"""Name resolution and the module graph (spec 7.3, 8.1 step 3; phase 2d).

``resolve(module, diags, stdlib)`` resolves the entry module and, through
its ``import`` items, every module it reaches (transitively, cycles
allowed): it reads and parses each imported file once (keyed by its real
path), builds one ``ModuleScope`` per module -- one symbol per top-level
``const`` / ``fn`` / extern fn / import, duplicates are N002 -- and links
each ``ImportSymbol`` to the scope of the module it names.  Import paths
(decisions D-084): ``import ./a/b`` and ``import ../x/y`` are relative to
the importing file, ``import std.a.b`` to the standard library directory;
each names ``<path>.charmi`` or ``<path>/mod.charmi`` (exactly one must
exist, else N009).  The result is the entry module's scope; ``scope.graph``
lists every module, the entry first.

Local scopes (``let``/``var`` bindings, local constants) are created by
sema while it walks function bodies; ``LocalScope`` lives here so the two
stages share one definition of shadowing.

Symbols are plain classes.  Every symbol knows its defining ``module``
(``ModuleScope``) and whether it is ``is_pub`` (visible from other modules,
decisions D-086).  Sema fills in the "result" fields (``FnSymbol.hfn``,
``ExternFnSymbol.hext``, ``ConstSymbol.value``) as it checks declarations;
``types.StructType.assoc`` / ``types.EnumType.assoc`` map associated-item
names to ``FnSymbol`` / ``ConstSymbol`` objects created by sema for struct
and enum bodies.
"""

from __future__ import annotations

import os

from . import ast
from .diagnostics import Diagnostics, Label, SourceFile, Span
from . import types as T


# Names that denote built-in types.  They cannot be redefined by items or
# local bindings (N002), which keeps type and value lookup unambiguous
# (decisions D-023).
RESERVED_TYPE_NAMES: set[str] = set(T.PRIMITIVES.keys())


# ---------------------------------------------------------------------------
# Symbols


class Symbol:
    """Base class of module-level (and associated) symbols.  ``module`` is
    the defining ``ModuleScope`` (set by ``ModuleScope.define``, and by sema
    for associated items); ``is_pub``: visible outside it (D-086)."""

    def __init__(self, name: str, name_span: Span, decl: ast.Node):
        self.name = name
        self.name_span = name_span
        self.decl = decl
        self.module: ModuleScope | None = None
        self.is_pub = False
        if isinstance(decl, ast.Item):
            self.is_pub = decl.is_pub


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
    """``import ./util`` / ``import std.net as n``: the name of an imported
    module.  ``target`` is that module's scope, or None if the import could
    not be resolved (N009 / D001 / a parse error was reported).  ``pub
    import`` re-exports the module: ``m.util.f()`` from a module importing
    ``m`` (decisions D-086)."""

    def __init__(self, name: str, name_span: Span, decl: ast.ImportDecl):
        super().__init__(name, name_span, decl)
        self.target: ModuleScope | None = None


# ---------------------------------------------------------------------------
# Scopes


class ModuleScope:
    """All top-level names of one module (one file, spec 7.3), in
    declaration order, plus the module's place in the graph.

    * ``path``: the file path diagnostics print (``ast.Module.path``);
      ``real_path``: ``os.path.realpath`` of it, the module's identity.
    * ``display_name``: prefix of the module's qualified names in messages
      and type names (``util.Point``); "" for the entry module (decisions
      D-085).  ``link_prefix``: prefix of its functions' link names after
      ``charmi.`` (``charmi.util:util.f``); "" for the entry module.
    * ``imports``: its ``ImportSymbol``s in source order; ``graph``: the
      ``ModuleGraph`` it belongs to; ``index``: its position there.
    """

    def __init__(self, module: ast.Module):
        self.module = module
        self.symbols: dict[str, Symbol] = {}
        self.order: list[Symbol] = []
        self.path = module.path
        self.real_path = module.path
        self.display_name = ""
        self.link_prefix = ""
        self.index = 0
        self.imports: list[ImportSymbol] = []
        self.graph: ModuleGraph | None = None

    def lookup(self, name: str) -> Symbol | None:
        if name in self.symbols:
            return self.symbols[name]
        return None

    def qualify(self, name: str) -> str:
        """The qualified display name of a top-level item ``name``."""
        if self.display_name == "":
            return name
        return self.display_name + "." + name

    def define(self, sym: Symbol, diags: Diagnostics) -> bool:
        """Add ``sym``; report N002 and return False on a duplicate."""
        if not check_definable_name(sym.name, sym.name_span, diags):
            return False
        prev = self.lookup(sym.name)
        if prev is not None:
            report_duplicate(sym.name, sym.name_span, prev.name_span, diags)
            return False
        sym.module = self
        self.symbols[sym.name] = sym
        self.order.append(sym)
        return True


class ModuleGraph:
    """Every module of a program: the entry module first, then the imported
    ones in the order they were first reached (breadth first, imports in
    source order).  ``stdlib`` is the standard library directory used for
    ``import std.*`` (decisions D-084)."""

    def __init__(self, stdlib: str):
        self.stdlib = stdlib
        self.modules: list[ModuleScope] = []
        self.by_real_path: dict[str, ModuleScope] = {}
        self.display_names: set[str] = set()

    def add(self, ms: ModuleScope) -> None:
        ms.index = len(self.modules)
        ms.graph = self
        self.modules.append(ms)
        self.by_real_path[ms.real_path] = ms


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
    """The name an import binds: its alias, else the last path segment."""
    if decl.alias is not None:
        return decl.alias
    if decl.path:
        return decl.path[len(decl.path) - 1]
    return "<import>"


def import_text(decl: ast.ImportDecl) -> str:
    """The import path as written: ``./util``, ``../x/y``, ``std.net``."""
    if not decl.relative:
        return ".".join(decl.path)
    text = "/".join(decl.path)
    if len(decl.path) > 0 and decl.path[0] == "..":
        return text
    return "./" + text


def link_name(sym: Symbol) -> str:
    """The link name of a Charmi function: ``charmi.`` + the module's link
    prefix + the qualified name (``charmi.Ticket.redeem`` in the entry
    module, ``charmi.util:util.f`` elsewhere; decisions D-085)."""
    prefix = ""
    if sym.module is not None:
        prefix = sym.module.link_prefix
    qual = sym.name
    if isinstance(sym, FnSymbol):
        qual = sym.qual_name
    return "charmi." + prefix + qual


def default_stdlib() -> str:
    """``<repo>/std``: the ``std`` directory next to the ``charmi0`` package."""
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "std")


# ---------------------------------------------------------------------------
# Import paths (decisions D-084)


class ImportTarget:
    """Where an import points: ``path`` (the file to load, as diagnostics
    print it) or ``error`` (the N009 message) plus a ``help`` line."""

    def __init__(self, path: str, error: str, help: str | None, label: str = "module not found"):
        self.path = path
        self.error = error
        self.help = help
        self.label = label


def find_import(decl: ast.ImportDecl, importer_path: str, stdlib: str) -> ImportTarget:
    """The file ``decl`` names: ``<base>.charmi`` or ``<base>/mod.charmi``,
    where ``<base>`` is the path relative to the importing file's directory
    (``./``, ``../``) or to ``stdlib`` (``std.a.b``).  Exactly one of the two
    files must exist."""
    text = import_text(decl)
    if len(decl.path) == 0:
        return ImportTarget("", f"`import {text}` names no module", None)
    if decl.relative:
        base = os.path.dirname(importer_path)
        for seg in decl.path:
            base = os.path.join(base, seg)
    else:
        if decl.path[0] != "std":
            return ImportTarget(
                "", f"cannot find module `{text}`: a non-relative import must start with `std.`",
                f"write `./{'/'.join(decl.path)}` for a file relative to this one; package "
                "imports arrive with `charmi.toml` in phase 7 (decisions D-084)")
        if len(decl.path) < 2:
            return ImportTarget("", "`import std` names no module", "import a module of the standard "
                                "library: `import std.name` (decisions D-084)")
        base = stdlib
        i = 1
        while i < len(decl.path):
            base = os.path.join(base, decl.path[i])
            i += 1
    base = os.path.normpath(base)
    flat = base + ".charmi"
    nested = os.path.join(base, "mod.charmi")
    has_flat = os.path.isfile(flat)
    has_nested = os.path.isfile(nested)
    if has_flat and has_nested:
        return ImportTarget("", f"module `{text}` is ambiguous: both `{flat}` and `{nested}` exist",
                            "remove or rename one of them (decisions D-084)", "ambiguous module path")
    if has_flat:
        return ImportTarget(flat, "", None)
    if has_nested:
        return ImportTarget(nested, "", None)
    where = ""
    if not decl.relative:
        where = f" (standard library: `{stdlib}`)"
    # A path that exists but is not a regular file (a directory, a device).
    odd: list[str] = []
    if os.path.exists(flat):
        odd.append(flat)
    if os.path.exists(nested):
        odd.append(nested)
    if len(odd) > 0:
        what = " and ".join("`" + o + "`" for o in odd)
        verb = "is not a regular file" if len(odd) == 1 else "are not regular files"
        return ImportTarget("", f"cannot find module `{text}`: {what} {verb}{where}",
                            f"a module is the file `{os.path.basename(flat)}` or `{os.path.basename(base)}/mod.charmi` "
                            "(decisions D-084)", "not a module file")
    return ImportTarget("", f"cannot find module `{text}`: neither `{flat}` nor `{nested}` exists{where}",
                        None)


def display_name_taken(graph: ModuleGraph, name: str) -> bool:
    """True if a module displayed as ``name`` would print like something
    else: another module's display name, or a top-level ``const`` of the
    entry module (whose names are unqualified, so the nested type of its
    ``const util = struct { pub const P = ... }`` prints as ``util.P``;
    decisions D-085)."""
    if name == "" or name in graph.display_names:
        return True
    if len(graph.modules) > 0 and isinstance(graph.modules[0].lookup(name), ConstSymbol):
        return True
    return False


def module_display_name(graph: ModuleGraph, decl: ast.ImportDecl, path: str) -> str:
    """The display name of a newly loaded module (decisions D-085): the file
    stem (the directory name for a ``mod.charmi``), or, if that is taken
    (``display_name_taken``), its path without ``.charmi`` / ``/mod.charmi``
    relative to the entry module's directory (``a/util``, ``../lib/util``)
    or, for the standard library, below ``std/`` (``std/net``).  A ``/``
    is in no Charmi name, so a path form never prints like an item."""
    base = os.path.splitext(path)[0]
    if os.path.basename(base) == "mod":
        base = os.path.dirname(base)
    stem = os.path.basename(base)
    if not display_name_taken(graph, stem):
        return stem
    if decl.relative and len(graph.modules) > 0:
        key = os.path.relpath(base, os.path.dirname(graph.modules[0].path)).replace(os.sep, "/")
        if "/" not in key:
            key = "./" + key  # next to the entry module
    else:
        key = "std/" + os.path.relpath(base, graph.stdlib).replace(os.sep, "/")
    if "/" in key and not display_name_taken(graph, key):
        return key
    n = len(graph.modules)
    while display_name_taken(graph, key + "#" + str(n)):
        n += 1
    return key + "#" + str(n)


def read_module_source(path: str, span: Span, diags: Diagnostics) -> SourceFile | None:
    """Read an imported file; D001 at the import if it cannot be read."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        diags.error("D001", f"cannot read module file `{path}`: {exc}", span, label="imported here")
        return None
    return SourceFile(path, text)


# ---------------------------------------------------------------------------
# Entry points


def define_module_names(scope: ModuleScope, diags: Diagnostics) -> None:
    """One symbol per top-level item of ``scope.module`` (N002 on duplicates)."""
    for item in scope.module.items:
        if isinstance(item, ast.FnDecl):
            if item.is_extern:
                abi = item.abi if item.abi is not None else "c"
                scope.define(ExternFnSymbol(item.name, item.name_span, item, abi), diags)
            else:
                scope.define(FnSymbol(item.name, item.name_span, item, None, scope.qualify(item.name)), diags)
        elif isinstance(item, ast.ConstDecl):
            scope.define(ConstSymbol(item.name, item.name_span, item, None, scope.qualify(item.name)), diags)
        elif isinstance(item, ast.ExternBlock):
            for fn in item.fns:
                esym = ExternFnSymbol(fn.name, fn.name_span, fn, item.abi)
                if item.is_pub:
                    esym.is_pub = True  # `pub extern "c" { ... }` exports every fn
                scope.define(esym, diags)
        elif isinstance(item, ast.ImportDecl):
            isym = ImportSymbol(import_name(item), item.span, item)
            if scope.define(isym, diags):
                scope.imports.append(isym)
        # TestDecl / ComptimeItem / MacroItem define no names; sema reports T015.


def resolve(module: ast.Module, diags: Diagnostics, stdlib: str | None = None) -> ModuleScope:
    """Resolve ``module`` and every module its imports reach.  Returns the
    entry module's scope; ``scope.graph.modules`` lists all of them."""
    from . import parser  # imported files are parsed here (spec 8.1 step 3)

    if stdlib is None:
        stdlib = default_stdlib()
    graph = ModuleGraph(stdlib)
    entry = ModuleScope(module)
    entry.real_path = os.path.realpath(module.path)
    graph.add(entry)
    i = 0
    while i < len(graph.modules):
        ms = graph.modules[i]
        define_module_names(ms, diags)
        for isym in ms.imports:
            decl = isym.decl
            assert isinstance(decl, ast.ImportDecl)
            found = find_import(decl, ms.path, stdlib)
            if found.error != "":
                diags.error("N009", found.error, decl.span, label=found.label, help=found.help)
                continue
            real = os.path.realpath(found.path)
            target = graph.by_real_path.get(real)
            if target is None:
                src = read_module_source(found.path, decl.span, diags)
                if src is None:
                    continue
                target = ModuleScope(parser.parse(src, diags))
                target.real_path = real
                target.display_name = module_display_name(graph, decl, found.path)
                target.link_prefix = target.display_name + ":"
                graph.display_names.add(target.display_name)
                graph.add(target)
            isym.target = target
        i += 1
    return entry
