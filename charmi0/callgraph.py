"""Call graph, recursion (P006) and stack bounds (P007).

Spec 5.5, 7.1 and 8.1 steps 6 and 8 (phase 3d; decisions D-127..D-131).

The **call graph** is built over CIR after monomorphization (every
``cir.Function`` is an instance; phase 4 adds the instances of generic
functions) and holds the functions reachable at run time (phase 4i,
decisions D-207): the closure of the run-time roots (``run_time_roots``:
``main``, ``@export`` functions; every ``pub`` function of a program without
``main``) over direct calls, address-taken functions and the function
tables of views (``mark_reachable``), so a function only comptime code
calls (``const F = fib(10)``) is left out -- the interpreter's call depth
(C002) bounds its recursion -- and codegen does not emit it.  A direct
``Call`` is an edge to its ``func`` (a ``Function`` or an ``ExternFn``); a
call through a ``fn`` value (``Call.callee``) is an edge to every function
whose address is taken in reachable code -- a ``Const`` holding the
``Function`` -- with the callee's ``FnType`` (a non-capturing closure
converted to ``fn`` is its call function; a closure called as a closure is
a direct call of its call function); a call through a view, to the slot of
every reachable table of its interface.  A callee that is a constant
function is a direct edge.

**P006** (``check_recursion``, a CIR checker): safe code may not recurse.  A
cycle of the graph is accepted when it passes through an ``unsafe fn``, an
``@recursive(max_depth = N)`` function, or a call written inside an
``unsafe { }`` block (``Call.in_unsafe``; spec 7.1 lists recursion among the
operations ``unsafe`` unlocks).  The rejected cycles are those of the
graph without those functions and calls: one P006 per strongly connected
component of it, at the call that closes the cycle through its first
function (program order), with notes listing the cycle.

**P007** (``check_stack_bounds``, after LLVM codegen): the deepest stack of
an entry point (``main``, or a spawned thread's closure, D-353) must fit
its thread's stack (the main thread: ``--main-stack``, default 8 MiB).  Each function's
frame is what LLVM reports for the code it emitted (``codegen.emit_object``,
D-130) plus ``FRAME_OVERHEAD``; an extern uses its ``@stack_hint(N)`` or
``DEFAULT_EXTERN_STACK``; ``LEAF_RESERVE`` is added once.  The bound of a
function is its frame plus the largest bound of its callees, over the
condensation of the graph (a DAG); inside a strongly connected component
(recursion) the ``@recursive`` functions are *counted*: the stack is cut
into pieces that start at an activation of one and continue through the
component's other functions; an ``@recursive(max_depth = N)`` function
heads at most N pieces at once and one more activation that its prologue
rejects (its frame alone).  Recursion through the other functions alone
(through an ``unsafe fn`` or an ``unsafe`` block, spec 7.1) has no count:
its depth is the programmer's responsibility, and such a cycle counts once
(cut at its *breakers*, the ``unsafe fn``s and the callees of calls in
``unsafe`` blocks).  The start-up gives the main thread the stack checked
here (``codegen.StartupGen``, D-132).
"""

from __future__ import annotations

from . import cir
from . import types as T
from .diagnostics import Diagnostics, Label, Span

# The stack an extern function is assumed to use without `@stack_hint(N)`
# (spec 5.5).
DEFAULT_EXTERN_STACK = 64 * 1024
# Phase 6a (decisions D-336): the stack a C caller must leave for a C entry
# (an `@export` or an item-level `extern "c" fn`), which P007 checks each
# one against (``codegen.FOREIGN_STACK``), and the frame of the entry's
# C-ABI wrapper that converts the arguments.
FOREIGN_STACK = 64 * 1024
C_ENTRY_FRAME = 512
# The callee of a call through an `extern "c" fn` pointer that may reach C
# code (an extern's address): assumed to use ``DEFAULT_EXTERN_STACK``.
C_POINTER = cir.ExternFn(name="(a C function pointer)", params=[], ret=T.VOID)
# The C library's errno-address function that `sys.errno_location` calls
# (decisions D-457; the name is the target's, codegen's concern): the stack
# it may use, as the `@stack_hint` std's externs of the kind carry.
ERRNO_STACK = 2048
ERRNO_FN = cir.ExternFn(name="(the C library's errno function)", params=[], ret=T.VOID, stack_hint=ERRNO_STACK)
# The C library's `posix_spawn_file_actions_addchdir` (or `_np`) that
# `sys.spawn_addchdir` calls (D-458), with the `@stack_hint` of std's other
# spawn file actions.
SPAWN_CHDIR_STACK = 16384
SPAWN_CHDIR_FN = cir.ExternFn(name="(the C library's addchdir file action)", params=[], ret=T.VOID,
                              stack_hint=SPAWN_CHDIR_STACK)
# The C library's `free` / `free_sized` that `heap.c_free` calls (phase 7h,
# D-519), with the `@stack_hint` of std's `malloc`.
C_FREE_STACK = 4096
C_FREE_FN = cir.ExternFn(name="(the C library's free)", params=[], ret=T.VOID, stack_hint=C_FREE_STACK)
# The intrinsics that are calls of a C function, and that function.
C_CALL_INTRINSICS = {"sys.errno_location": ERRNO_FN, "sys.spawn_addchdir": SPAWN_CHDIR_FN, "heap.c_free": C_FREE_FN}
# The main thread's stack bound without `--main-stack` (spec 5.5).
DEFAULT_MAIN_STACK = 8 * 1024 * 1024
# Added to each frame LLVM reports: the return address the call pushes
# (8 bytes on x86-64; AArch64 keeps it in the frame) and alignment padding.
FRAME_OVERHEAD = 16
# Added once per path: the 128-byte red zone a leaf function may use below
# the stack pointer on x86-64, and the C library / compiler-rt helpers LLVM
# may call from any function (`memcpy`, `memmove`, `__udivti3`, ...), leaves
# with small frames.
LEAF_RESERVE = 4096
# Phase 6i (std.fiber, decisions D-391): what a `fiber.switch` pushes below
# the frame of the function that switches (the callee-saved registers, 64
# bytes on x86-64 and 160 on AArch64, and the return address), rounded up;
# the values the switch keeps across it (the `@recursive` limit and counts
# of the stack) are in that function's own frame, which LLVM reports.
FIBER_SWITCH_FRAME = 256


def fmt_bytes(n: int) -> str:
    """``n`` bytes, with KiB / MiB for large sizes (``8388608 bytes (8 MiB)``)."""
    mib = 1024 * 1024
    if n >= mib:
        if n % mib == 0:
            return f"{n} bytes ({n // mib} MiB)"
        return f"{n} bytes (about {(n + mib // 2) // mib} MiB)"
    if n >= 1024:
        if n % 1024 == 0:
            return f"{n} bytes ({n // 1024} KiB)"
        return f"{n} bytes (about {(n + 512) // 1024} KiB)"
    return f"{n} bytes"


def where(span: Span | None) -> str:
    if span is None:
        return "<unknown>"
    return f"{span.file.path}:{span.line}:{span.col}"


# ---------------------------------------------------------------------------
# The graph


class CallSite:
    """One call: ``span``; ``indirect`` when it is through a ``fn`` value of
    type ``via``, the callee's address being taken at ``taken_at``, or
    through a view (``view`` the member, ``table`` the type whose table
    holds the callee);
    ``in_unsafe`` when it is written inside an ``unsafe`` block."""

    def __init__(self, span: Span | None, indirect: bool, via: T.FnType | None, taken_at: Span | None,
                 in_unsafe: bool, view: str = "", table: str = ""):
        self.span = span
        self.indirect = indirect
        self.via = via
        self.taken_at = taken_at
        self.in_unsafe = in_unsafe
        # A call through a view (phase 4h, decisions D-203): the member
        # called (`Writer.write`) and the concrete type of the table whose
        # slot holds the callee; "" for every other call.
        self.view = view
        self.table = table


class Edge:
    """The calls of one function to one callee: ``first`` the first one
    (in block order; a direct call before an indirect one), ``first_safe``
    the first one outside ``unsafe`` blocks (None if every call is in one),
    ``has_unsafe`` whether one of them is in an ``unsafe`` block."""

    def __init__(self, callee: "cir.Function | cir.ExternFn", site: CallSite):
        self.callee = callee
        self.first = site
        self.first_safe: CallSite | None = None
        self.has_unsafe = site.in_unsafe
        if not site.in_unsafe:
            self.first_safe = site

    def add(self, site: CallSite) -> None:
        if self.first.indirect and not site.indirect:
            self.first = site
        if site.in_unsafe:
            self.has_unsafe = True
        elif self.first_safe is None or (self.first_safe.indirect and not site.indirect):
            self.first_safe = site


class AddressTaken:
    def __init__(self, fn: cir.Function, ty: T.FnType, span: Span | None):
        self.fn = fn
        self.ty = ty
        self.span = span


class CallGraph:
    """``functions``: the functions reachable at run time (D-207), in
    program order (``index`` maps them back);
    ``edges[i]`` the edges of ``functions[i]`` in order of their first
    call; ``taken`` every function whose address is taken, with the ``fn``
    type it is taken as and where (first in program order)."""

    def __init__(self, prog: cir.Program):
        self.prog = prog
        self.functions: list[cir.Function] = []
        for fn in prog.functions:
            if fn.reachable:
                self.functions.append(fn)  # the reachable subgraph (D-207)
        self.index: dict[cir.Function, int] = {}
        i = 0
        while i < len(self.functions):
            self.index[self.functions[i]] = i
            i += 1
        self.edges: list[list[Edge]] = []
        self.taken: list[AddressTaken] = []
        # Phase 6i (D-391): whether each function switches fibers
        # (``fiber.switch``), whose saved registers lie below its frame.
        self.switches: list[bool] = []
        for fn in self.functions:
            self.switches.append(False)

    def note_taken(self, fn: cir.Function, ty: T.FnType, span: Span | None) -> None:
        for a in self.taken:
            if a.fn is fn and a.ty == ty:
                return
        self.taken.append(AddressTaken(fn, ty, span))

    def callees(self, i: int) -> list[int]:
        """The Charmi functions ``functions[i]`` calls, by index."""
        out: list[int] = []
        for e in self.edges[i]:
            callee = e.callee
            if isinstance(callee, cir.Function):
                out.append(self.index[callee])
        return out


def ordered_blocks(fn: cir.Function) -> list[cir.BasicBlock]:
    """The reachable blocks in id order (roughly source order)."""
    seen: set[int] = set()
    for b in fn.reachable_blocks:
        seen.add(b.id)
    out: list[cir.BasicBlock] = []
    for b in fn.blocks:
        if b.id in seen:
            out.append(b)
    return out


def rvalue_operands(rv: cir.Rvalue) -> list[cir.Operand]:
    if isinstance(rv, cir.Use):
        return [rv.operand]
    if isinstance(rv, (cir.BinOp, cir.OverflowOp)):
        return [rv.lhs, rv.rhs]
    if isinstance(rv, (cir.UnOp, cir.Cast, cir.BitCast, cir.RepeatArray)):
        return [rv.operand]
    if isinstance(rv, (cir.MakeStruct, cir.MakeAggregate)):
        return list(rv.fields)
    if isinstance(rv, cir.MakeSlice):
        out = [rv.ptr, rv.start, rv.len]
        if rv.end is not None:
            out.append(rv.end)
        return out
    if isinstance(rv, cir.MakeEnum):
        if rv.payload is None:
            return []
        return [rv.payload]
    if isinstance(rv, cir.IndexRef):
        return [rv.ptr, rv.index]
    if isinstance(rv, cir.TakeElem):
        return [rv.index]
    if isinstance(rv, cir.MakeView):
        return [rv.ref]
    if isinstance(rv, cir.Upcast):
        return [rv.operand]
    if isinstance(rv, (cir.Intrinsic, cir.VectorOp)):
        return list(rv.args)
    return []  # Ref, RawAddr, Discriminant, EnterRecursion, ViewConst: places only


def inst_operands(inst: cir.Inst) -> list[cir.Operand]:
    if isinstance(inst, cir.Assign):
        return rvalue_operands(inst.value)
    if isinstance(inst, cir.Call):
        out = list(inst.args)
        if inst.callee is not None:
            out.append(inst.callee)
        return out
    if isinstance(inst, cir.Discard):
        return [inst.operand]
    return []


def term_operands(t: cir.Terminator | None) -> list[cir.Operand]:
    if isinstance(t, cir.Branch):
        return [t.cond]
    if isinstance(t, cir.Return) and t.value is not None:
        return [t.value]
    return []


def function_const(op: cir.Operand) -> cir.Function | None:
    if isinstance(op, cir.Const) and isinstance(op.value, cir.Function):
        return op.value
    return None


def taken_span(op: cir.Const, fallback: Span | None) -> Span | None:
    """Where a function's address is taken: the name (or closure literal)
    lowering recorded on the constant, else the instruction holding it."""
    if op.span is not None:
        return op.span
    return fallback


# ---------------------------------------------------------------------------
# Run-time roots and reachability (phase 4i, decisions D-207)


def run_time_roots(prog: cir.Program) -> list[cir.Function]:
    """The functions run time starts from (spec 5.5; decisions D-207), in
    program order: ``main`` (reached through the start-up, D-132) and every
    ``@export`` function (``Function.is_export``); when the program has no
    ``main`` (``charmi0 check`` of a library, the language server on a
    library module), every lowered ``pub`` function and method
    (``Function.is_pub``: generic templates are not lowered, and their
    instances, like the members of constructed types, are reached through
    their callers) and every function a ``pub`` constant's value holds
    (``Program.pub_const_fns``: ``pub const F: fn(u32) u32 = rec`` lets any
    client call ``rec``).  Phase 5a's test entry points join them
    (decisions D-211, D-215): every checked test (``Function.test_name``;
    `check`, `test` and the language server check tests) and the test
    runner ``Program.test_main``, which calls them -- a user `main` stays
    a root in a test executable, so `test` reports the same P006 as
    `check`.  Phase 6d adds the call function of every closure a spawn
    starts (``Function.thread_entries``, decisions D-353).  ``charmi0
    check``, ``charmi0 build`` and the language server all take their roots
    from here, so for one entry they report the same P006."""
    has_main = False
    for fn in prog.functions:
        if fn.symbol == "main":
            has_main = True
    out: list[cir.Function] = []
    for fn in prog.functions:
        if fn.symbol == "main" or fn.is_export or fn.test_name != "" or fn is prog.test_main:
            out.append(fn)
        elif len(fn.thread_entries) > 0:
            out.append(fn)  # a thread's closure (phase 6d, D-353)
        elif not has_main and fn.is_pub:
            out.append(fn)
    if not has_main:
        for fn in prog.pub_const_fns:
            if fn not in out:
                out.append(fn)
    return out


def reach_table(vt: cir.VTable, tables: dict[cir.VTable, bool], work: list[cir.Function]) -> None:
    """A function table reachable code converts to (or upcasts to, through
    ``embeds``): its methods and the functions its constants hold are
    reachable (phase 4h tables, D-202, D-207)."""
    stack = [vt]
    while len(stack) > 0:
        t = stack.pop()
        if t in tables:
            continue
        tables[t] = True
        for m in t.methods:
            work.append(m)
        for m in t.consumers:
            work.append(m)  # consuming entries (phase 5c, D-237)
        for c in t.consts:
            f = function_const(c)
            if f is not None:
                work.append(f)
        for e in t.embeds:
            stack.append(e)


def mark_reachable(prog: cir.Program, roots: list[cir.Function]) -> None:
    """Set ``Function.reachable`` / ``VTable.reachable``: the closure of
    ``roots`` over CIR (decisions D-207).  A reachable function reaches
    every function a ``Call`` names directly and every function whose
    address a ``Const`` in it holds (an address taken counts as reachable
    even if no call through it is visible; frozen static data holds no
    function values -- an aggregate holding one stays an HIR literal, D-140
    -- so its addresses are ``Const``s of the functions reading it), and
    the tables of the views it makes (``MakeView``), with their embedded
    tables.  A call through a ``fn`` value or a view then reaches only
    address-taken functions and tables that are reachable themselves, so
    it adds nothing here.  An address taken only in comptime code (never
    lowered for codegen) or only in unreachable functions counts for
    nothing."""
    reached: dict[cir.Function, bool] = {}
    tables: dict[cir.VTable, bool] = {}
    work: list[cir.Function] = []
    i = len(roots) - 1
    while i >= 0:
        work.append(roots[i])
        i -= 1
    while len(work) > 0:
        fn = work.pop()
        if fn in reached:
            continue
        reached[fn] = True
        for b in ordered_blocks(fn):
            for inst in b.insts:
                if isinstance(inst, cir.Call) and isinstance(inst.func, cir.Function):
                    work.append(inst.func)
                if isinstance(inst, cir.Assign) and isinstance(inst.value, cir.MakeView):
                    if inst.value.table is not None:
                        reach_table(inst.value.table, tables, work)
                for op in inst_operands(inst):
                    f = function_const(op)
                    if f is not None:
                        work.append(f)
            for op in term_operands(b.term):
                f = function_const(op)
                if f is not None:
                    work.append(f)
    for fn in prog.functions:
        fn.reachable = fn in reached
    for vt in prog.vtables:
        vt.reachable = vt in tables


def build(prog: cir.Program) -> CallGraph:
    """The call graph of ``prog``: its functions reachable from the run-time
    roots (``run_time_roots``, ``mark_reachable``; decisions D-207), with
    the indirect candidates limited to what is reachable (see the module
    docstring).  Marks ``Function.reachable`` and ``VTable.reachable``."""
    mark_reachable(prog, run_time_roots(prog))
    g = CallGraph(prog)
    for vt in prog.vtables:
        if not vt.reachable:
            continue
        # A function value stored as a table's constant is taken too (phase 4h).
        for c in vt.consts:
            f0 = function_const(c)
            if f0 is not None and isinstance(c.ty, T.FnType):
                g.note_taken(f0, c.ty, c.span)
    for fn in g.functions:
        for b in ordered_blocks(fn):
            for inst in b.insts:
                if isinstance(inst, cir.Assign) and isinstance(inst.value, cir.Intrinsic) \
                        and inst.value.name == "fiber.switch":
                    g.switches[g.index[fn]] = True
                for op in inst_operands(inst):
                    f = function_const(op)
                    if f is not None and isinstance(op, cir.Const) and isinstance(op.ty, T.FnType):
                        g.note_taken(f, op.ty, taken_span(op, inst.span))
            for op in term_operands(b.term):
                f = function_const(op)
                if f is not None and isinstance(op, cir.Const) and isinstance(op.ty, T.FnType):
                    span = None
                    if b.term is not None:
                        span = b.term.span
                    g.note_taken(f, op.ty, taken_span(op, span))
    for fn in g.functions:
        edges: list[Edge] = []
        by_callee: dict[object, Edge] = {}
        for b in ordered_blocks(fn):
            for inst in b.insts:
                if isinstance(inst, cir.Assign) and isinstance(inst.value, cir.Intrinsic) \
                        and inst.value.name in C_CALL_INTRINSICS:
                    # a call of a C library function the headers name (D-457, D-458)
                    cfn = C_CALL_INTRINSICS[inst.value.name]
                    e = by_callee.get(cfn)
                    site = CallSite(inst.span, False, None, None, True)
                    if e is None:
                        e = Edge(cfn, site)
                        by_callee[cfn] = e
                        edges.append(e)
                    else:
                        e.add(site)
                    continue
                if not isinstance(inst, cir.Call):
                    continue
                targets: list[tuple[object, CallSite]] = []
                direct = inst.func
                if direct is None and inst.callee is not None:
                    direct = function_const(inst.callee)
                if direct is not None:
                    targets.append((direct, CallSite(inst.span, False, None, None, inst.in_unsafe)))
                elif inst.callee is not None:
                    ft = fn.operand_type(inst.callee)
                    if isinstance(ft, T.FnType):
                        for a in g.taken:
                            if a.ty == ft:
                                targets.append((a.fn, CallSite(inst.span, True, ft, a.span, inst.in_unsafe)))
                        if ft.c_abi:
                            # It may hold a C function's address (D-336).
                            targets.append((C_POINTER, CallSite(inst.span, True, ft, None, inst.in_unsafe)))
                elif inst.slot is not None:
                    # A call through a view (phase 4h, decisions D-203): every
                    # function in that slot of every table of the interface
                    # (embedded interfaces' tables are in the program's list).
                    sl = inst.slot
                    member = f"{sl.iface}.{sl.name}"
                    for vt in prog.vtables:
                        if sl.consumes:
                            # A consuming call through a `linear dyn` (phase
                            # 5c, D-237): that slot of every table a
                            # reachable conversion makes.
                            if vt.reachable and vt.iface is sl.iface and sl.slot < len(vt.consumers):
                                targets.append((vt.consumers[sl.slot],
                                                CallSite(inst.span, True, None, None, inst.in_unsafe, member,
                                                         str(vt.concrete))))
                            continue
                        if vt.reachable and vt.iface is sl.iface and sl.slot < len(vt.methods):
                            targets.append((vt.methods[sl.slot], CallSite(inst.span, True, None, None, inst.in_unsafe,
                                                                         member, str(vt.concrete))))
                for callee, site in targets:
                    e = by_callee.get(callee)
                    if e is None:
                        assert isinstance(callee, (cir.Function, cir.ExternFn))
                        e = Edge(callee, site)
                        by_callee[callee] = e
                        edges.append(e)
                    else:
                        e.add(site)
        g.edges.append(edges)
    return g


def sccs(n: int, succ: list[list[int]]) -> list[list[int]]:
    """The strongly connected components of the graph ``0..n-1`` /
    ``succ`` (Tarjan's algorithm, iterative), each sorted, in reverse
    topological order: a component comes after every component it reaches."""
    index = [-1] * n
    low = [0] * n
    on_stack = [False] * n
    stack: list[int] = []
    out: list[list[int]] = []
    counter = 0
    root = 0
    while root < n:
        if index[root] >= 0:
            root += 1
            continue
        index[root] = counter
        low[root] = counter
        counter += 1
        stack.append(root)
        on_stack[root] = True
        work: list[list[int]] = [[root, 0]]
        while len(work) > 0:
            top = work[-1]
            v = top[0]
            if top[1] < len(succ[v]):
                w = succ[v][top[1]]
                top[1] += 1
                if index[w] < 0:
                    index[w] = counter
                    low[w] = counter
                    counter += 1
                    stack.append(w)
                    on_stack[w] = True
                    work.append([w, 0])
                elif on_stack[w] and index[w] < low[v]:
                    low[v] = index[w]
                continue
            work.pop()
            if len(work) > 0:
                u = work[-1][0]
                if low[v] < low[u]:
                    low[u] = low[v]
            if low[v] == index[v]:
                comp: list[int] = []
                while True:
                    w = stack.pop()
                    on_stack[w] = False
                    comp.append(w)
                    if w == v:
                        break
                comp.sort()
                out.append(comp)
        root += 1
    return out


def is_cyclic(comp: list[int], succ: list[list[int]]) -> bool:
    if len(comp) > 1:
        return True
    v = comp[0]
    return v in succ[v]


# ---------------------------------------------------------------------------
# P006: recursion in safe code


def is_breaker(fn: cir.Function) -> bool:
    """A cycle through this function is allowed (spec 5.5, 7.1)."""
    return fn.is_unsafe or fn.max_depth > 0


def check_program(prog: cir.Program, diags: Diagnostics) -> CallGraph:
    """Build the call graph and report P006; returns the graph."""
    g = build(prog)
    check_recursion(g, diags)
    return g


def check_recursion(g: CallGraph, diags: Diagnostics) -> None:
    n = len(g.functions)
    succ: list[list[int]] = []
    safe_edge: list[dict[int, Edge]] = []
    i = 0
    while i < n:
        out: list[int] = []
        by: dict[int, Edge] = {}
        if not is_breaker(g.functions[i]):
            for e in g.edges[i]:
                callee = e.callee
                if not isinstance(callee, cir.Function) or e.first_safe is None or is_breaker(callee):
                    continue
                j = g.index[callee]
                out.append(j)
                by[j] = e
        succ.append(out)
        safe_edge.append(by)
        i += 1
    comps = sccs(n, succ)
    cyclic: list[list[int]] = []
    for comp in comps:
        if is_cyclic(comp, succ):
            cyclic.append(comp)
    cyclic.sort(key=lambda c: c[0])
    for comp in cyclic:
        report_cycle(g, comp, succ, safe_edge, diags)


def find_cycle(start: int, comp: list[int], succ: list[list[int]]) -> list[int]:
    """The shortest cycle through ``start`` inside ``comp``: the functions
    in call order, starting with ``start`` (its last one calls ``start``)."""
    in_comp: set[int] = set(comp)
    parent: dict[int, int] = {start: -1}
    queue = [start]
    qi = 0
    last = -1
    while qi < len(queue) and last < 0:
        v = queue[qi]
        qi += 1
        for w in succ[v]:
            if w == start:
                last = v
                break
            if w in in_comp and w not in parent:
                parent[w] = v
                queue.append(w)
    assert last >= 0, "a strongly connected component without a cycle"
    path: list[int] = []
    v = last
    while v >= 0:
        path.append(v)
        v = parent[v]
    path.reverse()
    return path


def fn_label(fn: cir.Function) -> str:
    return f"`{fn.name}`"


def call_text(caller: cir.Function, callee: "cir.Function | cir.ExternFn", site: CallSite) -> str:
    """``f` calls `g` at FILE:LINE:COL`` (through a ``fn`` value: where)."""
    cname = callee.name
    if site.view != "":
        text = (f"{fn_label(caller)} calls `{site.view}` through a view at {where(site.span)}, which may be "
                f"`{cname}` (in the function table of `{site.table}`)")
    elif site.indirect:
        text = (f"{fn_label(caller)} calls a `{site.via}` value at {where(site.span)}, which may be `{cname}` "
                f"(its address is taken at {where(site.taken_at)})")
    else:
        text = f"{fn_label(caller)} calls `{cname}` at {where(site.span)}"
    return text


def report_cycle(g: CallGraph, comp: list[int], succ: list[list[int]], safe_edge: list[dict[int, Edge]],
                 diags: Diagnostics) -> None:
    start = comp[0]
    path = find_cycle(start, comp, succ)
    fns = g.functions
    # A long cycle shows its first and last calls (MAX_PATH_STEPS).
    shown = shown_steps(len(path))
    names: list[str] = []
    for k in shown:
        if k < 0:
            names.append(f"... ({len(path) - MAX_PATH_STEPS + 1} more)")
        else:
            names.append(fn_label(fns[path[k]]))
    names.append(fn_label(fns[start]))
    chain = " -> ".join(names)
    notes = ["the cycle: " + chain]
    secondary: list[Label] = []
    closing: CallSite | None = None
    for k in shown:
        if k < 0:
            notes.append(f"... {len(path) - MAX_PATH_STEPS + 1} more calls in the cycle ...")
            continue
        v = path[k]
        w = start
        if k + 1 < len(path):
            w = path[k + 1]
        e = safe_edge[v][w]
        site = e.first_safe
        assert site is not None
        notes.append(call_text(fns[v], fns[w], site))
        if k + 1 == len(path):
            closing = site
        elif site.span is not None:
            if site.view != "":
                secondary.append(Label(site.span, f"calls `{site.view}` through a view, which may be "
                                                  f"`{fns[w].name}`"))
            elif site.indirect:
                secondary.append(Label(site.span, f"calls a `{site.via}` value, which may be `{fns[w].name}`"))
            else:
                secondary.append(Label(site.span, f"`{fns[v].name}` calls `{fns[w].name}`"))
    assert closing is not None
    if len(path) == 1:
        msg = f"recursion in safe code: {fn_label(fns[start])} calls itself"
    else:
        msg = f"recursion in safe code: {chain}"
    if closing.view != "":
        label = f"calls `{closing.view}` through a view, which may be `{fns[start].name}`"
    elif closing.indirect:
        label = f"calls a `{closing.via}` value, which may be `{fns[start].name}`"
        if closing.taken_at is not None:
            secondary.append(Label(closing.taken_at, f"the address of `{fns[start].name}` is taken here"))
    else:
        label = f"calls `{fns[start].name}` again"
    diags.error("P006", msg, closing.span, label=label, secondary=secondary, notes=notes,
                help="safe code may not recurse (spec 5.5): mark a function of the cycle "
                     "`@recursive(max_depth = N)` (it must return `!T`; a call deeper than N returns "
                     "`error.StackExhausted`), make one an `unsafe fn` or write the call in an `unsafe` "
                     "block (the depth is then yours to bound), or use a loop (decisions D-127)")


# ---------------------------------------------------------------------------
# P007: stack bounds


def frame_table(g: CallGraph, frames: dict[str, int]) -> list[int]:
    """Each function's frame as LLVM reported it (0 when it reported none:
    no frame, or inlined everywhere).  A symbol LLVM made from one of ours
    (``charmi.f.specialized.1``) counts for the function whose symbol plus
    ``.`` is its longest prefix."""
    out: list[int] = []
    by_symbol: dict[str, int] = {}
    i = 0
    while i < len(g.functions):
        out.append(0)
        by_symbol[g.functions[i].symbol] = i
        i += 1
    for sym in sorted(frames):
        size = frames[sym]
        j = by_symbol.get(sym, -1)
        if j < 0:
            cut = len(sym)
            while j < 0 and cut > 0:
                cut = sym.rfind(".", 0, cut)
                if cut <= 0:
                    break
                j = by_symbol.get(sym[:cut], -1)
        if j >= 0 and size > out[j]:
            out[j] = size
    return out


def extern_stack(ext: cir.ExternFn) -> int:
    if ext.stack_hint >= 0:
        return ext.stack_hint
    return DEFAULT_EXTERN_STACK


class Bound:
    """The deepest stack below (and including) a function: ``total``
    bytes; ``exit`` the edge out of its component the path takes (None:
    the path ends there); ``recursion`` the component's description when
    it recurses."""

    def __init__(self) -> None:
        self.total = 0
        self.exit_from = -1
        self.exit: Edge | None = None
        self.recursion: list[str] = []


class StackBounds:
    """``bounds[i]`` for every function of the graph."""

    def __init__(self, g: CallGraph, frames: list[int]):
        self.g = g
        self.frames = frames
        self.bounds: list[Bound] = []
        self.comp_of: list[int] = []

    def frame(self, i: int) -> int:
        if self.g.switches[i]:
            return self.frames[i] + FRAME_OVERHEAD + FIBER_SWITCH_FRAME
        return self.frames[i] + FRAME_OVERHEAD


def compute_bounds(g: CallGraph, frames: list[int], extern_extra: int = 0) -> StackBounds:
    """``extern_extra``: added to every extern call (D-336: the deepest C
    entry, which C code may call back while the extern runs)."""
    n = len(g.functions)
    sb = StackBounds(g, frames)
    succ: list[list[int]] = []
    i = 0
    while i < n:
        succ.append(g.callees(i))
        sb.bounds.append(Bound())
        sb.comp_of.append(-1)
        i += 1
    comps = sccs(n, succ)
    ci = 0
    while ci < len(comps):
        comp = comps[ci]
        for v in comp:
            sb.comp_of[v] = ci
        best = 0
        best_from = -1
        best_edge: Edge | None = None
        for v in comp:
            for e in g.edges[v]:
                callee = e.callee
                if isinstance(callee, cir.ExternFn):
                    c = extern_stack(callee) + extern_extra
                else:
                    j = g.index[callee]
                    if sb.comp_of[j] == ci:
                        continue
                    c = sb.bounds[j].total
                if c > best or best_edge is None:
                    best = c
                    best_from = v
                    best_edge = e
        if not is_cyclic(comp, succ):
            b = sb.bounds[comp[0]]
            b.total = sb.frame(comp[0]) + best
            b.exit_from = best_from
            b.exit = best_edge
        else:
            recursion_bounds(sb, comp, best, best_from, best_edge)
        ci += 1
    return sb


def recursion_bounds(sb: StackBounds, comp: list[int], exit_total: int, exit_from: int,
                     exit_edge: Edge | None) -> None:
    """The bounds of the functions of a component that recurses (see the
    module docstring and decisions D-130).  The *counted* functions are its
    ``@recursive`` ones; the stack is a piece among the other functions
    (``deep``), then pieces that each start at an activation of a counted
    function and continue among the others -- at most ``max_depth`` of
    them per counted function, plus one activation its prologue rejects --
    then the deepest call out of the component, or the rejected frame, on
    top.  Recursion among the other functions alone (through an ``unsafe
    fn`` or an ``unsafe`` block, not through a counted function) is not
    bounded by any count: ``deep`` counts it once (spec 7.1)."""
    g = sb.g
    fns = g.functions
    counted: list[int] = []
    rest: list[int] = []
    for v in comp:
        if fns[v].max_depth > 0:
            counted.append(v)
        else:
            rest.append(v)
    deep, deep_next, lines = rest_depths(sb, comp, rest)
    total_w = 0
    reject = 0
    head_lines: list[str] = []
    for b in counted:
        fn = fns[b]
        best = 0
        nxt = -1
        for w in rest_callees(g, b, deep):
            if deep[w] > best:
                best = deep[w]
                nxt = w
        piece = sb.frame(b) + best
        total_w += fn.max_depth * piece
        if sb.frame(b) > reject:
            reject = sb.frame(b)
        names = [f"`{fn.name}`"]
        if nxt >= 0:
            names.append(describe_piece(fns, nxt, deep_next))
        head_lines.append(f"`{fn.name}` is `@recursive(max_depth = {fn.max_depth})`: up to {fn.max_depth} "
                          f"activations of at most {fmt_bytes(piece)} each ({' -> '.join(names)}), plus one "
                          f"call its prologue rejects ({fmt_bytes(sb.frame(b))})")
    top = exit_total
    ends_rejected = False
    if reject > exit_total:
        top = reject
        ends_rejected = True
    for v in comp:
        bd = sb.bounds[v]
        pre = deep.get(v, 0)
        bd.total = pre + total_w + top
        if not ends_rejected:
            bd.exit_from = exit_from
            bd.exit = exit_edge
        bd.recursion = head_lines + lines
        if pre > 0 and len(counted) > 0:
            bd.recursion = [f"`{fns[v].name}` before the recursion: {fmt_bytes(pre)} "
                            f"({describe_piece(fns, v, deep_next)})"] + bd.recursion


def rest_callees(g: CallGraph, v: int, deep: dict[int, int]) -> list[int]:
    """The callees of ``v`` among the component's uncounted functions
    (those ``deep`` has), without repeats."""
    out: list[int] = []
    for e in g.edges[v]:
        callee = e.callee
        if isinstance(callee, cir.Function):
            j = g.index[callee]
            if j in deep and j not in out:
                out.append(j)
    return out


def rest_depths(sb: StackBounds, comp: list[int], rest: list[int]) -> tuple[dict[int, int], dict[int, int], list[str]]:
    """``deep[v]`` for each uncounted function ``v`` of the component: the
    deepest stack from an activation of ``v`` through calls among the
    uncounted functions only (the next function on it: ``deep_next``),
    over the condensation of that subgraph.  A cycle of it passes through
    an ``unsafe fn`` or a call in an ``unsafe`` block (P006): its breakers
    -- the ``unsafe fn``s and the callees of such calls in the cycle's
    component -- head pieces that are counted once each.  Also returns the
    notes describing those."""
    g = sb.g
    fns = g.functions
    local: dict[int, int] = {}
    k = 0
    while k < len(rest):
        local[rest[k]] = k
        k += 1
    succ: list[list[int]] = []
    for v in rest:
        out: list[int] = []
        for e in g.edges[v]:
            callee = e.callee
            if isinstance(callee, cir.Function):
                j = g.index[callee]
                if j in local and local[j] not in out:
                    out.append(local[j])
        succ.append(out)
    deep: dict[int, int] = {}
    deep_next: dict[int, int] = {}
    lines: list[str] = []
    for sub in sccs(len(rest), succ):
        members: set[int] = set()
        for x in sub:
            members.add(rest[x])
        # The deepest continuation out of this part (computed already:
        # reverse topological order).
        out_best = 0
        out_next = -1
        for x in sub:
            for y in succ[x]:
                w = rest[y]
                if w not in members and deep[w] > out_best:
                    out_best = deep[w]
                    out_next = w
        if not is_cyclic(sub, succ):
            v = rest[sub[0]]
            deep[v] = sb.frame(v) + out_best
            deep_next[v] = out_next
            continue
        unchecked_depths(sb, sorted(members), out_best, out_next, deep, deep_next, lines)
    return deep, deep_next, lines


def unchecked_depths(sb: StackBounds, part: list[int], out_best: int, out_next: int, deep: dict[int, int],
                     deep_next: dict[int, int], lines: list[str]) -> None:
    """``deep`` for the functions of ``part``, a strongly connected group of
    uncounted functions whose cycles all pass through an ``unsafe fn`` or a
    call in an ``unsafe`` block: pieces start at those *breakers* and follow
    calls into the other functions of the group (acyclic, P006); each
    breaker's piece counts once (the depth of unsafe recursion is not
    checked, spec 7.1), then the deepest continuation ``out_best``."""
    g = sb.g
    fns = g.functions
    in_part: set[int] = set(part)
    breakers: set[int] = set()
    for v in part:
        if fns[v].is_unsafe:
            breakers.add(v)
    for v in part:
        for e in g.edges[v]:
            callee = e.callee
            if isinstance(callee, cir.Function) and e.has_unsafe:
                j = g.index[callee]
                if j in in_part:
                    breakers.add(j)
    inner: dict[int, list[int]] = {}
    for v in part:
        out: list[int] = []
        for e in g.edges[v]:
            callee = e.callee
            if isinstance(callee, cir.Function):
                j = g.index[callee]
                if j in in_part and j not in breakers and j not in out:
                    out.append(j)
        inner[v] = out
    # seg[v]: the deepest piece from v through non-breakers, by an
    # iterative depth-first search (the inner graph is acyclic: P006).
    seg: dict[int, int] = {}
    seg_next: dict[int, int] = {}
    state: dict[int, int] = {}  # 1: on the path, 2: done
    for root in part:
        if root in state:
            continue
        work: list[list[int]] = [[root, 0]]
        state[root] = 1
        while len(work) > 0:
            top = work[-1]
            v = top[0]
            if top[1] < len(inner[v]):
                w = inner[v][top[1]]
                top[1] += 1
                st = state.get(w, 0)
                if st == 1:
                    raise ValueError("recursion without a breaker in the stack bound (P006 missed it)")
                if st == 0:
                    state[w] = 1
                    work.append([w, 0])
                continue
            work.pop()
            state[v] = 2
            best = 0
            nxt = -1
            for w in inner[v]:
                if seg[w] > best:
                    best = seg[w]
                    nxt = w
            seg[v] = sb.frame(v) + best
            seg_next[v] = nxt
    once = 0
    for b in sorted(breakers):
        fn = fns[b]
        once += seg[b]
        why = "an `unsafe fn`" if fn.is_unsafe else "called in an `unsafe` block"
        lines.append(f"`{fn.name}` recurses as {why}, counted once ({fmt_bytes(seg[b])}: "
                     f"{describe_piece(fns, b, seg_next)}); the depth of unsafe recursion is not checked "
                     "(spec 7.1)")
    for v in part:
        pre = 0
        if v not in breakers:
            pre = seg[v]
        deep[v] = pre + once + out_best
        nxt = seg_next[v]
        if nxt < 0:
            nxt = out_next
        deep_next[v] = nxt


def describe_piece(fns: list[cir.Function], v: int, seg_next: dict[int, int]) -> str:
    names: list[str] = []
    while v >= 0 and len(names) < 8:
        names.append(f"`{fns[v].name}`")
        v = seg_next.get(v, -1)
    if v >= 0:
        names.append("...")
    return " -> ".join(names)


# The deepest path / the cycle in P007's and P006's notes: at most this
# many steps (functions with their calls); a longer one shows its first
# and last steps and how many it leaves out.
MAX_PATH_STEPS = 16
PATH_TAIL_STEPS = 3


def c_entry_extra(g: CallGraph, table: list[int]) -> int:
    """The stack a C callback may add below an extern call (phase 6a,
    decisions D-336): the deepest bound of the program's C entries (their
    own extern calls counted once, without it -- a callback that C code
    re-enters from inside itself is recursion through `unsafe` code, whose
    depth is the programmer's) plus the entry's wrapper frame; 0 without
    C entries."""
    entries: list[int] = []
    i = 0
    while i < len(g.functions):
        if g.functions[i].c_abi and not g.functions[i].thread_start:
            entries.append(i)
        i += 1
    if len(entries) == 0:
        return 0
    sb = compute_bounds(g, table)
    best = 0
    for i in entries:
        if sb.bounds[i].total > best:
            best = sb.bounds[i].total
    return best + C_ENTRY_FRAME


# Phase 6i (std.fiber, decisions D-393): a fiber's mapping is a guard page,
# then `stack_size - FIBER_RESERVE` bytes of stack P007 checks the fiber
# against, then the reserve (its record, at the top); and the frame of
# `charmi:fiber_entry`, where a fresh stack starts.
FIBER_RESERVE = 16 * 1024
FIBER_ENTRY_FRAME = 256

# A thread started by std.thread runs its closure below the trampoline and
# the packet's run function (phase 6d, decisions D-353): their frames.
THREAD_ENTRY_FRAME = 1024


def is_packet_run(fn: cir.Function) -> bool:
    """std.thread's ``Packet(F).run``, which holds a thread's closure and
    its result in its frame while it calls the closure (D-353)."""
    return fn.name.startswith("std.thread.Packet(") and fn.name.endswith(".run")


def thread_body_frames(g: CallGraph, table: list[int], entry: int) -> int:
    """The frames below a thread's closure ``g.functions[entry]`` on its
    thread (phase 6d, decisions D-353): the largest trampoline frame
    (``thread_start``) plus the largest ``Packet(F).run`` frame calling the
    closure -- ``run`` keeps the closure and its result there, so a large
    capture or result needs its stack.  Optimized code may inline ``run``
    into the trampoline; both are counted, so the sum is an upper bound."""
    tramp = 0
    run = 0
    i = 0
    while i < len(g.functions):
        fn = g.functions[i]
        if fn.thread_start and table[i] > tramp:
            tramp = table[i]
        if is_packet_run(fn) and table[i] > run and entry in g.callees(i):
            run = table[i]
        i += 1
    return tramp + run


def fiber_runs(g: CallGraph, entry: int) -> list[int]:
    """std.fiber's ``Packet(F).run`` functions that call the fiber closure
    ``g.functions[entry]`` (phase 6i, D-393): each holds the closure and its
    result in its frame, runs it, and ends the fiber (its last switch)."""
    out: list[int] = []
    i = 0
    while i < len(g.functions):
        fn = g.functions[i]
        if fn.name.startswith("std.fiber.Packet(") and fn.name.endswith(".run") and entry in g.callees(i):
            out.append(i)
        i += 1
    return out


def switch_note(g: CallGraph, sb: StackBounds, v: int) -> str:
    """The note of a function on a P007 path that switches fibers (D-391,
    D-393), or ""."""
    if not g.switches[v]:
        return ""
    n = 0
    for fn in g.functions:
        if fn.max_depth > 0:
            n += 1
    if n == 0:
        return (f"`{g.functions[v].name}` switches fibers: {fmt_bytes(FIBER_SWITCH_FRAME)} of saved registers "
                "below its frame")
    return (f"`{g.functions[v].name}` switches fibers: {fmt_bytes(FIBER_SWITCH_FRAME)} of saved registers below "
            f"its frame, which keeps this stack's `@recursive` limit and {n} activation count"
            f"{'' if n == 1 else 's'} (8 bytes each) across the switch")


def check_stack_bounds(g: CallGraph, frames: dict[str, int], entry: cir.Function, limit: int,
                       limit_how: str, diags: Diagnostics, c_entry: bool = False,
                       thread_site: Span | None = None, fiber: bool = False) -> int:
    """P007 for the entry point ``entry``: its deepest stack (``frames``:
    the frame sizes LLVM reported, by symbol) must be at most ``limit``
    bytes (``limit_how`` says where the limit comes from).  ``c_entry``:
    ``entry`` is called from C (an `@export` / `extern "c" fn`, D-336), and
    ``limit`` is what its C caller must leave.  ``thread_site``: ``entry``
    is a thread's closure started there with a stack of ``limit`` bytes
    (phase 6d, D-353).  Returns the bound."""
    table = frame_table(g, frames)
    extra = 0
    if not c_entry:
        extra = c_entry_extra(g, table)
    sb = compute_bounds(g, table, extra)
    i = g.index[entry]
    total = sb.bounds[i].total + LEAF_RESERVE
    if c_entry:
        total += C_ENTRY_FRAME
    region = limit
    if fiber:
        # A fiber (phase 6i, D-393): the closure runs below its packet's
        # `run` and `charmi:fiber_entry`, in the stack less the reserve.
        region = limit - FIBER_RESERVE
        if region < 0:
            region = 0
        for r in fiber_runs(g, i):
            if sb.bounds[r].total + LEAF_RESERVE > total:
                total = sb.bounds[r].total + LEAF_RESERVE
                i = r
        total += FIBER_ENTRY_FRAME
        if total <= region:
            return total
    elif thread_site is not None:
        total += THREAD_ENTRY_FRAME + thread_body_frames(g, table, i)
    if not fiber and total <= limit:
        return total
    # One step per component on the deepest path: its notes and the label
    # at the call that leaves it.
    step_notes: list[list[str]] = []
    step_labels: list[Label | None] = []
    v = i
    seen_comps: set[int] = set()
    while v >= 0:
        fn = g.functions[v]
        bd = sb.bounds[v]
        c = sb.comp_of[v]
        if c in seen_comps:
            break
        seen_comps.add(c)
        notes: list[str] = []
        label: Label | None = None
        step_notes.append(notes)
        if len(bd.recursion) > 0:
            notes.append(f"`{fn.name}` ({where(fn.span)}) recurses: {fmt_bytes(bd.total - exit_part(sb, bd))} "
                         "for the recursion")
            for line in bd.recursion:
                notes.append(line)
        else:
            notes.append(f"`{fn.name}` ({where(fn.span)}): a frame of {fmt_bytes(sb.frame(v))}")
        sw = switch_note(g, sb, v)
        if sw != "":
            notes.append(sw)
        e = bd.exit
        if e is None:
            step_labels.append(None)
            break
        caller = g.functions[bd.exit_from]
        site = e.first
        callee = e.callee
        if site.span is not None:
            label = Label(site.span, f"calls `{callee.name}`")
        step_labels.append(label)
        notes.append(call_text(caller, callee, site))
        if isinstance(callee, cir.ExternFn):
            if callee.stack_hint >= 0:
                notes.append(f"extern `{callee.name}`: {fmt_bytes(callee.stack_hint)} (its `@stack_hint`)")
            else:
                notes.append(f"extern `{callee.name}`: assumed {fmt_bytes(DEFAULT_EXTERN_STACK)} (declare "
                             "`@stack_hint(N)` on it if it needs less)")
            break
        v = g.index[callee]
    notes = []
    secondary: list[Label] = []
    for k in shown_steps(len(step_notes)):
        if k < 0:
            notes.append(f"... {len(step_notes) - MAX_PATH_STEPS + 1} more functions on this path ...")
            continue
        for line in step_notes[k]:
            notes.append(line)
        lab = step_labels[k]
        if lab is not None:
            secondary.append(lab)
    if fiber:
        site = thread_site if thread_site is not None else entry.span
        notes.append(f"plus {fmt_bytes(FIBER_ENTRY_FRAME)} for the fiber's entry and {fmt_bytes(LEAF_RESERVE)} "
                     f"for the red zone and C library helpers: {fmt_bytes(total)} in all, more than the "
                     f"{fmt_bytes(region)} a stack of {fmt_bytes(limit)} leaves below its "
                     f"{fmt_bytes(FIBER_RESERVE)} reserve")
        diags.error("P007", f"the stack of this fiber may need {fmt_bytes(total)}, more than the "
                    f"{fmt_bytes(region)} its stack of {fmt_bytes(limit)} leaves", site,
                    label="the fiber's closure starts here", secondary=secondary, notes=notes,
                    help="give the fiber a larger `stack_size` (it is `comptime`, so the bound is checked here), "
                         "make the deepest path shallower, or keep large buffers in memory from an allocator "
                         "(spec 5.5, decisions D-393)")
        return total
    if thread_site is not None:
        body = thread_body_frames(g, table, i)
        notes.append(f"plus {fmt_bytes(THREAD_ENTRY_FRAME + body)} for the thread's entry (its trampoline and "
                     f"the frame holding the closure and its result) and "
                     f"{fmt_bytes(LEAF_RESERVE)} for the red zone and C library helpers: {fmt_bytes(total)} in "
                     f"all, more than the {fmt_bytes(limit)} {limit_how}")
        diags.error("P007", f"the stack of this thread may need {fmt_bytes(total)}, more than the "
                    f"{fmt_bytes(limit)} it is given", thread_site, label="the thread's closure starts here",
                    secondary=secondary, notes=notes,
                    help="give the thread a larger `stack_size` (it is `comptime`, so the bound is checked "
                         "here), make the deepest path shallower, or keep large buffers in memory from an "
                         "allocator (spec 5.5, decisions D-353)")
        return total
    notes.append(f"plus {fmt_bytes(LEAF_RESERVE)} for the red zone and C library helpers: "
                 f"{fmt_bytes(total)} in all, more than the {fmt_bytes(limit)} {limit_how}")
    span = entry.name_span
    if span is None:
        span = entry.span
    if c_entry:
        diags.error("P007", f"the stack of the C entry `{entry.name}` may need {fmt_bytes(total)}, more than the "
                    f"{fmt_bytes(limit)} a C caller must leave", span, label="the deepest call path starts here",
                    secondary=secondary, notes=notes,
                    help="C may call it on a thread Charmi did not start, with only the stack a C caller "
                         "promises: make the deepest path shallower, or keep large buffers in memory from an "
                         "allocator (decisions D-336)")
        return total
    diags.error("P007", f"the stack of `{entry.name}` may need {fmt_bytes(total)}, more than the main thread's "
                f"{fmt_bytes(limit)}", span, label="the deepest call path starts here",
                secondary=secondary, notes=notes,
                help="make the deepest path shallower (a smaller `max_depth`, smaller local arrays -- keep "
                     "large buffers in memory from an allocator), or raise the bound with `--main-stack SIZE` "
                     "/ `[package] main-stack` in charmi.toml (decisions D-130, D-131)")
    return total


def shown_steps(n: int) -> list[int]:
    """The steps of a path of ``n`` steps the notes show, in order, with -1
    where the ones left out would be: all of them up to ``MAX_PATH_STEPS``,
    else the first ``MAX_PATH_STEPS - PATH_TAIL_STEPS - 1``, -1 and the last
    ``PATH_TAIL_STEPS`` (``MAX_PATH_STEPS`` lines in all)."""
    out: list[int] = []
    if n <= MAX_PATH_STEPS:
        k = 0
        while k < n:
            out.append(k)
            k += 1
        return out
    head = MAX_PATH_STEPS - PATH_TAIL_STEPS - 1
    k = 0
    while k < head:
        out.append(k)
        k += 1
    out.append(-1)
    k = n - PATH_TAIL_STEPS
    while k < n:
        out.append(k)
        k += 1
    return out


def exit_part(sb: StackBounds, bd: Bound) -> int:
    """The part of ``bd.total`` below the edge leaving the component."""
    e = bd.exit
    if e is None:
        return 0
    callee = e.callee
    if isinstance(callee, cir.ExternFn):
        return extern_stack(callee)
    return sb.bounds[sb.g.index[callee]].total
