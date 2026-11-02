"""Lowering: typed HIR -> CIR (spec 8.1 step 5; docs/internals.md "Lowering").

API: ``lower_program(hprog, diags) -> cir.Program``.

Lowering runs only after sema reported no errors, so it does not report
user errors itself: every safety rule is left to the CIR checkers, and this
module's job is to make the CFG say exactly what the program does.  HIR that
lowering cannot handle (a construct of a later phase that sema should have
rejected) raises ``LowerError``; the driver turns it into ``I001``.

Protocol (``cir.py`` module docstring, which the checkers rely on):

* Params are the first locals (``kind="param"``) and start live; user
  bindings are ``kind="user"`` and get ``StorageLive`` right before their
  initializing ``Assign`` (after the initializer was evaluated, so an early
  exit inside the initializer does not see the binding); temporaries are
  ``kind="temp"`` and never get StorageLive/StorageDead.
* Every scope exit emits ``StorageDead`` for the scope's locals, innermost
  scope first and, within a scope, in reverse declaration order: at a
  block's normal end with the block's ``end_span``; at ``return`` /
  ``break`` / ``continue`` with that expression's span, for every scope the
  jump leaves, *after* the return/break value was moved into a temporary
  (or the loop's result temporary).  At the end of the function body the
  params get StorageDead at the body's ``end_span``.
* A block's tail value is moved/copied into a temporary before the block's
  StorageDeads, so a tail naming a local of the block does not read a dead
  local (and a linear tail is consumed by the block's consumer).
* ``HExprStmt`` -> ``Discard`` of the value (unless void/never); ``let _``
  -> ``Discard`` at the pattern span; struct patterns move/copy each bound
  field into its binding, then ``Destructure`` the (sub)place.
* Join blocks: ``if`` -> ``merge_span = if_span``; ``and``/``or`` ->
  ``merge_span`` = the operator; ``match`` -> its ``match_span`` (the
  ``match`` keyword, the ``?`` of a try, the ``??`` of an option default,
  decisions D-111); loop exits -> ``merge_span`` = the loop keyword; loop
  headers -> ``loop_span`` = the loop keyword.
* After a diverging expression (``return``/``break``/``continue``, a call
  returning ``never``) lowering continues in a fresh block without
  predecessors, which ``Function.reachable_blocks`` drops.

Evaluation order is left to right (decisions D-043): call arguments and
struct-literal fields that are places are copied/moved into temporaries in
order, each with its own span; the receiver borrow of a method call is
created first, as a two-phase ``Ref`` the call activates (D-007, D-048); a
``&mut`` place passed as an argument is reborrowed (D-006).  A linear value
that must stay pending while a later sibling may ``return``/``break``/
``continue`` is held in a scoped local (unnamed for a temporary, named after
a user local that is moved there, D-049) so that the early exit's
StorageDead reports it (L001) at the exit.  ``place op= v`` evaluates ``v``
first (D-050); reading a ``never`` place jumps to an empty infinite loop
(D-051).

Phase 2a: tuple and array literals become ``MakeAggregate``, ``[x] ** N``
``RepeatArray``, constant array indices ``ProjIndex`` (D-057), slices
``MakeSlice`` over a borrow of the array (D-058), ``.ptr`` of an array
``RawAddr``, ``@bit_cast`` ``BitCast`` (D-061); tuple patterns destructure
like struct patterns and tuple ``==``/``!=`` is expanded elementwise (D-059).

Phase 2b (decisions D-067..D-072): ``HMakeEnum`` is ``MakeEnum``; ``match``
is a chain of tests per or-free alternative (``Discriminant`` + ``eq``
branches for variants, ``eq`` for literals) whose success edge binds the
alternative's names and jumps to the arm body; the last alternative of the
last arm is not tested (sema proved the match exhaustive).  Binding by value
moves or copies parts into the bindings: a non-copyable payload is moved out
whole (``Move(e.<k>)``, which consumes the enum), an enum whose payload is
copyable or absent is consumed by ``Destructure(e, variant=k)``, and a
linear value bound to ``_`` is discarded (L006).  A by-reference match binds
``Ref``s and consumes nothing.  ``xs.get(i)``, ``try_from`` and the
``checked_*`` methods are explicit tests (``IndexRef``, ``OverflowOp``).

Phase 2c (decisions D-079..D-081): ``for`` is a header / body / latch CFG
over a hidden counter, with the iterable held in a hidden scope around the
loop (``lower_for``); a by-value loop over non-copyable elements takes them
with ``TakeElem`` from a scoped holder that only the normal exit ends
(``IterEnd``).  Scopes are lists of ``ScopeEntry`` -- locals and ``defer``s
in declaration order -- and every scope exit lowers a fresh copy of each
pending deferred block, in reverse order, interleaved with the locals'
``StorageDead`` (``exit_scopes``).

Phase 2e (decisions D-090..D-092): ``HFnRef`` is a function constant,
``HCallIndirect`` a ``Call`` with a ``callee`` operand (evaluated first).
Closures were converted by sema (a struct literal plus a call function), so
they lower like any struct and call; the call function of a linear closure
is ``Function.callable_once`` and a place receiver of it is moved by the
``Call`` itself (L009 for a second call).
"""

from __future__ import annotations

from . import cir
from . import comptime as CT
from . import hir
from . import types as T
from .diagnostics import Diagnostics, Span
from .linearity import place_name


class LowerError(Exception):
    """HIR that lowering does not support (sema should have rejected it)."""


# ---------------------------------------------------------------------------
# Program


class ProgramContext:
    """Maps HIR functions/externs to the CIR objects calls refer to.
    ``check_only``: lowering comptime code for the linearity and borrow
    checkers only (``lower_for_checks``): a callee outside the program gets
    a signature-only stub, and comptime-only nodes and types are accepted
    (decisions D-144)."""

    def __init__(self) -> None:
        self.functions: dict[hir.HFunction, cir.Function] = {}
        self.externs: dict[hir.HExtern, cir.ExternFn] = {}
        self.extern_list: list[cir.ExternFn] = []
        self.check_only = False
        # An error was reported before lowering (only no-panic obligations
        # and C003 let it run, D-044, D-148): the program is checked, never
        # compiled, so a view whose table failed is lowered without one.
        self.errors_reported = False
        # Phase 4h (decisions D-202): the CIR function table of each HIR one.
        self.vtables: dict[hir.HVTable, cir.VTable] = {}
        self.vtable_list: list[cir.VTable] = []

    def vtable(self, ht: hir.HVTable) -> cir.VTable:
        """The CIR table of ``ht`` (its functions are in the program; its
        embedded tables were made before it, ``HProgram.vtables`` order)."""
        found = self.vtables.get(ht)
        if found is not None:
            return found
        t = cir.VTable(name=ht.name, concrete=ht.concrete, iface=ht.iface)
        self.vtables[ht] = t
        for hf in ht.methods:
            f = self.functions.get(hf)
            if f is None:
                raise LowerError(f"function table {ht.name} names {hf.name}, which is not in the program")
            t.methods.append(f)
        for n in ht.method_names:
            t.method_names.append(n)
        for h in ht.consts:
            t.consts.append(self.table_const(h))
        for n in ht.const_names:
            t.const_names.append(n)
        for sub in ht.embeds:
            t.embeds.append(self.vtable(sub))
        for hc in ht.consumers:
            fc = self.functions.get(hc)
            if fc is None:
                raise LowerError(f"function table {ht.name} names {hc.name}, which is not in the program")
            t.consumers.append(fc)
        for n in ht.consumer_names:
            t.consumer_names.append(n)
        self.vtable_list.append(t)
        return t

    def table_const(self, h: hir.HExpr) -> cir.Const:
        """The constant a table slot holds for the constant HIR ``h``
        (``sema.Checker.table_const``)."""
        if isinstance(h, hir.HIntLit) or isinstance(h, hir.HFloatLit):
            return cir.Const(h.value, h.ty)
        if isinstance(h, hir.HBoolLit):
            return cir.Const(1 if h.value else 0, h.ty)
        if isinstance(h, hir.HNullLit) or isinstance(h, hir.HVoidLit):
            return cir.Const(None, h.ty)
        if isinstance(h, hir.HStrLit):
            return cir.Const(h.value, h.ty)
        if isinstance(h, hir.HStatic):
            return cir.Const(h.obj, h.ty)
        if isinstance(h, hir.HCoerce) and h.kind == "range" and isinstance(h.expr, hir.HIntLit):
            return cir.Const(h.expr.value, h.ty)
        if isinstance(h, hir.HFnRef):
            f = self.functions.get(h.func)
            if f is None:
                raise LowerError(f"a table constant names {h.func.name}, which is not in the program")
            return cir.Const(f, h.ty, h.span)
        if isinstance(h, hir.HDeref) and isinstance(h.base, hir.HStatic):
            return cir.Const(h.base.obj, h.base.ty)  # the slot points to the static data
        raise LowerError(f"a table constant cannot be {type(h).__name__}")

    def add_extern(self, he: hir.HExtern) -> cir.ExternFn:
        ce = cir.ExternFn(name=he.name, params=list(he.params), ret=he.ret,
                          variadic=he.variadic, abi=he.abi, stack_hint=he.stack_hint, span=he.span)
        self.externs[he] = ce
        self.extern_list.append(ce)
        return ce


def lower_program(hprog: hir.HProgram, diags: Diagnostics) -> cir.Program:
    ctx = ProgramContext()
    ctx.errors_reported = diags.error_count() > 0
    for he in hprog.externs:
        if he not in ctx.externs:
            ctx.add_extern(he)
    builders: list[cir.FunctionBuilder] = []
    for hf in hprog.functions:
        b = new_function_builder(hf)
        ctx.functions[hf] = b.fn
        builders.append(b)
    for ht in hprog.vtables:
        ctx.vtable(ht)  # phase 4h (decisions D-202), in sema's order
    functions: list[cir.Function] = []
    i = 0
    while i < len(hprog.functions):
        lowerer = FunctionLowerer(ctx, hprog.functions[i], builders[i])
        lowerer.lower()
        functions.append(builders[i].fn)
        i += 1
    check_link_names(functions, diags)
    prechecks: list[cir.Function] = []
    for hf in hprog.prechecks:
        # A pre-check function (phase 4b, decisions D-148) is lowered for
        # the linearity and borrow checkers only, like comptime code.
        pf = lower_for_checks(hf, False)
        pf.precheck_params = list(hf.precheck_params)
        prechecks.append(pf)
    pub_const_fns: list[cir.Function] = []
    for hf in hprog.pub_const_fns:
        cf = ctx.functions.get(hf)
        if cf is not None and cf not in pub_const_fns:
            pub_const_fns.append(cf)
    test_main: cir.Function | None = None
    if hprog.test_main is not None:
        test_main = ctx.functions.get(hprog.test_main)  # phase 5a (D-215)
    return cir.Program(functions=functions, externs=ctx.extern_list,
                       structs=list(hprog.structs), link_libs=list(hprog.link_libs),
                       enums=list(hprog.enums), prechecks=prechecks, vtables=ctx.vtable_list,
                       pub_const_fns=pub_const_fns, test_main=test_main, test_count=len(hprog.tests))


def check_link_names(functions: list[cir.Function], diags: Diagnostics) -> None:
    """Every function has its own link name (phase 4b, decisions D-147):
    instances and members of constructed types are named after their
    arguments, with a ``#k`` suffix when two spell alike; a collision left
    is a compiler bug (I001), never a silent rename by LLVM."""
    seen: dict[str, cir.Function] = {}
    for f in functions:
        other = seen.get(f.symbol)
        if other is not None:
            diags.error("I001", f"internal compiler error: two functions have the link name `{f.symbol}`"
                        f" (`{other.name}` and `{f.name}`)", f.span)
            continue
        seen[f.symbol] = f


def new_function_builder(hf: hir.HFunction) -> cir.FunctionBuilder:
    """The CIR function (signature and attributes) of ``hf``, still empty."""
    b = cir.FunctionBuilder(hf.name, hf.symbol, hf.ret, hf.span)
    b.fn.is_unsafe = hf.is_unsafe
    b.fn.is_export = hf.is_export
    b.fn.c_abi = hf.c_abi  # called from C (phase 6a, D-333, D-335)
    b.fn.c_symbol = hf.c_symbol
    b.fn.test_name = hf.test_name  # a test: a run-time root (phase 5a, D-211)
    b.fn.thread_spawn = hf.thread_spawn  # phase 6d (D-353)
    b.fn.thread_start = hf.thread_start
    b.fn.thread_entries = list(hf.thread_entries)
    # A run-time root of a library (phase 4i, D-207): a `pub` function the
    # program declares; generic instances and members of constructed types
    # are reached through their callers.
    owner = hf.owner
    constructed = isinstance(owner, (T.StructType, T.EnumType)) and owner.constructed
    b.fn.is_pub = hf.is_pub and hf.instance_text == "" and hf.closure_of is None and not constructed
    b.fn.target_features = list(hf.target_features)  # phase 5.3 (D-325)
    b.fn.foreign_target = hf.foreign_target
    info = T.closure_info(hf.closure_of)
    if info is not None and info.self_kind == "value":
        b.fn.callable_once = True  # a linear closure's call (D-092)
    if hf.body is not None:
        b.fn.end_span = hf.body.end_span
    b.fn.max_depth = hf.max_depth  # `@recursive(max_depth = N)` (D-128)
    b.fn.recursive_span = hf.recursive_span
    b.fn.name_span = hf.name_span
    b.fn.instance_notes = list(hf.instance_notes)  # phase 4b (D-150)
    b.fn.debug_name = hf.instance_short  # `max(i32)` (D-147)
    return b


def lower_for_checks(hf: hir.HFunction, frozen_result: bool) -> cir.Function:
    """Lower one body of comptime code for the linearity and borrow checkers
    only (spec 4: their rules apply to all code; decisions D-144): the body
    of a comptime-only function, or a top-level evaluation wrapped as a
    function without parameters (``frozen_result``: its result is frozen,
    so it may refer to the storage of its outermost block, which stays alive
    until then).  Nothing here reaches codegen; callees are stubs."""
    ctx = ProgramContext()
    ctx.check_only = True
    b = new_function_builder(hf)
    b.fn.max_depth = 0  # no prologue: the checks do not need it
    b.fn.frozen_result = frozen_result
    ctx.functions[hf] = b.fn
    lowerer = FunctionLowerer(ctx, hf, b)
    lowerer.lower()
    return b.fn


# ---------------------------------------------------------------------------
# Helpers on HIR


# The vector operations lowered as a test around an unchecked operation
# (``Lowerer.vector_checked``, phase 5.3).
VECTOR_CHECKED_OPS: tuple[str, ...] = ("checked_add", "checked_sub", "checked_mul", "checked_div", "checked_rem",
                                       "try_from", "get", "load", "store")


def _no_value(ty: T.Type) -> bool:
    """void and never produce no runtime value (no call destination, no Discard)."""
    return isinstance(ty, T.VoidType) or isinstance(ty, T.NeverType)


def _is_pure(e: hir.HExpr) -> bool:
    """True if evaluating ``e`` cannot change any place's value (no calls,
    blocks, control flow, borrows).  Used to decide whether an earlier
    operand that reads a place must be copied into a temporary first."""
    if isinstance(e, hir.HIntLit) or isinstance(e, hir.HBoolLit):
        return True
    if isinstance(e, hir.HStrLit) or isinstance(e, hir.HVoidLit):
        return True
    if isinstance(e, hir.HFloatLit) or isinstance(e, hir.HNullLit):
        return True
    if isinstance(e, hir.HFnRef) or isinstance(e, hir.HStatic) or isinstance(e, hir.HExternRef):
        return True
    if isinstance(e, hir.HLocalRef):
        return True
    if isinstance(e, hir.HField):
        return _is_pure(e.base)
    if isinstance(e, hir.HIndex):
        return _is_pure(e.base) and _is_pure(e.index)
    if isinstance(e, hir.HBitCast):
        return _is_pure(e.expr)
    if isinstance(e, hir.HArrayRepeat):
        return _is_pure(e.base)
    if isinstance(e, hir.HTupleLit) or isinstance(e, hir.HArrayLit):
        for el in e.elems:
            if not _is_pure(el):
                return False
        return True
    if isinstance(e, hir.HDeref):
        return _is_pure(e.base)
    if isinstance(e, hir.HUnary):
        return _is_pure(e.operand)
    if isinstance(e, hir.HCast):
        return _is_pure(e.expr)
    if isinstance(e, hir.HCoerce):
        return e.kind != "never" and _is_pure(e.expr)
    if isinstance(e, hir.HBinary):
        return _is_pure(e.lhs) and _is_pure(e.rhs)
    if isinstance(e, hir.HStructLit):
        for f in e.fields:
            if not _is_pure(f):
                return False
        return True
    if isinstance(e, hir.HMakeEnum):
        return e.payload is None or _is_pure(e.payload)
    if isinstance(e, hir.HErrorName):
        return True
    return False


def _static_index(e: hir.HIndex) -> bool:
    """A constant index below an array's length: a ``ProjIndex`` place.
    Every other index (a runtime one, a slice's, one sema reported P005
    for) reaches its element through an ``IndexRef`` (decisions D-119)."""
    return isinstance(e.base.ty, T.ArrayType) and isinstance(e.index, hir.HIntLit) and not e.reported


def _has_dyn_index(e: hir.HExpr) -> bool:
    """The place ``e`` goes through an element reached by an ``IndexRef``."""
    cur = e
    while True:
        if isinstance(cur, hir.HIndex):
            if not _static_index(cur):
                return True
            cur = cur.base
        elif isinstance(cur, hir.HField) or isinstance(cur, hir.HDeref):
            cur = cur.base
        else:
            return False


def _span_text(span: Span | None, fallback: str) -> str:
    """The source text of ``span`` for a message (``fallback`` if it is long
    or spans lines)."""
    if span is None:
        return fallback
    text = span.file.text[span.start:span.end]
    if "\n" in text or len(text) > 40 or len(text) == 0:
        return fallback
    return text


def _all_pure(exprs: list[hir.HExpr]) -> bool:
    for e in exprs:
        if not _is_pure(e):
            return False
    return True


def _expr_children(e: hir.HExpr) -> list[hir.HExpr]:
    return hir.expr_children(e)


def _may_exit(e: hir.HExpr) -> bool:
    """True if ``e`` contains a ``return``/``break``/``continue`` (conservative:
    a break out of a loop nested inside ``e`` counts too)."""
    if isinstance(e, hir.HReturn) or isinstance(e, hir.HBreak) or isinstance(e, hir.HContinue):
        return True
    for c in _expr_children(e):
        if _may_exit(c):
            return True
    return False


def _any_may_exit(exprs: list[hir.HExpr]) -> bool:
    for e in exprs:
        if _may_exit(e):
            return True
    return False


def _pattern_locals(p: hir.HPattern | None, out: list[hir.HLocal]) -> None:
    """The locals ``p`` binds, in pattern order."""
    if p is None:
        return
    if isinstance(p, hir.HPatBind):
        out.append(p.local)
    elif isinstance(p, hir.HPatVariant):
        _pattern_locals(p.sub, out)
    elif isinstance(p, hir.HPatTuple):
        for el in p.elems:
            _pattern_locals(el, out)
    elif isinstance(p, hir.HPatStruct):
        for f in p.fields:
            _pattern_locals(f, out)


def _has_variant_proj(p: cir.Place) -> bool:
    for pr in p.proj:
        if isinstance(pr, cir.ProjVariant):
            return True
    return False


# The source spelling of the HIR ops that carry a no-panic obligation
# (spec 5.2; ``cir.OpSite``, decisions D-114).
OBLIGATION_OPS: dict[str, str] = {
    "add": "+", "sub": "-", "mul": "*", "div": "/", "rem": "%", "shl": "<<", "shr": ">>",
}


def op_site(e: hir.HBinary) -> cir.OpSite | None:
    """The obligation site of an integer arithmetic ``HBinary`` (None for
    every other op): the operator token, the operator as written (``+=``
    for a compound assignment) and sema's help line."""
    if e.op not in OBLIGATION_OPS or not isinstance(e.lhs.ty, T.IntType):
        return None
    span = e.op_span if e.op_span is not None else e.span
    text = OBLIGATION_OPS[e.op]
    if e.compound != "":
        text = e.compound
    return cir.OpSite(span, text, e.help)


def _float_bound(v: int, fty: T.Type) -> float:
    """The exclusive upper bound ``v`` (a power of two) as a constant of the
    float type ``fty``: infinity when an f32 cannot hold it."""
    if isinstance(fty, T.FloatType) and fty.bits == 32 and v >= 2 ** 128:
        return float("inf")
    return float(v)


def _int_type(t: T.Type) -> T.IntType:
    if not isinstance(t, T.IntType):
        raise LowerError(f"expected an integer type, found {t}")
    return t


# ---------------------------------------------------------------------------
# Function lowering


class LoopContext:
    def __init__(self, target: hir.HExpr, header: cir.BasicBlock, exit_block: cir.BasicBlock,
                 result: int | None, depth: int, continue_depth: int = -1):
        self.target = target  # the HLoop / HWhile / HFor
        self.header = header  # `continue` target (a `for` loop's latch)
        self.exit_block = exit_block  # `break` target
        self.result = result  # local id of the break-value temporary, or None
        self.depth = depth  # len(scopes) outside the loop: break leaves scopes[depth:]
        # `continue` leaves scopes[continue_depth:]: a `for` loop keeps its
        # hidden scope (the by-value holder) across iterations (D-080).
        self.continue_depth = depth
        if continue_depth >= 0:
            self.continue_depth = continue_depth


class ScopeEntry:
    """One entry of a lowering scope, in declaration order: a local whose
    ``StorageDead`` is due at every exit of the scope, or a ``defer`` whose
    body runs there (``local`` is -1; decisions D-081)."""

    def __init__(self, local: int, defer: hir.HDefer | None, unsafe_depth: int = 0,
                 errdefer: hir.HErrDefer | None = None):
        self.local = local
        self.defer = defer
        self.unsafe_depth = unsafe_depth  # of a defer: the `unsafe` blocks around it
        # An `errdefer` (phase 5.1, decisions D-290; ``local`` is -1 and
        # ``defer`` None): its call runs at the error exits of the scope.
        self.errdefer = errdefer


class Pending:
    """Work that must follow the instruction consuming a list of operands:
    StorageDead of scoped holders of linear temporaries, and Discards of
    linear temporaries that were only borrowed."""

    def __init__(self) -> None:
        self.hidden: list[int] = []
        self.discards: list[tuple[int, Span]] = []


class FunctionLowerer:
    def __init__(self, ctx: ProgramContext, hf: hir.HFunction, builder: cir.FunctionBuilder):
        self.ctx = ctx
        self.hf = hf
        self.b = builder
        self.fn = builder.fn
        self.local_map: dict[hir.HLocal, int] = {}
        self.scopes: list[list[ScopeEntry]] = []
        self.loops: list[LoopContext] = []
        # Match-arm bindings declared before their alternatives bind them
        # (every alternative of an arm binds the same locals).
        self.pre_bound: set[hir.HLocal] = set()
        # How many `unsafe { }` blocks enclose the code being lowered: calls
        # there get `Call.in_unsafe` (a recursion through them is allowed,
        # spec 7.1; decisions D-127).
        self.unsafe_depth = 0
        # The `errdefer` copies lowered so far (``cir.ErrDeferBegin.id``),
        # and the temporaries and holders each errdefer's copies share
        # (``pooled_local``): the pool of the copy being lowered, the next
        # position in it, and whether this copy still follows it.
        self.errdefer_copies = 0
        self.errdefer_pools: dict[hir.HErrDefer, list[int]] = {}
        self.local_pool: list[int] | None = None
        self.pool_pos = 0
        self.pool_reuse = False

    # -- entry point -----------------------------------------------------------

    def lower(self) -> None:
        hf = self.hf
        body = hf.body
        if body is None:
            raise LowerError(f"function {hf.name} has no body")
        params: list[ScopeEntry] = []
        for p in hf.params:
            loc = self.b.new_local(p.ty, "param", name=p.name, span=p.span, mutable=p.mutable)
            self.local_map[p] = loc.id
            params.append(ScopeEntry(loc.id, None))
        self.scopes = [params]
        if hf.unsafe_context:
            self.unsafe_depth = 1  # a closure written in `unsafe` code (D-127)
        if hf.max_depth > 0:
            self.lower_recursion_prologue()
        value = self.lower_block(body)
        end = body.end_span
        self.exit_scopes(0, end)
        self.scopes = []
        if isinstance(hf.ret, T.NeverType):
            # Only reachable if the body falls through, which sema rejects.
            self.b.terminate(cir.Unreachable(end))
        elif isinstance(hf.ret, T.VoidType):
            self.discard_if_value(value, end)
            self.b.terminate(cir.Return(None, end))
        else:
            if isinstance(self.fn.operand_type(value), T.NeverType):
                value = self.dead_operand(hf.ret)
            self.b.terminate(cir.Return(value, end))

    def lower_recursion_prologue(self) -> None:
        """``@recursive(max_depth = N)`` (spec 5.5, 8.3; decisions D-129):
        ``EnterRecursion`` counts the activation and tests the depth and the
        stack pointer; when it fails, the function returns
        ``Err(error.StackExhausted)`` before its body runs (sema allows no
        linear parameter here, so nothing is left unconsumed).  Codegen
        restores the count at every ``Return``, this one included."""
        hf = self.hf
        span = hf.recursive_span
        ret = hf.ret
        if not isinstance(ret, T.EnumType) or ret.builtin != "Result" or len(ret.args) != 2:
            raise LowerError(f"`@recursive` function `{hf.name}` does not return an error union")
        err_ty = ret.args[1]
        if not isinstance(err_ty, T.EnumType):
            raise LowerError(f"`@recursive` function `{hf.name}` has the error type `{err_ty}`")
        k = self.set_variant(err_ty, "StackExhausted")
        err_k = ret.variant_index("Err")
        if err_k is None:
            raise LowerError("`Result` without `Err`")
        ok = self.new_temp(T.BOOL, span)
        self.emit(cir.Assign(cir.Place(ok), cir.EnterRecursion(hf.max_depth), span))
        body = self.b.new_block()
        fail = self.b.new_block()
        self.b.terminate(cir.Branch(cir.Copy(cir.Place(ok)), body, fail, span))
        self.b.switch_to(fail)
        e = self.new_temp(err_ty, span)
        self.emit(cir.Assign(cir.Place(e), cir.MakeEnum(err_ty, k, None), span))
        r = self.new_temp(ret, span)
        self.emit(cir.Assign(cir.Place(r), cir.MakeEnum(ret, err_k, self.use_place(cir.Place(e))), span))
        self.exit_scopes(0, span)
        self.b.terminate(cir.Return(self.use_place(cir.Place(r)), span))
        self.b.switch_to(body)

    # -- small builders ----------------------------------------------------------

    def emit(self, inst: cir.Inst) -> None:
        self.b.emit(inst)

    def new_temp(self, ty: T.Type, span: Span | None) -> int:
        lid = self.pooled_local(ty, "temp", None)
        if lid >= 0:
            return lid
        lid = self.b.new_local(ty, "temp", span=span).id
        self.pool_append(lid)
        return lid

    def pooled_local(self, ty: T.Type, kind: str, name: str | None) -> int:
        """Inside a copy of an `errdefer` call (phase 5.1, decisions D-290):
        the local the earlier copies of the same errdefer made at this
        point, reused -- the copies lie on disjoint paths (each ends in a
        `return`), and lowering one is deterministic, so every copy asks
        for the same temporaries in the same order.  Without the reuse the
        tracked locals of the linearity checker would grow as errdefers x
        exits.  -1: make a new one (no copy is being lowered, the pool is
        used up, or this copy asked for something else)."""
        pool = self.local_pool
        if pool is None or not self.pool_reuse:
            return -1
        if self.pool_pos >= len(pool):
            return -1
        lid = pool[self.pool_pos]
        loc = self.fn.locals[lid]
        if loc.kind != kind or loc.name != name or not (loc.ty == ty):
            self.pool_reuse = False  # diverged: fresh locals from here on
            return -1
        self.pool_pos += 1
        return lid

    def pool_append(self, lid: int) -> None:
        pool = self.local_pool
        if pool is not None and self.pool_reuse and self.pool_pos == len(pool):
            pool.append(lid)
            self.pool_pos += 1

    def use_place(self, p: cir.Place) -> cir.Operand:
        """By-value use of a place: Copy iff its type is copyable."""
        if T.is_copyable(self.fn.place_type(p)):
            return cir.Copy(p)
        return cir.Move(p)

    def goto(self, target: cir.BasicBlock, span: Span | None) -> None:
        self.b.terminate(cir.Goto(target, span))

    def start_dead_block(self) -> None:
        """Continue lowering after a diverging expression in a block that has
        no predecessors (dropped from ``reachable_blocks``)."""
        self.b.switch_to(self.b.new_block())

    def dead_operand(self, ty: T.Type) -> cir.Operand:
        """A placeholder value of type ``ty`` for code after a diverging
        expression; it only ever appears in unreachable blocks."""
        if _no_value(ty):
            return cir.Const(None, ty)
        if isinstance(ty, T.IntType) or isinstance(ty, T.BoolType):
            return cir.Const(0, ty)
        if isinstance(ty, T.RangeType):
            return cir.Const(ty.lo, ty)
        if isinstance(ty, T.FloatType):
            return cir.Const(0.0, ty)
        return self.use_place(cir.Place(self.new_temp(ty, None)))

    def rvalue_to_temp(self, rv: cir.Rvalue, ty: T.Type, span: Span | None) -> cir.Operand:
        t = self.new_temp(ty, span)
        self.emit(cir.Assign(cir.Place(t), rv, span))
        return self.use_place(cir.Place(t))

    def to_temp(self, op: cir.Operand, span: Span | None) -> cir.Operand:
        return self.rvalue_to_temp(cir.Use(op), self.fn.operand_type(op), span)

    def is_stable(self, p: cir.Place) -> bool:
        """A place no later evaluation can change: a temporary (or a field of
        one) not reached through a reference."""
        if self.fn.locals[p.local].kind != "temp":
            return False
        return not p.has_deref

    def stabilize(self, op: cir.Operand, span: Span | None) -> cir.Operand:
        if isinstance(op, cir.Const):
            return op
        if self.is_stable(op.place):
            return op
        return self.to_temp(op, span)

    def operand_to_temp_local(self, op: cir.Operand, span: Span | None) -> int:
        """A temporary local holding ``op`` (reused if ``op`` already names a
        whole temporary)."""
        if not isinstance(op, cir.Const):
            if len(op.place.proj) == 0 and self.fn.locals[op.place.local].kind == "temp":
                return op.place.local
        t = self.new_temp(self.fn.operand_type(op), span)
        self.emit(cir.Assign(cir.Place(t), cir.Use(op), span))
        return t

    def ref_into_temp(self, p: cir.Place, mut: bool, ty: T.Type | None, span: Span | None,
                      two_phase: bool = False) -> cir.Operand:
        """``&p`` / ``&mut p`` into a temporary of type ``ty``; for ``p`` the
        erased pointee ``*w`` of a view ``w`` it is the reborrow of the view,
        a view of type ``ty`` (phase 4h, decisions D-202)."""
        if ty is None or not (isinstance(ty, T.RefType) or isinstance(ty, T.DynType)
                              or isinstance(ty, T.SliceType)):
            ty = T.RefType(self.fn.place_type(p), mut)
        return self.rvalue_to_temp(cir.Ref(p, mut, two_phase and mut), ty, span)

    def slice_base_tys(self, base: hir.HExpr, result: T.Type, n_usize: int) -> list[T.Type] | None:
        """``lower_args`` parameter types for a slice ``base`` followed by
        ``n_usize`` indices: a ``[]mut T`` place base is reborrowed (as a
        ``[]mut T`` when ``result`` -- the subslice, ``?[]mut T`` or
        ``?&mut T`` -- is mutable, else as a ``[]T``; phase 5b).  None
        otherwise (no reborrows)."""
        bt = base.ty
        if not (isinstance(bt, T.SliceType) and bt.mut and hir.is_place(base)):
            return None
        rt = result
        if T.is_option(rt):
            inner = T.variant_payload(rt, T.SOME_VARIANT)
            if inner is not None:
                rt = inner
        mut = (isinstance(rt, T.SliceType) and rt.mut) or (isinstance(rt, T.RefType) and rt.mut)
        out: list[T.Type] = [T.SliceType(bt.elem, mut)]
        i = 0
        while i < n_usize:
            out.append(T.USIZE)
            i += 1
        return out

    def slice_operand(self, e: hir.HExpr, mut: bool) -> cir.Operand:
        """The slice ``e`` as the base of an element access, a subslice or a
        built-in method: a ``[]mut T`` place is reborrowed (``Ref(*s)``,
        mutably for ``mut``, as a ``[]T`` otherwise), so it is not moved
        (phase 5b); any other slice is its operand."""
        if hir.is_place(e) and isinstance(e.ty, T.SliceType) and e.ty.mut:
            p = self.lower_place(e, mut)
            return self.ref_into_temp(p.deref(), mut, T.SliceType(e.ty.elem, mut), e.span)
        return self.lower_operand(e)

    def discard_if_value(self, op: cir.Operand, span: Span | None) -> None:
        if _no_value(self.fn.operand_type(op)):
            return
        self.emit(cir.Discard(op, span))

    def finish_pending(self, pending: Pending, span: Span | None) -> None:
        for d in pending.discards:
            self.emit(cir.Discard(cir.Move(cir.Place(d[0])), d[1]))
        i = len(pending.hidden) - 1
        while i >= 0:
            h = pending.hidden[i]
            self.emit(cir.StorageDead(h, span))
            self.forget_scoped(h)
            i -= 1
        pending.discards = []
        pending.hidden = []

    def hold_in_scope(self, op: cir.Operand, span: Span | None, pending: Pending,
                      name: str | None = None, decl_span: Span | None = None) -> cir.Operand:
        """Move a pending linear value into a scoped local, so an early exit
        before its consumer reports it via StorageDead.  Temporaries get an
        unnamed holder; a user local (or a field of one) moved here keeps its
        name and declaration span for the L001 message (D-049)."""
        ty = self.fn.operand_type(op)
        if decl_span is None:
            decl_span = span
        h = self.pooled_local(ty, "user", name)
        if h < 0:
            hl = self.b.new_local(ty, "user", name=name, span=decl_span)
            hl.held = name is not None
            h = hl.id
            self.pool_append(h)
        self.emit(cir.StorageLive(h, span))
        self.emit(cir.Assign(cir.Place(h), cir.Use(op), span))
        self.scopes[-1].append(ScopeEntry(h, None))
        pending.hidden.append(h)
        return cir.Move(cir.Place(h))

    def place_display(self, p: cir.Place) -> str | None:
        """Source-like name of a place (``t``, ``s.a``), None if it is a
        temporary or goes through a dereference."""
        loc = self.fn.locals[p.local]
        if loc.kind == "temp" or loc.name is None:
            return None
        text = loc.name
        for pr in p.proj:
            if isinstance(pr, cir.ProjDeref):
                return None
            if pr.name:
                text = text + "." + pr.name
            else:
                text = text + "." + str(pr.index)
        return text

    def forget_scoped(self, lid: int) -> None:
        i = len(self.scopes) - 1
        while i >= 0:
            scope = self.scopes[i]
            j = len(scope) - 1
            while j >= 0:
                if scope[j].defer is None and scope[j].errdefer is None and scope[j].local == lid:
                    del scope[j]
                    return
                j -= 1
            i -= 1

    # -- scopes ------------------------------------------------------------------

    def declare_local(self, hl: hir.HLocal) -> int:
        name: str | None = hl.name
        if hir.is_internal_local(hl):
            name = None  # sema's desugaring locals are reported as temporaries
        loc = self.b.new_local(hl.ty, "user", name=name, span=hl.span, mutable=hl.mutable)
        loc.topic = hl.topic  # a pipeline's `_` (D-133), for diagnostics
        self.local_map[hl] = loc.id
        return loc.id

    def bind_local(self, hl: hir.HLocal, rv: cir.Rvalue, span: Span | None, live_span: Span | None) -> None:
        lid = self.declare_local(hl)
        self.emit(cir.StorageLive(lid, live_span))
        self.emit(cir.Assign(cir.Place(lid), rv, span))
        self.scopes[-1].append(ScopeEntry(lid, None))

    def name_internal_local(self, hl: hir.HLocal, rv: cir.Rvalue) -> None:
        """A desugaring local (``$map_value``) that a user local (or a
        field of one) was moved into keeps that name and declaration span
        for diagnostics, like a held call argument (D-049); otherwise it is
        a temporary."""
        if not isinstance(rv, cir.Use) or not isinstance(rv.operand, cir.Move):
            return
        src = rv.operand.place
        name = self.place_display(src)
        if name is None:
            return
        loc = self.fn.locals[self.local_id(hl)]
        loc.name = name
        loc.span = self.fn.locals[src.local].span

    def local_id(self, hl: hir.HLocal) -> int:
        if hl not in self.local_map:
            raise LowerError(f"local {hl.name} used before its declaration in {self.hf.name}")
        return self.local_map[hl]

    def exit_scopes(self, depth: int, span: Span | None, error_exit: bool = False) -> None:
        """Leave scopes[depth:], innermost first; within a scope in reverse
        order of declaration: StorageDead for each local, and the body of
        each ``defer`` (D-081), so a deferred block runs while every local
        declared before it is still live.  The deferred code is lowered
        afresh at every exit (spec 8.1 step 5: explicit edges).  At an
        ``error_exit`` (phase 5.1, decisions D-290) the `errdefer` calls
        run there too, in the same order, each copy between an
        ``ErrDeferBegin`` and an ``ErrDeferEnd``; every other exit skips
        them."""
        i = len(self.scopes) - 1
        while i >= depth:
            scope = self.scopes[i]
            j = len(scope) - 1
            while j >= 0:
                ent = scope[j]
                if ent.errdefer is not None:
                    if error_exit:
                        saved = self.unsafe_depth
                        self.unsafe_depth = ent.unsafe_depth
                        self.lower_errdeferred(ent.errdefer, span)
                        self.unsafe_depth = saved
                elif ent.defer is not None:
                    saved = self.unsafe_depth
                    self.unsafe_depth = ent.unsafe_depth
                    self.lower_deferred(ent.defer)
                    self.unsafe_depth = saved
                else:
                    if i == 1 and self.fn.frozen_result:
                        # The outermost block of a top-level comptime
                        # evaluation: its locals live until the result is
                        # frozen (decisions D-140, D-144).
                        self.fn.frozen_locals.add(ent.local)
                    self.emit(cir.StorageDead(ent.local, span, error_exit))
                j -= 1
            i -= 1

    def lower_deferred(self, d: hir.HDefer) -> None:
        """One copy of a deferred block, at a scope exit.  Sema guarantees it
        cannot jump out of itself (T024), so it ends where it started (or
        diverges through a never-returning call)."""
        v = self.lower_block(d.body)
        self.discard_if_value(v, d.body.end_span)

    def lower_errdeferred(self, d: hir.HErrDefer, exit_span: Span | None) -> None:
        """One copy of an `errdefer` call, at an error exit (decisions
        D-290): ``ErrDeferBegin`` ends the current block, the call is
        lowered in fresh blocks (sema guarantees nothing jumps out of it,
        T038), and ``ErrDeferEnd`` jumps to a fresh block where the exit
        continues.  The linearity checker runs or deletes the copy."""
        places: list[cir.Place] = []
        for n in d.named:
            places.append(self.lower_place(n))
        begin = cir.ErrDeferBegin(self.errdefer_copies, places, d.kw_span, exit_span)
        self.errdefer_copies += 1
        self.emit(begin)
        region = self.b.new_block()
        self.goto(region, d.kw_span)
        self.b.switch_to(region)
        pool = self.errdefer_pools.get(d)
        if pool is None:
            pool = []
            self.errdefer_pools[d] = pool
        saved = (self.local_pool, self.pool_pos, self.pool_reuse)
        self.local_pool = pool
        self.pool_pos = 0
        self.pool_reuse = True
        op = self.lower_operand(d.call)
        if not _no_value(self.fn.operand_type(op)):
            self.emit(cir.Discard(op, d.call.span, True))
        self.local_pool, self.pool_pos, self.pool_reuse = saved
        self.emit(cir.ErrDeferEnd(begin.id, d.kw_span))
        after = self.b.new_block()
        self.goto(after, d.kw_span)
        self.b.switch_to(after)
        begin.region = region
        begin.after = after

    def find_loop(self, target: hir.HExpr) -> LoopContext:
        i = len(self.loops) - 1
        while i >= 0:
            if self.loops[i].target is target:
                return self.loops[i]
            i -= 1
        raise LowerError("break/continue target is not an enclosing loop")

    # -- places --------------------------------------------------------------------

    def lower_place(self, e: hir.HExpr, mut: bool = False) -> cir.Place:
        """Lower a place expression (``hir.is_place``).  ``mut``: the place
        will be written or borrowed mutably; an element reached through an
        ``IndexRef`` (a runtime index, a slice element: decisions D-119) is
        then borrowed mutably, and so is a ``&mut`` dereferenced on the
        way (writing through it needs unique access to it)."""
        if isinstance(e, hir.HLocalRef):
            return cir.Place(self.local_id(e.local))
        if isinstance(e, hir.HField):
            if not hir.is_place(e.base):
                raise LowerError("field of a non-place used as a place")
            return self.lower_place(e.base, mut).field(e.index, e.name)
        if isinstance(e, hir.HIndex):
            if not _static_index(e):
                return self.element_place(e, mut)
            if not hir.is_place(e.base):
                raise LowerError("element of a non-place used as a place")
            return self.lower_place(e.base, mut).index(self.const_index(e))
        if isinstance(e, hir.HDeref):
            if hir.is_place(e.base):
                bt = e.base.ty
                return self.lower_place(e.base, mut and isinstance(bt, T.RefType) and bt.mut).deref()
            op = self.lower_operand(e.base)
            if isinstance(self.fn.operand_type(op), T.NeverType):
                # Dead code after a diverging base: a placeholder reference.
                return cir.Place(self.new_temp(T.RefType(e.ty, False), None)).deref()
            t = self.operand_to_temp_local(op, e.base.span)
            return cir.Place(t).deref()
        raise LowerError(f"not a place expression: {type(e).__name__}")

    def const_index(self, e: hir.HIndex) -> int:
        """The constant index of a static element (``_static_index``,
        decisions D-057)."""
        if not isinstance(e.index, hir.HIntLit):
            raise LowerError("array index is not a constant")
        return e.index.value

    def element_place(self, e: hir.HIndex, mut: bool) -> cir.Place:
        """``xs[i]`` with a runtime index, or any element of a slice
        (decisions D-119): ``*r`` for ``r = IndexRef(&T, ptr, i)`` (``&mut T``
        when ``mut``), where ``ptr`` is the slice or a borrow of the array
        taken after the index was evaluated.  The ``IndexRef`` carries the
        obligation ``i < len`` (P005) unless sema already reported it."""
        bt = e.base.ty
        site: cir.BoundsSite | None = None
        if not e.reported:
            site = cir.BoundsSite(e.index.span, _span_text(e.base.span, "the array" if isinstance(
                bt, T.ArrayType) else "the slice"))
        if isinstance(bt, T.SliceType):
            if mut and not bt.mut:
                raise LowerError("mutable access to a slice element")
            base_op = self.slice_operand(e.base, mut)
            if isinstance(self.fn.operand_type(base_op), T.NeverType):
                return cir.Place(self.new_temp(T.RefType(e.ty, False), None)).deref()
            if not _is_pure(e.index):
                base_op = self.stabilize(base_op, e.base.span)
            idx = self.lower_operand(e.index)
            ref_ty = T.RefType(e.ty, mut)
            r = self.new_temp(ref_ty, e.span)
            self.emit(cir.Assign(cir.Place(r), cir.IndexRef(ref_ty, base_op, idx, site), e.span))
            return cir.Place(r).deref()
        if not isinstance(bt, T.ArrayType):
            raise LowerError(f"index into {bt}")
        if hir.is_place(e.base):
            ap = self.lower_place(e.base, mut)
        else:
            op = self.lower_operand(e.base)
            if isinstance(self.fn.operand_type(op), T.NeverType):
                return cir.Place(self.new_temp(T.RefType(e.ty, mut), None)).deref()
            ap = cir.Place(self.operand_to_temp_local(op, e.base.span))
        idx = self.lower_operand(e.index)
        if not isinstance(idx, cir.Const) and not self.is_stable(idx.place):
            idx = self.to_temp(idx, e.index.span)
        ptr = self.array_ref(ap, bt, mut, e.base.span)
        ref_ty = T.RefType(e.ty, mut)
        r = self.new_temp(ref_ty, e.span)
        self.emit(cir.Assign(cir.Place(r), cir.IndexRef(ref_ty, ptr, idx, site), e.span))
        return cir.Place(r).deref()

    def array_ref(self, ap: cir.Place, aty: T.Type, mut: bool, span: Span | None) -> cir.Operand:
        """A ``&[N]T`` (``&mut`` when ``mut``) to the array place ``ap``: the
        element reference temporary itself when ``ap`` is ``*t`` for one
        (``m[i][j]``), else a new borrow."""
        if len(ap.proj) == 1 and isinstance(ap.proj[0], cir.ProjDeref):
            loc = self.fn.locals[ap.local]
            lt = loc.ty
            if loc.kind == "temp" and isinstance(lt, T.RefType) and lt.pointee == aty and (lt.mut or not mut):
                if lt.mut and not mut:
                    return self.ref_into_temp(ap, False, T.RefType(aty, False), span)
                return self.use_place(cir.Place(ap.local))
        return self.ref_into_temp(ap, mut, T.RefType(aty, mut), span)

    def lower_borrow_target(self, e: hir.HExpr, later: list[hir.HExpr], pending: Pending,
                            mut: bool = False) -> cir.Place:
        """The place a borrow of ``e`` refers to; a non-place value is
        materialized into a temporary first.  A linear temporary that is only
        borrowed can never be consumed: it is discarded after the consuming
        instruction (L006; sema normally reports this first, decisions D-026)."""
        if hir.is_place(e):
            return self.lower_place(e, mut)
        op = self.lower_operand(e)
        t = self.operand_to_temp_local(op, e.span)
        if not T.is_linear(self.fn.locals[t].ty):
            return cir.Place(t)
        if _any_may_exit(later):
            held = self.hold_in_scope(cir.Move(cir.Place(t)), e.span, pending)
            t = held.place.local
        pending.discards.append((t, e.span))
        return cir.Place(t)

    # -- operands ------------------------------------------------------------------

    def lower_operand(self, e: hir.HExpr) -> cir.Operand:
        """Evaluate ``e`` for its value."""
        if isinstance(e, hir.HIntLit):
            return cir.Const(e.value, e.ty)
        if isinstance(e, hir.HBoolLit):
            return cir.Const(1 if e.value else 0, e.ty)
        if isinstance(e, hir.HStrLit):
            return cir.Const(e.value, e.ty)
        if isinstance(e, hir.HVoidLit):
            return cir.Const(None, T.VOID)
        if isinstance(e, hir.HFloatLit):
            return cir.Const(e.value, e.ty)
        if isinstance(e, hir.HNullLit):
            return cir.Const(None, e.ty)
        if isinstance(e, hir.HStatic):
            return cir.Const(e.obj, e.ty)  # static data computed at compile time (D-140)
        if isinstance(e, hir.HDeref) and e.raw_owned:
            return self.lower_raw_read(e)
        if isinstance(e, hir.HLocalRef) or isinstance(e, hir.HDeref):
            return self.read_dyn(e, self.read_place(self.lower_place(e)))
        if isinstance(e, hir.HField) or isinstance(e, hir.HIndex):
            if hir.is_place(e):
                return self.read_dyn(e, self.read_place(self.lower_place(e)))
            return self.lower_field_of_value(e)
        if (isinstance(e, hir.HTupleLit) or isinstance(e, hir.HArrayLit) or isinstance(e, hir.HArrayRepeat)
                or isinstance(e, hir.HMakeSlice) or isinstance(e, hir.HRawAddr) or isinstance(e, hir.HBitCast)):
            return self.lower_rvalue_expr(e)
        if isinstance(e, hir.HAddrOf):
            return self.lower_addr_of(e, [], None)
        if isinstance(e, hir.HBinary):
            if e.op == "land" or e.op == "lor":
                return self.lower_short_circuit(e)
            return self.lower_rvalue_expr(e)
        if isinstance(e, hir.HUnary) or isinstance(e, hir.HCast) or isinstance(e, hir.HStructLit):
            return self.lower_rvalue_expr(e)
        if isinstance(e, hir.HMakeEnum) or isinstance(e, hir.HErrorName):
            return self.lower_rvalue_expr(e)
        if isinstance(e, hir.HErrWiden):
            return self.lower_match(self.widen_match(e))
        if isinstance(e, hir.HMatch):
            return self.lower_match(e)
        if isinstance(e, hir.HIndexGet):
            return self.lower_index_get(e)
        if isinstance(e, hir.HSliceGet):
            return self.lower_slice_get(e)
        if isinstance(e, hir.HSubslice):
            return self.lower_subslice(e)
        if isinstance(e, hir.HIntConvert):
            return self.lower_int_convert(e)
        if isinstance(e, hir.HNumConvert):
            return self.lower_num_convert(e)
        if isinstance(e, hir.HCheckedArith):
            return self.lower_checked(e)
        if isinstance(e, hir.HIntOp):
            return self.lower_int_op(e)
        if isinstance(e, hir.HCoerce):
            return self.lower_coerce(e)
        if isinstance(e, hir.HCall):
            return self.lower_call(e)
        if isinstance(e, hir.HBlock):
            return self.lower_block(e)
        if isinstance(e, hir.HIf):
            return self.lower_if(e)
        if isinstance(e, hir.HLoop):
            return self.lower_loop(e)
        if isinstance(e, hir.HWhile):
            return self.lower_while(e)
        if isinstance(e, hir.HFor):
            return self.lower_for(e)
        if isinstance(e, hir.HUnrolled):
            return self.lower_unrolled(e)
        if isinstance(e, hir.HBreak):
            return self.lower_break(e)
        if isinstance(e, hir.HContinue):
            return self.lower_continue(e)
        if isinstance(e, hir.HReturn):
            return self.lower_return(e)
        if isinstance(e, hir.HFnRef):
            # A function's address is a constant (D-090).
            target = self.callee(e.func)
            if not isinstance(target, cir.Function):
                raise LowerError("an extern function used as a value")
            return cir.Const(target, e.ty, e.span)
        if isinstance(e, hir.HExternRef):
            # A C function's address (phase 6a, D-333).
            return cir.Const(self.callee(e.ext), e.ty, e.span)
        if isinstance(e, hir.HCallIndirect):
            return self.lower_call_indirect(e)
        if isinstance(e, hir.HMakeView):
            return self.lower_make_view(e)
        if isinstance(e, hir.HCallView):
            return self.lower_call_view(e)
        if isinstance(e, hir.HViewConst):
            return self.lower_view_const(e)
        if isinstance(e, hir.HUpcast):
            return self.lower_upcast(e)
        if isinstance(e, hir.HIntrinsicCall):
            return self.lower_intrinsic(e)
        if isinstance(e, hir.HVectorOp):
            return self.lower_vector(e)
        if isinstance(e, hir.HComptimeBuiltin):
            return self.lower_comptime_builtin(e)
        if isinstance(e, hir.HTypeValue) or isinstance(e, hir.HTypeExpr):
            # Comptime code only (D-145): an opaque `type` value for the checkers.
            if not self.ctx.check_only:
                raise LowerError("a `type` value outside comptime code")
            return cir.Const(None, T.TYPE, e.span)
        if isinstance(e, hir.HTypeOp) or isinstance(e, hir.HDynCall):
            # Comptime code only (D-153): its operands are used, the type it
            # builds is an opaque `type` value for the checkers.
            if not self.ctx.check_only:
                raise LowerError("a type built at compile time outside comptime code")
            for c in hir.expr_children(e):
                self.discard_if_value(self.lower_operand(c), c.span)
            return cir.Const(None, T.TYPE, e.span)
        if isinstance(e, hir.HOpaque):
            return self.lower_opaque(e)
        if isinstance(e, hir.HQuote):
            return self.lower_quote(e)
        if isinstance(e, hir.HMeta) or isinstance(e, hir.HMetaValue):
            # Comptime code only (phase 4e, D-173): the operands are used
            # (a `push` receiver is a `&mut` borrow), the result is an opaque
            # value for the checkers.
            if not self.ctx.check_only:
                raise LowerError("an operation on code values outside comptime code")
            for c in hir.expr_children(e):
                self.discard_if_value(self.lower_operand(c), c.span)
            if _no_value(e.ty):
                return cir.Const(None, T.VOID)
            return self.rvalue_to_temp(cir.Use(cir.Const(None, e.ty)), e.ty, e.span)
        if isinstance(e, hir.HReflect):
            # Comptime code only (phase 4c, D-154): the type operand and the
            # name are used; the result is an opaque value for the checkers.
            if not self.ctx.check_only:
                raise LowerError("a reflection of a computed type outside comptime code")
            for c in hir.expr_children(e):
                self.discard_if_value(self.lower_operand(c), c.span)
            return self.rvalue_to_temp(cir.Use(cir.Const(None, e.ty)), e.ty, e.span)
        raise LowerError(f"unknown HIR expression {type(e).__name__}")

    def lower_quote(self, e: hir.HQuote) -> cir.Operand:
        """``quote { ... }`` (comptime code only, phase 4e, D-172): each
        splice is used; a repetition uses its drivers, then binds its
        element locals to opaque values around its parts.  The result is
        an opaque ``Tokens`` for the checkers."""
        if not self.ctx.check_only:
            raise LowerError("`quote` outside comptime code")
        self.lower_quote_parts(e.parts)
        return self.rvalue_to_temp(cir.Use(cir.Const(None, e.ty)), e.ty, e.span)

    def lower_quote_parts(self, parts: list) -> None:
        for p in parts:
            if isinstance(p, hir.HQuoteSplice):
                self.discard_if_value(self.lower_operand(p.expr), p.expr.span)
            elif isinstance(p, hir.HQuoteGroup):
                self.lower_quote_parts(p.parts)
            elif isinstance(p, hir.HQuoteRepeat):
                for d in p.drivers:
                    self.discard_if_value(self.lower_operand(d), d.span)
                self.scopes.append([])
                for el in p.elems:
                    self.bind_local(el, cir.Use(cir.Const(None, el.ty)), p.open_span, p.open_span)
                self.lower_quote_parts(p.parts)
                self.exit_scopes(len(self.scopes) - 1, p.close_span)
                self.scopes.pop()

    def lower_raw_read(self, e: hir.HDeref) -> cir.Operand:
        """``p.read()`` (phase 4b, decisions D-150): one ``Assign`` marked
        ``raw`` moves (or copies) the pointee out of the memory ``p``
        owns into a temporary."""
        op = self.lower_operand(e.base)
        if isinstance(self.fn.operand_type(op), T.NeverType):
            return self.dead_operand(e.ty)
        t = self.operand_to_temp_local(op, e.base.span)
        src = cir.Place(t).deref()
        dest = cir.Place(self.new_temp(e.ty, e.span))
        self.emit(cir.Assign(dest, cir.Use(self.read_place(src)), e.span, False, True))
        return self.use_place(dest)

    def lower_opaque(self, e: hir.HOpaque) -> cir.Operand:
        """What the generic pre-check cannot type (phase 4b, decisions
        D-148): a call of a stub taking a shared borrow of each ``reads``
        place (non-places are consumed) and each ``moves`` value, then a
        ``Forget`` of the ``forget`` place (a method call's receiver, whose
        receiver kind is unknown).  Only pre-check functions, lowered for the
        checkers alone, contain it."""
        if not self.ctx.check_only:
            raise LowerError("an opaque pre-check operation outside a pre-check function")
        ops: list[cir.Operand] = []
        for r in e.reads:
            if hir.is_place(r):
                p = self.lower_place(r)
                ops.append(self.ref_into_temp(p, False, None, r.span))
            else:
                ops.append(self.stabilize(self.lower_operand(r), r.span))
        for m in e.moves:
            ops.append(self.stabilize(self.lower_operand(m), m.span))
        stub = cir.FunctionBuilder("<opaque>", "<opaque>", e.ty, e.span)
        for op in ops:
            stub.new_local(self.fn.operand_type(op), "param")
        dest: cir.Place | None = None
        if not _no_value(e.ty):
            dest = cir.Place(self.new_temp(e.ty, e.span))
        self.emit(cir.Call(dest, stub.fn, ops, e.span, None, self.unsafe_depth > 0))
        if e.forget is not None and hir.is_place(e.forget):
            fp = self.lower_place(e.forget)
            if not fp.has_deref:
                self.emit(cir.Forget(cir.Place(fp.local), e.span))
        if isinstance(e.ty, T.NeverType):
            self.b.terminate(cir.Unreachable(e.span))
            self.start_dead_block()
            return cir.Const(None, T.NEVER)
        if dest is None:
            return cir.Const(None, T.VOID)
        return self.use_place(dest)

    def lower_comptime_builtin(self, e: hir.HComptimeBuiltin) -> cir.Operand:
        """A run-time ``@set_eval_quota(n)`` is a no-op (decisions D-141,
        D-144).  The comptime allocator builtins only occur in comptime code,
        lowered for the checkers alone: their arguments are used, and the
        result -- a raw pointer, or a slice of raw-pointer memory -- holds
        no borrow (``lower_for_checks``)."""
        if e.name == "set_eval_quota":
            return cir.Const(None, T.VOID)
        if e.name == "compile_error":
            # Lowered only in a generic pre-check function (phase 4c,
            # D-159): the path ends here, like a call that never returns.
            if not self.ctx.check_only:
                raise LowerError("`@compile_error` in a compiled function")
            self.b.terminate(cir.Unreachable(e.span, True))
            self.start_dead_block()
            return cir.Const(None, T.NEVER)
        if not self.ctx.check_only:
            raise LowerError(f"`@{e.name}` outside comptime code")
        if e.name == "compile_error_at":
            # Comptime code lowered for the checkers (phase 4f, D-188): its
            # arguments are used, then the path ends like `@compile_error`.
            for a in e.args:
                self.discard_if_value(self.lower_operand(a), a.span)
            self.b.terminate(cir.Unreachable(e.span, True))
            self.start_dead_block()
            return cir.Const(None, T.NEVER)
        for a in e.args:
            self.discard_if_value(self.lower_operand(a), a.span)
        if _no_value(e.ty):
            return cir.Const(None, T.VOID)
        return self.rvalue_to_temp(cir.Use(cir.Const(None, e.ty)), e.ty, e.span)

    def read_dyn(self, e: hir.HExpr, op: cir.Operand) -> cir.Operand:
        """A value read through an element reference (``_has_dyn_index``) is
        copied into a temporary right away, so the borrow behind it ends
        here (``xs[i] = xs[j]``, D-119); such values are copyable (sema
        rejects moving them out)."""
        if isinstance(op, cir.Const) or not _has_dyn_index(e):
            return op
        return self.to_temp(op, e.span)

    def read_place(self, p: cir.Place) -> cir.Operand:
        """By-value read of a place.  No value of type `never` exists, so
        reading a `never` place (a `never` parameter, `*r` with `r: &never`)
        is unreachable: lowered as a jump to an empty infinite loop, which
        keeps the CFG within the `Unreachable` contract (D-029, D-034) and
        is well defined even if unsafe code fabricated such a value (D-051)."""
        if isinstance(self.fn.place_type(p), T.NeverType):
            spin = self.b.new_block()
            self.goto(spin, None)
            self.b.switch_to(spin)
            self.goto(spin, None)
            self.start_dead_block()
            return cir.Const(None, T.NEVER)
        return self.use_place(p)

    def lower_rvalue_expr(self, e: hir.HExpr) -> cir.Operand:
        pending = Pending()
        rv = self.lower_rvalue(e, pending)
        op = self.rvalue_to_temp(rv, e.ty, e.span)
        self.finish_pending(pending, e.span)
        return op

    def lower_rvalue(self, e: hir.HExpr, pending: Pending) -> cir.Rvalue:
        """Evaluate the operands of ``e`` and return the rvalue computing it;
        the caller emits the consuming Assign, then ``finish_pending``."""
        if isinstance(e, hir.HBinary) and e.op != "land" and e.op != "lor":
            ops = self.lower_args([e.lhs, e.rhs], None, [], False, pending)
            if isinstance(e.lhs.ty, T.TupleType):
                return self.tuple_compare(e.op, ops[0], ops[1], e.lhs.ty, e.span)
            return cir.BinOp(e.op, ops[0], ops[1], e.lhs.ty, op_site(e))
        if isinstance(e, hir.HUnary):
            site: cir.OpSite | None = None
            if e.op == "neg" and isinstance(e.operand.ty, T.IntType):
                site = cir.OpSite(e.span, "-")
            return cir.UnOp(e.op, self.lower_operand(e.operand), e.operand.ty, site)
        if isinstance(e, hir.HCast) and isinstance(e.expr.ty, T.EnumType):
            # A payload-free enum as an integer: its tag (D-067).
            if hir.is_place(e.expr) and not _has_dyn_index(e.expr):
                ep = self.lower_place(e.expr)
            else:
                ep = cir.Place(self.operand_to_temp_local(self.lower_operand(e.expr), e.expr.span))
            tag_ty = T.tag_type_of(e.expr.ty)
            d = self.rvalue_to_temp(cir.Discriminant(ep), tag_ty, e.span)
            return cir.Cast(d, tag_ty, e.ty)
        if isinstance(e, hir.HCast):
            return cir.Cast(self.lower_operand(e.expr), e.expr.ty, e.ty)
        if isinstance(e, hir.HMakeEnum):
            payload: cir.Operand | None = None
            if e.payload is not None:
                payload = self.lower_args([e.payload], None, [], True, pending)[0]
            return cir.MakeEnum(e.ty, e.variant, payload)
        if isinstance(e, hir.HErrorName):
            return cir.MakeEnum(e.ty, self.set_variant(e.ty, e.name), None)
        if isinstance(e, hir.HStructLit):
            ops = self.lower_args(e.fields, None, [], True, pending)
            return cir.MakeStruct(e.struct, tuple(ops), e.union_member)
        if isinstance(e, hir.HTupleLit) or isinstance(e, hir.HArrayLit):
            ops = self.lower_args(e.elems, None, [], True, pending)
            return cir.MakeAggregate(e.ty, tuple(ops))
        if isinstance(e, hir.HArrayRepeat):
            return cir.RepeatArray(e.ty, self.lower_operand(e.base), e.count)
        if isinstance(e, hir.HMakeSlice):
            ptr = self.lower_operand(e.ptr)
            return cir.MakeSlice(e.ty, ptr, cir.Const(e.start, T.USIZE), cir.Const(e.length, T.USIZE))
        if isinstance(e, hir.HRawAddr):
            raw_mut = isinstance(e.ty, T.RawPtrType) and e.ty.mut
            return cir.RawAddr(self.lower_place(e.place, raw_mut), e.ty)
        if isinstance(e, hir.HBitCast):
            return cir.BitCast(self.lower_operand(e.expr), e.expr.ty, e.ty)
        if isinstance(e, hir.HAddrOf) and hir.is_place(e.place):
            return cir.Ref(self.lower_place(e.place, e.mut), e.mut)
        return cir.Use(self.lower_operand(e))

    def tuple_compare(self, op: str, lhs: cir.Operand, rhs: cir.Operand, ty: T.TupleType,
                      span: Span | None) -> cir.Rvalue:
        """``==`` / ``!=`` on tuples: elementwise, combined with `and` (`==`)
        or `or` (`!=`) without short-circuiting (decisions D-059)."""
        if isinstance(lhs, cir.Const) or isinstance(rhs, cir.Const):
            raise LowerError("tuple comparison of a constant")
        combine = "and"
        if op == "ne":
            combine = "or"
        parts: list[cir.Operand] = []
        i = 0
        while i < len(ty.elems):
            et = ty.elems[i]
            a = cir.Copy(lhs.place.field(i, str(i)))
            b = cir.Copy(rhs.place.field(i, str(i)))
            if isinstance(et, T.TupleType):
                rv = self.tuple_compare(op, a, b, et, span)
            else:
                rv = cir.BinOp(op, a, b, et)
            if len(ty.elems) == 1:
                return rv
            parts.append(self.rvalue_to_temp(rv, T.BOOL, span))
            i += 1
        acc = parts[0]
        j = 1
        while j < len(parts) - 1:
            acc = self.rvalue_to_temp(cir.BinOp(combine, acc, parts[j], T.BOOL), T.BOOL, span)
            j += 1
        return cir.BinOp(combine, acc, parts[len(parts) - 1], T.BOOL)

    def is_reborrow_arg(self, e: hir.HExpr, param_ty: T.Type | None) -> bool:
        """D-006: a place holding ``&mut T`` passed for a ``&mut T`` parameter
        (or a variadic slot) is reborrowed instead of moved; so is a place
        holding a mutable view passed for one (phase 4h, D-201)."""
        if not hir.is_place(e):
            return False
        if isinstance(e.ty, T.DynType):
            return e.ty.mut and isinstance(param_ty, T.DynType) and param_ty.mut
        if isinstance(e.ty, T.SliceType):
            # A `[]mut T` place is reborrowed like a `&mut` (phase 5b).
            return e.ty.mut and (param_ty is None or isinstance(param_ty, T.SliceType))
        if not isinstance(e.ty, T.RefType) or not e.ty.mut:
            return False
        if param_ty is None:
            return True
        return isinstance(param_ty, T.RefType) and param_ty.mut

    def lower_args(self, exprs: list[hir.HExpr], param_tys: list[T.Type] | None,
                   after: list[hir.HExpr], uniform: bool, pending: Pending,
                   receiver: bool = False) -> list[cir.Operand]:
        """Evaluate ``exprs`` left to right into operands that stay valid until
        the consuming instruction.  ``param_tys`` is given for call arguments
        (enables D-006 reborrows); ``after`` are expressions evaluated after
        these but before the consumer.  With ``uniform`` every place operand
        is moved/copied into its own temporary (call arguments, struct fields:
        exact spans per operand); otherwise only when a later sibling could
        change the place.  With ``receiver`` the first expression is a
        method receiver borrow: its ``Ref`` is two-phase (D-048)."""
        ops: list[cir.Operand] = []
        n = len(exprs)
        i = 0
        while i < n:
            e = exprs[i]
            later: list[hir.HExpr] = []
            j = i + 1
            while j < n:
                later.append(exprs[j])
                j += 1
            for x in after:
                later.append(x)
            if param_tys is not None:
                pty: T.Type | None = None
                if i < len(param_tys):
                    pty = param_tys[i]
                if self.is_reborrow_arg(e, pty):
                    rmut = True
                    rty = e.ty
                    if isinstance(e.ty, T.SliceType) and isinstance(pty, T.SliceType) and not pty.mut:
                        rmut = False  # a `[]mut T` base read as a `[]T` (phase 5b)
                        rty = pty
                    p = self.lower_place(e, rmut)
                    ops.append(self.ref_into_temp(p.deref(), rmut, rty, e.span, receiver and i == 0 and rmut))
                    i += 1
                    continue
            if isinstance(e, hir.HAddrOf):
                op = self.lower_addr_of(e, later, pending, receiver and i == 0)
            else:
                op = self.lower_operand(e)
            ops.append(self.pend_operand(op, e, later, uniform, pending))
            i += 1
        return ops

    def pend_operand(self, op: cir.Operand, e: hir.HExpr, later: list[hir.HExpr],
                     uniform: bool, pending: Pending) -> cir.Operand:
        if isinstance(op, cir.Const):
            return op
        place = op.place
        ty = self.fn.place_type(place)
        if T.is_linear(ty) and _any_may_exit(later):
            if self.is_stable(place):
                # A linear temporary: hold it in a scoped local so an early
                # exit in a later sibling reports it (L001 at the exit).
                return self.hold_in_scope(op, e.span, pending)
            # A linear user local / param (or a field of one) is moved now,
            # left to right (D-043), into a holder named after it: a later
            # sibling that uses it again is L002, and an early exit in a later
            # sibling reports the pending argument via the holder (D-049).
            loc = self.fn.locals[place.local]
            return self.hold_in_scope(op, e.span, pending, self.place_display(place), loc.span)
        if self.is_stable(place):
            return op
        if uniform or not _all_pure(later):
            return self.to_temp(op, e.span)
        return op

    def lower_addr_of(self, e: hir.HAddrOf, later: list[hir.HExpr], pending: Pending | None,
                      two_phase: bool = False) -> cir.Operand:
        own = pending
        if own is None:
            own = Pending()
        p = self.lower_borrow_target(e.place, later, own, e.mut)
        op = self.ref_into_temp(p, e.mut, e.ty, e.span, two_phase)
        if pending is None:
            self.finish_pending(own, e.span)
        return op

    def lower_field_of_value(self, e: hir.HExpr) -> cir.Operand:
        """``value.field`` / ``value[i]`` where ``value`` is not a place:
        materialize the value into a temporary and project.  If the value is
        linear, the rest of the temporary is consumed right away:
        ``Destructure`` after moving a field out, ``Discard`` (L006) after
        copying one."""
        if not isinstance(e, hir.HField) and not isinstance(e, hir.HIndex):
            raise LowerError("not a field or element expression")
        base_op = self.lower_operand(e.base)
        if isinstance(self.fn.operand_type(base_op), T.NeverType):
            return self.dead_operand(e.ty)
        t = self.operand_to_temp_local(base_op, e.base.span)
        if isinstance(e, hir.HField):
            fplace = cir.Place(t).field(e.index, e.name)
        elif _static_index(e):
            fplace = cir.Place(t).index(self.const_index(e))
        else:
            # A runtime index into an array value (copyable elements, D-119).
            site: cir.BoundsSite | None = None
            if not e.reported:
                site = cir.BoundsSite(e.index.span, _span_text(e.base.span, "the array"))
            idx = self.lower_operand(e.index)
            aty = self.fn.locals[t].ty
            ptr = self.ref_into_temp(cir.Place(t), False, T.RefType(aty, False), e.base.span)
            ref_ty = T.RefType(e.ty, False)
            r = self.new_temp(ref_ty, e.span)
            self.emit(cir.Assign(cir.Place(r), cir.IndexRef(ref_ty, ptr, idx, site), e.span))
            fplace = cir.Place(r).deref()
            fop = self.to_temp(self.use_place(fplace), e.span)
            if T.is_linear(aty):
                self.emit(cir.Discard(cir.Move(cir.Place(t)), e.base.span))
            return fop
        fop = self.use_place(fplace)
        if not T.is_linear(self.fn.locals[t].ty):
            return fop
        result = self.to_temp(fop, e.span)
        if isinstance(fop, cir.Move):
            self.emit(cir.Destructure(cir.Place(t), e.span))
        else:
            self.emit(cir.Discard(cir.Move(cir.Place(t)), e.base.span))
        return result

    def lower_coerce(self, e: hir.HCoerce) -> cir.Operand:
        if e.kind == "never":
            self.lower_operand(e.expr)
            return self.dead_operand(e.ty)
        if e.kind == "mut_to_shared":
            # A shared reborrow `&*r`, so a `&mut` place stays usable.
            if hir.is_place(e.expr):
                p = self.lower_place(e.expr)
            else:
                op = self.lower_operand(e.expr)
                if isinstance(self.fn.operand_type(op), T.NeverType):
                    return self.dead_operand(e.ty)
                p = cir.Place(self.operand_to_temp_local(op, e.expr.span))
            return self.ref_into_temp(p.deref(), False, e.ty, e.span)
        if e.kind == "slice_shared":
            # `[]mut T` -> `[]T` (phase 5b): a shared reborrow `&*s` of a
            # place, so it stays usable; a value is reinterpreted.
            if hir.is_place(e.expr):
                return self.ref_into_temp(self.lower_place(e.expr).deref(), False, e.ty, e.span)
            op = self.lower_operand(e.expr)
            if isinstance(self.fn.operand_type(op), T.NeverType):
                return self.dead_operand(e.ty)
            return self.rvalue_to_temp(cir.Cast(op, e.expr.ty, e.ty), e.ty, e.span)
        if e.kind == "view_shared":
            # `dyn I` -> `dyn &I` (phase 4h, D-200): a shared reborrow `&*w`
            # of a view place, so it stays usable; a value is reinterpreted.
            if hir.is_place(e.expr):
                return self.ref_into_temp(self.lower_place(e.expr).deref(), False, e.ty, e.span)
            op = self.lower_operand(e.expr)
            if isinstance(self.fn.operand_type(op), T.NeverType):
                return self.dead_operand(e.ty)
            return self.rvalue_to_temp(cir.Cast(op, e.expr.ty, e.ty), e.ty, e.span)
        if e.kind == "ptr":
            # Raw pointer weakening (`*mut T -> *T`, `*T -> ?*T`): no code.
            op = self.lower_operand(e.expr)
            if isinstance(self.fn.operand_type(op), T.NeverType):
                return self.dead_operand(e.ty)
            return self.rvalue_to_temp(cir.Cast(op, e.expr.ty, e.ty), e.ty, e.span)
        if e.kind == "range":
            # Between `T` and `Range(T, lo, hi)` (D-120): no code; one that
            # may leave the target's bounds is an obligation (P008).
            op = self.lower_operand(e.expr)
            if isinstance(self.fn.operand_type(op), T.NeverType):
                return self.dead_operand(e.ty)
            site: cir.BoundsSite | None = None
            if e.checked:
                site = cir.BoundsSite(e.expr.span, _span_text(e.expr.span, "the value"))
            return self.rvalue_to_temp(cir.Cast(op, e.expr.ty, e.ty, site), e.ty, e.span)
        if (e.kind == "comptime_int" or e.kind == "comptime_float") and self.ctx.check_only:
            # Only in comptime code (checked when evaluated, D-137).
            op = self.lower_operand(e.expr)
            if isinstance(self.fn.operand_type(op), T.NeverType):
                return self.dead_operand(e.ty)
            return self.rvalue_to_temp(cir.Cast(op, e.expr.ty, e.ty), e.ty, e.span)
        raise LowerError(f"coercion {e.kind!r} is not supported yet")

    # -- calls ------------------------------------------------------------------------

    def callee(self, func: hir.HFunction | hir.HExtern) -> cir.Function | cir.ExternFn:
        if isinstance(func, hir.HFunction):
            if func not in self.ctx.functions:
                if not self.ctx.check_only:
                    raise LowerError(f"call to function {func.name} that is not in the program")
                stub = new_function_builder(func).fn  # its signature is all the checkers need
                self.ctx.functions[func] = stub
                return stub
            return self.ctx.functions[func]
        if func not in self.ctx.externs:
            return self.ctx.add_extern(func)
        return self.ctx.externs[func]

    def is_receiver_borrow(self, func: hir.HFunction | hir.HExtern, args: list[hir.HExpr]) -> bool:
        """D-007/D-048: a call to a method (first parameter named `self`)
        whose receiver argument is a borrow: an auto-borrow / explicit `&x`
        (``HAddrOf``) or a `&mut` place that is reborrowed (D-006), as in
        `self.add(self.get())` inside a `&mut self` method."""
        if not isinstance(func, hir.HFunction):
            return False
        if len(func.params) == 0 or len(args) == 0:
            return False
        if func.params[0].name != "self":
            return False
        if isinstance(args[0], hir.HAddrOf):
            return True
        return self.is_reborrow_arg(args[0], func.params[0].ty)

    def lower_call(self, e: hir.HCall) -> cir.Operand:
        func = e.func
        callee = self.callee(func)
        param_tys: list[T.Type] = []
        if isinstance(func, hir.HFunction):
            for p in func.params:
                param_tys.append(p.ty)
        else:
            for t in func.params:
                param_tys.append(t)
        pending = Pending()
        if (isinstance(callee, cir.Function) and callee.callable_once and len(e.args) > 0
                and hir.is_place(e.args[0])):
            # A linear closure called by name: its place is moved by the
            # Call itself (after the other arguments), so calling it again
            # is reported at the call as L009 (D-092).
            recv_place = self.lower_place(e.args[0])
            rest = self.lower_args(e.args[1:], param_tys[1:], [], True, pending)
            ops = [self.use_place(recv_place)] + rest
        else:
            # Left to right (D-043); a receiver borrow is created first, as a
            # two-phase borrow that the call activates (D-048).
            receiver = self.is_receiver_borrow(func, e.args)
            ops = self.lower_args(e.args, param_tys, [], True, pending, receiver)
        ret = func.ret
        dest: cir.Place | None = None
        if not _no_value(ret):
            dest = cir.Place(self.new_temp(ret, e.span))
        self.emit(cir.Call(dest, callee, ops, e.span, None, self.unsafe_depth > 0))
        self.finish_pending(pending, e.span)
        if isinstance(ret, T.NeverType):
            self.b.terminate(cir.Unreachable(e.span))
            self.start_dead_block()
            return cir.Const(None, T.NEVER)
        if dest is None:
            return cir.Const(None, T.VOID)
        return self.use_place(dest)

    def lower_call_indirect(self, e: hir.HCallIndirect) -> cir.Operand:
        """A call through a `fn` value (D-090): the callee is evaluated
        first (copied into a temporary, so the arguments cannot change it),
        then the arguments left to right."""
        ft = e.callee.ty
        if not isinstance(ft, T.FnType):
            raise LowerError(f"indirect call through a value of type {ft}")
        param_tys: list[T.Type] = [ft]
        for p in ft.params:
            param_tys.append(p)
        pending = Pending()
        exprs: list[hir.HExpr] = [e.callee]
        for a in e.args:
            exprs.append(a)
        ops = self.lower_args(exprs, param_tys, [], True, pending)
        callee_op = ops[0]
        if isinstance(self.fn.operand_type(callee_op), T.NeverType):
            return self.dead_operand(e.ty)
        ret = ft.ret
        dest: cir.Place | None = None
        if not _no_value(ret):
            dest = cir.Place(self.new_temp(ret, e.span))
        self.emit(cir.Call(dest, None, ops[1:], e.span, callee_op, self.unsafe_depth > 0))
        self.finish_pending(pending, e.span)
        if isinstance(ret, T.NeverType):
            self.b.terminate(cir.Unreachable(e.span))
            self.start_dead_block()
            return cir.Const(None, T.NEVER)
        if dest is None:
            return cir.Const(None, T.VOID)
        return self.use_place(dest)

    # -- views (phase 4h, decisions D-202) ---------------------------------------------

    def lower_make_view(self, e: hir.HMakeView) -> cir.Operand:
        """``dyn I(r)``: the reference (a `&mut` place reborrowed, D-006)
        and the address of the table."""
        pending = Pending()
        ops = self.lower_args([e.ref], [e.ref.ty], [], True, pending)
        ref = ops[0]
        if isinstance(self.fn.operand_type(ref), T.NeverType):
            return self.dead_operand(e.ty)
        table: cir.VTable | None = None
        if isinstance(e, hir.HLinearDynView):
            # A view of what a `linear dyn` owns: its own table (phase 5c).
            vop = self.rvalue_to_temp(cir.LinearDynView(ref, None, e.ty), e.ty, e.span)
            self.finish_pending(pending, e.span)
            return vop
        if e.table is not None and e.table.complete:
            table = self.ctx.vtable(e.table)
        elif not self.ctx.check_only and not self.hf.precheck and not self.ctx.errors_reported:
            # Without a table only after the error that stopped making it
            # (a default method's C003 or folded P-code, which do not stop
            # lowering: the checkers run, nothing is compiled; D-044, D-148).
            raise LowerError("a view without a function table in compiled code")
        rv: cir.MakeView = cir.MakeView(ref, table, e.ty)
        if isinstance(e, hir.HMakeLinearDyn):
            rv = cir.MakeLinearDyn(ref, table, e.ty)  # moves the box (phase 5c)
        op = self.rvalue_to_temp(rv, e.ty, e.span)
        self.finish_pending(pending, e.span)
        return op

    def view_value(self, view: hir.HExpr, mut: bool, later: list[hir.HExpr], pending: Pending,
                   two_phase: bool) -> cir.Operand:
        """The view ``view`` as a receiver or upcast operand: a mutable view
        place is reborrowed (mutably for ``mut``, a two-phase receiver
        borrow with ``two_phase``, D-048), a shared view place copied, a
        value used as it is."""
        dt = view.ty
        if hir.is_place(view) and isinstance(dt, T.DynType) and dt.mut:
            p = self.lower_place(view, mut)
            return self.ref_into_temp(p.deref(), mut, T.DynType(dt.iface, mut), view.span, two_phase and mut)
        op = self.lower_operand(view)
        return self.pend_operand(op, view, later, True, pending)

    def lower_call_view(self, e: hir.HCallView) -> cir.Operand:
        """A call through a view (D-202): the view operand first (reborrowed
        as a two-phase receiver), then the arguments, then the ``Call`` with
        the method slot."""
        pending = Pending()
        if e.consumes:
            # A consuming call moves the `linear dyn` (phase 5c, D-237).
            ops0 = self.lower_args([e.view], [e.view.ty], e.args, True, pending)
            recv = ops0[0]
        else:
            recv = self.view_value(e.view, e.mut, e.args, pending, True)
        if isinstance(self.fn.operand_type(recv), T.NeverType):
            return self.dead_operand(e.ty)
        rest = self.lower_args(e.args, list(e.params), [], True, pending)
        ret = e.ty
        dest: cir.Place | None = None
        if not _no_value(ret):
            dest = cir.Place(self.new_temp(ret, e.span))
        slot = cir.ViewSlot(e.iface, e.name, e.slot, tuple(e.params), ret, e.mut, e.consumes)
        ops = [recv] + rest
        self.emit(cir.Call(dest, None, ops, e.span, None, self.unsafe_depth > 0, slot))
        self.finish_pending(pending, e.span)
        if isinstance(ret, T.NeverType):
            self.b.terminate(cir.Unreachable(e.span))
            self.start_dead_block()
            return cir.Const(None, T.NEVER)
        if dest is None:
            return cir.Const(None, T.VOID)
        return self.use_place(dest)

    def lower_view_const(self, e: hir.HViewConst) -> cir.Operand:
        """``v.NAME``: a read of the view's table, no access to what it erases."""
        if hir.is_place(e.view):
            p = self.lower_place(e.view)
        else:
            op = self.lower_operand(e.view)
            if isinstance(self.fn.operand_type(op), T.NeverType):
                return self.dead_operand(e.ty)
            p = cir.Place(self.operand_to_temp_local(op, e.view.span))
        return self.rvalue_to_temp(cir.ViewConst(p, e.index, e.ty, e.name), e.ty, e.span)

    def lower_intrinsic(self, e: hir.HIntrinsicCall) -> cir.Operand:
        """A run-time std intrinsic (phase 5b): its arguments left to right
        (moved like call arguments), then one ``cir.Intrinsic`` into a
        temporary of its result type (a ``void`` one for "mem.leak",
        "mem.copy" and "mem.set")."""
        pending = Pending()
        ops = self.lower_args(e.args, None, [], True, pending)
        for op in ops:
            if isinstance(self.fn.operand_type(op), T.NeverType):
                self.finish_pending(pending, e.span)
                return self.dead_operand(e.ty)
        if e.name == "hint.unreachable":
            # `std.hint.unreachable()` (phase 5.3, D-326): the path ends.
            self.finish_pending(pending, e.span)
            self.b.terminate(cir.Unreachable(e.span, False, True))
            self.start_dead_block()
            return self.dead_operand(e.ty)
        if e.name == "mem.from_raw_parts" or e.name == "mem.from_raw_parts_mut":
            # A slice of a raw pointer and a length: no code of its own.
            out = self.rvalue_to_temp(cir.MakeSlice(e.ty, ops[0], cir.Const(0, T.USIZE), ops[1]), e.ty, e.span)
            self.finish_pending(pending, e.span)
            return out
        out = self.rvalue_to_temp(cir.Intrinsic(e.name, e.ty, tuple(ops), e.type_arg), e.ty, e.span)
        self.finish_pending(pending, e.span)
        if _no_value(e.ty):
            return cir.Const(None, e.ty)
        return out

    def lower_vector(self, e: hir.HVectorOp) -> cir.Operand:
        """A vector operation (spec 3.6; phase 5.3, decisions D-319): its
        operands left to right, then one ``cir.VectorOp``; the operations
        with a ``?V`` / ``bool`` result are explicit control flow around an
        unchecked one (``vector_checked``).  A lane index or shift amount
        written in the source carries its obligation (``site``)."""
        if e.op == "const":
            assert isinstance(e.extra, CT.VVector)
            return cir.Const(tuple(e.extra.lanes), e.ty, e.span)
        pending = Pending()
        ptys: list[T.Type] | None = None
        if e.op == "load" or e.op == "load_unchecked":
            ptys = [e.args[0].ty, T.USIZE]
        elif e.op == "store" or e.op == "store_unchecked":
            ptys = [e.args[0].ty, e.args[1].ty, T.USIZE]
        raw = self.lower_args(e.args, ptys, [], True, pending)
        ops: list[cir.Operand] = []
        i = 0
        while i < len(raw):
            ops.append(self.stabilize(raw[i], e.args[i].span))
            i += 1
        self.finish_pending(pending, e.span)
        for op in ops:
            if isinstance(self.fn.operand_type(op), T.NeverType):
                return self.dead_operand(e.ty)
        site: cir.BoundsSite | cir.OpSite | None = None
        if e.site is not None:
            if e.op == "shl" or e.op == "shr":
                site = cir.OpSite(e.site, "<<" if e.op == "shl" else ">>")
            else:
                site = cir.BoundsSite(e.site, "a vector lane")
        if e.op in VECTOR_CHECKED_OPS:
            return self.vector_checked(e, ops)
        out = self.rvalue_to_temp(cir.VectorOp(e.op, e.ty, tuple(ops), e.extra, site), e.ty, e.span)
        if _no_value(e.ty):
            return cir.Const(None, e.ty)
        return out

    def vector_checked(self, e: hir.HVectorOp, ops: list[cir.Operand]) -> cir.Operand:
        """The vector operations with a ``?V`` (``checked_*``, ``try_from``,
        ``load``, ``get``) or ``bool`` (``store``) result: a test, then the
        unchecked operation only where it is defined (D-319)."""
        sp = e.span
        op = e.op
        if op == "checked_add" or op == "checked_sub" or op == "checked_mul":
            stem = op[len("checked_"):]
            vt = self.fn.operand_type(ops[0])
            ovf = self.rvalue_to_temp(cir.VectorOp("overflows_" + stem, T.BOOL, (ops[0], ops[1])), T.BOOL, sp)

            def wrapped() -> cir.Operand:
                return self.rvalue_to_temp(cir.VectorOp(stem + "_wrap", vt, (ops[0], ops[1])), vt, sp)

            return self.option_result(e.ty, ovf, wrapped, sp)
        if op == "checked_div" or op == "checked_rem":
            vt2 = self.fn.operand_type(ops[0])
            ok = self.rvalue_to_temp(cir.VectorOp("div_ok", T.BOOL, (ops[0], ops[1])), T.BOOL, sp)
            bad = self.rvalue_to_temp(cir.UnOp("not", ok, T.BOOL), T.BOOL, sp)
            name = op[len("checked_"):]

            def quotient() -> cir.Operand:
                return self.rvalue_to_temp(cir.VectorOp(name, vt2, (ops[0], ops[1])), vt2, sp)

            return self.option_result(e.ty, bad, quotient, sp)
        if op == "try_from":
            dst = T.variant_payload(e.ty, T.SOME_VARIANT)
            assert isinstance(dst, T.VectorType)
            ok2 = self.rvalue_to_temp(cir.VectorOp("convert_ok", T.BOOL, (ops[0],), dst.elem), T.BOOL, sp)
            bad2 = self.rvalue_to_temp(cir.UnOp("not", ok2, T.BOOL), T.BOOL, sp)

            def converted() -> cir.Operand:
                return self.rvalue_to_temp(cir.VectorOp("convert", dst, (ops[0],)), dst, sp)

            return self.option_result(e.ty, bad2, converted, sp)
        if op == "get":
            vt3 = self.fn.operand_type(ops[0])
            assert isinstance(vt3, T.VectorType)
            bad3 = self.rvalue_to_temp(cir.BinOp("ge", ops[1], cir.Const(vt3.lanes, T.USIZE), T.USIZE), T.BOOL, sp)
            elem = vt3.elem

            def lane() -> cir.Operand:
                return self.rvalue_to_temp(cir.VectorOp("extract", elem, (ops[0], ops[1])), elem, sp)

            return self.option_result(e.ty, bad3, lane, sp)
        # `V.load(xs, at)` / `v.store(xs, at)`: in bounds iff `N <= len` and
        # `at <= len - N`, a test that cannot overflow (spec 3.6).
        vt4: T.Type = e.ty
        sl = ops[0]
        at = ops[1]
        if op == "store":
            vt4 = self.fn.operand_type(ops[0])
            sl = ops[1]
            at = ops[2]
        assert isinstance(vt4, (T.VectorType, T.EnumType))
        lanes = 0
        if isinstance(vt4, T.VectorType):
            lanes = vt4.lanes
        else:
            pl = T.variant_payload(vt4, T.SOME_VARIANT)
            assert isinstance(pl, T.VectorType)
            lanes = pl.lanes
        sl_local = self.operand_to_temp_local(sl, sp)
        length = cir.Copy(cir.Place(sl_local).field(1, "len"))
        short = self.rvalue_to_temp(cir.BinOp("lt", length, cir.Const(lanes, T.USIZE), T.USIZE), T.BOOL, sp)
        room = self.rvalue_to_temp(cir.BinOp("sub", length, cir.Const(lanes, T.USIZE), T.USIZE), T.USIZE, sp)
        past = self.rvalue_to_temp(cir.BinOp("gt", at, room, T.USIZE), T.BOOL, sp)
        bad4 = self.rvalue_to_temp(cir.BinOp("or", short, past, T.BOOL), T.BOOL, sp)
        slice_op = self.use_place(cir.Place(sl_local))
        if op == "load":
            pv = T.variant_payload(e.ty, T.SOME_VARIANT)
            assert isinstance(pv, T.VectorType)

            def loaded() -> cir.Operand:
                return self.rvalue_to_temp(cir.VectorOp("load_unchecked", pv, (slice_op, at)), pv, sp)

            return self.option_result(e.ty, bad4, loaded, sp)
        result = self.new_temp(T.BOOL, sp)
        ok_bb = self.b.new_block()
        bad_bb = self.b.new_block()
        join = self.b.new_block()
        join.merge_span = sp
        self.b.terminate(cir.Branch(bad4, bad_bb, ok_bb, sp))
        self.b.switch_to(ok_bb)
        self.emit(cir.Assign(cir.Place(self.new_temp(T.VOID, sp)),
                             cir.VectorOp("store_unchecked", T.VOID, (ops[0], slice_op, at)), sp))
        self.emit(cir.Assign(cir.Place(result), cir.Use(cir.Const(1, T.BOOL)), sp))
        self.goto(join, sp)
        self.b.switch_to(bad_bb)
        self.emit(cir.Assign(cir.Place(result), cir.Use(cir.Const(0, T.BOOL)), sp))
        self.goto(join, sp)
        self.b.switch_to(join)
        return cir.Copy(cir.Place(result))

    def lower_upcast(self, e: hir.HUpcast) -> cir.Operand:
        dt = e.view.ty
        mut = isinstance(dt, T.DynType) and dt.mut
        pending = Pending()
        op = self.view_value(e.view, mut, [], pending, False)
        if isinstance(self.fn.operand_type(op), T.NeverType):
            return self.dead_operand(e.ty)
        out = self.rvalue_to_temp(cir.Upcast(op, tuple(e.path), e.ty), e.ty, e.span)
        self.finish_pending(pending, e.span)
        return out

    # -- blocks and statements ----------------------------------------------------------

    def lower_block(self, blk: hir.HBlock) -> cir.Operand:
        self.scopes.append([])
        if blk.is_unsafe:
            self.unsafe_depth += 1
        for s in blk.stmts:
            self.lower_stmt(s)
        if blk.tail is not None:
            value = self.stabilize(self.lower_operand(blk.tail), blk.tail.span)
        elif isinstance(blk.ty, T.VoidType):
            value = cir.Const(None, T.VOID)
        else:
            # No tail and not void: the block diverges (its type is never).
            value = self.dead_operand(blk.ty)
        if blk.is_unsafe:
            self.unsafe_depth -= 1
        self.exit_scopes(len(self.scopes) - 1, blk.end_span)
        self.scopes.pop()
        return value

    def lower_stmt(self, s: hir.HStmt) -> None:
        if isinstance(s, hir.HLet):
            self.lower_let(s)
        elif isinstance(s, hir.HAssign):
            self.lower_assign(s)
        elif isinstance(s, hir.HExprStmt):
            op = self.lower_operand(s.expr)
            self.discard_if_value(op, s.span)
        elif isinstance(s, hir.HDefer):
            # Runs at every later exit of this scope (D-081), lowered as if
            # where it was written (inside the `unsafe` blocks it is in).
            self.scopes[-1].append(ScopeEntry(-1, s, self.unsafe_depth))
        elif isinstance(s, hir.HErrDefer):
            # Runs at every later error exit of this scope (D-290).
            self.scopes[-1].append(ScopeEntry(-1, None, self.unsafe_depth, s))
        else:
            raise LowerError(f"unknown HIR statement {type(s).__name__}")

    def lower_let(self, s: hir.HLet) -> None:
        pat = s.pattern
        if isinstance(pat, hir.HPatBind):
            pending = Pending()
            rv = self.lower_rvalue(s.init, pending)
            self.bind_local(pat.local, rv, s.init.span, pat.span)
            if hir.is_internal_local(pat.local):
                self.name_internal_local(pat.local, rv)
            self.finish_pending(pending, s.init.span)
            return
        if isinstance(pat, hir.HPatWild):
            op = self.lower_operand(s.init)
            self.discard_if_value(op, pat.span)
            return
        if isinstance(pat, hir.HPatStruct) or isinstance(pat, hir.HPatTuple) or isinstance(pat, hir.HPatVariant):
            if hir.is_place(s.init) and not _has_dyn_index(s.init):
                p = self.lower_place(s.init)
            else:
                op = self.lower_operand(s.init)
                if isinstance(self.fn.operand_type(op), T.NeverType):
                    # Dead code: still declare the bindings, from a placeholder.
                    p = cir.Place(self.new_temp(pat.ty, None))
                else:
                    p = cir.Place(self.operand_to_temp_local(op, s.init.span))
            # `let` patterns are irrefutable (sema): no tests.
            self.bind_pattern(pat, p, "value", True)
            return
        raise LowerError(f"pattern {type(pat).__name__} is not supported in `let`")

    # -- patterns --------------------------------------------------------------------

    def bind_to(self, hl: hir.HLocal, rv: cir.Rvalue, span: Span | None) -> None:
        """Initialize the binding ``hl`` (a match-arm binding declared before
        its alternatives, or a fresh local)."""
        if hl in self.pre_bound:
            lid = self.local_map[hl]
            self.emit(cir.StorageLive(lid, span))
            self.emit(cir.Assign(cir.Place(lid), rv, span))
            return
        self.bind_local(hl, rv, span, span)

    def sub_patterns(self, pat: hir.HPattern) -> tuple[list[hir.HPattern], list[str]]:
        subs: list[hir.HPattern] = []
        names: list[str] = []
        if isinstance(pat, hir.HPatStruct):
            i = 0
            while i < len(pat.fields):
                subs.append(pat.fields[i])
                name = ""
                if i < len(pat.struct.fields):
                    name = pat.struct.fields[i].name
                names.append(name)
                i += 1
        elif isinstance(pat, hir.HPatTuple):
            i = 0
            while i < len(pat.elems):
                subs.append(pat.elems[i])
                names.append(str(i))
                i += 1
        else:
            raise LowerError(f"pattern {type(pat).__name__} is not a destructuring pattern")
        return subs, names

    def bind_pattern(self, pat: hir.HPattern, place: cir.Place, mode: str, top: bool = False,
                     access: Span | None = None) -> None:
        """Bind the names of ``pat`` (which matches ``place``) and consume
        what a by-value pattern takes apart (``mode`` "value"); "ref" /
        "mut" bind references and consume nothing (decisions D-069, D-070).
        Struct and tuple patterns move/copy each bound part, then
        ``Destructure`` the place (L006 for a linear part bound to `_`).
        ``access`` (a match scrutinee's span) is the span of the reads and
        moves of ``place`` and its parts, so that a scrutinee consumed
        earlier is one L002 at the scrutinee rather than one per arm."""
        if isinstance(pat, hir.HPatBind):
            if mode == "value":
                rv: cir.Rvalue = cir.Use(self.use_place(place))
            else:
                rv = cir.Ref(place, mode == "mut")
            span = pat.span
            if access is not None:
                span = access
            self.bind_to(pat.local, rv, span)
            return
        ty = self.fn.place_type(place)
        if isinstance(pat, hir.HPatWild):
            if mode == "value" and top and T.is_linear(ty):
                self.emit(cir.Discard(cir.Move(place), pat.span))  # L006 at the `_`
            return
        if isinstance(pat, hir.HPatLit):
            return
        span = pat.span
        if access is not None:
            span = access
        if isinstance(pat, hir.HPatStruct) or isinstance(pat, hir.HPatTuple):
            subs, names = self.sub_patterns(pat)
            wild_spans: dict[int, Span] = {}
            i = 0
            while i < len(subs):
                fp = subs[i]
                if isinstance(fp, hir.HPatWild):
                    # A `_` part is left live: Destructure reports a linear
                    # one (L006) at the `_`.
                    if fp.span is not None:
                        wild_spans[i] = fp.span
                elif not isinstance(fp, hir.HPatLit):
                    self.bind_pattern(fp, place.field(i, names[i]), mode, False, access)
                i += 1
            if mode == "value" and not (T.is_copyable(ty) and _has_variant_proj(place)):
                drain_item = isinstance(pat, hir.HPatTuple) and pat.drain_item
                self.emit(cir.Destructure(place, span, -1, wild_spans, drain_item))
            return
        if isinstance(pat, hir.HPatVariant):
            k = pat.variant
            pt = T.variant_payload(ty, k)
            tracked = not T.is_copyable(ty)
            if pt is None or pat.sub is None:
                if mode == "value" and tracked:
                    self.emit(cir.Destructure(place, span, k))
                return
            pplace = place.variant(k, T.variant_name(ty, k))
            if mode != "value":
                self.bind_pattern(pat.sub, pplace, mode, False, access)
                return
            if T.is_copyable(pt):
                self.bind_pattern(pat.sub, pplace, "value", False, access)
                if tracked:
                    self.emit(cir.Destructure(place, span, k))
                return
            # A non-copyable payload is moved out whole, which consumes the
            # enum (D-070); its sub-pattern then takes the moved value apart.
            sub = pat.sub
            move_span = sub.span
            if access is not None:
                move_span = access
            if isinstance(sub, hir.HPatBind):
                self.bind_to(sub.local, cir.Use(cir.Move(pplace)), move_span)
                return
            t = self.new_temp(pt, sub.span)
            self.emit(cir.Assign(cir.Place(t), cir.Use(cir.Move(pplace)), move_span))
            if isinstance(sub, hir.HPatWild):
                self.emit(cir.Discard(cir.Move(cir.Place(t)), sub.span))  # L006 if linear
                return
            self.bind_pattern(sub, cir.Place(t), "value")
            return
        raise LowerError(f"pattern {type(pat).__name__} is not supported yet")

    def branch_on(self, cond: cir.Operand, fail: cir.BasicBlock, span: Span | None) -> None:
        ok = self.b.new_block()
        self.b.terminate(cir.Branch(cond, ok, fail, span))
        self.b.switch_to(ok)

    def test_pattern(self, pat: hir.HPattern | None, place: cir.Place, fail: cir.BasicBlock,
                     access: Span | None) -> None:
        """Branch to ``fail`` unless the value at ``place`` matches ``pat``
        (tests only read the place; ``access`` as in ``bind_pattern``)."""
        if pat is None or isinstance(pat, hir.HPatWild) or isinstance(pat, hir.HPatBind):
            return
        ty = self.fn.place_type(place)
        span = pat.span
        if access is not None:
            span = access
        if isinstance(pat, hir.HPatLit):
            if isinstance(ty, T.RangeType):
                ty = ty.base  # compare the integer (D-120)
            cond = self.rvalue_to_temp(cir.BinOp("eq", cir.Copy(place), cir.Const(pat.value, ty), ty),
                                       T.BOOL, span)
            self.branch_on(cond, fail, pat.span)
            return
        if isinstance(pat, hir.HPatStruct) or isinstance(pat, hir.HPatTuple):
            subs, names = self.sub_patterns(pat)
            i = 0
            while i < len(subs):
                self.test_pattern(subs[i], place.field(i, names[i]), fail, access)
                i += 1
            return
        if isinstance(pat, hir.HPatVariant):
            k = pat.variant
            if T.variant_count(ty) > 1:
                tag_ty = T.tag_type_of(ty)
                d = self.rvalue_to_temp(cir.Discriminant(place), tag_ty, span)
                cond = self.rvalue_to_temp(cir.BinOp("eq", d, cir.Const(k, tag_ty), tag_ty), T.BOOL, span)
                self.branch_on(cond, fail, pat.span)
            if pat.sub is not None and T.variant_payload(ty, k) is not None:
                self.test_pattern(pat.sub, place.variant(k, T.variant_name(ty, k)), fail, access)
            return
        raise LowerError(f"pattern {type(pat).__name__} is not supported yet")

    def lower_match(self, e: hir.HMatch) -> cir.Operand:
        mode = "value"
        if e.ref_mode != "":
            mode = e.ref_mode
        scrut = e.scrutinee
        if mode != "value" or (hir.is_place(scrut) and not _has_dyn_index(scrut)):
            base = self.lower_place(scrut, mode == "mut")
        else:
            op = self.lower_operand(scrut)
            if isinstance(self.fn.operand_type(op), T.NeverType):
                return self.dead_operand(e.ty)
            base = cir.Place(self.operand_to_temp_local(op, scrut.span))
        if len(e.arms) == 0:
            # No value of the (uninhabited) scrutinee type exists (D-051).
            spin = self.b.new_block()
            self.goto(spin, e.match_span)
            self.b.switch_to(spin)
            self.goto(spin, e.match_span)
            self.start_dead_block()
            return cir.Const(None, T.NEVER)
        result: int | None = None
        if not _no_value(e.ty):
            result = self.new_temp(e.ty, e.span)
        join = self.b.new_block()
        join.merge_span = e.match_span
        n = len(e.arms)
        ai = 0
        while ai < n:
            arm = e.arms[ai]
            body_bb = self.b.new_block()
            body_bb.merge_span = e.match_span
            self.scopes.append([])
            names: list[hir.HLocal] = []
            if len(arm.pats) > 0:
                _pattern_locals(arm.pats[0], names)
            for hl in names:
                self.scopes[-1].append(ScopeEntry(self.declare_local(hl), None))
                self.pre_bound.add(hl)
            pi = 0
            while pi < len(arm.pats):
                pat = arm.pats[pi]
                last = ai == n - 1 and pi == len(arm.pats) - 1
                fail: cir.BasicBlock | None = None
                if not last:
                    fail = self.b.new_block()
                    self.test_pattern(pat, base, fail, scrut.span)
                self.bind_pattern(pat, base, mode, True, scrut.span)
                self.goto(body_bb, pat.span)
                if fail is not None:
                    self.b.switch_to(fail)
                else:
                    self.start_dead_block()  # exhaustive: nothing falls through
                pi += 1
            next_tests = self.b.current
            self.b.switch_to(body_bb)
            v = self.lower_operand(arm.body)
            self.branch_result(v, result, arm.body.span)
            end = arm.body.span
            if isinstance(arm.body, hir.HBlock):
                end = arm.body.end_span
            self.exit_scopes(len(self.scopes) - 1, end)
            self.scopes.pop()
            for hl in names:
                self.pre_bound.discard(hl)
            self.goto(join, end)
            self.b.switch_to(next_tests)
            ai += 1
        self.b.switch_to(join)
        return self.result_operand(e.ty, result)

    # -- inferred error sets (phase 3c, decisions D-124) -------------------------------

    def set_variant(self, ty: T.Type, name: str) -> int:
        """The index of variant ``name`` of the (resolved) error set ``ty``."""
        if not isinstance(ty, T.EnumType):
            raise LowerError(f"`{ty}` is not an enum")
        k = ty.variant_index(name)
        if k is None:
            if self.ctx.check_only:
                return 0  # a set not resolved yet: the checkers do not look at the index
            raise LowerError(f"the error set `{ty.name}` has no variant `{name}`")
        return k

    def widen_match(self, e: hir.HErrWiden) -> hir.HMatch:
        """``HErrWiden`` as the ``match`` it means: each variant of the
        source error type becomes the variant of the same name of the
        inferred set, its payload moved over (``Result(T, E)`` sources:
        ``Ok(v) => Ok(v), Err(x) => Err(widen(x))``).  An empty source has
        no arms: it holds no value, like ``match e {}`` (D-051)."""
        span = e.span
        src = e.expr.ty
        dst = e.ty
        if not isinstance(src, T.EnumType) or not isinstance(dst, T.EnumType):
            raise LowerError("error widening of a non-enum")
        arms: list[hir.HMatchArm] = []
        if T.is_result(dst):
            ok_t = dst.args[0]
            err_src = src.args[1]
            err_dst = dst.args[1]
            ok_local = hir.HLocal("$ok", ok_t, False, span)
            err_local = hir.HLocal("$err", err_src, False, span)
            ok_pat = hir.HPatVariant(span, src, T.OK_VARIANT, hir.HPatBind(span, ok_t, ok_local))
            ok_body = hir.HMakeEnum(dst, span, T.OK_VARIANT, hir.HLocalRef(ok_t, span, ok_local))
            err_pat = hir.HPatVariant(span, src, T.ERR_VARIANT, hir.HPatBind(span, err_src, err_local))
            widened = hir.HErrWiden(err_dst, span, hir.HLocalRef(err_src, span, err_local))
            err_body = hir.HMakeEnum(dst, span, T.ERR_VARIANT, widened)
            arms.append(hir.HMatchArm([ok_pat], ok_body, span))
            arms.append(hir.HMatchArm([err_pat], err_body, span))
            return hir.HMatch(dst, span, e.expr, arms, span, "")
        k = 0
        while k < len(src.variants):
            v = src.variants[k]
            j = self.set_variant(dst, v.name)
            if v.payload is None:
                pat = hir.HPatVariant(span, src, k, None)
                body: hir.HExpr = hir.HMakeEnum(dst, span, j, None)
            else:
                p = hir.HLocal("$payload", v.payload, False, span)
                pat = hir.HPatVariant(span, src, k, hir.HPatBind(span, v.payload, p))
                body = hir.HMakeEnum(dst, span, j, hir.HLocalRef(v.payload, span, p))
            arms.append(hir.HMatchArm([pat], body, span))
            k += 1
        return hir.HMatch(dst, span, e.expr, arms, span, "")

    # -- no-panic helpers (decisions D-072) --------------------------------------------

    def lower_index_get(self, e: hir.HIndexGet) -> cir.Operand:
        """``xs.get(i)``: ``if i < len { Some(&xs[i]) } else { None }``."""
        pending = Pending()
        ops = self.lower_args([e.base, e.index], self.slice_base_tys(e.base, e.ty, 1), [], False, pending)
        base = self.stabilize(ops[0], e.base.span)
        idx = self.stabilize(ops[1], e.index.span)
        self.finish_pending(pending, e.span)
        bty = self.fn.operand_type(base)
        if isinstance(bty, T.RefType) and isinstance(bty.pointee, T.ArrayType):
            length: cir.Operand = cir.Const(bty.pointee.length, T.USIZE)
        elif isinstance(bty, T.SliceType) and not isinstance(base, cir.Const):
            length = cir.Copy(base.place.field(1, "len"))
        else:
            raise LowerError(f"`get` on {bty}")
        ref_ty = T.variant_payload(e.ty, T.SOME_VARIANT)
        if ref_ty is None:
            raise LowerError(f"`get` result type {e.ty}")
        cond = self.rvalue_to_temp(cir.BinOp("lt", idx, length, T.USIZE), T.BOOL, e.span)
        result = self.new_temp(e.ty, e.span)
        some_bb = self.b.new_block()
        none_bb = self.b.new_block()
        join = self.b.new_block()
        join.merge_span = e.span
        self.b.terminate(cir.Branch(cond, some_bb, none_bb, e.span))
        self.b.switch_to(some_bb)
        r = self.rvalue_to_temp(cir.IndexRef(ref_ty, base, idx), ref_ty, e.span)
        self.emit(cir.Assign(cir.Place(result), cir.MakeEnum(e.ty, T.SOME_VARIANT, r), e.span))
        self.goto(join, e.span)
        self.b.switch_to(none_bb)
        self.emit(cir.Assign(cir.Place(result), cir.MakeEnum(e.ty, T.NONE_VARIANT, None), e.span))
        self.goto(join, e.span)
        self.b.switch_to(join)
        return cir.Copy(cir.Place(result))

    def lower_slice_get(self, e: hir.HSliceGet) -> cir.Operand:
        """``xs.slice(a, b)``: ``if a > b or b > len { None } else {
        Some(xs[a..b]) }`` (the slice holds the loans of ``xs``)."""
        pending = Pending()
        ops = self.lower_args([e.base, e.lo, e.hi], self.slice_base_tys(e.base, e.ty, 2), [], False, pending)
        base = self.stabilize(ops[0], e.base.span)
        lo = self.stabilize(ops[1], e.lo.span)
        hi = self.stabilize(ops[2], e.hi.span)
        self.finish_pending(pending, e.span)
        bty = self.fn.operand_type(base)
        ptr: cir.Operand = base
        if isinstance(bty, T.RefType) and isinstance(bty.pointee, T.ArrayType):
            length: cir.Operand = cir.Const(bty.pointee.length, T.USIZE)
        elif isinstance(bty, T.SliceType) and not isinstance(base, cir.Const):
            length = cir.Copy(base.place.field(1, "len"))
            ptr = cir.Copy(base.place.field(0, "ptr"))
        else:
            raise LowerError(f"`slice` on {bty}")
        sty = T.variant_payload(e.ty, T.SOME_VARIANT)
        if sty is None:
            raise LowerError(f"`slice` result type {e.ty}")
        c1 = self.rvalue_to_temp(cir.BinOp("gt", lo, hi, T.USIZE), T.BOOL, e.span)
        c2 = self.rvalue_to_temp(cir.BinOp("gt", hi, length, T.USIZE), T.BOOL, e.span)
        bad = self.rvalue_to_temp(cir.BinOp("or", c1, c2, T.BOOL), T.BOOL, e.span)

        def sub_slice() -> cir.Operand:
            n = self.rvalue_to_temp(cir.BinOp("sub_wrap", hi, lo, T.USIZE), T.USIZE, e.span)
            return self.rvalue_to_temp(cir.MakeSlice(sty, ptr, lo, n), sty, e.span)

        return self.option_result(e.ty, bad, sub_slice, e.span)

    def reborrowed_slice(self, p: cir.Place) -> cir.Place:
        """The slice a `[]mut` base temp reborrows (``%t = borrow_mut
        (*%s)``, just emitted in this block), else ``p``: its ``len`` is the
        one the bounds of ``s[a..b]`` mention, so P005 sees the same length
        as for a ``[]T`` base (phase 5b review)."""
        if len(p.proj) != 0:
            return p
        insts = self.b.current.insts
        i = len(insts) - 1
        while i >= 0:
            inst = insts[i]
            if isinstance(inst, cir.Assign) and inst.dest.local == p.local:
                rv = inst.value
                if len(inst.dest.proj) == 0 and isinstance(rv, cir.Ref) and len(rv.place.proj) > 0 \
                        and isinstance(rv.place.proj[-1], cir.ProjDeref):
                    src = cir.Place(rv.place.local, rv.place.proj[:-1])
                    if isinstance(self.fn.place_type(src), T.SliceType):
                        return src
                return p
            i -= 1
        return p

    def lower_subslice(self, e: hir.HSubslice) -> cir.Operand:
        """``xs[a..b]`` with bounds to prove (decisions D-119): the base (a
        borrow of the array, or the slice), then the bounds, left to right;
        ``len = b -% a`` and a ``MakeSlice`` carrying the obligation ``a <=
        b <= len(xs)`` (P005) and its ``end`` ``b``.  The length is a
        wrapping subtraction: it is computed before the obligation that makes
        it exact, so the range analysis must not assume that it does not
        wrap -- that assumption (``b - len == a``) would prove ``a <= b``."""
        pending = Pending()
        exprs: list[hir.HExpr] = [e.base]
        if e.lo is not None:
            exprs.append(e.lo)
        if e.hi is not None:
            exprs.append(e.hi)
        ops = self.lower_args(exprs, self.slice_base_tys(e.base, e.ty, len(exprs) - 1), [], False, pending)
        for op in ops:
            if isinstance(self.fn.operand_type(op), T.NeverType):
                self.finish_pending(pending, e.span)
                return self.dead_operand(e.ty)
        base = ops[0]
        k = 1
        lo: cir.Operand = cir.Const(0, T.USIZE)
        if e.lo is not None:
            lo = ops[k]
            k += 1
        bty = self.fn.operand_type(base)
        if isinstance(bty, T.RefType) and isinstance(bty.pointee, T.ArrayType):
            length: cir.Operand = cir.Const(bty.pointee.length, T.USIZE)
        elif isinstance(bty, T.SliceType) and not isinstance(base, cir.Const):
            length = cir.Copy(self.reborrowed_slice(base.place).field(1, "len"))
        else:
            raise LowerError(f"slicing {bty}")
        end = length
        if e.hi is not None:
            end = ops[k]
        n = end
        if not (isinstance(lo, cir.Const) and lo.value == 0):
            n = self.rvalue_to_temp(cir.BinOp("sub_wrap", end, lo, T.USIZE), T.USIZE, e.span)
        lo_span: Span | None = None
        if e.lo is not None:
            lo_span = e.lo.span
        hi_span: Span | None = None
        if e.hi is not None:
            hi_span = e.hi.span
        what = "the array"
        if isinstance(bty, T.SliceType):
            what = "the slice"
        text_span = e.base.span
        if isinstance(e.base, hir.HAddrOf):
            text_span = e.base.place.span
        site = cir.BoundsSite(e.span, _span_text(text_span, what), lo_span, hi_span)
        op = self.rvalue_to_temp(cir.MakeSlice(e.ty, base, lo, n, end, site), e.ty, e.span)
        self.finish_pending(pending, e.span)
        return op

    def option_result(self, ty: T.Type, cond_none: cir.Operand, some_value, span: Span | None) -> cir.Operand:
        """``if cond_none { None } else { Some(some_value()) }`` into a new
        temporary of the option type ``ty``; ``some_value`` emits the payload
        computation in the `Some` branch and returns its operand."""
        result = self.new_temp(ty, span)
        some_bb = self.b.new_block()
        none_bb = self.b.new_block()
        join = self.b.new_block()
        join.merge_span = span
        self.b.terminate(cir.Branch(cond_none, none_bb, some_bb, span))
        self.b.switch_to(some_bb)
        v = some_value()
        self.emit(cir.Assign(cir.Place(result), cir.MakeEnum(ty, T.SOME_VARIANT, v), span))
        self.goto(join, span)
        self.b.switch_to(none_bb)
        self.emit(cir.Assign(cir.Place(result), cir.MakeEnum(ty, T.NONE_VARIANT, None), span))
        self.goto(join, span)
        self.b.switch_to(join)
        return cir.Copy(cir.Place(result))

    def lower_int_convert(self, e: hir.HIntConvert) -> cir.Operand:
        x = self.stabilize(self.lower_operand(e.expr), e.expr.span)
        if isinstance(self.fn.operand_type(x), T.NeverType):
            return self.dead_operand(e.ty)
        src = _int_type(e.expr.ty)
        if e.kind == "truncate":
            # Wraps modulo 2^bits (CIR `Cast` between integers truncates or
            # extends by the source's signedness, which is that wrap).
            return self.rvalue_to_temp(cir.Cast(x, src, e.ty), e.ty, e.span)
        payload = T.variant_payload(e.ty, T.SOME_VARIANT)
        if payload is None:
            raise LowerError(f"`try_from` result type {e.ty}")
        dst = _int_type(payload)
        lo = dst.min
        if src.min > lo:
            lo = src.min
        hi = dst.max
        if src.max < hi:
            hi = src.max
        checks: list[cir.Operand] = []
        if lo > src.min:
            checks.append(self.rvalue_to_temp(cir.BinOp("lt", x, cir.Const(lo, src), src), T.BOOL, e.span))
        if hi < src.max:
            checks.append(self.rvalue_to_temp(cir.BinOp("gt", x, cir.Const(hi, src), src), T.BOOL, e.span))
        if len(checks) == 0:
            # Every value fits: always `Some`.
            v = self.rvalue_to_temp(cir.Cast(x, src, dst), dst, e.span)
            return self.rvalue_to_temp(cir.MakeEnum(e.ty, T.SOME_VARIANT, v), e.ty, e.span)
        bad = checks[0]
        if len(checks) == 2:
            bad = self.rvalue_to_temp(cir.BinOp("or", checks[0], checks[1], T.BOOL), T.BOOL, e.span)

        def payload_value() -> cir.Operand:
            return self.rvalue_to_temp(cir.Cast(x, src, dst), dst, e.span)

        return self.option_result(e.ty, bad, payload_value, e.span)

    def lower_num_convert(self, e: hir.HNumConvert) -> cir.Operand:
        """``U.try_from(x)`` / ``F.round_from(x)`` over floats (phase 5g,
        decisions D-269).  ``round_from`` is a CIR ``Cast`` (``sitofp`` /
        ``uitofp`` / ``fptrunc`` / ``fpext``).  ``try_from`` is explicit
        control flow: the range tests come first (they fail for NaN), the
        ``fptosi`` / ``fptoui`` only in the branch where the value is in
        range, so LLVM never sees a poison conversion; the value is exact
        if converting back gives the original."""
        x = self.stabilize(self.lower_operand(e.expr), e.expr.span)
        if isinstance(self.fn.operand_type(x), T.NeverType):
            return self.dead_operand(e.ty)
        src = self.fn.operand_type(x)
        sp = e.span
        if isinstance(src, T.RangeType):
            src = src.base
        if e.kind == "round_from":
            assert isinstance(e.ty, T.FloatType)
            if src == e.ty:
                return x
            return self.rvalue_to_temp(cir.Cast(x, src, e.ty), e.ty, sp)
        payload = T.variant_payload(e.ty, T.SOME_VARIANT)
        if payload is None:
            raise LowerError(f"`try_from` result type {e.ty}")
        dst = payload
        if isinstance(src, T.FloatType) and isinstance(dst, T.FloatType):
            if dst.bits >= src.bits:
                v = self.rvalue_to_temp(cir.Cast(x, src, dst), dst, sp) if dst != src else x
                return self.rvalue_to_temp(cir.MakeEnum(e.ty, T.SOME_VARIANT, v), e.ty, sp)
            g = self.rvalue_to_temp(cir.Cast(x, src, dst), dst, sp)
            back = self.rvalue_to_temp(cir.Cast(g, dst, src), src, sp)
            same = self.rvalue_to_temp(cir.BinOp("eq", back, x, src), T.BOOL, sp)
            nan = self.rvalue_to_temp(cir.BinOp("ne", x, x, src), T.BOOL, sp)
            ok = self.rvalue_to_temp(cir.BinOp("or", same, nan, T.BOOL), T.BOOL, sp)
            bad = self.rvalue_to_temp(cir.UnOp("not", ok, T.BOOL), T.BOOL, sp)
            return self.option_result(e.ty, bad, lambda: g, sp)
        if isinstance(src, T.FloatType):
            assert isinstance(dst, T.IntType)
            lo_c = cir.Const(float(dst.min), src)
            hi_c = cir.Const(_float_bound(2 ** dst.bits if not dst.signed else 2 ** (dst.bits - 1), src), src)
            ge = self.rvalue_to_temp(cir.BinOp("ge", x, lo_c, src), T.BOOL, sp)
            lt = self.rvalue_to_temp(cir.BinOp("lt", x, hi_c, src), T.BOOL, sp)
            in_range = self.rvalue_to_temp(cir.BinOp("and", ge, lt, T.BOOL), T.BOOL, sp)
            result = self.new_temp(e.ty, sp)
            range_bb = self.b.new_block()
            some_bb = self.b.new_block()
            none_bb = self.b.new_block()
            join = self.b.new_block()
            join.merge_span = sp
            self.b.terminate(cir.Branch(in_range, range_bb, none_bb, sp))
            self.b.switch_to(range_bb)
            i = self.rvalue_to_temp(cir.Cast(x, src, dst), dst, sp)
            back = self.rvalue_to_temp(cir.Cast(i, dst, src), src, sp)
            same = self.rvalue_to_temp(cir.BinOp("eq", back, x, src), T.BOOL, sp)
            self.b.terminate(cir.Branch(same, some_bb, none_bb, sp))
            self.b.switch_to(some_bb)
            self.emit(cir.Assign(cir.Place(result), cir.MakeEnum(e.ty, T.SOME_VARIANT, i), sp))
            self.goto(join, sp)
            self.b.switch_to(none_bb)
            self.emit(cir.Assign(cir.Place(result), cir.MakeEnum(e.ty, T.NONE_VARIANT, None), sp))
            self.goto(join, sp)
            self.b.switch_to(join)
            return cir.Copy(cir.Place(result))
        # An integer into a float: exact unless the rounded value differs.
        sint = T.int_base(src)
        assert sint is not None and isinstance(dst, T.FloatType)
        mant = 24 if dst.bits == 32 else 53
        f = self.rvalue_to_temp(cir.Cast(x, src, dst), dst, sp)
        if sint.bits <= mant:
            return self.rvalue_to_temp(cir.MakeEnum(e.ty, T.SOME_VARIANT, f), e.ty, sp)
        top = 2 ** sint.bits if not sint.signed else 2 ** (sint.bits - 1)
        hi_c = cir.Const(_float_bound(top, dst), dst)
        in_range = self.rvalue_to_temp(cir.BinOp("lt", f, hi_c, dst), T.BOOL, sp)
        result = self.new_temp(e.ty, sp)
        range_bb = self.b.new_block()
        some_bb = self.b.new_block()
        none_bb = self.b.new_block()
        join = self.b.new_block()
        join.merge_span = sp
        self.b.terminate(cir.Branch(in_range, range_bb, none_bb, sp))
        self.b.switch_to(range_bb)
        back = self.rvalue_to_temp(cir.Cast(f, dst, src), src, sp)
        same = self.rvalue_to_temp(cir.BinOp("eq", back, x, src), T.BOOL, sp)
        self.b.terminate(cir.Branch(same, some_bb, none_bb, sp))
        self.b.switch_to(some_bb)
        self.emit(cir.Assign(cir.Place(result), cir.MakeEnum(e.ty, T.SOME_VARIANT, f), sp))
        self.goto(join, sp)
        self.b.switch_to(none_bb)
        self.emit(cir.Assign(cir.Place(result), cir.MakeEnum(e.ty, T.NONE_VARIANT, None), sp))
        self.goto(join, sp)
        self.b.switch_to(join)
        return cir.Copy(cir.Place(result))

    def lower_checked(self, e: hir.HCheckedArith) -> cir.Operand:
        pending = Pending()
        ops = self.lower_args([e.lhs, e.rhs], None, [], False, pending)
        a = self.stabilize(ops[0], e.lhs.span)
        b = self.stabilize(ops[1], e.rhs.span)
        self.finish_pending(pending, e.span)
        if isinstance(self.fn.operand_type(a), T.NeverType) or isinstance(self.fn.operand_type(b), T.NeverType):
            return self.dead_operand(e.ty)
        ty = _int_type(e.lhs.ty)
        if e.op == "add" or e.op == "sub" or e.op == "mul":
            pair_ty = T.TupleType((ty, T.BOOL))
            pair = self.new_temp(pair_ty, e.span)
            self.emit(cir.Assign(cir.Place(pair), cir.OverflowOp(e.op, a, b, ty), e.span))

            def wrapped() -> cir.Operand:
                return cir.Copy(cir.Place(pair).field(0, "0"))

            return self.option_result(e.ty, cir.Copy(cir.Place(pair).field(1, "1")), wrapped, e.span)
        if e.op != "div" and e.op != "rem":
            raise LowerError(f"checked operation {e.op}")
        bad = self.rvalue_to_temp(cir.BinOp("eq", b, cir.Const(0, ty), ty), T.BOOL, e.span)
        if ty.signed:
            am = self.rvalue_to_temp(cir.BinOp("eq", a, cir.Const(ty.min, ty), ty), T.BOOL, e.span)
            bm = self.rvalue_to_temp(cir.BinOp("eq", b, cir.Const(-1, ty), ty), T.BOOL, e.span)
            ov = self.rvalue_to_temp(cir.BinOp("and", am, bm, T.BOOL), T.BOOL, e.span)
            bad = self.rvalue_to_temp(cir.BinOp("or", bad, ov, T.BOOL), T.BOOL, e.span)
        op = e.op

        def quotient() -> cir.Operand:
            # Divisor nonzero and not MIN / -1 here (D-072).
            return self.rvalue_to_temp(cir.BinOp(op, a, b, ty), ty, e.span)

        return self.option_result(e.ty, bad, quotient, e.span)

    def lower_int_op(self, e: hir.HIntOp) -> cir.Operand:
        """``HIntOp`` (decisions D-116) as explicit control flow, so the range
        analysis sees every value it can take: ``saturating_*`` is an
        ``OverflowOp`` whose overflow edge stores the bound the exact result
        passed; ``shl_wrapping`` / ``shr_wrapping`` mask the amount with ``bits
        - 1`` first; ``min`` / ``max`` / ``clamp`` select with comparisons.
        The operations made here carry no obligation (no ``OpSite``): each is
        safe by construction."""
        pending = Pending()
        ops = self.lower_args(e.args, None, [], False, pending)
        vals: list[cir.Operand] = []
        i = 0
        while i < len(ops):
            vals.append(self.stabilize(ops[i], e.args[i].span))
            i += 1
        self.finish_pending(pending, e.span)
        for v in vals:
            if isinstance(self.fn.operand_type(v), T.NeverType):
                return self.dead_operand(e.ty)
        ty = _int_type(e.ty)
        sp = e.span
        op = e.op
        if op == "shl_wrapping" or op == "shr_wrapping":
            amount_ty = _int_type(self.fn.operand_type(vals[1]))
            mask = self.rvalue_to_temp(cir.BinOp("and", vals[1], cir.Const(ty.bits - 1, amount_ty), amount_ty),
                                       amount_ty, sp)
            name = "shl"
            if op == "shr_wrapping":
                name = "shr"
            return self.rvalue_to_temp(cir.BinOp(name, vals[0], mask, ty), ty, sp)
        if op == "min" or op == "max":
            cmp = "le"
            if op == "max":
                cmp = "ge"
            return self.select_by(cmp, vals[0], vals[1], ty, sp)
        if op == "clamp":
            low = self.select_by("ge", vals[0], vals[1], ty, sp)
            return self.select_by("le", low, vals[2], ty, sp)
        if op != "saturating_add" and op != "saturating_sub" and op != "saturating_mul":
            raise LowerError(f"integer operation {op}")
        kind = op[len("saturating_"):]
        pair_ty = T.TupleType((ty, T.BOOL))
        pair = self.new_temp(pair_ty, sp)
        self.emit(cir.Assign(cir.Place(pair), cir.OverflowOp(kind, vals[0], vals[1], ty), sp))
        result = self.new_temp(ty, sp)
        ok_bb = self.b.new_block()
        over_bb = self.b.new_block()
        join = self.b.new_block()
        join.merge_span = sp
        self.b.terminate(cir.Branch(cir.Copy(cir.Place(pair).field(1, "1")), over_bb, ok_bb, sp))
        self.b.switch_to(ok_bb)
        self.emit(cir.Assign(cir.Place(result), cir.Use(cir.Copy(cir.Place(pair).field(0, "0"))), sp))
        self.goto(join, sp)
        self.b.switch_to(over_bb)
        if not ty.signed:
            bound = ty.max
            if kind == "sub":
                bound = ty.min
            self.emit(cir.Assign(cir.Place(result), cir.Use(cir.Const(bound, ty)), sp))
            self.goto(join, sp)
        else:
            # The exact result left the range downwards iff: `a + b` with b
            # < 0, `a - b` with b > 0 (so: not b < 0, as b != 0 here), `a * b`
            # with exactly one negative operand.
            below = self.rvalue_to_temp(cir.BinOp("lt", vals[1], cir.Const(0, ty), ty), T.BOOL, sp)
            if kind == "mul":
                aneg = self.rvalue_to_temp(cir.BinOp("lt", vals[0], cir.Const(0, ty), ty), T.BOOL, sp)
                below = self.rvalue_to_temp(cir.BinOp("xor", aneg, below, T.BOOL), T.BOOL, sp)
            min_bb = self.b.new_block()
            max_bb = self.b.new_block()
            if kind == "sub":
                self.b.terminate(cir.Branch(below, max_bb, min_bb, sp))
            else:
                self.b.terminate(cir.Branch(below, min_bb, max_bb, sp))
            self.b.switch_to(min_bb)
            self.emit(cir.Assign(cir.Place(result), cir.Use(cir.Const(ty.min, ty)), sp))
            self.goto(join, sp)
            self.b.switch_to(max_bb)
            self.emit(cir.Assign(cir.Place(result), cir.Use(cir.Const(ty.max, ty)), sp))
            self.goto(join, sp)
        self.b.switch_to(join)
        return cir.Copy(cir.Place(result))

    def select_by(self, cmp: str, a: cir.Operand, b: cir.Operand, ty: T.IntType, span: Span | None) -> cir.Operand:
        """``if a <cmp> b { a } else { b }`` into a new temporary."""
        cond = self.rvalue_to_temp(cir.BinOp(cmp, a, b, ty), T.BOOL, span)
        result = self.new_temp(ty, span)
        then_bb = self.b.new_block()
        else_bb = self.b.new_block()
        join = self.b.new_block()
        join.merge_span = span
        self.b.terminate(cir.Branch(cond, then_bb, else_bb, span))
        self.b.switch_to(then_bb)
        self.emit(cir.Assign(cir.Place(result), cir.Use(a), span))
        self.goto(join, span)
        self.b.switch_to(else_bb)
        self.emit(cir.Assign(cir.Place(result), cir.Use(b), span))
        self.goto(join, span)
        self.b.switch_to(join)
        return cir.Copy(cir.Place(result))

    def lower_assign(self, s: hir.HAssign) -> None:
        # The value is evaluated before the place (left-hand side last).
        value = s.value
        if s.compound and isinstance(value, hir.HBinary) and value.op != "land" and value.op != "lor":
            # `place op= v` (D-050): evaluate `v` first, then read the place,
            # combine and write it back with nothing in between, so the read
            # and the write name the same place even if `v` re-points a
            # reference the place goes through.
            cpending = Pending()
            rhs = self.lower_args([value.rhs], None, [], False, cpending)[0]
            lhs = self.lower_operand(value.lhs)
            p = self.lower_place(s.place, True)
            self.emit(cir.Assign(p, cir.BinOp(value.op, lhs, rhs, value.lhs.ty, op_site(value)), s.span))
            self.finish_pending(cpending, s.span)
            return
        pending = Pending()
        if _is_pure(s.place):
            rv = self.lower_rvalue(s.value, pending)
        else:
            ops = self.lower_args([s.value], None, [s.place], False, pending)
            rv = cir.Use(ops[0])
        p = self.lower_place(s.place, True)
        self.emit(cir.Assign(p, rv, s.span, False, s.raw_owned))  # `p.write(x)` (D-150)
        self.finish_pending(pending, s.span)

    # -- control flow ------------------------------------------------------------------------

    def branch_result(self, value: cir.Operand, result: int | None, span: Span | None) -> None:
        """Store a branch's value into the construct's result temporary."""
        if isinstance(self.fn.operand_type(value), T.NeverType):
            return  # the branch diverged; we are in dead code
        if result is not None:
            self.emit(cir.Assign(cir.Place(result), cir.Use(value), span))
        else:
            self.discard_if_value(value, span)

    def result_operand(self, ty: T.Type, result: int | None) -> cir.Operand:
        if result is not None:
            return self.use_place(cir.Place(result))
        if isinstance(ty, T.NeverType):
            return cir.Const(None, T.NEVER)
        return cir.Const(None, T.VOID)

    def lower_if(self, e: hir.HIf) -> cir.Operand:
        if e.dead_then:
            # `if arch.cpu_has(<another architecture's feature>)`: the
            # constant `false`, so only the `else` side exists (D-325).
            if e.else_ is None:
                return cir.Const(None, T.VOID)
            return self.lower_operand(e.else_)
        cond = self.lower_operand(e.cond)
        result: int | None = None
        if not _no_value(e.ty):
            result = self.new_temp(e.ty, e.span)
        then_bb = self.b.new_block()
        else_bb: cir.BasicBlock | None = None
        if e.else_ is not None:
            else_bb = self.b.new_block()
        join = self.b.new_block()
        join.merge_span = e.if_span
        self.b.terminate(cir.Branch(cond, then_bb, else_bb if else_bb is not None else join, e.if_span))
        self.b.switch_to(then_bb)
        v = self.lower_block(e.then)
        self.branch_result(v, result, e.then.span)
        self.goto(join, e.then.end_span)
        if e.else_ is not None and else_bb is not None:
            self.b.switch_to(else_bb)
            v2 = self.lower_operand(e.else_)
            self.branch_result(v2, result, e.else_.span)
            self.goto(join, e.else_.span)
        self.b.switch_to(join)
        return self.result_operand(e.ty, result)

    def lower_short_circuit(self, e: hir.HBinary) -> cir.Operand:
        op_span = e.op_span if e.op_span is not None else e.span
        lhs = self.lower_operand(e.lhs)
        result = self.new_temp(T.BOOL, e.span)
        rhs_bb = self.b.new_block()
        short_bb = self.b.new_block()
        join = self.b.new_block()
        join.merge_span = op_span
        if e.op == "land":
            self.b.terminate(cir.Branch(lhs, rhs_bb, short_bb, op_span))
        else:
            self.b.terminate(cir.Branch(lhs, short_bb, rhs_bb, op_span))
        self.b.switch_to(rhs_bb)
        rhs = self.lower_operand(e.rhs)
        self.branch_result(rhs, result, e.rhs.span)
        self.goto(join, op_span)
        self.b.switch_to(short_bb)
        short_value = 0
        if e.op == "lor":
            short_value = 1
        self.emit(cir.Assign(cir.Place(result), cir.Use(cir.Const(short_value, T.BOOL)), op_span))
        self.goto(join, op_span)
        self.b.switch_to(join)
        return cir.Copy(cir.Place(result))

    def lower_loop(self, e: hir.HLoop) -> cir.Operand:
        result: int | None = None
        if not _no_value(e.ty):
            result = self.new_temp(e.ty, e.span)
        header = self.b.new_block()
        header.loop_span = e.kw_span
        exit_block = self.b.new_block()
        exit_block.merge_span = e.kw_span
        self.goto(header, e.kw_span)
        self.b.switch_to(header)
        self.loops.append(LoopContext(e, header, exit_block, result, len(self.scopes)))
        v = self.lower_block(e.body)
        self.discard_if_value(v, e.body.end_span)
        self.goto(header, e.body.end_span)
        self.loops.pop()
        self.b.switch_to(exit_block)
        return self.result_operand(e.ty, result)

    def lower_while(self, e: hir.HWhile) -> cir.Operand:
        header = self.b.new_block()
        header.loop_span = e.kw_span
        self.goto(header, e.kw_span)
        self.b.switch_to(header)
        cond = self.lower_operand(e.cond)
        body_bb = self.b.new_block()
        exit_block = self.b.new_block()
        exit_block.merge_span = e.kw_span
        self.b.terminate(cir.Branch(cond, body_bb, exit_block, e.kw_span))
        self.b.switch_to(body_bb)
        self.loops.append(LoopContext(e, header, exit_block, None, len(self.scopes)))
        v = self.lower_block(e.body)
        self.discard_if_value(v, e.body.end_span)
        self.goto(header, e.body.end_span)
        self.loops.pop()
        self.b.switch_to(exit_block)
        return cir.Const(None, T.VOID)

    def lower_for(self, e: hir.HFor) -> cir.Operand:
        """``for`` (decisions D-079, D-080).  The iterable (or the two
        bounds, left to right) is evaluated once, in a hidden scope around
        the loop; the header tests a hidden counter against the length
        (``loop_span`` = the ``for`` keyword), the body binds the element
        (and index) in a per-iteration scope, and the latch -- the
        ``continue`` target -- increments the counter.  The increment cannot
        overflow: it follows an iteration with ``counter < length``.  A loop
        over an array by value moves the array into a holder local of the
        hidden scope, takes each element with ``TakeElem``, and ends the
        holder with ``IterEnd`` only on the normal exit; ``break`` /
        ``return`` / ``?`` reach the holder's StorageDead while it is live
        (L001 for linear elements)."""
        if e.kind == "iter" or e.kind == "drain":
            return self.lower_for_protocol(e)
        kw = e.kw_span
        self.scopes.append([])
        outer = len(self.scopes) - 1
        ctr_ty: T.Type = T.USIZE
        holder = -1
        src = -1
        length: cir.Operand = cir.Const(0, T.USIZE)
        if e.kind == "range":
            if e.lo is None or e.hi is None:
                raise LowerError("range `for` without bounds")
            ctr_ty = e.elem
            lo = self.stabilize(self.lower_operand(e.lo), e.lo.span)
            hi = self.stabilize(self.lower_operand(e.hi), e.hi.span)
            if isinstance(self.fn.operand_type(lo), T.NeverType) or isinstance(self.fn.operand_type(hi), T.NeverType):
                self.scopes.pop()
                return cir.Const(None, T.NEVER)  # dead code (sema rewrites diverging heads)
            cur = self.new_temp(ctr_ty, kw)
            self.emit(cir.Assign(cir.Place(cur), cir.Use(lo), kw))
            length = hi
        else:
            if e.iterable is None:
                raise LowerError("`for` without an iterable")
            ity = e.iterable.ty
            op = self.lower_operand(e.iterable)
            if isinstance(self.fn.operand_type(op), T.NeverType):
                self.scopes.pop()
                return cir.Const(None, T.NEVER)
            if e.kind == "array":
                if not isinstance(ity, T.ArrayType):
                    raise LowerError(f"by-value `for` over {ity}")
                if T.is_copyable(ity):
                    holder = self.operand_to_temp_local(op, e.iterable.span)
                else:
                    holder = self.for_holder(op, ity, e.iterable.span)
                length = cir.Const(ity.length, T.USIZE)
            elif e.kind == "tokens":
                # Over a `Tokens` value (comptime code only, phase 4e): its
                # length and elements are opaque to the checkers.
                if not self.ctx.check_only:
                    raise LowerError("`for` over `Tokens` outside comptime code")
                self.discard_if_value(op, e.iterable.span)
                length = cir.Const(None, T.USIZE)
            elif e.kind == "view" or e.kind == "mut":
                src = self.operand_to_temp_local(op, e.iterable.span)
                self.name_referent(src)
                if isinstance(ity, T.SliceType) and e.kind == "view":
                    n = self.new_temp(T.USIZE, e.iterable.span)
                    self.emit(cir.Assign(cir.Place(n), cir.Use(cir.Copy(cir.Place(src).field(1, "len"))),
                                         e.iterable.span))
                    length = cir.Copy(cir.Place(n))
                elif isinstance(ity, T.RefType) and isinstance(ity.pointee, T.ArrayType):
                    length = cir.Const(ity.pointee.length, T.USIZE)
                else:
                    raise LowerError(f"`for` over {ity}")
            else:
                raise LowerError(f"unknown `for` kind {e.kind!r}")
            cur = self.new_temp(T.USIZE, kw)
            self.emit(cir.Assign(cir.Place(cur), cir.Use(cir.Const(0, T.USIZE)), kw))
        header = self.b.new_block()
        header.loop_span = kw
        body_bb = self.b.new_block()
        latch = self.b.new_block()
        done = self.b.new_block()
        exit_block = self.b.new_block()
        exit_block.merge_span = kw
        self.goto(header, kw)
        self.b.switch_to(header)
        cond = self.rvalue_to_temp(cir.BinOp("lt", cir.Copy(cir.Place(cur)), length, ctr_ty), T.BOOL, kw)
        self.b.terminate(cir.Branch(cond, body_bb, done, kw))
        self.b.switch_to(body_bb)
        self.loops.append(LoopContext(e, latch, exit_block, None, outer, outer + 1))
        self.scopes.append([])
        if e.index_pat is not None:
            self.bind_for_value(e.index_pat, cir.Use(cir.Copy(cir.Place(cur))), T.USIZE)
        self.bind_for_element(e, holder, src, cur)
        v = self.lower_block(e.body)
        self.discard_if_value(v, e.body.end_span)
        self.exit_scopes(len(self.scopes) - 1, e.body.end_span)
        self.scopes.pop()
        self.goto(latch, e.body.end_span)
        self.loops.pop()
        self.b.switch_to(latch)
        # `cur < length <= MAX` held before this increment: no overflow (D-079).
        self.emit(cir.Assign(cir.Place(cur), cir.BinOp("add", cir.Copy(cir.Place(cur)), cir.Const(1, ctr_ty),
                                                       ctr_ty), kw))
        self.goto(header, kw)
        self.b.switch_to(done)
        if holder >= 0 and self.fn.locals[holder].kind == "user":
            self.emit(cir.IterEnd(cir.Place(holder), kw))
        self.exit_scopes(outer, kw)
        self.scopes.pop()
        self.goto(exit_block, kw)
        self.b.switch_to(exit_block)
        return cir.Const(None, T.VOID)

    def lower_for_protocol(self, e: hir.HFor) -> cir.Operand:
        """An ``"iter"`` / ``"drain"`` `for` (phase 5d, decisions D-244):
        the iterable is evaluated once into the hidden local (in a hidden
        scope around the loop); the header runs ``e.step`` -- the `match`
        on ``next()`` sema built, whose last arm breaks out (with the drain's
        `Done` value) -- and loops back.  ``continue`` goes to the header,
        ``break`` / ``return`` / ``?`` leave the hidden scope, so a drain
        left early is L001 there."""
        kw = e.kw_span
        if e.iterable is None or e.hidden is None or e.step is None:
            raise LowerError("protocol `for` without its parts")
        self.scopes.append([])
        outer = len(self.scopes) - 1
        op = self.lower_operand(e.iterable)
        if isinstance(self.fn.operand_type(op), T.NeverType):
            self.scopes.pop()
            return cir.Const(None, T.NEVER)
        self.bind_local(e.hidden, cir.Use(op), e.iterable.span, e.iterable.span)
        loc = self.fn.locals[self.local_map[e.hidden]]
        if e.kind == "drain":
            loc.name = "the drain"
            loc.note = ("a drain `for` takes every element: leaving it early (`break`, `return`, `?`) keeps the "
                        "rest of the drain alive; to keep some elements, take them with `pop()` / `remove()` "
                        "instead, or hand each one to a function with `drain_each(f)` (decisions D-244)")
        else:
            loc.name = "the iterator"
        result: int | None = None
        if not _no_value(e.ty):
            result = self.new_temp(e.ty, e.span)
        header = self.b.new_block()
        header.loop_span = kw
        exit_block = self.b.new_block()
        exit_block.merge_span = kw
        self.goto(header, kw)
        self.b.switch_to(header)
        self.loops.append(LoopContext(e, header, exit_block, result, outer, outer + 1))
        v = self.lower_operand(e.step)
        self.discard_if_value(v, e.body.end_span)
        self.goto(header, kw)
        self.loops.pop()
        self.b.switch_to(exit_block)
        self.scopes.pop()
        return self.result_operand(e.ty, result)

    def name_referent(self, local: int) -> None:
        """Give the hidden reference of a view or `&mut` loop the name of
        what it points to, from the ``Ref`` that just made it (``&mut xs``
        or the reborrow ``&mut *r``), so a conflict with the per-iteration
        reborrow names `xs` / `*r` rather than `*temporary` (D-080)."""
        insts = self.b.current.insts
        i = len(insts) - 1
        while i >= 0:
            inst = insts[i]
            if isinstance(inst, cir.Assign) and inst.dest.local == local and len(inst.dest.proj) == 0:
                if isinstance(inst.value, cir.Ref):
                    base = self.fn.locals[inst.value.place.local]
                    if (base.kind != "temp" and base.name is not None) or base.referent is not None:
                        self.fn.locals[local].referent = place_name(self.fn, inst.value.place)
                return
            i -= 1

    def for_holder(self, op: cir.Operand, ty: T.Type, span: Span | None) -> int:
        """The scoped local a by-value `for` loop over a non-copyable array
        moves the array into (D-080).  Named after the source local, if the
        iterable is one, so L001 names it."""
        name: str | None = None
        decl = span
        if not isinstance(op, cir.Const):
            name = self.place_display(op.place)
            if name is not None:
                decl = self.fn.locals[op.place.local].span
        loc = self.b.new_local(ty, "user", name=name, span=decl)
        what = "the array"
        if name is not None:
            what = "`" + name + "`"
        loc.note = ("a `for` loop over " + what + " by value takes its elements one at a time and must take "
                    "all of them: leaving the loop early (`break`, `return`, `?`) would drop the elements not "
                    "taken yet; to stop early, iterate by reference (`for x in &xs`) and consume the array "
                    "after the loop (decisions D-080)")
        self.emit(cir.StorageLive(loc.id, span))
        self.emit(cir.Assign(cir.Place(loc.id), cir.Use(op), span))
        self.scopes[-1].append(ScopeEntry(loc.id, None))
        return loc.id

    def bind_for_value(self, pat: hir.HPattern, rv: cir.Rvalue, ty: T.Type) -> None:
        """Bind a by-value loop pattern (the element, or the index of
        ``enumerate()``) to the value ``rv`` computes, like a `let`."""
        if isinstance(pat, hir.HPatBind):
            self.bind_local(pat.local, rv, pat.span, pat.span)
            return
        if isinstance(pat, hir.HPatWild) and T.is_copyable(ty):
            return
        t = self.new_temp(ty, pat.span)
        self.emit(cir.Assign(cir.Place(t), rv, pat.span))
        self.bind_pattern(pat, cir.Place(t), "value", True)

    def bind_for_element(self, e: hir.HFor, holder: int, src: int, cur: int) -> None:
        pat = e.pattern
        idx = cir.Copy(cir.Place(cur))
        if e.kind == "range":
            if e.var_ty is not None and e.var_ty != e.elem:
                # A `Range(T, lo, hi)` loop variable (D-122): the counter is
                # in `[lo, hi)` here, so the cast needs no proof.
                self.bind_for_value(pat, cir.Cast(idx, e.elem, e.var_ty), e.var_ty)
                return
            self.bind_for_value(pat, cir.Use(idx), e.elem)
            return
        if e.kind == "array":
            self.bind_for_value(pat, cir.TakeElem(cir.Place(holder), idx), e.elem)
            return
        if e.kind == "tokens":
            self.bind_for_value(pat, cir.Use(cir.Const(None, e.elem)), e.elem)
            return
        is_mut = e.kind == "mut"
        ref_ty = T.RefType(e.elem, is_mut)
        if is_mut:
            # A fresh reborrow of the hidden `&mut [N]T` per iteration: the
            # element references of different iterations do not overlap in
            # time, and the hidden reference stays usable (D-006).
            ptr = self.ref_into_temp(cir.Place(src).deref(), True, self.fn.locals[src].ty, pat.span)
        else:
            ptr = cir.Copy(cir.Place(src))
        r = self.new_temp(ref_ty, pat.span)
        self.emit(cir.Assign(cir.Place(r), cir.IndexRef(ref_ty, ptr, idx), pat.span))
        self.bind_pattern(pat, cir.Place(r).deref(), e.mode, True)

    def lower_unrolled(self, e: hir.HUnrolled) -> cir.Operand:
        """An unrolled `comptime for` (phase 4c, decisions D-156): its
        blocks one after the other, with no back edge.  The ``continue``
        target of block ``k`` is the start of block ``k + 1`` (past the last
        one: the exit), the ``break`` target the exit, whose
        ``merge_span`` is the ``comptime for`` keywords.  Each iteration
        starts in a block of its own, and every block made for it carries
        its label in ``iterations`` (after the labels of loops nested in
        it), so the CIR checkers report an error once and name the
        iteration (D-161)."""
        exit_block = self.b.new_block()
        exit_block.merge_span = e.kw_span
        start = self.b.new_block()
        self.goto(start, e.kw_span)
        self.b.switch_to(start)
        k = 0
        while k < len(e.blocks):
            blk = e.blocks[k]
            label = ""
            if k < len(e.labels):
                label = e.labels[k]
            entry = self.b.current
            first_new = len(self.fn.blocks)
            nxt = self.b.new_block()
            self.loops.append(LoopContext(e, nxt, exit_block, None, len(self.scopes)))
            v = self.lower_block(blk)
            self.discard_if_value(v, blk.end_span)
            self.goto(nxt, blk.end_span)
            self.loops.pop()
            if label != "":
                made: list[cir.BasicBlock] = [entry]
                for b in self.fn.blocks[first_new + 1:]:
                    if b is not entry:
                        made.append(b)
                for b in made:
                    b.iterations.append(label)  # inner loops' labels come first
            self.b.switch_to(nxt)
            k += 1
        self.goto(exit_block, e.kw_span)
        self.b.switch_to(exit_block)
        return cir.Const(None, T.VOID)

    def lower_break(self, e: hir.HBreak) -> cir.Operand:
        ctx = self.find_loop(e.target)
        if e.value is not None:
            v = self.lower_operand(e.value)
            if ctx.result is not None:
                self.branch_result(v, ctx.result, e.value.span)
            else:
                self.discard_if_value(v, e.value.span)
        self.exit_scopes(ctx.depth, e.span)
        self.goto(ctx.exit_block, e.span)
        self.start_dead_block()
        return cir.Const(None, T.NEVER)

    def lower_continue(self, e: hir.HContinue) -> cir.Operand:
        ctx = self.find_loop(e.target)
        self.exit_scopes(ctx.continue_depth, e.span)
        self.goto(ctx.header, e.span)
        self.start_dead_block()
        return cir.Const(None, T.NEVER)

    def lower_return(self, e: hir.HReturn) -> cir.Operand:
        value: cir.Operand | None = None
        if e.value is not None:
            v = self.lower_operand(e.value)
            vty = self.fn.operand_type(v)
            if isinstance(vty, T.NeverType):
                value = None  # the value diverged: dead code
            elif isinstance(self.fn.ret, T.VoidType):
                self.discard_if_value(v, e.value.span)
            else:
                value = self.stabilize(v, e.value.span)
        self.exit_scopes(0, e.span, e.error_exit)
        self.b.terminate(cir.Return(value, e.span))
        self.start_dead_block()
        return cir.Const(None, T.NEVER)
