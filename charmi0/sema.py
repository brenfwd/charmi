"""Type checking: ``ast.Module`` + ``resolve.ModuleScope`` -> ``hir.HProgram``.

Checkpoint-1 scope (spec 10): integers, bool, void, never, structs (free and
linear) with associated fns and methods, ``let``/``var``, ``if``/``else``
expressions, ``while``, ``loop``/``break``, ``return``, wrapping arithmetic,
comparisons and bitwise ops, ``extern "c"`` functions (variadic too),
``unsafe`` blocks/fns, string literals as ``*u8``, integer ``const`` items.
Every other construct is reported as T015 rather than crashing.

Structure:

* ``Checker`` owns module-level state: const evaluation (struct type
  creation, integer folding), the type evaluator, function/extern
  signatures, and the final ``HProgram``.
* ``BodyChecker`` checks one function body (or one const initializer in
  "const mode") and produces typed HIR, honouring the invariants listed in
  ``hir.py``.

Recovery: an expression that failed to check gets the type ``ERR``; every
rule silently accepts ``ERR`` so one mistake produces one diagnostic.  ``ERR``
never reaches lowering because lowering only runs when sema reported nothing.

Gap-filling rules are recorded in docs/decisions.md (D-003..D-006, D-008,
D-009, D-011, D-013..D-016, D-019, D-020, D-023..D-028).
"""

from __future__ import annotations

from . import ast
from . import hir
from . import resolve as R
from . import types as T
from .diagnostics import Diagnostics, Label, Span


# ---------------------------------------------------------------------------
# Error type


class ErrorType(T.Type):
    """Type of an expression that already produced a diagnostic."""

    def __str__(self) -> str:
        return "<error>"

    def __repr__(self) -> str:
        return "<type error>"


ERR = ErrorType()

STR_TYPE = T.RawPtrType(T.U8, False)  # decisions D-005


def is_err(t: T.Type | None) -> bool:
    return isinstance(t, ErrorType)


def is_never(t: T.Type | None) -> bool:
    return isinstance(t, T.NeverType)


def is_void(t: T.Type | None) -> bool:
    return isinstance(t, T.VoidType)


def is_comptime_int(t: T.Type | None) -> bool:
    return isinstance(t, T.ComptimeIntType)


def is_int(t: T.Type | None) -> bool:
    return isinstance(t, T.IntType)


def unparen(e: ast.Expr) -> ast.Expr:
    while isinstance(e, ast.Paren):
        e = e.inner
    return e


def kw_span(span: Span, length: int) -> Span:
    """The keyword at the start of ``span`` (``if``/``while``/``loop``)."""
    end = span.start + length
    if end > span.end:
        end = span.end
    return Span(span.file, span.start, end)


# ---------------------------------------------------------------------------
# Integer folding helpers


def wrap_int(value: int, ty: T.IntType) -> int:
    mask = (1 << ty.bits) - 1
    v = value & mask
    if ty.signed and v >= (1 << (ty.bits - 1)):
        v = v - (1 << ty.bits)
    return v


def trunc_div(a: int, b: int) -> int:
    """Division truncating toward zero (LLVM sdiv/udiv semantics)."""
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        return -q
    return q


def trunc_rem(a: int, b: int) -> int:
    return a - b * trunc_div(a, b)


def range_text(ty: T.IntType) -> str:
    return f"{ty.min}..={ty.max}"


def lossless_widening(src: T.IntType, dst: T.IntType) -> bool:
    """decisions D-025: lossless integer conversions only."""
    if src.signed == dst.signed:
        return dst.bits >= src.bits
    if not src.signed and dst.signed:
        return dst.bits > src.bits
    return False


def is_literal(h: hir.HExpr) -> bool:
    return isinstance(h, (hir.HIntLit, hir.HBoolLit, hir.HStrLit, hir.HVoidLit))


def diverges(h: hir.HExpr) -> bool:
    if is_never(h.ty):
        return True
    if isinstance(h, hir.HCoerce) and h.kind == "never":
        return True
    return False


def by_value_structs(ty: T.Type) -> list[T.StructType]:
    """Struct types stored inline in a value of ``ty`` (not behind a pointer)."""
    if isinstance(ty, T.StructType):
        return [ty]
    if isinstance(ty, T.TupleType):
        out: list[T.StructType] = []
        for e in ty.elems:
            out.extend(by_value_structs(e))
        return out
    if isinstance(ty, T.ArrayType):
        if ty.length > 0:
            return by_value_structs(ty.elem)
    return []


def path_str(h: hir.HExpr) -> str:
    """Source-like text of a place, for messages.  A field reached through a
    reference prints as written with auto-deref (``p.x``); through a raw
    pointer as ``(*p).x`` (``*p.x`` would mean ``*(p.x)``, spec 2)."""
    if isinstance(h, hir.HLocalRef):
        return h.local.name
    if isinstance(h, hir.HField):
        base = h.base
        while isinstance(base, hir.HDeref) and isinstance(base.base.ty, T.RefType):
            base = base.base  # auto-deref, as written
        if isinstance(base, hir.HDeref):
            return "(" + path_str(base) + ")." + h.name
        return path_str(base) + "." + h.name
    if isinstance(h, hir.HDeref):
        return "*" + path_str(h.base)
    return "<value>"


def source_text(span: Span) -> str:
    return span.file.text[span.start:span.end]


def compound_wrap_help(s: ast.Assign, op: str) -> str:
    """P001 help for `v += a`: there is no `+%=` (D-004), so spell out the
    wrapping assignment."""
    target = source_text(s.target.span)
    value = source_text(s.value.span)
    if "\n" in target or len(target) > 40:
        target = "x"
    if "\n" in value or len(value) > 40:
        value = "..."
    elif isinstance(s.value, ast.Binary):
        value = "(" + value + ")"  # `v -= a - b` is `v = v -% (a - b)`
    return (f"write `{target} = {target} {op}% {value}`: there are no wrapping compound assignments "
            "(range analysis arrives in phase 3; decisions D-004)")


def place_through_deref(h: hir.HExpr) -> bool:
    cur = h
    while True:
        if isinstance(cur, hir.HDeref):
            return True
        if isinstance(cur, hir.HField):
            cur = cur.base
            continue
        return False


def simple_place(h: hir.HExpr) -> bool:
    """A place rooted at a local through fields/derefs (no calls)."""
    if isinstance(h, hir.HLocalRef):
        return True
    if isinstance(h, hir.HField):
        return simple_place(h.base)
    if isinstance(h, hir.HDeref):
        return simple_place(h.base)
    return False


def clone_place(h: hir.HExpr) -> hir.HExpr:
    if isinstance(h, hir.HLocalRef):
        return hir.HLocalRef(h.ty, h.span, h.local)
    if isinstance(h, hir.HField):
        return hir.HField(h.ty, h.span, clone_place(h.base), h.index, h.name)
    if isinstance(h, hir.HDeref):
        return hir.HDeref(h.ty, h.span, clone_place(h.base))
    raise ValueError("clone_place on a non-place")


CMP_OPS = {"==": "eq", "!=": "ne", "<": "lt", "<=": "le", ">": "gt", ">=": "ge"}
ARITH_OPS = {"+": "add", "-": "sub", "*": "mul"}
WRAP_OPS = {"+%": "add_wrap", "-%": "sub_wrap", "*%": "mul_wrap"}
BIT_OPS = {"&": "and", "|": "or", "^": "xor"}
DIV_OPS = {"/": "div", "%": "rem"}
SHIFT_OPS = {"<<": "shl", ">>": "shr"}

COMPOUND_OPS = {"+=": "+", "-=": "-", "*=": "*", "&=": "&", "|=": "|", "^=": "^"}

UNSUPPORTED_EXPRS: list[tuple[type, str]] = [
    (ast.FloatLit, "floating-point literals arrive in phase 2"),
    (ast.NullLit, "`null` arrives in phase 2"),
    (ast.DotName, "enum literals and anonymous tuples arrive in phase 2"),
    (ast.Index, "indexing arrives in phase 2"),
    (ast.SliceExpr, "slicing arrives in phase 2"),
    (ast.RawGroup, "raw brace-group arguments arrive in phase 4"),
    (ast.BuiltinCall, "builtin functions (`@name(...)`) arrive in phase 4"),
    (ast.Try, "the `?` operator arrives in phase 2"),
    (ast.ArrayLit, "array literals arrive in phase 2"),
    (ast.Tuple, "tuples arrive in phase 2"),
    (ast.Match, "`match` arrives in phase 2"),
    (ast.For, "`for` loops arrive in phase 2"),
    (ast.Closure, "closures arrive in phase 2"),
    (ast.Quote, "`quote` arrives in phase 4"),
]

TYPE_EXPR_NODES = (
    ast.StructType, ast.EnumType, ast.UnionType, ast.PtrType, ast.ArrayType,
    ast.SliceType, ast.OptionalType, ast.ErrorUnionType, ast.FnTypeExpr,
)


def unsupported_reason(e: ast.Node) -> str | None:
    for cls, why in UNSUPPORTED_EXPRS:
        if isinstance(e, cls):
            return why
    return None


# ---------------------------------------------------------------------------
# Module-level checker


class Checker:
    def __init__(self, module: ast.Module, scope: R.ModuleScope, diags: Diagnostics):
        self.module = module
        self.scope = scope
        self.diags = diags
        self.structs: list[T.StructType] = []
        # struct uid -> enclosing struct (for nested `const Inner = struct {...}`)
        self.struct_parent: dict[int, T.StructType | None] = {}
        # struct uid -> associated symbols in declaration order
        self.struct_assoc_order: dict[int, list[R.Symbol]] = {}
        self.fn_order: list[R.FnSymbol] = []
        self.extern_order: list[R.ExternFnSymbol] = []
        self.link_libs: list[str] = []
        self.main: hir.HFunction | None = None
        # Top-level items (their attributes are checked once, in run()).
        self.top_items: set[ast.Item] = set()
        # Consts whose cycle was reported (T018): one error per cycle, even
        # though the type evaluator may look at the cyclic name twice.
        self.cycle_reported: set[str] = set()

    def error(self, code: str, message: str, span: Span | None, label: str = "",
              help: str | None = None, secondary: list[Label] | None = None,
              notes: list[str] | None = None) -> None:
        self.diags.error(code, message, span, label=label, secondary=secondary,
                         notes=notes, help=help)

    # -- driver ------------------------------------------------------------

    def run(self) -> hir.HProgram:
        # 1. items that are not supported yet, attributes
        self.check_attrs(self.module.attrs)  # trailing module-level `@link(...)`
        for item in self.module.items:
            self.top_items.add(item)
            self.check_item_kind(item)
            self.check_attrs(item.attrs)
        # 2. constants: creates struct types, folds integer constants
        for sym in self.scope.order:
            if isinstance(sym, R.ConstSymbol):
                self.eval_const(sym, sym.name_span)
        i = 0
        while i < len(self.structs):
            st = self.structs[i]
            for asym in self.struct_assoc_order[st.uid]:
                if isinstance(asym, R.ConstSymbol):
                    self.eval_const(asym, asym.name_span)
            i += 1
        self.check_recursive_structs()
        # 3. signatures, in source order (associated fns after their struct)
        for item in self.module.items:
            if isinstance(item, ast.FnDecl):
                sym = self.scope.lookup(item.name)
                if isinstance(sym, R.FnSymbol) and sym.decl is item:
                    self.collect_fn(sym)
                elif isinstance(sym, R.ExternFnSymbol) and sym.decl is item:
                    self.collect_extern(sym)
            elif isinstance(item, ast.ConstDecl):
                sym = self.scope.lookup(item.name)
                if isinstance(sym, R.ConstSymbol) and sym.decl is item and sym.struct is not None:
                    self.collect_struct_fns(sym.struct)
            elif isinstance(item, ast.ExternBlock):
                for fn in item.fns:
                    sym = self.scope.lookup(fn.name)
                    if isinstance(sym, R.ExternFnSymbol) and sym.decl is fn:
                        self.collect_extern(sym)
        for fsym in self.fn_order:
            self.declare_fn(fsym)
        for esym in self.extern_order:
            self.declare_extern(esym)
        main_sym = self.scope.lookup("main")
        if main_sym is not None:
            self.check_main(main_sym)
        # 4. bodies
        for fsym in self.fn_order:
            self.check_fn_body(fsym)
        functions = []
        for fsym in self.fn_order:
            if fsym.hfn is not None:
                functions.append(fsym.hfn)
        externs = []
        for esym in self.extern_order:
            if esym.hext is not None:
                externs.append(esym.hext)
        return hir.HProgram(functions=functions, externs=externs, structs=list(self.structs),
                            main=self.main, link_libs=list(self.link_libs))

    def collect_fn(self, sym: R.FnSymbol) -> None:
        self.fn_order.append(sym)

    def collect_extern(self, sym: R.ExternFnSymbol) -> None:
        self.extern_order.append(sym)

    def collect_struct_fns(self, st: T.StructType) -> None:
        for asym in self.struct_assoc_order[st.uid]:
            if isinstance(asym, R.FnSymbol):
                self.collect_fn(asym)
            elif isinstance(asym, R.ConstSymbol) and asym.struct is not None:
                self.collect_struct_fns(asym.struct)

    def check_item_kind(self, item: ast.Item) -> None:
        if isinstance(item, ast.ImportDecl):
            self.error("T015", "`import` is not supported yet (modules arrive in phase 2)",
                       item.span, label="imports arrive in phase 2")
        elif isinstance(item, ast.TestDecl):
            self.error("T015", "`test` blocks are not supported yet (phase 5)", item.span)
        elif isinstance(item, ast.ComptimeItem):
            self.error("T015", "module-level `comptime` blocks are not supported yet (phase 4)",
                       item.span)
        elif isinstance(item, ast.MacroItem):
            self.error("T015", "module-level macro invocations are not supported yet (phase 4)",
                       item.span)
        elif isinstance(item, ast.FnDecl):
            if not item.is_extern and item.body is None:
                # Parser recovery produced a body-less fn; it reported already.
                pass
        elif isinstance(item, ast.ExternBlock):
            if item.abi != "c":
                self.error("T015", f"extern ABI \"{item.abi}\" is not supported; only \"c\"",
                           item.span)

    def check_attrs(self, attrs: list[ast.Attribute]) -> None:
        for a in attrs:
            if a.name == "link":
                ok = len(a.args) == 1 and isinstance(a.args[0], ast.StrLit) and len(a.kwargs) == 0
                if ok:
                    lit = a.args[0]
                    assert isinstance(lit, ast.StrLit)
                    self.link_libs.append(lit.value.decode("utf-8", errors="replace"))
                else:
                    self.error("T001", "`@link` expects one string argument: `@link(\"z\")`", a.span)
            else:
                self.error("T015", f"attribute `@{a.name}` is not supported yet", a.span,
                           help="supported in checkpoint 1: `@link(\"lib\")`")

    # -- constants ---------------------------------------------------------

    def eval_const(self, sym: R.ConstSymbol, use_span: Span) -> R.ConstValue:
        if sym.state == R.CONST_DONE and sym.value is not None:
            return sym.value
        if sym.state == R.CONST_EVALUATING:
            if sym.value is not None:
                # A struct type under construction: refer to it (e.g. `next: *Node`).
                return sym.value
            if sym.qual_name not in self.cycle_reported:
                self.cycle_reported.add(sym.qual_name)
                self.error("T018", f"the value of `{sym.qual_name}` depends on itself", use_span,
                           label="cyclic reference", secondary=[Label(sym.name_span, "defined here")])
            return R.ConstValue("error", ERR)
        sym.state = R.CONST_EVALUATING
        v = self.compute_const(sym)
        sym.value = v
        sym.state = R.CONST_DONE
        return v

    def compute_const(self, sym: R.ConstSymbol) -> R.ConstValue:
        decl = sym.decl
        assert isinstance(decl, ast.ConstDecl)
        if sym.owner is not None:
            self.check_attrs(decl.attrs)
        init = unparen(decl.value)
        owner = sym.owner
        if isinstance(init, ast.StructType):
            if decl.ty is not None:
                self.error("T015", "type annotations on type constants are not supported", decl.ty.span)
            st = self.create_struct(init, sym)
            return R.ConstValue("type", T.TYPE, type_value=st)
        if self.is_type_like(init, owner, None):
            if decl.ty is not None:
                self.error("T015", "type annotations on type constants are not supported", decl.ty.span)
            t = self.eval_type(init, owner, None)
            if is_err(t):
                return R.ConstValue("error", ERR)
            return R.ConstValue("type", T.TYPE, type_value=t)
        bc = BodyChecker(self, None, None, owner, True)
        return bc.const_value(decl)

    def create_struct(self, node: ast.StructType, sym: R.ConstSymbol) -> T.StructType:
        st = T.StructType(name=sym.qual_name, declared_linear=node.is_linear,
                          span=sym.name_span, module=self.module)
        sym.struct = st
        sym.value = R.ConstValue("type", T.TYPE, type_value=st)
        self.structs.append(st)
        self.struct_parent[st.uid] = sym.owner
        self.struct_assoc_order[st.uid] = []
        self.check_attrs(node.attrs)
        # Associated items first, so field types may name `Self.Inner`.
        first_span: dict[str, Span] = {}
        for d in node.decls:
            if isinstance(d, ast.FnDecl):
                name = d.name
                name_span = d.name_span
                asym: R.Symbol = R.FnSymbol(name, name_span, d, st, st.name + "." + name)
                if d.is_extern:
                    self.error("T015", "extern fns inside struct bodies are not supported", d.span)
                    continue
            elif isinstance(d, ast.ConstDecl):
                name = d.name
                name_span = d.name_span
                asym = R.ConstSymbol(name, name_span, d, st, st.name + "." + name)
            else:
                self.error("T015", "only `fn` and `const` declarations are supported inside a struct body",
                           d.span)
                continue
            if not R.check_definable_name(name, name_span, self.diags):
                continue
            if name in first_span:
                R.report_duplicate(name, name_span, first_span[name], self.diags)
                continue
            first_span[name] = name_span
            st.assoc[name] = asym
            self.struct_assoc_order[st.uid].append(asym)
        field_spans: dict[str, Span] = {}
        for f in node.fields:
            fty = self.eval_type(f.ty, st, None)
            if f.name in field_spans:
                R.report_duplicate(f.name, f.name_span, field_spans[f.name], self.diags)
                continue
            field_spans[f.name] = f.name_span
            if isinstance(fty, (T.RefType, T.SliceType)):
                self.error("T020", f"field `{f.name}` has reference type `{fty}`; struct fields "
                           "cannot hold references yet", f.ty.span,
                           label="reference-typed field",
                           help="view types arrive with the full borrow checker in phase 2 (decisions D-019); "
                                "use a raw pointer inside `unsafe` code instead")
                fty = ERR
            elif is_never(fty):
                self.error("T020", f"field `{f.name}` cannot have type `never`", f.ty.span)
                fty = ERR
            st.fields.append(T.StructField(f.name, fty, f.name_span, f.is_pub))
        return st

    def check_recursive_structs(self) -> None:
        reported: set[int] = set()
        for st in self.structs:
            if st.uid in reported:
                continue
            path: list[tuple[T.StructType, T.StructField]] = []
            visited: set[int] = set()
            if not self.find_cycle(st, st, visited, path):
                continue
            notes = []
            for owner, f in path:
                notes.append(f"`{owner.name}.{f.name}` stores `{f.ty}` by value")
                reported.add(owner.uid)
            first_owner, first_field = path[0]
            self.error("T019", f"recursive struct `{st.name}` has infinite size",
                       first_field.span if first_field.span is not None else st.span,
                       label="recursive without indirection", notes=notes,
                       help="store the recursive part behind a raw pointer (`*T`)")

    def find_cycle(self, cur: T.StructType, target: T.StructType, visited: set[int],
                   path: list[tuple[T.StructType, T.StructField]]) -> bool:
        for f in cur.fields:
            for inner in by_value_structs(f.ty):
                path.append((cur, f))
                if inner is target:
                    return True
                if inner.uid not in visited:
                    visited.add(inner.uid)
                    if self.find_cycle(inner, target, visited, path):
                        return True
                path.pop()
        return False

    # -- type evaluator ----------------------------------------------------

    def type_path(self, e: ast.Expr, owner: T.StructType | None,
                  scope: R.LocalScope | None) -> T.Type | None:
        """The type denoted by a Name/Field path, or None if it is not a type.
        Reports nothing except errors inside const definitions it evaluates."""
        e = unparen(e)
        if isinstance(e, ast.Name):
            name = e.ident
            if scope is not None:
                entry = scope.lookup(name)
                if isinstance(entry, hir.HLocal):
                    return None
                if isinstance(entry, R.ConstValue):
                    if entry.kind == "type":
                        return entry.type_value
                    if entry.kind == "error":
                        return ERR
                    return None
            if name == "Self" and owner is not None:
                return owner
            sym = self.scope.lookup(name)
            if isinstance(sym, R.ConstSymbol):
                v = self.eval_const(sym, e.span)
                if v.kind == "type":
                    return v.type_value
                if v.kind == "error":
                    return ERR
                return None
            if isinstance(sym, R.ImportSymbol):
                return ERR  # T015 reported at the import
            if sym is not None:
                return None
            if name in T.PRIMITIVES:
                return T.PRIMITIVES[name]
            return None
        if isinstance(e, ast.Field):
            base = self.type_path(e.base, owner, scope)
            if base is None:
                return None
            if is_err(base):
                return ERR
            if isinstance(base, T.StructType):
                asym = base.assoc.get(e.name)
                if isinstance(asym, R.ConstSymbol):
                    v = self.eval_const(asym, e.name_span)
                    if v.kind == "type":
                        return v.type_value
                    if v.kind == "error":
                        return ERR
            return None
        return None

    def name_exists(self, name: str, owner: T.StructType | None, scope: R.LocalScope | None) -> bool:
        if scope is not None and scope.lookup(name) is not None:
            return True
        if name == "Self" and owner is not None:
            return True
        if self.scope.lookup(name) is not None:
            return True
        return name in T.PRIMITIVES

    def is_type_like(self, e: ast.Expr, owner: T.StructType | None,
                     scope: R.LocalScope | None) -> bool:
        e = unparen(e)
        if isinstance(e, (ast.Name, ast.Field)):
            return self.type_path(e, owner, scope) is not None
        if isinstance(e, ast.Unary) and (e.op == "&" or e.op == "&mut" or e.op == "*"):
            return self.is_type_like(e.operand, owner, scope)
        if isinstance(e, TYPE_EXPR_NODES):
            return True
        return False

    def eval_type(self, e: ast.Expr, owner: T.StructType | None,
                  scope: R.LocalScope | None) -> T.Type:
        """Evaluate a type expression; reports N001/N005/T015 and returns ERR on failure."""
        e = unparen(e)
        if isinstance(e, ast.Name):
            return self.lookup_type_name(e.ident, e.span, owner, scope)
        if isinstance(e, ast.Field):
            base = self.type_path(e.base, owner, scope)
            if base is None:
                root = unparen(e.base)
                while isinstance(root, ast.Field):
                    root = unparen(root.base)
                if isinstance(root, ast.Name) and not self.name_exists(root.ident, owner, scope):
                    self.error("N001", f"cannot find `{root.ident}` in this scope", root.span,
                               label="not found")
                    return ERR
                self.error("N005", "expected a type, found a value", e.span, label="not a type")
                return ERR
            if is_err(base):
                return ERR
            if not isinstance(base, T.StructType):
                self.error("T015", f"associated items of `{base}` are not supported yet", e.span)
                return ERR
            asym = base.assoc.get(e.name)
            if asym is None:
                self.error("N004", f"no associated item named `{e.name}` in `{base}`", e.name_span,
                           label="not found")
                return ERR
            if isinstance(asym, R.ConstSymbol):
                v = self.eval_const(asym, e.name_span)
                if v.kind == "type" and v.type_value is not None:
                    return v.type_value
                if v.kind == "error":
                    return ERR
            self.error("N005", f"expected a type, found `{base}.{e.name}`", e.span, label="not a type")
            return ERR
        if isinstance(e, ast.Unary):
            if e.op == "&" or e.op == "&mut" or e.op == "*":
                inner = self.eval_type(e.operand, owner, scope)
                if is_err(inner):
                    return ERR
                if e.op == "*":
                    return T.RawPtrType(inner, False)
                return T.RefType(inner, e.op == "&mut")
            self.error("N005", "expected a type, found an expression", e.span, label="not a type")
            return ERR
        if isinstance(e, ast.PtrType):
            inner = self.eval_type(e.pointee, owner, scope)
            if is_err(inner):
                return ERR
            return T.RawPtrType(inner, e.mut)
        if isinstance(e, ast.StructType):
            self.error("T015", "anonymous struct types are not supported; bind the struct to a `const`",
                       e.span, help="`const Point = struct { x: i32, y: i32 }` (decisions D-023)")
            return ERR
        if isinstance(e, ast.EnumType):
            self.error("T015", "enum types arrive in phase 2", e.span)
            return ERR
        if isinstance(e, ast.UnionType):
            self.error("T015", "union types arrive in phase 2", e.span)
            return ERR
        if isinstance(e, ast.ArrayType):
            self.error("T015", "array types arrive in phase 2", e.span)
            return ERR
        if isinstance(e, ast.SliceType):
            self.error("T015", "slice types arrive in phase 2", e.span)
            return ERR
        if isinstance(e, ast.OptionalType):
            self.error("T015", "optional types `?T` arrive in phase 2", e.span)
            return ERR
        if isinstance(e, ast.ErrorUnionType):
            self.error("T015", "error union types `E!T` arrive in phase 2", e.span)
            return ERR
        if isinstance(e, ast.FnTypeExpr):
            self.error("T015", "function types arrive in phase 2", e.span)
            return ERR
        if isinstance(e, ast.Tuple):
            self.error("T015", "tuple types arrive in phase 2", e.span)
            return ERR
        if isinstance(e, ast.BuiltinCall):
            self.error("T015", f"`@{e.name}` is not supported yet (phase 4)", e.span)
            return ERR
        if isinstance(e, ast.Call):
            self.error("T015", "type constructors (generic types) arrive in phase 4", e.span)
            return ERR
        self.error("N005", "expected a type, found an expression", e.span, label="not a type")
        return ERR

    def lookup_type_name(self, name: str, span: Span, owner: T.StructType | None,
                         scope: R.LocalScope | None) -> T.Type:
        if scope is not None:
            entry = scope.lookup(name)
            if isinstance(entry, hir.HLocal):
                self.error("N005", f"expected a type, found local variable `{name}`", span,
                           label="not a type")
                return ERR
            if isinstance(entry, R.ConstValue):
                if entry.kind == "type" and entry.type_value is not None:
                    return entry.type_value
                if entry.kind == "error":
                    return ERR
                self.error("N005", f"expected a type, found constant `{name}`", span, label="not a type")
                return ERR
        if name == "Self":
            if owner is not None:
                return owner
        sym = self.scope.lookup(name)
        if isinstance(sym, R.ConstSymbol):
            v = self.eval_const(sym, span)
            if v.kind == "type" and v.type_value is not None:
                return v.type_value
            if v.kind == "error":
                return ERR
            self.error("N005", f"expected a type, found constant `{name}`", span, label="not a type")
            return ERR
        if isinstance(sym, R.FnSymbol) or isinstance(sym, R.ExternFnSymbol):
            self.error("N005", f"expected a type, found function `{name}`", span, label="not a type")
            return ERR
        if isinstance(sym, R.ImportSymbol):
            return ERR
        if name in T.PRIMITIVES:
            t = T.PRIMITIVES[name]
            if isinstance(t, T.FloatType):
                self.error("T015", "floating-point types arrive in phase 2", span)
                return ERR
            if t.is_comptime_only():
                self.error("T015", f"comptime-only type `{name}` is not supported in this position yet",
                           span)
                return ERR
            return t
        if name == "Self":
            self.error("N001", "`Self` is only available inside a struct body", span,
                       label="not inside a struct")
            return ERR
        self.error("N001", f"cannot find type `{name}` in this scope", span, label="not found")
        return ERR

    # -- signatures --------------------------------------------------------

    def declare_fn(self, sym: R.FnSymbol) -> None:
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        owner = sym.owner
        if owner is not None:
            self.check_attrs(d.attrs)
        symbol = "charmi." + sym.qual_name  # `main` is renamed by check_main
        hfn = hir.HFunction(name=sym.qual_name, symbol=symbol, params=[], ret=T.VOID, body=None,
                            span=d.span, is_unsafe=d.is_unsafe, is_pub=d.is_pub, is_export=False,
                            owner=owner)
        seen: dict[str, Span] = {}
        for p in d.params:
            if p.is_comptime:
                self.error("T015", "`comptime` parameters arrive in phase 4", p.span)
            ty = self.eval_type(p.ty, owner, None)
            if p.name in seen:
                R.report_duplicate(p.name, p.name_span, seen[p.name], self.diags)
            else:
                R.check_definable_name(p.name, p.name_span, self.diags)
                seen[p.name] = p.name_span
            local = hir.HLocal(name=p.name, ty=ty, mutable=False, span=p.name_span, is_param=True,
                               id=len(hfn.params))
            hfn.params.append(local)
            hfn.locals.append(local)
        if d.is_variadic:
            self.error("T015", "variadic parameters are only supported on extern fns", d.span)
        if d.ret is not None:
            hfn.ret = self.eval_type(d.ret, owner, None)
        if owner is not None and len(d.params) > 0 and d.params[0].name == "self":
            t0 = hfn.params[0].ty
            if t0 == owner:
                sym.self_kind = "value"
            elif isinstance(t0, T.RefType) and t0.pointee == owner:
                sym.self_kind = "mut" if t0.mut else "ref"
        sym.hfn = hfn

    def check_main(self, sym: R.Symbol) -> None:
        if not isinstance(sym, R.FnSymbol):
            self.error("T013", "`main` must be a function: `pub fn main() i32` or `pub fn main() void`",
                       sym.name_span)
            return
        hfn = sym.hfn
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if hfn is None:
            return
        hfn.symbol = "main"
        hfn.is_export = True
        self.main = hfn
        ret_ok = hfn.ret == T.I32 or is_void(hfn.ret) or is_err(hfn.ret)
        if not d.is_pub or d.is_unsafe or len(d.params) != 0 or not ret_ok:
            problems = []
            if not d.is_pub:
                problems.append("`main` must be `pub`")
            if d.is_unsafe:
                problems.append("`main` cannot be `unsafe`")
            if len(d.params) != 0:
                problems.append("`main` takes no parameters in checkpoint 1")
            if not ret_ok:
                problems.append(f"`main` must return `i32` or `void`, not `{hfn.ret}`")
            self.error("T013", "invalid `main` signature", d.name_span, label="invalid signature",
                       notes=problems, help="use `pub fn main() i32` or `pub fn main() void` (decisions D-016)")

    def declare_extern(self, sym: R.ExternFnSymbol) -> None:
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if d not in self.top_items:
            self.check_attrs(d.attrs)  # fns inside an `extern "c" { ... }` block
        params: list[T.Type] = []
        for p in d.params:
            if p.is_comptime:
                self.error("T015", "`comptime` parameters are not allowed on extern fns", p.span)
            ty = self.eval_type(p.ty, None, None)
            self.check_ffi_type(ty, p.ty.span, False)
            params.append(ty)
        ret: T.Type = T.VOID
        if d.ret is not None:
            ret = self.eval_type(d.ret, None, None)
            self.check_ffi_type(ret, d.ret.span, True)
        sym.hext = hir.HExtern(name=d.name, params=params, ret=ret, variadic=d.is_variadic,
                               span=d.span, abi="c")

    def check_ffi_type(self, ty: T.Type, span: Span, is_ret: bool) -> None:
        if is_err(ty) or is_int(ty) or isinstance(ty, (T.BoolType, T.RawPtrType)):
            return
        if is_ret and (is_void(ty) or is_never(ty)):
            return
        if isinstance(ty, T.StructType):
            self.error("T015", f"struct `{ty}` cannot cross the C ABI yet (needs `@repr(c)`, phase 6)", span)
            return
        self.error("T001", f"type `{ty}` is not FFI-safe", span, label="not FFI-safe",
                   help="extern signatures may use integers, `bool` and raw pointers (decisions D-028)")

    # -- bodies --------------------------------------------------------------

    def check_fn_body(self, sym: R.FnSymbol) -> None:
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        hfn = sym.hfn
        if hfn is None or d.body is None:
            return
        bc = BodyChecker(self, sym, hfn, sym.owner, False)
        hfn.body = bc.check_fn_body(d.body)


# ---------------------------------------------------------------------------
# Function-body checker


class LoopCtx:
    def __init__(self, node: hir.HExpr, is_loop: bool, expected: T.Type | None):
        self.node = node  # hir.HLoop | hir.HWhile
        self.is_loop = is_loop
        self.expected = expected
        self.break_ty: T.Type | None = None
        self.has_break = False


class BodyChecker:
    """Checks one function body (or one const initializer when ``const_mode``)."""

    def __init__(self, c: Checker, sym: R.FnSymbol | None, hfn: hir.HFunction | None,
                 owner: T.StructType | None, const_mode: bool):
        self.c = c
        self.diags = c.diags
        self.sym = sym
        self.hfn = hfn
        self.owner = owner
        self.const_mode = const_mode
        self.scope = R.LocalScope(None)
        self.unsafe_depth = 0
        if hfn is not None and hfn.is_unsafe:
            self.unsafe_depth = 1
        self.loops: list[LoopCtx] = []
        self.next_id = 0
        if hfn is not None:
            self.next_id = len(hfn.locals)

    # -- helpers -------------------------------------------------------------

    def error(self, code: str, message: str, span: Span | None, label: str = "",
              help: str | None = None, secondary: list[Label] | None = None,
              notes: list[str] | None = None) -> None:
        self.diags.error(code, message, span, label=label, secondary=secondary,
                         notes=notes, help=help)

    def err_expr(self, span: Span) -> hir.HExpr:
        return hir.HVoidLit(ERR, span)

    def new_local(self, name: str, ty: T.Type, mutable: bool, span: Span) -> hir.HLocal:
        local = hir.HLocal(name=name, ty=ty, mutable=mutable, span=span, is_param=False,
                           id=self.next_id)
        self.next_id += 1
        if self.hfn is not None:
            self.hfn.locals.append(local)
        return local

    def eval_type(self, e: ast.Expr) -> T.Type:
        return self.c.eval_type(e, self.owner, self.scope)

    def type_path(self, e: ast.Expr) -> T.Type | None:
        return self.c.type_path(e, self.owner, self.scope)

    def owns(self, st: T.StructType) -> bool:
        """True if the current fn is an associated fn of ``st`` (or of a struct
        nested in its body): the "defining module" of D-011 / D-026."""
        o = self.owner
        while o is not None:
            if o is st:
                return True
            o = self.c.struct_parent.get(o.uid)
        return False

    # -- entry points --------------------------------------------------------

    def check_fn_body(self, body: ast.Block) -> hir.HBlock:
        assert self.hfn is not None
        for p in self.hfn.params:
            self.scope.define(p.name, p)
        return self.check_block(body, self.hfn.ret)

    def const_value(self, decl: ast.ConstDecl) -> R.ConstValue:
        """Fold a const initializer to an integer or bool constant."""
        saved = self.const_mode
        self.const_mode = True
        first_diag = len(self.diags.items)
        if decl.ty is not None:
            ty = self.eval_type(decl.ty)
            if is_err(ty):
                self.const_mode = saved
                return R.ConstValue("error", ERR)
            h = self.expr_to(decl.value, ty)
        else:
            h = self.operand_value(decl.value, None)
        self.const_mode = saved
        if is_err(h.ty):
            return R.ConstValue("error", ERR)
        if isinstance(h, hir.HIntLit):
            return R.ConstValue("int", h.ty, int_value=h.value)
        if isinstance(h, hir.HBoolLit):
            return R.ConstValue("bool", T.BOOL, bool_value=h.value)
        if isinstance(h.ty, T.IntType) and self.only_obligations_since(first_diag):
            # A typed operation sema could not fold because of a P error
            # (`MIN8 / -1`): that error is the whole story.  The const gets
            # the placeholder value 0 so its uses stay well typed (D-044).
            return R.ConstValue("int", h.ty, int_value=0)
        self.error("T015", "const initializer is not a compile-time integer or bool constant",
                   decl.value.span, label="not a constant",
                   help="checkpoint 1 has no comptime interpreter; constants may be integers, bools or types")
        return R.ConstValue("error", ERR)

    def only_obligations_since(self, first: int) -> bool:
        """True if at least one error was reported since ``diags.items[first]``
        and all of them are no-panic obligations P001-P004 (D-044)."""
        found = False
        i = first
        while i < len(self.diags.items):
            d = self.diags.items[i]
            if d.severity == "error":
                if d.code != "P001" and d.code != "P002" and d.code != "P003" and d.code != "P004":
                    return False
                found = True
            i += 1
        return found

    # -- coercion ------------------------------------------------------------

    def coerce(self, h: hir.HExpr, target: T.Type | None) -> hir.HExpr:
        """Coerce the value ``h`` to ``target`` (spec 3.4); T001 on mismatch."""
        if target is None:
            return h
        src = h.ty
        if src == target or is_err(src) or is_err(target):
            return h
        if is_never(src):
            return hir.HCoerce(target, h.span, h, "never")
        if is_comptime_int(src):
            if isinstance(target, T.IntType) and isinstance(h, hir.HIntLit):
                if not target.contains(h.value):
                    self.error("T004", f"integer {h.value} does not fit in `{target}`", h.span,
                               label=f"out of range for `{target}` ({range_text(target)})")
                return hir.HIntLit(target, h.span, h.value)
            self.error("T001", f"mismatched types: expected `{target}`, found integer constant", h.span,
                       label=f"expected `{target}`")
            return h
        if (isinstance(src, T.RefType) and isinstance(target, T.RefType) and src.mut
                and not target.mut and src.pointee == target.pointee):
            if hir.is_place(h):
                # Shared reborrow keeps the `&mut` usable (decisions D-027).
                return hir.HAddrOf(target, h.span, hir.HDeref(src.pointee, h.span, h), False)
            return hir.HCoerce(target, h.span, h, "mut_to_shared")
        self.error("T001", f"mismatched types: expected `{target}`, found `{src}`", h.span,
                   label=f"expected `{target}`")
        return h

    def materialize(self, h: hir.HExpr, expected: T.Type | None) -> hir.HExpr:
        """Give a ``comptime_int`` constant a runtime type: ``expected`` if it is
        an integer type, else ``i32`` (decisions D-003)."""
        if is_comptime_int(h.ty):
            if isinstance(expected, T.IntType):
                return self.coerce(h, expected)
            return self.coerce(h, T.I32)
        return h

    def use_value(self, h: hir.HExpr) -> hir.HExpr:
        """``h`` is used by value: moving a non-copyable value out of a place
        must be allowed (L007, L011)."""
        if hir.is_place(h) and not is_err(h.ty) and not T.is_copyable(h.ty):
            self.check_move_out(h)
        return h

    def check_move_out(self, h: hir.HExpr) -> bool:
        """Moving out through a dereference is L011 (D-013); otherwise every
        linear struct along the field path must belong to the current fn
        (L007, D-011 / D-026)."""
        cur = h
        while isinstance(cur, hir.HField):
            cur = cur.base
        if isinstance(cur, hir.HDeref):
            what = "linear value" if T.is_linear(h.ty) else "`&mut` reference"
            behind = "a reference"
            if isinstance(cur.base.ty, T.RawPtrType):
                behind = "a raw pointer"
            self.error("L011", f"cannot move {what} `{path_str(h)}` (type `{h.ty}`) out from behind {behind}",
                       h.span, label="moved out of a borrowed place",
                       help="a linear value can only be moved out of a local it owns (decisions D-013)")
            return False
        cur = h
        while isinstance(cur, hir.HField):
            base_ty = cur.base.ty
            if isinstance(base_ty, T.StructType) and T.is_linear(base_ty) and not self.owns(base_ty):
                self.error("L007", f"cannot move field `{cur.name}` out of linear type `{base_ty}` outside "
                           f"its associated functions", h.span, label="field moved out here",
                           help=f"only `{base_ty}`'s own associated fns may take it apart (decisions D-011)")
                return False
            cur = cur.base
        return True

    # -- typed sub-expression helpers ---------------------------------------

    def operand_value(self, e: ast.Expr, hint: T.Type | None) -> hir.HExpr:
        """Check ``e`` as a by-value operand; constants stay ``comptime_int``."""
        h = self.check_expr(e, hint)
        return self.use_value(h)

    def expr_to(self, e: ast.Expr, ty: T.Type) -> hir.HExpr:
        h = self.check_expr(e, ty)
        h = self.use_value(h)
        return self.coerce(h, ty)

    def expr_infer(self, e: ast.Expr) -> hir.HExpr:
        h = self.check_expr(e, None)
        h = self.use_value(h)
        return self.materialize(h, None)

    # -- expressions ---------------------------------------------------------

    def check_expr(self, e: ast.Expr, expected: T.Type | None) -> hir.HExpr:
        if self.const_mode and not isinstance(e, (ast.IntLit, ast.BoolLit, ast.CharLit, ast.Name,
                                                   ast.Paren, ast.Field, ast.Unary, ast.Binary,
                                                   ast.Cast)):
            self.error("T015", "this expression is not a compile-time constant", e.span,
                       label="not a constant",
                       help="checkpoint 1 folds only integer and bool expressions (no comptime interpreter yet)")
            return self.err_expr(e.span)
        if isinstance(e, ast.IntLit):
            return self.check_int_lit(e, False)
        if isinstance(e, ast.BoolLit):
            return hir.HBoolLit(T.BOOL, e.span, e.value)
        if isinstance(e, ast.StrLit):
            return hir.HStrLit(STR_TYPE, e.span, e.value)
        if isinstance(e, ast.CharLit):
            return hir.HIntLit(T.U8 if e.is_byte else T.U32, e.span, e.value)
        if isinstance(e, ast.Name):
            return self.check_name(e)
        if isinstance(e, ast.Paren):
            return self.check_expr(e.inner, expected)
        if isinstance(e, ast.Field):
            return self.check_field(e)
        if isinstance(e, ast.Call):
            return self.check_call(e)
        if isinstance(e, ast.Unary):
            return self.check_unary(e, expected)
        if isinstance(e, ast.Binary):
            return self.check_binary(e, expected)
        if isinstance(e, ast.Cast):
            return self.check_cast(e)
        if isinstance(e, ast.StructLit):
            return self.check_struct_lit(e)
        if isinstance(e, ast.Block):
            if (len(e.stmts) == 0 and e.tail is None and not e.is_unsafe and not e.is_comptime):
                return hir.HVoidLit(T.VOID, e.span)
            return self.check_block(e, expected)
        if isinstance(e, ast.If):
            return self.check_if(e, expected)
        if isinstance(e, ast.While):
            return self.check_while(e)
        if isinstance(e, ast.Loop):
            return self.check_loop(e, expected)
        if isinstance(e, ast.Break):
            return self.check_break(e)
        if isinstance(e, ast.Continue):
            return self.check_continue(e)
        if isinstance(e, ast.Return):
            return self.check_return(e)
        if isinstance(e, ast.ErrorUnionType) and e.error is None:
            # C-style `!x`: `!T` parses as an error-union type (spec 3).
            inner = source_text(e.ok.span)
            if "\n" in inner or len(inner) > 40:
                inner = "x"
            self.error("N006", f"expected a value, found the error-union type `!{inner}`", e.span,
                       label="`!T` is a type, not negation",
                       help=f"Charmi has no `!` operator: to negate a `bool`, write `not {inner}` "
                            "(the boolean operators are `and`, `or`, `not`)")
            return self.err_expr(e.span)
        if isinstance(e, TYPE_EXPR_NODES):
            self.error("N006", "expected a value, found a type", e.span, label="this is a type")
            return self.err_expr(e.span)
        why = unsupported_reason(e)
        if why is None:
            why = f"`{type(e).__name__}` expressions are not supported yet"
        # Children of unsupported constructs are not checked: no cascades.
        self.error("T015", "feature not supported yet: " + why, e.span, label="not supported yet")
        return self.err_expr(e.span)

    def check_int_lit(self, e: ast.IntLit, negate: bool) -> hir.HExpr:
        value = e.value
        if negate:
            value = -value
        if e.suffix is None:
            return hir.HIntLit(T.COMPTIME_INT, e.span, value)
        if e.suffix in T.INT_TYPES:
            ty = T.INT_TYPES[e.suffix]
            if not ty.contains(value):
                self.error("T004", f"integer {value} does not fit in `{ty}`", e.span,
                           label=f"out of range for `{ty}` ({range_text(ty)})")
            return hir.HIntLit(ty, e.span, value)
        if e.suffix == "f32" or e.suffix == "f64":
            self.error("T015", "floating-point literals arrive in phase 2", e.span)
            return self.err_expr(e.span)
        self.error("T001", f"unknown integer literal suffix `{e.suffix}`", e.span)
        return self.err_expr(e.span)

    def const_to_expr(self, v: R.ConstValue, span: Span, name: str) -> hir.HExpr:
        if v.kind == "int" and v.ty is not None:
            return hir.HIntLit(v.ty, span, v.int_value)
        if v.kind == "bool":
            return hir.HBoolLit(T.BOOL, span, v.bool_value)
        if v.kind == "type":
            self.error("N006", f"expected a value, found type `{name}`", span, label="this is a type")
        return self.err_expr(span)

    def check_name(self, e: ast.Name) -> hir.HExpr:
        name = e.ident
        entry = self.scope.lookup(name)
        if isinstance(entry, hir.HLocal):
            if self.const_mode:
                self.error("T015", f"`{name}` is a runtime value, not a compile-time constant", e.span,
                           label="not a constant")
                return self.err_expr(e.span)
            return hir.HLocalRef(entry.ty, e.span, entry)
        if isinstance(entry, R.ConstValue):
            return self.const_to_expr(entry, e.span, name)
        if name == "Self" and self.owner is not None:
            self.error("N006", "expected a value, found type `Self`", e.span, label="this is a type")
            return self.err_expr(e.span)
        sym = self.c.scope.lookup(name)
        if isinstance(sym, R.ConstSymbol):
            v = self.c.eval_const(sym, e.span)
            return self.const_to_expr(v, e.span, name)
        if isinstance(sym, R.FnSymbol) or isinstance(sym, R.ExternFnSymbol):
            self.error("T015", f"function `{name}` cannot be used as a value yet", e.span,
                       label="function pointers arrive in phase 2", help=f"call it: `{name}(...)`")
            return self.err_expr(e.span)
        if isinstance(sym, R.ImportSymbol):
            return self.err_expr(e.span)
        if name in T.PRIMITIVES:
            self.error("N006", f"expected a value, found type `{name}`", e.span, label="this is a type")
            return self.err_expr(e.span)
        self.error("N001", f"cannot find value `{name}` in this scope", e.span, label="not found")
        return self.err_expr(e.span)

    def auto_deref(self, h: hir.HExpr) -> hir.HExpr:
        while isinstance(h.ty, T.RefType):
            h = hir.HDeref(h.ty.pointee, h.span, h)
        return h

    def check_field(self, e: ast.Field) -> hir.HExpr:
        tp = self.type_path(e.base)
        if tp is not None:
            return self.check_assoc_value(tp, e)
        base = self.check_expr(e.base, None)
        if is_err(base.ty):
            return self.err_expr(e.span)
        if not hir.is_place(base) and T.is_linear(base.ty):
            self.error("L006", f"linear temporary of type `{base.ty}` is discarded after reading `{e.name}`",
                       base.span, label="this value is never consumed",
                       help="bind it with `let` first (decisions D-026)")
            return self.err_expr(e.span)
        cur = self.auto_deref(base)
        st = cur.ty
        if isinstance(st, T.StructType):
            idx = st.field_index(e.name)
            if idx is None:
                hint = None
                if e.name in st.assoc:
                    hint = f"`{e.name}` is an associated function; call it with `(...)`"
                self.error("N003", f"no field `{e.name}` on type `{st}`", e.name_span,
                           label="unknown field", help=hint)
                return self.err_expr(e.span)
            fty = st.fields[idx].ty
            return hir.HField(fty, e.span, cur, idx, e.name)
        if is_err(st):
            return self.err_expr(e.span)
        hint = None
        if isinstance(st, T.RawPtrType):
            hint = "dereference the raw pointer explicitly inside `unsafe`: `(*p).field`"
        self.error("T014", f"type `{base.ty}` has no fields", e.span, label=f"no field `{e.name}`",
                   help=hint)
        return self.err_expr(e.span)

    def check_assoc_value(self, tp: T.Type, e: ast.Field) -> hir.HExpr:
        if is_err(tp):
            return self.err_expr(e.span)
        if not isinstance(tp, T.StructType):
            self.error("T015", f"associated items of `{tp}` are not supported yet", e.span)
            return self.err_expr(e.span)
        asym = tp.assoc.get(e.name)
        if asym is None:
            self.error("N004", f"no associated item named `{e.name}` in `{tp}`", e.name_span,
                       label="not found")
            return self.err_expr(e.span)
        if isinstance(asym, R.ConstSymbol):
            v = self.c.eval_const(asym, e.name_span)
            return self.const_to_expr(v, e.span, tp.name + "." + e.name)
        self.error("T015", f"function `{tp}.{e.name}` cannot be used as a value yet", e.span,
                   label="function pointers arrive in phase 2", help=f"call it: `{tp}.{e.name}(...)`")
        return self.err_expr(e.span)

    # -- calls ---------------------------------------------------------------

    def check_call(self, e: ast.Call) -> hir.HExpr:
        callee = unparen(e.callee)
        if isinstance(callee, ast.Name):
            entry = self.scope.lookup(callee.ident)
            sym = self.c.scope.lookup(callee.ident)
            if entry is None and isinstance(sym, R.FnSymbol):
                return self.finish_fn_call(e, sym, [])
            if entry is None and isinstance(sym, R.ExternFnSymbol):
                return self.finish_extern_call(e, sym)
            h = self.check_name(callee)
            return self.not_callable(e, h)
        if isinstance(callee, ast.Field):
            tp = self.type_path(callee.base)
            if tp is not None:
                return self.check_assoc_call(e, callee, tp)
            return self.check_method_call(e, callee)
        h = self.check_expr(callee, None)
        return self.not_callable(e, h)

    def not_callable(self, e: ast.Call, h: hir.HExpr) -> hir.HExpr:
        if not is_err(h.ty):
            self.error("T003", f"value of type `{h.ty}` is not callable", e.callee.span,
                       label="not a function")
        for a in e.args:
            self.expr_infer(a)
        return self.err_expr(e.span)

    def check_args(self, e: ast.Call, name: str, params: list[T.Type], variadic: bool,
                   pre: list[hir.HExpr]) -> list[hir.HExpr]:
        n_fixed = len(params)
        total = len(pre) + len(e.args)
        if (not variadic and total != n_fixed) or (variadic and total < n_fixed):
            # Counts exclude a method-call receiver (`pre`).
            want = n_fixed - len(pre)
            given = total - len(pre)
            at_least = "at least " if variadic else ""
            plural = "" if want == 1 else "s"
            self.error("T002", f"`{name}` takes {at_least}{want} argument{plural} but {given} "
                       f"{'was' if given == 1 else 'were'} given", e.span,
                       label=f"expected {at_least}{want} argument{plural}")
        args = list(pre)
        i = len(pre)
        for a in e.args:
            if i < n_fixed:
                h = self.expr_to(a, params[i])
            else:
                h = self.expr_infer(a)
                if variadic:
                    self.check_variadic_arg(h)
            args.append(h)
            i += 1
        return args

    def check_variadic_arg(self, h: hir.HExpr) -> None:
        t = h.ty
        if is_err(t) or is_int(t) or isinstance(t, T.RawPtrType):
            return
        self.error("T001", f"type `{t}` cannot be passed as a variadic argument", h.span,
                   label="not allowed in `...`",
                   help="variadic arguments may be integers or raw pointers (decisions D-028)")

    def require_unsafe(self, what: str, span: Span) -> None:
        if self.unsafe_depth == 0:
            self.error("U001", f"{what} requires an `unsafe` block or function", span,
                       label="requires `unsafe`", help="wrap it in `unsafe { ... }` (decisions D-008)")

    def finish_fn_call(self, e: ast.Call, sym: R.FnSymbol, pre: list[hir.HExpr]) -> hir.HExpr:
        hfn = sym.hfn
        if hfn is None:
            for a in e.args:
                self.expr_infer(a)
            return self.err_expr(e.span)
        params = [p.ty for p in hfn.params]
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if d.is_unsafe:
            self.require_unsafe(f"call to unsafe function `{sym.qual_name}`", e.span)
        args = self.check_args(e, sym.qual_name, params, False, pre)
        return hir.HCall(hfn.ret, e.span, hfn, args)

    def finish_extern_call(self, e: ast.Call, sym: R.ExternFnSymbol) -> hir.HExpr:
        hext = sym.hext
        if hext is None:
            for a in e.args:
                self.expr_infer(a)
            return self.err_expr(e.span)
        self.require_unsafe(f"call to extern function `{sym.name}`", e.span)
        args = self.check_args(e, sym.name, list(hext.params), hext.variadic, [])
        return hir.HCall(hext.ret, e.span, hext, args)

    def check_assoc_call(self, e: ast.Call, callee: ast.Field, tp: T.Type) -> hir.HExpr:
        if is_err(tp):
            for a in e.args:
                self.expr_infer(a)
            return self.err_expr(e.span)
        if not isinstance(tp, T.StructType):
            self.error("T015", f"associated functions of `{tp}` are not supported yet", callee.span,
                       label="not supported yet")
            for a in e.args:
                self.expr_infer(a)
            return self.err_expr(e.span)
        asym = tp.assoc.get(callee.name)
        if asym is None:
            self.error("N004", f"no associated function named `{callee.name}` in `{tp}`",
                       callee.name_span, label="not found")
            for a in e.args:
                self.expr_infer(a)
            return self.err_expr(e.span)
        if not isinstance(asym, R.FnSymbol):
            self.error("T003", f"`{tp}.{callee.name}` is a constant, not a function", callee.span,
                       label="not a function")
            for a in e.args:
                self.expr_infer(a)
            return self.err_expr(e.span)
        return self.finish_fn_call(e, asym, [])

    def check_method_call(self, e: ast.Call, callee: ast.Field) -> hir.HExpr:
        recv = self.check_expr(callee.base, None)
        if is_err(recv.ty):
            for a in e.args:
                self.expr_infer(a)
            return self.err_expr(e.span)
        cur = self.auto_deref(recv)
        st = cur.ty
        if not isinstance(st, T.StructType):
            if is_int(st) or is_comptime_int(st) or isinstance(st, T.BoolType):
                self.error("T015", f"methods on primitive type `{recv.ty}` are not supported yet",
                           callee.name_span, label="not supported yet")
            else:
                self.error("N004", f"no method named `{callee.name}` on type `{recv.ty}`",
                           callee.name_span, label="method not found")
            for a in e.args:
                self.expr_infer(a)
            return self.err_expr(e.span)
        asym = st.assoc.get(callee.name)
        if not isinstance(asym, R.FnSymbol):
            if st.field_index(callee.name) is not None:
                self.error("T003", f"field `{callee.name}` of `{st}` is not callable", callee.name_span,
                           label="not a method")
            elif asym is not None:
                self.error("T003", f"`{st}.{callee.name}` is a constant, not a method", callee.name_span,
                           label="not a method")
            else:
                self.error("N004", f"no method named `{callee.name}` on type `{st}`", callee.name_span,
                           label="method not found")
            for a in e.args:
                self.expr_infer(a)
            return self.err_expr(e.span)
        if asym.self_kind is None:
            self.error("T017", self.not_a_method_message(asym), callee.name_span, label="not a method",
                       help=f"call it as `{st}.{callee.name}(...)`; methods take `self: Self`, "
                            "`self: &Self` or `self: &mut Self` first")
            for a in e.args:
                self.expr_infer(a)
            return self.err_expr(e.span)
        receiver = self.adjust_receiver(recv, cur, st, asym.self_kind, callee)
        return self.finish_fn_call(e, asym, [receiver])

    def not_a_method_message(self, asym: R.FnSymbol) -> str:
        """T017 headline: why ``asym`` cannot be called with method syntax
        (spec 3.1: the first parameter must be `self: Self`/`&Self`/`&mut Self`)."""
        name = asym.qual_name
        d = asym.decl
        if not isinstance(d, ast.FnDecl):
            return f"`{name}` cannot be called with method syntax"
        i = 0
        while i < len(d.params):
            if d.params[i].name == "self":
                if i > 0:
                    return f"`self` is not the first parameter of `{name}`, so it cannot be called with method syntax"
                ty_text = "?"
                if asym.hfn is not None and len(asym.hfn.params) > 0:
                    ty_text = str(asym.hfn.params[0].ty)
                return (f"the `self` parameter of `{name}` has type `{ty_text}`, so it cannot be called "
                        "with method syntax")
            i += 1
        return f"`{name}` has no `self` parameter and cannot be called with method syntax"

    def adjust_receiver(self, recv: hir.HExpr, cur: hir.HExpr, st: T.StructType, kind: str,
                        callee: ast.Field) -> hir.HExpr:
        """Receiver adjustment for ``recv.method(...)`` (spec 3.1, hir docstring)."""
        span = callee.base.span
        if kind == "ref":
            rt = recv.ty
            if isinstance(rt, T.RefType) and not rt.mut and rt.pointee == st:
                return recv
            if not hir.is_place(cur) and T.is_linear(st):
                self.report_linear_temp_borrow(cur)
            return hir.HAddrOf(T.RefType(st, False), span, cur, False)
        if kind == "mut":
            rt = recv.ty
            if isinstance(rt, T.RefType) and rt.mut and rt.pointee == st:
                return recv  # lowering reborrows `&mut` places (decisions D-006)
            if hir.is_place(cur):
                reason = self.place_mutability(cur)
                if reason is not None:
                    self.error("T006", f"cannot borrow `{path_str(cur)}` as mutable for method "
                               f"`{callee.name}`", span, label=reason,
                               help=self.mutability_help(cur))
            elif T.is_linear(st):
                self.report_linear_temp_borrow(cur)
            return hir.HAddrOf(T.RefType(st, True), span, cur, True)
        # by value: `self: Self`
        if hir.is_place(cur) and not T.is_copyable(st):
            if isinstance(cur, hir.HField):
                self.error("L011", f"consuming method `{callee.name}` cannot be called on field "
                           f"`{path_str(cur)}`", span, label="receiver is a field",
                           help="move the field into a local first, or call "
                                f"`{st}.{callee.name}(...)` explicitly (decisions D-013)")
                return cur
            return self.use_value(cur)
        return cur

    def report_linear_temp_borrow(self, h: hir.HExpr) -> None:
        self.error("L006", f"linear temporary of type `{h.ty}` is discarded after this borrow", h.span,
                   label="this value is never consumed",
                   help="bind it with `let` first so it can be consumed later (decisions D-026)")

    def place_mutability(self, h: hir.HExpr) -> str | None:
        """None if the place may be assigned / mutably borrowed, else the reason."""
        if isinstance(h, hir.HLocalRef):
            if h.local.mutable:
                return None
            if h.local.is_param:
                return f"`{h.local.name}` is a parameter (parameters are immutable)"
            return f"`{h.local.name}` is not declared with `var`"
        if isinstance(h, hir.HField):
            if hir.is_place(h.base):
                return self.place_mutability(h.base)
            return None
        if isinstance(h, hir.HDeref):
            bt = h.base.ty
            if isinstance(bt, T.RefType):
                if bt.mut:
                    return None
                return f"`{path_str(h)}` is behind a `&` reference"
            if isinstance(bt, T.RawPtrType):
                if bt.mut:
                    return None
                return f"`{path_str(h)}` is behind a `*` (const) pointer"
            return None
        return None

    def mutability_help(self, h: hir.HExpr) -> str:
        """The fix for a place ``place_mutability`` rejected (T005/T006),
        matching the reason it gave."""
        if isinstance(h, hir.HLocalRef):
            name = h.local.name
            if h.local.is_param:
                return (f"parameters cannot be `var`: bind a mutable copy (`var {name} = {name}`), "
                        f"or take the parameter as `&mut {h.local.ty}` to change the caller's value "
                        "(decisions D-014)")
            return f"declare `{name}` with `var` (decisions D-014)"
        if isinstance(h, hir.HField):
            if hir.is_place(h.base):
                return self.mutability_help(h.base)
        if isinstance(h, hir.HDeref):
            bt = h.base.ty
            what = "the reference"
            if hir.is_place(h.base):
                what = f"`{path_str(h.base)}`"
            if isinstance(bt, T.RefType):
                return (f"{what} has type `{bt}`; writing through it needs a `&mut {bt.pointee}` "
                        "(decisions D-014)")
            if isinstance(bt, T.RawPtrType):
                return (f"{what} has type `{bt}`; writing through it needs a `*mut {bt.pointee}` "
                        "(decisions D-014)")
        return "only `var` bindings and places behind `&mut` can be changed (decisions D-014)"

    # -- operators -----------------------------------------------------------

    def check_unary(self, e: ast.Unary, expected: T.Type | None) -> hir.HExpr:
        op = e.op
        if op == "-":
            inner = unparen(e.operand)
            if isinstance(inner, ast.IntLit):
                lit = self.check_int_lit(inner, True)
                if isinstance(lit, hir.HIntLit):
                    return hir.HIntLit(lit.ty, e.span, lit.value)
                return lit
            h = self.operand_value(e.operand, expected)
            if is_err(h.ty):
                return self.err_expr(e.span)
            if not (is_int(h.ty) or is_comptime_int(h.ty)):
                self.error("T007", f"cannot negate a value of type `{h.ty}`", e.span, label="not an integer")
                return self.err_expr(e.span)
            if isinstance(h, hir.HIntLit):
                v = -h.value
                ty = h.ty
                if isinstance(ty, T.IntType) and not ty.contains(v):
                    self.error("T004", f"constant expression overflows `{ty}`: {v}", e.span,
                               label=f"out of range for `{ty}` ({range_text(ty)})")
                return hir.HIntLit(h.ty, e.span, v)
            self.error("P001", "negation is not proven free of overflow", e.span,
                       label="may overflow", help="write `0 -% x` (range analysis arrives in phase 3; decisions D-004)")
            return hir.HUnary(h.ty, e.span, "neg", h)
        if op == "not":
            h = self.expr_to(e.operand, T.BOOL)
            if is_err(h.ty):
                return self.err_expr(e.span)
            if isinstance(h, hir.HBoolLit):
                return hir.HBoolLit(T.BOOL, e.span, not h.value)
            return hir.HUnary(T.BOOL, e.span, "not", h)
        if op == "~":
            h = self.operand_value(e.operand, expected)
            if is_err(h.ty):
                return self.err_expr(e.span)
            h = self.materialize(h, expected)
            ty = h.ty
            if not isinstance(ty, T.IntType):
                self.error("T007", f"operator `~` cannot be applied to `{ty}`", e.span,
                           label="not an integer")
                return self.err_expr(e.span)
            if isinstance(h, hir.HIntLit):
                return hir.HIntLit(ty, e.span, wrap_int(~h.value, ty))
            return hir.HUnary(ty, e.span, "bitnot", h)
        if op == "&" or op == "&mut":
            return self.check_borrow(e, op == "&mut", expected)
        if op == "*":
            return self.check_deref(e)
        if op == "try":
            self.error("T015", "feature not supported yet: `try` arrives in phase 2", e.span)
            return self.err_expr(e.span)
        self.error("T015", f"unary operator `{op}` is not supported", e.span)
        return self.err_expr(e.span)

    def check_borrow(self, e: ast.Unary, mut: bool, expected: T.Type | None) -> hir.HExpr:
        if self.const_mode:
            self.error("T015", "this expression is not a compile-time constant", e.span,
                       label="not a constant")
            return self.err_expr(e.span)
        hint = None
        if isinstance(expected, T.RefType):
            hint = expected.pointee
        h = self.check_expr(e.operand, hint)
        if is_err(h.ty):
            return self.err_expr(e.span)
        h = self.materialize(h, hint)
        if hir.is_place(h):
            if mut:
                reason = self.place_mutability(h)
                if reason is not None:
                    self.error("T006", f"cannot borrow `{path_str(h)}` as mutable", e.span, label=reason,
                               help=self.mutability_help(h))
        elif T.is_linear(h.ty):
            self.report_linear_temp_borrow(h)
        return hir.HAddrOf(T.RefType(h.ty, mut), e.span, h, mut)

    def check_deref(self, e: ast.Unary) -> hir.HExpr:
        if self.const_mode:
            self.error("T015", "this expression is not a compile-time constant", e.span,
                       label="not a constant")
            return self.err_expr(e.span)
        h = self.check_expr(e.operand, None)
        t = h.ty
        if is_err(t):
            return self.err_expr(e.span)
        if isinstance(t, T.RefType):
            return hir.HDeref(t.pointee, e.span, h)
        if isinstance(t, T.RawPtrType):
            self.require_unsafe("dereference of a raw pointer", e.span)
            return hir.HDeref(t.pointee, e.span, h)
        self.error("T007", f"type `{t}` cannot be dereferenced", e.span, label="not a reference or pointer")
        return self.err_expr(e.span)

    def check_binary(self, e: ast.Binary, expected: T.Type | None) -> hir.HExpr:
        op = e.op
        op_span = e.op_span if e.op_span is not None else e.span
        if op == "and" or op == "or":
            lhs = self.expr_to(e.lhs, T.BOOL)
            rhs = self.expr_to(e.rhs, T.BOOL)
            if is_err(lhs.ty) or is_err(rhs.ty):
                return self.err_expr(e.span)
            if isinstance(lhs, hir.HBoolLit) and isinstance(rhs, hir.HBoolLit):
                if op == "and":
                    return hir.HBoolLit(T.BOOL, e.span, lhs.value and rhs.value)
                return hir.HBoolLit(T.BOOL, e.span, lhs.value or rhs.value)
            return hir.HBinary(T.BOOL, e.span, "land" if op == "and" else "lor", lhs, rhs, op_span)
        if op == ".." or op == "**":
            what = "ranges `a..b`" if op == ".." else "array repetition `**`"
            self.error("T015", f"feature not supported yet: {what} arrive in phase 2", op_span)
            return self.err_expr(e.span)
        if op in CMP_OPS:
            lhs = self.operand_value(e.lhs, None)
            rhint = lhs.ty if is_int(lhs.ty) else None
            rhs = self.operand_value(e.rhs, rhint)
            return self.binary_op(op, lhs, rhs, e.span, op_span, None)
        if op in SHIFT_OPS:
            lhs = self.operand_value(e.lhs, expected)
            rhs = self.operand_value(e.rhs, None)
            return self.binary_op(op, lhs, rhs, e.span, op_span, expected)
        if op in ARITH_OPS or op in WRAP_OPS or op in BIT_OPS or op in DIV_OPS:
            lhs = self.operand_value(e.lhs, expected)
            rhint = lhs.ty if is_int(lhs.ty) else expected
            rhs = self.operand_value(e.rhs, rhint)
            return self.binary_op(op, lhs, rhs, e.span, op_span, expected)
        self.error("T015", f"binary operator `{op}` is not supported", op_span)
        return self.err_expr(e.span)

    def unify_operands(self, op: str, l: hir.HExpr, r: hir.HExpr, op_span: Span,
                       expected: T.Type | None) -> tuple[hir.HExpr, hir.HExpr, T.Type]:
        """Bring both operands to one type (D-020); ``comptime_int`` coerces to
        the other side.  Returns ERR as the type after reporting T007."""
        lt = l.ty
        rt = r.ty
        if is_never(lt) and is_never(rt):
            return l, r, T.NEVER
        if is_never(lt):
            r = self.materialize(r, expected)
            return hir.HCoerce(r.ty, l.span, l, "never"), r, r.ty
        if is_never(rt):
            l = self.materialize(l, expected)
            return l, hir.HCoerce(l.ty, r.span, r, "never"), l.ty
        if is_comptime_int(lt) and is_comptime_int(rt):
            return l, r, T.COMPTIME_INT
        if is_comptime_int(lt):
            if is_int(rt):
                return self.coerce(l, rt), r, rt
            self.error("T007", f"invalid operand types for `{op}`: integer constant and `{rt}`", op_span,
                       label="operand types differ")
            return l, r, ERR
        if is_comptime_int(rt):
            if is_int(lt):
                return l, self.coerce(r, lt), lt
            self.error("T007", f"invalid operand types for `{op}`: `{lt}` and integer constant", op_span,
                       label="operand types differ")
            return l, r, ERR
        if lt == rt:
            return l, r, lt
        help = None
        if is_int(lt) and is_int(rt):
            help = "there are no implicit integer conversions; widen with `as` (decisions D-020)"
        self.error("T007", f"mismatched operand types for `{op}`: `{lt}` and `{rt}`", op_span,
                   label="operand types differ", help=help)
        return l, r, ERR

    def binary_op(self, op: str, l: hir.HExpr, r: hir.HExpr, span: Span, op_span: Span,
                  expected: T.Type | None, compound: ast.Assign | None = None) -> hir.HExpr:
        """``compound`` is the `place op= value` statement this operation
        was desugared from (for its P001 message), else None."""
        if is_err(l.ty) or is_err(r.ty):
            return self.err_expr(span)
        if op in SHIFT_OPS:
            return self.shift_op(op, l, r, span, op_span, expected)
        if op in WRAP_OPS and is_comptime_int(l.ty) and is_comptime_int(r.ty):
            target = expected if isinstance(expected, T.IntType) else T.I32
            l = self.coerce(l, target)
            r = self.coerce(r, target)
        l, r, ty = self.unify_operands(op, l, r, op_span, expected)
        if is_err(ty):
            return self.err_expr(span)
        if op in CMP_OPS:
            return self.compare_op(op, l, r, ty, span, op_span)
        if is_never(ty):
            ty = T.I32 if not isinstance(expected, T.IntType) else expected
        if not (is_int(ty) or is_comptime_int(ty)):
            self.error("T007", f"operator `{op}` cannot be applied to `{ty}`", op_span,
                       label="expected integer operands")
            return self.err_expr(span)
        both = isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit)
        if op in ARITH_OPS:
            name = ARITH_OPS[op]
            if both:
                assert isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit)
                if op == "+":
                    v = l.value + r.value
                elif op == "-":
                    v = l.value - r.value
                else:
                    v = l.value * r.value
                return self.fold_result(v, ty, span)
            if compound is not None:
                self.error("P001", f"`{compound.op}` is not proven free of overflow", op_span,
                           label="may overflow", help=compound_wrap_help(compound, op))
                return hir.HBinary(ty, span, name, l, r, op_span)
            self.error("P001", f"`{op}` is not proven free of overflow", op_span, label="may overflow",
                       help=f"use the wrapping operator `{op}%` (range analysis arrives in phase 3; "
                            "decisions D-004)")
            return hir.HBinary(ty, span, name, l, r, op_span)
        if op in WRAP_OPS:
            name = WRAP_OPS[op]
            if both and isinstance(ty, T.IntType):
                assert isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit)
                if op == "+%":
                    v = l.value + r.value
                elif op == "-%":
                    v = l.value - r.value
                else:
                    v = l.value * r.value
                return hir.HIntLit(ty, span, wrap_int(v, ty))
            return hir.HBinary(ty, span, name, l, r, op_span)
        if op in BIT_OPS:
            name = BIT_OPS[op]
            if both:
                assert isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit)
                if op == "&":
                    v = l.value & r.value
                elif op == "|":
                    v = l.value | r.value
                else:
                    v = l.value ^ r.value
                return hir.HIntLit(ty, span, v)
            return hir.HBinary(ty, span, name, l, r, op_span)
        if op in DIV_OPS:
            return self.div_op(op, l, r, ty, span, op_span)
        self.error("T015", f"binary operator `{op}` is not supported", op_span)
        return self.err_expr(span)

    def fold_result(self, v: int, ty: T.Type, span: Span) -> hir.HExpr:
        if isinstance(ty, T.IntType) and not ty.contains(v):
            self.error("T004", f"constant expression overflows `{ty}`: {v}", span,
                       label=f"out of range for `{ty}` ({range_text(ty)})")
        return hir.HIntLit(ty, span, v)

    def compare_op(self, op: str, l: hir.HExpr, r: hir.HExpr, ty: T.Type, span: Span,
                   op_span: Span) -> hir.HExpr:
        name = CMP_OPS[op]
        ok = is_int(ty) or is_comptime_int(ty)
        if isinstance(ty, T.BoolType) and (op == "==" or op == "!="):
            ok = True
        if not ok:
            self.error("T007", f"operator `{op}` cannot be applied to `{ty}`", op_span,
                       label="not comparable",
                       help="integers support all comparisons, `bool` supports `==` and `!=` (decisions D-025)")
            return self.err_expr(span)
        if isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit):
            a = l.value
            b = r.value
            if op == "==":
                res = a == b
            elif op == "!=":
                res = a != b
            elif op == "<":
                res = a < b
            elif op == "<=":
                res = a <= b
            elif op == ">":
                res = a > b
            else:
                res = a >= b
            return hir.HBoolLit(T.BOOL, span, res)
        if isinstance(l, hir.HBoolLit) and isinstance(r, hir.HBoolLit):
            if op == "==":
                return hir.HBoolLit(T.BOOL, span, l.value == r.value)
            return hir.HBoolLit(T.BOOL, span, l.value != r.value)
        return hir.HBinary(T.BOOL, span, name, l, r, op_span)

    def div_op(self, op: str, l: hir.HExpr, r: hir.HExpr, ty: T.Type, span: Span,
               op_span: Span) -> hir.HExpr:
        name = DIV_OPS[op]
        if not isinstance(r, hir.HIntLit):
            self.error("P002", f"divisor of `{op}` is not proven nonzero", op_span, label="may divide by zero",
                       help="divide by a nonzero constant (range analysis arrives in phase 3; decisions D-004)")
            return hir.HBinary(ty, span, name, l, r, op_span)
        if r.value == 0:
            self.error("P002", f"`{op}` by zero", op_span, label="divisor is zero")
            if is_comptime_int(ty):
                # Nothing to fold; a placeholder constant keeps the HIR free of
                # comptime-typed operations (lowering still runs after P-codes,
                # decisions D-044) and avoids follow-up type errors.
                return hir.HIntLit(ty, span, 0)
            return hir.HBinary(ty, span, name, l, r, op_span)
        signed = is_comptime_int(ty) or (isinstance(ty, T.IntType) and ty.signed)
        if signed and r.value == -1:
            bad = True
            if isinstance(l, hir.HIntLit):
                bad = isinstance(ty, T.IntType) and l.value == ty.min
            if bad:
                self.error("P003", f"`{op}` by -1 is not proven free of `{ty}` MIN / -1 overflow", op_span,
                           label="may overflow",
                           help="the dividend must be a constant other than MIN (decisions D-004)")
                return hir.HBinary(ty, span, name, l, r, op_span)
        if isinstance(l, hir.HIntLit):
            if op == "/":
                v = trunc_div(l.value, r.value)
            else:
                v = trunc_rem(l.value, r.value)
            return self.fold_result(v, ty, span)
        return hir.HBinary(ty, span, name, l, r, op_span)

    def shift_op(self, op: str, l: hir.HExpr, r: hir.HExpr, span: Span, op_span: Span,
                 expected: T.Type | None) -> hir.HExpr:
        name = SHIFT_OPS[op]
        if is_comptime_int(l.ty) and is_comptime_int(r.ty):
            assert isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit)
            amount = r.value
            if amount < 0 or amount > 4096:
                self.error("P004", f"shift amount {amount} is out of range", op_span,
                           label="invalid shift amount")
                # Placeholder constant instead of an error expression: the HIR
                # stays valid for lowering after P-codes (decisions D-044).
                return hir.HIntLit(T.COMPTIME_INT, span, 0)
            if op == "<<":
                return hir.HIntLit(T.COMPTIME_INT, span, l.value << amount)
            return hir.HIntLit(T.COMPTIME_INT, span, l.value >> amount)
        if is_comptime_int(l.ty):
            l = self.materialize(l, expected)
        lt = l.ty
        if is_never(lt):
            lt = T.I32
            l = hir.HCoerce(lt, l.span, l, "never")
        if not isinstance(lt, T.IntType):
            self.error("T007", f"operator `{op}` cannot be applied to `{lt}`", op_span,
                       label="expected an integer")
            return self.err_expr(span)
        bits = lt.bits
        if isinstance(r, hir.HIntLit) and is_comptime_int(r.ty):
            amount = r.value
            r = hir.HIntLit(lt, r.span, amount)
            if amount < 0 or amount >= bits:
                self.error("P004", f"shift amount {amount} is not less than the bit width of `{lt}` ({bits})",
                           op_span, label="shift amount out of range")
                return hir.HBinary(lt, span, name, l, r, op_span)
        elif is_never(r.ty):
            r = hir.HCoerce(lt, r.span, r, "never")
            return hir.HBinary(lt, span, name, l, r, op_span)
        elif r.ty != lt:
            self.error("T007", f"shift amount must have type `{lt}`, found `{r.ty}`", op_span,
                       label="operand types differ", help="convert the amount with `as` (decisions D-025)")
            return self.err_expr(span)
        elif not isinstance(r, hir.HIntLit):
            self.error("P004", f"shift amount is not proven less than the bit width of `{lt}` ({bits})",
                       op_span, label="may shift out of range",
                       help="shift by a constant (range analysis arrives in phase 3; decisions D-004)")
            return hir.HBinary(lt, span, name, l, r, op_span)
        else:
            if r.value < 0 or r.value >= bits:
                self.error("P004", f"shift amount {r.value} is not less than the bit width of `{lt}` ({bits})",
                           op_span, label="shift amount out of range")
                return hir.HBinary(lt, span, name, l, r, op_span)
        if isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit):
            if op == "<<":
                return hir.HIntLit(lt, span, wrap_int(l.value << r.value, lt))
            return hir.HIntLit(lt, span, l.value >> r.value)
        return hir.HBinary(lt, span, name, l, r, op_span)

    def check_cast(self, e: ast.Cast) -> hir.HExpr:
        target = self.eval_type(e.ty)
        h = self.operand_value(e.expr, None)
        if is_err(target) or is_err(h.ty):
            return self.err_expr(e.span)
        src = h.ty
        if is_comptime_int(src):
            if isinstance(target, T.IntType) and isinstance(h, hir.HIntLit):
                if not target.contains(h.value):
                    self.error("T004", f"integer {h.value} does not fit in `{target}`", e.span,
                               label=f"out of range for `{target}` ({range_text(target)})")
                return hir.HIntLit(target, e.span, h.value)
            self.error("T012", f"cannot cast an integer constant to `{target}`", e.span, label="invalid cast")
            return self.err_expr(e.span)
        if isinstance(src, T.IntType) and isinstance(target, T.IntType):
            if not lossless_widening(src, target):
                self.error("T012", f"`{src} as {target}` may lose information", e.span,
                           label="not a lossless widening",
                           help="`as` only widens; narrowing (`try_from`, `truncate`) arrives in phase 3")
                return self.err_expr(e.span)
            if isinstance(h, hir.HIntLit):
                return hir.HIntLit(target, e.span, h.value)
            return hir.HCast(target, e.span, h)
        self.error("T012", f"cannot cast `{src}` to `{target}`", e.span, label="invalid cast",
                   help="`as` converts between integer types only (decisions D-025)")
        return self.err_expr(e.span)

    # -- struct literals -----------------------------------------------------

    def check_struct_lit(self, e: ast.StructLit) -> hir.HExpr:
        st = self.eval_type(e.ty)
        if is_err(st):
            for fi in e.fields:
                self.expr_infer(fi.value)
            return self.err_expr(e.span)
        if not isinstance(st, T.StructType):
            self.error("T009", f"`{st}` is not a struct type", e.ty.span, label="not a struct")
            for fi in e.fields:
                self.expr_infer(fi.value)
            return self.err_expr(e.span)
        n = len(st.fields)
        values: list[hir.HExpr | None] = []
        for _ in range(n):
            values.append(None)
        order: list[int] = []
        bad = False
        for fi in e.fields:
            idx = st.field_index(fi.name)
            if idx is None:
                self.error("T008", f"struct `{st}` has no field named `{fi.name}`", fi.name_span,
                           label="unknown field")
                self.expr_infer(fi.value)
                bad = True
                continue
            if values[idx] is not None:
                self.error("T008", f"field `{fi.name}` is specified more than once", fi.name_span,
                           label="duplicate field")
                self.expr_infer(fi.value)
                bad = True
                continue
            values[idx] = self.expr_to(fi.value, st.fields[idx].ty)
            order.append(idx)
        missing = []
        for i in range(n):
            if values[i] is None:
                missing.append("`" + st.fields[i].name + "`")
        if len(missing) > 0:
            plural = "s" if len(missing) > 1 else ""
            self.error("T008", f"missing field{plural} {', '.join(missing)} in literal of `{st}`", e.span,
                       label=f"missing {', '.join(missing)}")
            bad = True
        if bad:
            return self.err_expr(e.span)
        fields: list[hir.HExpr] = []
        for v in values:
            assert v is not None
            fields.append(v)
        in_order = True
        for k in range(1, len(order)):
            if order[k] < order[k - 1]:
                in_order = False
        if in_order:
            return hir.HStructLit(st, e.span, st, fields)
        # Source order differs from declaration order: hoist (decisions D-027).
        stmts: list[hir.HStmt] = []
        for idx in order:
            h = fields[idx]
            if is_literal(h):
                continue
            local = self.new_local(st.fields[idx].name, h.ty, False, h.span)
            stmts.append(hir.HLet(h.span, hir.HPatBind(h.span, h.ty, local), h))
            fields[idx] = hir.HLocalRef(h.ty, h.span, local)
        lit = hir.HStructLit(st, e.span, st, fields)
        return hir.HBlock(st, e.span, stmts, lit, e.span, False)

    # -- blocks and control flow ---------------------------------------------

    def is_blocklike(self, e: ast.Expr) -> bool:
        e = unparen(e)
        return isinstance(e, (ast.Block, ast.If, ast.Loop, ast.While))

    def check_block(self, b: ast.Block, expected: T.Type | None) -> hir.HBlock:
        if b.is_comptime:
            self.error("T015", "feature not supported yet: `comptime` blocks arrive in phase 4", b.span)
        saved_scope = self.scope
        self.scope = R.LocalScope(saved_scope)
        if b.is_unsafe:
            self.unsafe_depth += 1
        stmts: list[hir.HStmt] = []
        div = False
        for s in b.stmts:
            for hs in self.check_stmt(s):
                stmts.append(hs)
                if self.stmt_diverges(hs):
                    div = True
        tail: hir.HExpr | None = None
        ty: T.Type = T.VOID
        if b.tail is not None:
            if is_void(expected):
                # decisions D-024: a void-expected block discards its tail value.
                if self.is_blocklike(b.tail):
                    h = self.check_expr(b.tail, T.VOID)
                else:
                    h = self.check_expr(b.tail, None)
                h = self.use_value(h)
                h = self.materialize(h, None)
                if is_void(h.ty) or is_never(h.ty):
                    tail = h
                    ty = h.ty
                elif is_err(h.ty):
                    tail = h
                    ty = T.VOID
                else:
                    stmts.append(hir.HExprStmt(b.tail.span, h))
                    ty = T.VOID
            else:
                h = self.check_expr(b.tail, expected)
                h = self.use_value(h)
                if is_never(h.ty):
                    ty = T.NEVER
                elif expected is not None:
                    h = self.coerce(h, expected)
                    ty = expected
                else:
                    h = self.materialize(h, None)
                    ty = h.ty
                tail = h
        else:
            if div:
                ty = T.NEVER
            elif expected is not None and not is_void(expected) and not is_err(expected):
                self.error("T001", f"mismatched types: expected `{expected}`, found `void`", b.end_span,
                           label=f"block ends without a value of type `{expected}`")
                ty = expected
        if b.is_unsafe:
            self.unsafe_depth -= 1
        self.scope = saved_scope
        return hir.HBlock(ty, b.span, stmts, tail, b.end_span, b.is_unsafe)

    def stmt_diverges(self, s: hir.HStmt) -> bool:
        if isinstance(s, hir.HExprStmt):
            return diverges(s.expr)
        if isinstance(s, hir.HLet):
            return diverges(s.init)
        if isinstance(s, hir.HAssign):
            return diverges(s.value)
        return False

    def check_if(self, e: ast.If, expected: T.Type | None) -> hir.HExpr:
        if e.is_comptime:
            self.error("T015", "feature not supported yet: `comptime if` arrives in phase 4", e.span)
            return self.err_expr(e.span)
        cond = self.expr_to(e.cond, T.BOOL)
        if_span = kw_span(e.span, 2)
        if e.else_ is None:
            if is_void(expected):
                then = self.check_block(e.then, T.VOID)
            else:
                then = self.check_block(e.then, None)
                if not (is_void(then.ty) or is_never(then.ty) or is_err(then.ty)):
                    self.error("T010", f"`if` without `else` must have type `void`, but its block has type "
                               f"`{then.ty}`", e.span, label="missing `else` branch",
                               help="add an `else` branch, or use the `if` as a statement")
            return hir.HIf(T.VOID, e.span, cond, then, None, if_span)
        if expected is not None:
            then = self.check_block(e.then, expected)
            els = self.check_else(e.else_, expected)
            ty = expected
            if is_never(then.ty) and is_never(els.ty):
                ty = T.NEVER
            return hir.HIf(ty, e.span, cond, then, els, if_span)
        then = self.check_block(e.then, None)
        if is_never(then.ty):
            els = self.check_else(e.else_, None)
            return hir.HIf(els.ty, e.span, cond, then, els, if_span)
        if is_void(then.ty) or is_err(then.ty):
            els = self.check_else(e.else_, None)
            if not (is_void(els.ty) or is_never(els.ty) or is_err(els.ty) or is_err(then.ty)):
                self.error("T001", f"`if` and `else` have incompatible types: `void` and `{els.ty}`",
                           self.else_value_span(e.else_), label="expected `void`")
            return hir.HIf(then.ty, e.span, cond, then, els, if_span)
        els = self.check_else(e.else_, then.ty)
        return hir.HIf(then.ty, e.span, cond, then, els, if_span)

    def else_value_span(self, node: ast.Expr) -> Span:
        if isinstance(node, ast.Block) and node.tail is not None:
            return node.tail.span
        return node.span

    def check_else(self, node: ast.Expr, expected: T.Type | None) -> hir.HExpr:
        if isinstance(node, ast.Block):
            return self.check_block(node, expected)
        if isinstance(node, ast.If):
            h = self.check_if(node, expected)
            if isinstance(h, hir.HIf):
                return h
            return hir.HBlock(h.ty, node.span, [], h, node.span, False)
        h = self.check_expr(node, expected)
        return hir.HBlock(h.ty, node.span, [], h, node.span, False)

    def check_while(self, e: ast.While) -> hir.HExpr:
        cond = self.expr_to(e.cond, T.BOOL)
        node = hir.HWhile(T.VOID, e.span, cond, None, kw_span(e.span, 5))  # type: ignore[arg-type]
        ctx = LoopCtx(node, False, None)
        self.loops.append(ctx)
        body = self.check_block(e.body, T.VOID)
        self.loops.pop()
        node.body = body
        return node

    def check_loop(self, e: ast.Loop, expected: T.Type | None) -> hir.HExpr:
        node = hir.HLoop(T.NEVER, e.span, None, kw_span(e.span, 4))  # type: ignore[arg-type]
        exp = expected
        if exp is not None and (is_void(exp) or is_err(exp) or is_never(exp)):
            exp = None
        ctx = LoopCtx(node, True, exp)
        self.loops.append(ctx)
        body = self.check_block(e.body, T.VOID)
        self.loops.pop()
        node.body = body
        if not ctx.has_break:
            node.ty = T.NEVER
        elif ctx.expected is not None:
            node.ty = ctx.expected
        elif ctx.break_ty is not None:
            node.ty = ctx.break_ty
        else:
            node.ty = T.NEVER
        return node

    def check_break(self, e: ast.Break) -> hir.HExpr:
        if len(self.loops) == 0:
            self.error("T011", "`break` outside of a loop", e.span, label="not inside a loop")
            if e.value is not None:
                self.expr_infer(e.value)
            return self.err_expr(e.span)
        ctx = self.loops[len(self.loops) - 1]
        value: hir.HExpr | None = None
        if e.value is not None:
            if not ctx.is_loop:
                self.error("T001", "`break` with a value is only allowed inside `loop`", e.span,
                           label="`while` loops have type `void`", help="use `loop` (decisions D-024)")
                self.expr_infer(e.value)
            else:
                target = ctx.expected
                if target is None:
                    target = ctx.break_ty
                if target is not None:
                    value = self.expr_to(e.value, target)
                else:
                    value = self.expr_infer(e.value)
                    if not is_never(value.ty) and not is_err(value.ty):
                        ctx.break_ty = value.ty
        elif ctx.is_loop:
            target = ctx.expected
            if target is None:
                target = ctx.break_ty
            if target is None:
                ctx.break_ty = T.VOID
            elif not is_void(target) and not is_err(target):
                self.error("T001", f"`break` without a value in a `loop` of type `{target}`", e.span,
                           label=f"expected a value of type `{target}`")
        ctx.has_break = True
        return hir.HBreak(T.NEVER, e.span, value, ctx.node)  # type: ignore[arg-type]

    def check_continue(self, e: ast.Continue) -> hir.HExpr:
        if len(self.loops) == 0:
            self.error("T011", "`continue` outside of a loop", e.span, label="not inside a loop")
            return self.err_expr(e.span)
        ctx = self.loops[len(self.loops) - 1]
        return hir.HContinue(T.NEVER, e.span, ctx.node)  # type: ignore[arg-type]

    def check_return(self, e: ast.Return) -> hir.HExpr:
        assert self.hfn is not None
        ret = self.hfn.ret
        if e.value is None:
            if not is_void(ret) and not is_err(ret):
                help = None
                if e.value_on_next_line:
                    help = ("the value of `return` must start on the same line as `return`; the next "
                            "line is a separate statement (decisions D-038)")
                self.error("T001", f"`return` without a value in a function returning `{ret}`", e.span,
                           label=f"expected a value of type `{ret}`", help=help)
            return hir.HReturn(T.NEVER, e.span, None)
        v = self.expr_to(e.value, ret)
        return hir.HReturn(T.NEVER, e.span, v)

    # -- statements ----------------------------------------------------------

    def check_stmt(self, s: ast.Stmt) -> list[hir.HStmt]:
        if isinstance(s, ast.Let):
            return [self.check_let(s)]
        if isinstance(s, ast.Var):
            return [self.check_var(s)]
        if isinstance(s, ast.Assign):
            return self.check_assign(s)
        if isinstance(s, ast.ExprStmt):
            if self.is_blocklike(s.expr):
                h = self.check_expr(s.expr, T.VOID)
            else:
                h = self.check_expr(s.expr, None)
            h = self.use_value(h)
            h = self.materialize(h, None)
            return [hir.HExprStmt(s.span, h)]
        if isinstance(s, ast.ConstStmt):
            self.check_local_const(s.decl)
            return []
        if isinstance(s, ast.Defer):
            self.error("T015", "feature not supported yet: `defer` arrives in phase 2", s.span)
            return []
        self.error("T015", f"`{type(s).__name__}` statements are not supported yet", s.span)
        return []

    def check_local_const(self, decl: ast.ConstDecl) -> None:
        if not R.check_definable_name(decl.name, decl.name_span, self.diags):
            return
        init = unparen(decl.value)
        if isinstance(init, ast.StructType):
            self.error("T015", "struct types must be declared at module level (or in a struct body)",
                       init.span)
            self.scope.define(decl.name, R.ConstValue("error", ERR))
            return
        if self.c.is_type_like(init, self.owner, self.scope):
            t = self.eval_type(init)
            if is_err(t):
                self.scope.define(decl.name, R.ConstValue("error", ERR))
            else:
                self.scope.define(decl.name, R.ConstValue("type", T.TYPE, type_value=t))
            return
        self.scope.define(decl.name, self.const_value(decl))

    def let_init(self, value: ast.Expr, ann: T.Type | None, hint: T.Type | None) -> hir.HExpr:
        if ann is not None:
            return self.expr_to(value, ann)
        init = self.check_expr(value, hint)
        init = self.use_value(init)
        if hint is not None:
            return self.coerce(init, hint)
        init = self.materialize(init, None)
        if is_never(init.ty):
            # decisions D-027: a diverging initializer binds a void local.
            init = hir.HCoerce(T.VOID, init.span, init, "never")
        return init

    def check_let(self, s: ast.Let) -> hir.HStmt:
        ann: T.Type | None = None
        if s.ty is not None:
            ann = self.eval_type(s.ty)
        hint: T.Type | None = None
        if isinstance(s.pattern, ast.StructPat) and ann is None:
            pt = self.eval_type(s.pattern.path)
            if isinstance(pt, T.StructType):
                hint = pt
            else:
                if not is_err(pt):
                    self.error("T009", f"`{pt}` is not a struct type", s.pattern.path.span,
                               label="not a struct")
                init = self.expr_infer(s.value)
                self.bind_error_names(s.pattern)
                return hir.HLet(s.span, hir.HPatWild(s.pattern.span, ERR), init)
        init = self.let_init(s.value, ann, hint)
        ty = init.ty
        if ann is not None:
            ty = ann
        pat = self.check_pattern(s.pattern, ty)
        return hir.HLet(s.span, pat, init)

    def check_var(self, s: ast.Var) -> hir.HStmt:
        ann: T.Type | None = None
        if s.ty is not None:
            ann = self.eval_type(s.ty)
        init = self.let_init(s.value, ann, None)
        ty = init.ty
        if ann is not None:
            ty = ann
        R.check_definable_name(s.name, s.name_span, self.diags)
        local = self.new_local(s.name, ty, True, s.name_span)
        self.scope.define(s.name, local)
        return hir.HLet(s.span, hir.HPatBind(s.name_span, ty, local), init)

    def check_pattern(self, p: ast.Pattern, ty: T.Type) -> hir.HPattern:
        if isinstance(p, ast.BindPat):
            R.check_definable_name(p.name, p.span, self.diags)
            local = self.new_local(p.name, ty, False, p.span)
            self.scope.define(p.name, local)
            return hir.HPatBind(p.span, ty, local)
        if isinstance(p, ast.WildPat):
            return hir.HPatWild(p.span, ty)
        if isinstance(p, ast.StructPat):
            return self.check_struct_pattern(p, ty)
        if isinstance(p, ast.LitPat):
            self.error("T016", "refutable literal pattern in `let`", p.span,
                       label="`let` patterns must always match")
            return hir.HPatWild(p.span, ERR)
        what = "this pattern"
        if isinstance(p, ast.TuplePat):
            what = "tuple patterns"
        elif isinstance(p, ast.EnumPat):
            what = "enum patterns"
        elif isinstance(p, ast.OrPat):
            what = "`|` patterns"
        self.error("T015", f"feature not supported yet: {what} arrive in phase 2", p.span)
        self.bind_error_names(p)
        return hir.HPatWild(p.span, ERR)

    def check_struct_pattern(self, p: ast.StructPat, ty: T.Type) -> hir.HPattern:
        st = self.eval_type(p.path)
        if is_err(st):
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        if not isinstance(st, T.StructType):
            self.error("T009", f"`{st}` is not a struct type", p.path.span, label="not a struct")
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        if not is_err(ty) and ty != st:
            self.error("T001", f"mismatched types: expected `{ty}`, found struct pattern `{st}`", p.span,
                       label=f"expected `{ty}`")
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        if T.is_linear(st) and not self.owns(st):
            self.error("L007", f"cannot destructure linear type `{st}` outside its associated functions",
                       p.span, label="destructured here",
                       help=f"only `{st}`'s own associated fns may destructure it (decisions D-011)")
        n = len(st.fields)
        fields: list[hir.HPattern | None] = []
        for _ in range(n):
            fields.append(None)
        for fp in p.fields:
            idx = st.field_index(fp.name)
            if idx is None:
                self.error("N003", f"no field `{fp.name}` on type `{st}`", fp.name_span, label="unknown field")
                self.bind_error_names(fp.pattern)
                continue
            if fields[idx] is not None:
                self.error("T016", f"field `{fp.name}` appears more than once in the pattern", fp.name_span,
                           label="duplicate field")
                self.bind_error_names(fp.pattern)
                continue
            fields[idx] = self.check_pattern(fp.pattern, st.fields[idx].ty)
        out: list[hir.HPattern] = []
        for i in range(n):
            fpat = fields[i]
            if fpat is None:
                fpat = hir.HPatWild(p.span, st.fields[i].ty)  # omitted field = `_` (D-015)
            out.append(fpat)
        return hir.HPatStruct(p.span, st, st, out)

    def bind_error_names(self, p: ast.Pattern) -> None:
        """Bind the names of a rejected pattern with type ERR so that later uses
        do not cascade into N001."""
        if isinstance(p, ast.BindPat):
            self.scope.define(p.name, self.new_local(p.name, ERR, False, p.span))
        elif isinstance(p, ast.StructPat):
            for fp in p.fields:
                self.bind_error_names(fp.pattern)
        elif isinstance(p, ast.TuplePat):
            for sub in p.elems:
                self.bind_error_names(sub)
        elif isinstance(p, ast.EnumPat):
            if p.sub is not None:
                self.bind_error_names(p.sub)
        elif isinstance(p, ast.OrPat):
            if len(p.alts) > 0:
                self.bind_error_names(p.alts[0])

    def check_assign(self, s: ast.Assign) -> list[hir.HStmt]:
        tgt = s.target
        if isinstance(tgt, ast.Name) and tgt.ident == "_":
            # `_ = expr` is an explicit discard (D-040, spec 9.6): the value is
            # dropped like an expression statement's (L006 if linear).
            if s.op != "=":
                self.error("T005", f"`_` is not a place: `_ {s.op} ...` cannot assign to it", tgt.span,
                           label="`_` only discards a value", help="write `_ = expr` to discard a value")
                self.expr_infer(s.value)
                return []
            h = self.check_expr(s.value, None)
            h = self.use_value(h)
            h = self.materialize(h, None)
            return [hir.HExprStmt(s.span, h)]
        target = self.check_expr(s.target, None)
        if is_err(target.ty):
            self.expr_infer(s.value)
            return []
        if not hir.is_place(target):
            self.error("T005", "invalid left-hand side of assignment", s.target.span,
                       label="cannot assign to this expression")
            self.expr_infer(s.value)
            return []
        reason = self.place_mutability(target)
        if reason is not None:
            self.error("T005", f"cannot assign to `{path_str(target)}`", s.target.span, label=reason,
                       help=self.mutability_help(target))
        if s.op == "=":
            value = self.expr_to(s.value, target.ty)
            if T.is_linear(target.ty) and place_through_deref(target):
                self.error("L005", f"assignment through a reference would overwrite the linear value in "
                           f"`{path_str(target)}`", s.span, label="old value would be destroyed implicitly",
                           help="linear values behind references cannot be replaced by assignment (decisions D-026)")
            return [hir.HAssign(s.span, target, value)]
        if s.op not in COMPOUND_OPS:
            self.error("T015", f"assignment operator `{s.op}` is not supported", s.span)
            self.expr_infer(s.value)
            return []
        op = COMPOUND_OPS[s.op]
        if not simple_place(target):
            self.error("T015", f"`{s.op}` on a computed place is not supported yet", s.target.span,
                       help="assign the result explicitly: `p = p op v` (decisions D-025)")
            self.expr_infer(s.value)
            return []
        lhs = self.use_value(clone_place(target))
        hint = target.ty if is_int(target.ty) else None
        rhs = self.operand_value(s.value, hint)
        op_span = s.op_span if s.op_span is not None else s.span
        value = self.binary_op(op, lhs, rhs, s.span, op_span, target.ty, s)
        value = self.coerce(value, target.ty)
        return [hir.HAssign(s.span, target, value, compound=True)]


# ---------------------------------------------------------------------------
# Entry point


def check(module: ast.Module, scope: R.ModuleScope, diags: Diagnostics) -> hir.HProgram:
    c = Checker(module, scope, diags)
    return c.run()
