"""Name resolution for a single module (spec 8.1 step 3, checkpoint 1).

``resolve(module, diags)`` builds the module scope: one symbol per top-level
``const`` / ``fn`` / extern fn (and import alias), reporting duplicates as
N002.  Local scopes (``let``/``var`` bindings, local constants) are created by
sema while it walks function bodies; ``LocalScope`` lives here so the two
stages share one definition of shadowing.

Symbols are plain classes.  Sema fills in the "result" fields
(``FnSymbol.hfn``, ``ExternFnSymbol.hext``, ``ConstSymbol.value``) as it
checks declarations; ``types.StructType.assoc`` / ``types.EnumType.assoc``
map associated-item names to ``FnSymbol`` / ``ConstSymbol`` objects created
by sema for struct and enum bodies.
"""

from __future__ import annotations

from . import ast
from .diagnostics import Diagnostics, Label, Span
from . import types as T


# Names that denote built-in types.  They cannot be redefined by items or
# local bindings (N002), which keeps type and value lookup unambiguous
# (decisions D-023).
RESERVED_TYPE_NAMES: set[str] = set(T.PRIMITIVES.keys())


# ---------------------------------------------------------------------------
# Symbols


class Symbol:
    """Base class of module-level (and associated) symbols."""

    def __init__(self, name: str, name_span: Span, decl: ast.Node):
        self.name = name
        self.name_span = name_span
        self.decl = decl


class FnSymbol(Symbol):
    """A Charmi function (top-level or associated with a struct or enum)."""

    def __init__(self, name: str, name_span: Span, decl: ast.FnDecl,
                 owner: T.Type | None, qual_name: str):
        super().__init__(name, name_span, decl)
        self.owner = owner  # struct or enum whose body declares the fn, or None
        self.qual_name = qual_name  # "ok", "Ticket.redeem"
        self.hfn = None  # hir.HFunction, set by sema once the signature is known
        # "value" | "ref" | "mut" if the first param is `self: Self/&Self/&mut Self`
        self.self_kind: str | None = None


class ExternFnSymbol(Symbol):
    """A function declared in an ``extern "c" { ... }`` block."""

    def __init__(self, name: str, name_span: Span, decl: ast.FnDecl, abi: str):
        super().__init__(name, name_span, decl)
        self.abi = abi
        self.hext = None  # hir.HExtern, set by sema


# ConstSymbol evaluation states.
CONST_UNEVALUATED = 0
CONST_EVALUATING = 1
CONST_DONE = 2


class ConstValue:
    """The value of a ``const`` item: an integer, a float, a bool, or a type.

    kind in {"int", "float", "bool", "type", "error"}.  For "int" and
    "float", ``ty`` is the constant's type (``comptime_int`` /
    ``comptime_float`` if unannotated, decisions D-003, D-056).
    """

    def __init__(self, kind: str, ty: T.Type | None, int_value: int = 0,
                 bool_value: bool = False, type_value: T.Type | None = None,
                 float_value: float = 0.0):
        self.kind = kind
        self.ty = ty
        self.int_value = int_value
        self.bool_value = bool_value
        self.type_value = type_value
        self.float_value = float_value

    def __repr__(self) -> str:
        if self.kind == "int":
            return f"<const int {self.int_value}: {self.ty}>"
        if self.kind == "float":
            return f"<const float {self.float_value}: {self.ty}>"
        if self.kind == "bool":
            return f"<const bool {self.bool_value}>"
        if self.kind == "type":
            return f"<const type {self.type_value}>"
        return "<const error>"


class ConstSymbol(Symbol):
    """A ``const`` item (top-level or inside a struct body)."""

    def __init__(self, name: str, name_span: Span, decl: ast.ConstDecl,
                 owner: T.Type | None, qual_name: str):
        super().__init__(name, name_span, decl)
        self.owner = owner
        self.qual_name = qual_name
        self.state = CONST_UNEVALUATED
        self.value: ConstValue | None = None
        # The nominal struct type created by this const (`const P = struct {...}`).
        self.struct: T.StructType | None = None
        # The nominal enum type created by this const (`const E = enum {...}`).
        self.enum: T.EnumType | None = None


class ImportSymbol(Symbol):
    """``import a.b`` (phase 2).  Sema reports T015 at the import."""

    def __init__(self, name: str, name_span: Span, decl: ast.ImportDecl):
        super().__init__(name, name_span, decl)


# ---------------------------------------------------------------------------
# Scopes


class ModuleScope:
    """All top-level names of one module, in declaration order."""

    def __init__(self, module: ast.Module):
        self.module = module
        self.symbols: dict[str, Symbol] = {}
        self.order: list[Symbol] = []

    def lookup(self, name: str) -> Symbol | None:
        if name in self.symbols:
            return self.symbols[name]
        return None

    def define(self, sym: Symbol, diags: Diagnostics) -> bool:
        """Add ``sym``; report N002 and return False on a duplicate."""
        if not check_definable_name(sym.name, sym.name_span, diags):
            return False
        prev = self.lookup(sym.name)
        if prev is not None:
            report_duplicate(sym.name, sym.name_span, prev.name_span, diags)
            return False
        self.symbols[sym.name] = sym
        self.order.append(sym)
        return True


class LocalScope:
    """A block scope inside a function body.

    Entries are ``hir.HLocal`` (bindings) or ``ConstValue`` (local ``const``).
    Redefining a name in the same scope shadows the earlier binding (``let x
    = 1`` then ``let x = x +% 1``).
    """

    def __init__(self, parent: "LocalScope | None"):
        self.parent = parent
        self.names: dict[str, object] = {}

    def define(self, name: str, entry: object) -> None:
        self.names[name] = entry

    def lookup(self, name: str) -> object | None:
        scope: LocalScope | None = self
        while scope is not None:
            if name in scope.names:
                return scope.names[name]
            scope = scope.parent
        return None


# ---------------------------------------------------------------------------
# Helpers shared with sema


def report_duplicate(name: str, span: Span, first: Span | None, diags: Diagnostics) -> None:
    secondary = []
    if first is not None:
        secondary.append(Label(first, f"first definition of `{name}` here"))
    diags.error("N002", f"`{name}` is defined more than once", span,
                label=f"`{name}` redefined here", secondary=secondary)


def check_definable_name(name: str, span: Span, diags: Diagnostics) -> bool:
    """Built-in type names cannot be redefined (decisions D-023)."""
    if name in RESERVED_TYPE_NAMES:
        diags.error("N002", f"`{name}` is a built-in type and cannot be redefined", span,
                    label="redefines a built-in type")
        return False
    return True


def import_name(decl: ast.ImportDecl) -> str:
    if decl.alias is not None:
        return decl.alias
    if decl.path:
        return decl.path[len(decl.path) - 1]
    return "<import>"


# ---------------------------------------------------------------------------
# Entry point


def resolve(module: ast.Module, diags: Diagnostics) -> ModuleScope:
    scope = ModuleScope(module)
    for item in module.items:
        if isinstance(item, ast.FnDecl):
            if item.is_extern:
                abi = item.abi if item.abi is not None else "c"
                scope.define(ExternFnSymbol(item.name, item.name_span, item, abi), diags)
            else:
                scope.define(FnSymbol(item.name, item.name_span, item, None, item.name), diags)
        elif isinstance(item, ast.ConstDecl):
            scope.define(ConstSymbol(item.name, item.name_span, item, None, item.name), diags)
        elif isinstance(item, ast.ExternBlock):
            for fn in item.fns:
                scope.define(ExternFnSymbol(fn.name, fn.name_span, fn, item.abi), diags)
        elif isinstance(item, ast.ImportDecl):
            # Registered so later uses do not cascade into N001; sema reports T015.
            name = import_name(item)
            if scope.lookup(name) is None and name not in RESERVED_TYPE_NAMES:
                scope.define(ImportSymbol(name, item.span, item), diags)
        # TestDecl / ComptimeItem / MacroItem define no names; sema reports T015.
    return scope
