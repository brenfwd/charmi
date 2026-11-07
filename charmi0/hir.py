"""Typed, desugared HIR: the output of sema, the input of lowering (spec 8.1 step 4).

One ``HFunction`` exists per monomorphized function instance.  HIR is fully
explicit; lowering never has to consult the AST or re-derive types:

* every expression has ``ty`` (a ``types.Type``, never comptime-only except in
  comptime contexts that lowering does not see) and ``span``;
* names are resolved to ``HLocal`` objects or function symbols;
* tuple fields are ``HField`` with the element index (``name`` "0", "1",
  ...); slice halves are ``HField`` index 0 (``ptr``, ``*T``) and 1 (``len``,
  ``usize``) of a slice value; array elements are ``HIndex`` (constant index
  in phase 2a, decisions D-057);
* method calls are plain ``HCall`` with the receiver adjustment explicit
  (``HAddrOf`` for auto-borrow, ``HDeref`` for auto-deref, the bare place
  for by-value ``self``);
* field access through references is ``HField(HDeref(r), ...)``;
* integer literals have a concrete integer type; constant expressions have
  been folded to literals;
* implicit coercions are explicit ``HCoerce`` nodes;
* arithmetic ops carry their checked/wrapping flavour in ``op``;
* phase 2b (decisions D-067..D-072): enum values are built by
  ``HMakeEnum`` (``Some(x)``, ``E.B(x)``, ``.A``, and spec 3.4's ``T`` to
  ``?T`` coercion); ``match`` is ``HMatch`` whose arms list or-free pattern
  alternatives (sema expands ``p | q``, proves exhaustiveness and
  reachability); ``e?`` / ``try e`` is desugared by sema into an ``HMatch``
  whose failure arm is an ``HReturn`` at the ``?`` (phase 2.2: ``opt ??
  alt`` into an ``HMatch`` whose ``None`` arm is ``alt``, ``match_span``
  the ``??``, decisions D-111); ``is_some()`` and
  friends are an ``HMatch`` on a reference; ``xs.get(i)``,
  ``U.try_from(x)``, ``x.truncate(U)`` and ``a.checked_add(b)`` are
  ``HIndexGet`` / ``HIntConvert`` / ``HCheckedArith``, ``xs.slice(a, b)``
  ``HSliceGet``; phase 3a: ``saturating_*``, ``shl_wrapping`` /
  ``shr_wrapping``, ``min`` / ``max`` / ``clamp`` are ``HIntOp``;
* phase 2c (decisions D-079..D-081): ``for`` loops are ``HFor`` (integer
  ranges, arrays by value, slices / ``&[N]T`` / ``&mut [N]T`` through the
  reference, ``xs.enumerate()``); ``defer { ... }`` is the statement
  ``HDefer``, whose body lowering runs at every exit of the enclosing block;
* phase 5.1 (decisions D-290): ``errdefer <call>`` is the statement
  ``HErrDefer`` (the call and the linear places it ``named``), lowered at
  the error exits of the enclosing block only -- the ``HReturn``s with
  ``error_exit`` set;
* phase 2e (decisions D-090..D-095): a function used as a value is an
  ``HFnRef``, a call through a ``fn`` value ``HCallIndirect``.  A closure
  literal is closure-converted by sema: its value is an ``HStructLit`` of
  its anonymous struct type (``types.StructType.closure``) whose fields are
  the captures (moved / copied values, ``HAddrOf`` borrows), and its body
  is a separate ``HFunction`` (``closure_of`` set; listed in
  ``HProgram.functions``) taking the closure as its receiver; inside it a
  capture ``x`` is the place ``(*self).x`` / ``*(*self).x``, or, for a
  linear closure (``self: Self``), a local bound by destructuring ``self``
  first.  Calling a closure is an ``HCall`` of that function (a closure
  without captures passes nothing, so its expression, unless it is the
  literal itself, is evaluated by an ``HExprStmt`` before the call or the
  ``HFnRef`` of a ``fn`` coercion, D-096); ``map`` / ``map_err`` on ``?T``
  / ``E!T`` are desugared into an ``HMatch``.  Locals sema makes for such
  desugarings have names starting with ``$`` (``is_internal_local``).
* phase 3b (decisions D-119..D-122): ``HIndex`` takes any ``usize`` index
  into an array or a slice (proven on CIR: P005), ``xs[a..b]`` with bounds
  to prove is ``HSubslice``; ``Range(T, lo, hi)`` values coerce to and from
  their integer through ``HCoerce(kind="range")`` (``checked``: P008 on
  CIR); a ``for`` loop over constant bounds binds a ``Range`` loop variable
  (``HFor.var_ty``);
* phase 3c (decisions D-124): an error value converted into the inferred
  error set of the function being checked (by ``?``, ``Err(e)``, or an
  ``E!T`` result returned from a ``!T`` function) is ``HErrWiden``;
  ``error.Name`` in that function is ``HErrorName``.  Both name variants of
  a set that is only resolved after every body is checked, so lowering
  looks the variants up by name;
* phase 3d (decisions D-128, D-130): ``HFunction.max_depth`` is the N of
  ``@recursive(max_depth = N)`` (the result is an error union whose error
  type has a payload-less ``StackExhausted``; no parameter is linear), and
  ``HExtern.stack_hint`` an extern's ``@stack_hint(N)``; the body needs
  nothing new (lowering adds the prologue);
* phase 2.3 (decisions D-133): a pipeline ``lhs |> rhs`` is the ``HBlock``
  ``{ let _ = lhs; rhs }`` whose ``end_span`` is the ``|>`` token: the
  hidden local is an ``HLocal`` with ``topic`` set, and each ``_`` of
  ``rhs`` an ``HLocalRef`` to it (a ``&mut`` place on the left is bound as
  the reborrow ``HAddrOf(HDeref(place), mut=True)``).  A literal ``lhs``
  (an integer, float or bool constant) needs no local: every ``_`` read is
  a copy of the literal and the pipeline is ``rhs`` itself, listed in
  ``HProgram.literal_topics``; when ``_`` is borrowed it gets the hidden
  local after all, and a place-shaped ``rhs`` is still wrapped in the
  ``HBlock`` (with no statements), since a pipeline is never a place
  (decisions D-134).

* phase 4b (decisions D-145..D-150): a function with ``comptime T:
  type`` parameters has one ``HFunction`` per instance
  (``instance_text``); a type in comptime code is ``HTypeValue``, a
  ``struct`` / ``enum`` expression there ``HTypeExpr`` (evaluated, each
  time a new type) -- neither reaches run-time HIR.  The pre-check
  functions of ``pub`` generics are in ``HProgram.prechecks``: their
  operations on values of a type parameter are ``HOpaque``.

* phase 4c (decisions D-154..D-159): a reflection member of a type known
  at check time (``T.size``, ``f.name``, ``T.kind_of``) is folded by sema
  into literals (``HBoolLit``, a ``usize`` ``HIntLit``, a static ``[]u8``,
  ``HMakeEnum`` of ``TypeKind``); the comptime-only lists (``T.fields``)
  and members of types computed by comptime code (``hir.HReflect``) stay in
  comptime code.  A ``comptime if`` is the ``HBlock`` of the branch taken
  (no ``HIf``; untaken branches are not checked); a ``comptime for`` is an
  ``HUnrolled`` holding one ``HBlock`` per iteration; a ``@compile_error``
  is an ``HComptimeBuiltin`` "compile_error" of type ``never`` (an error
  was reported, except in the generic pre-check, where it ends the path).

* phase 4d (decisions D-162..D-166): ``@embed_file("path")`` is an
  ``HStrLit`` of the bytes the compiler read (``origin`` names the file),
  so it needs no new case downstream; ``HProgram.embedded_files`` lists
  the files read, as build inputs.

* phase 4h (decisions D-200..D-203): ``dyn I(&x)`` is ``HMakeView`` (its
  ``HVTable`` made per (concrete type, interface)), a call through a view
  ``HCallView`` (a method slot), ``v.CONST`` ``HViewConst``, an upcast
  ``HUpcast``, ``dyn I`` -> ``dyn &I`` ``HCoerce(kind="view_shared")``;
  ``HProgram.vtables`` lists the tables.

* phase 4e (decisions D-170..D-176): ``quote { ... }`` is ``HQuote``
  (a template of ``HQuoteTok`` / ``HQuoteGroup`` / ``HQuoteSplice`` /
  ``HQuoteRepeat``), every built-in operation on code values -- the
  ``Tokens`` methods, the field-like members of tokens, groups, spans and
  ``Ast(K)`` nodes, std intrinsics -- an ``HMeta`` naming it, and a frozen
  code value an ``HMetaValue``; ``for t in toks`` is ``HFor`` kind
  "tokens".  None of them reaches run-time HIR.

Value categories: ``HLocalRef``, ``HField`` / ``HIndex`` (of a place),
``HDeref`` are *places*, and so is ``HIndex`` of any slice value (memory the
slice borrows); everything else is a value.  Lowering decides copy vs move from the
type: ``types.is_copyable(ty)`` -> copy, else move.

``HExprStmt`` marks a value that is discarded (lowering emits ``Discard`` so
the linearity checker can report L006).  ``HLet`` with ``HPatWild`` likewise.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .diagnostics import Span
from .types import EnumType, SliceType, StructType, Type


# ---------------------------------------------------------------------------
# Symbols


@dataclass(eq=False)
class HLocal:
    """A local binding (parameter, let/var, pattern binding).  Unique per binding."""

    name: str
    ty: Type
    mutable: bool  # `var` (assignable, `&mut`-borrowable); params and `let` are not
    span: Span  # where the binding was introduced (for "created here" labels)
    is_param: bool = False
    id: int = -1  # assigned by sema, unique within the function
    # The hidden local of a pipeline ``lhs |> rhs`` (phase 2.3, spec 2
    # "Pipelines", decisions D-133): named ``_``, bound to ``lhs`` by the
    # ``HLet`` of the ``HBlock`` the pipeline is; every ``_`` of ``rhs`` is
    # an ``HLocalRef`` to it.  No source name can refer to a local named
    # ``_`` otherwise (a parameter or ``var`` named ``_`` binds no name).
    topic: bool = False
    # Phase 4f (decisions D-185, D-190): the hygiene context of a parameter
    # or binding whose name a macro made (0: written by the user); sema
    # binds it by (name, context), ``resolve.hkey``.
    hygiene: int = 0

    def __repr__(self) -> str:
        return f"<local {self.name}#{self.id}: {self.ty}>"


def is_internal_local(local: HLocal) -> bool:
    """A local sema made for a desugaring (``$map_value``, ``$ok``, ...):
    its name starts with ``$``, which no source name can.  Lowering gives it
    no source name, so diagnostics call it a temporary."""
    return local.name.startswith("$")


@dataclass(eq=False)
class HExtern:
    """An ``extern "c"`` function declaration."""

    name: str  # link name
    params: list[Type]
    ret: Type
    variadic: bool
    span: Span
    abi: str = "c"
    # `@stack_hint(N)` (phase 3d, spec 5.5, decisions D-130): the stack the C
    # function may use; -1 when not declared (the bound assumes 64 KiB).
    stack_hint: int = -1


@dataclass(eq=False)
class MacroOrigin:
    """Where macro-generated code came from (phase 4f, spec 6.4 "`unsafe`
    in expanded code is attributed to the macro definition for audit",
    decisions D-188): the macro's qualified name, its definition (the
    function's name), and the outermost caller-written call."""

    macro: str
    def_span: Span
    call: Span
    # The `unsafe` token's own span in the macro's `quote` (phase 7b,
    # decisions D-430): where the audit looks for its `// SAFETY:` comment.
    keyword: Span | None = None


@dataclass(eq=False)
class HFunction:
    """A monomorphized function instance with a typed body."""

    name: str  # display name, e.g. "Ticket.redeem", "util.Point.new" (another module, D-085)
    symbol: str  # link name, e.g. "main", "charmi.Ticket.redeem", "charmi.util:util.Point.new"
    params: list[HLocal]
    ret: Type
    body: "HBlock | None"  # filled in after signatures are known
    span: Span  # whole declaration
    is_unsafe: bool = False
    is_pub: bool = False
    is_export: bool = False  # @export / main: external linkage
    # Phase 6a (decisions D-333, D-335): C code calls it -- an `@export("sym")`
    # function (``c_symbol`` "sym", also ``is_export``) or an item-level
    # `extern "c" fn` with a body (``c_symbol`` ""); see ``cir.Function``.
    c_abi: bool = False
    c_symbol: str = ""
    owner: Type | None = None  # struct or enum whose body declares this fn
    locals: list[HLocal] = field(default_factory=list)  # every local incl. params
    # For the call function of a closure literal (phase 2e, decisions
    # D-091): the closure's struct type (``types.StructType`` whose
    # ``closure`` describes the call; ``params[0]`` is the receiver unless
    # its ``self_kind`` is "none").  None for every other function.
    closure_of: Type | None = None
    # `@recursive(max_depth = N)` (phase 3d, spec 5.5, decisions D-128): N,
    # else 0; the result type is an error union whose error type has the
    # payload-less variant `StackExhausted` (sema checks it).
    # `recursive_span` is the attribute.
    max_depth: int = 0
    recursive_span: Span | None = None
    # The function's name in its declaration (None for closures): where
    # P007 is reported for an entry point (phase 3d).
    name_span: Span | None = None
    # The call function of a closure literal written inside an `unsafe`
    # block or fn: its body is checked as `unsafe` code (the context is
    # lexical), and its calls count as calls in an `unsafe` block for P006
    # (decisions D-127).
    unsafe_context: bool = False
    # Phase 4b (decisions D-147, D-148): an instance of a function with
    # comptime parameters is displayed ``instance_text`` (``max(T = i32)``;
    # "" for any other function).  A *pre-check function* (``precheck``) is
    # the body of a ``pub`` generic checked once with each ``comptime T:
    # type`` bound to an opaque ``types.ParamType`` (spec 6.2): it is listed
    # in ``HProgram.prechecks``, lowered and checked by linearity.py and
    # borrow.py (their L-codes become C003), never compiled;
    # ``precheck_params`` names the parameters pre-checked as linear.
    instance_text: str = ""
    instance_short: str = ""  # the same with the arguments only: ``max(i32)``
    precheck: bool = False
    precheck_params: list[str] = field(default_factory=list)
    # The notes the CIR checkers add to an error in this instance (or in a
    # member of a constructed type): "in the instance `max(T = i32)`, first
    # instantiated at ...", innermost first (decisions D-150).
    instance_notes: list[str] = field(default_factory=list)
    # Phase 4c (spec 6.2, decisions D-159): the generic pre-check evaluated
    # a `@compile_error` on a path it knows is taken for a linear `T` (``comptime if
    # T.linear { @compile_error(..) }``): the function is unavailable for
    # linear type arguments, so the pre-check reports nothing for it.
    unavailable_linear: bool = False
    # Phase 4g (decisions D-196): the definition check of a constrained
    # generic left a `comptime if` / `comptime for` that depends on a
    # constrained parameter to the instances (both branches unchecked), so
    # its CIR is not linearity-checked at the definition.
    defn_partial: bool = False
    # Phase 4f (decisions D-188): an `unsafe fn` whose `unsafe` keyword a
    # macro's `quote` made -- the audit's attribution.
    macro_origin: MacroOrigin | None = None
    # Its `unsafe` blocks in the order sema checked them (source order),
    # recorded by sema for ``unsafe_sites``.
    unsafe_blocks: list["HBlock"] = field(default_factory=list)
    # Phase 5a (spec 7.5, decisions D-210): a `test "name" { ... }` block
    # checked as a parameterless `!void` function -- ``test_name`` is its
    # name as written (``adds``; "" for every other function), ``name`` the
    # display name ``test "adds"``, ``symbol`` ``charmi:test:<module>:<k>``.
    test_name: str = ""
    # Phase 6d (spec 7.4, 5.5; decisions D-353): ``thread_spawn`` -- a std
    # spawn function marked ``@thread_spawn`` ("thread") or
    # ``@thread_spawn(scoped)`` ("scoped"): sema checks the closure passed
    # to it, and for "scoped" the borrow checker the owners of its loans;
    # ``thread_start`` -- std.thread's ``@thread_start`` C trampoline (not
    # checked against a C caller's stack: each thread is checked from its
    # closure); ``thread_entries`` -- on the call function of a closure
    # passed to a spawn: the (stack size, spawn call) pairs P007 checks its
    # stack against.
    thread_spawn: str = ""
    thread_start: bool = False
    thread_entries: list = field(default_factory=list)
    # Phase 5.3 (spec 3.6, decisions D-325): the features the function is
    # compiled with on top of the build's (its `@target_features`, or the
    # caller's a generic instance inherited; closed under implication),
    # and ``foreign_target``: one of them belongs to another architecture,
    # so the function is checked but never emitted.
    target_features: list[str] = field(default_factory=list)
    foreign_target: bool = False

    def __repr__(self) -> str:
        return f"<fn {self.name}>"


@dataclass(eq=False)
class HTest:
    """One checked test (phase 5a, decisions D-210): its name as written,
    the module path of its module, the function sema made for it and the
    span of its name literal.  ``HProgram.tests`` lists them by module
    path, then in source order; the runner's index of a test is its
    position there."""

    name: str
    module: str
    function: HFunction
    span: Span


@dataclass
class HProgram:
    """One program: the functions, externs and types of every module
    (phase 2d, decisions D-085); ``main`` is the entry module's."""

    functions: list[HFunction]
    externs: list[HExtern]
    structs: list[StructType]
    main: HFunction | None
    link_libs: list[str] = field(default_factory=list)
    # User enums and the built-in Option/Result instances, in creation order.
    enums: list[EnumType] = field(default_factory=list)
    # False when sema left an error to a P005 it reported (a non-copyable
    # value moved out of, or a linear one assigned to, a constant index past
    # an array's end: the element does not exist, decisions D-119): the
    # P005 is then the only error, but the HIR cannot be lowered.
    lowerable: bool = True
    # The pipelines ``lhs |> rhs`` whose topic is a constant (a literal left
    # operand, or one that folds to a literal: spec 2 "Pipelines", decisions
    # D-133, D-134), for tools: (the ``|>`` token, the literal --
    # ``HIntLit`` / ``HFloatLit`` / ``HBoolLit``, ``comptime_int`` /
    # ``comptime_float`` when untyped).  Such a pipeline usually leaves no
    # trace in the HIR (its ``_``s are copies of the literal, often folded
    # away), so the language server's hover learns the topic here.
    literal_topics: list[tuple[Span, HExpr]] = field(default_factory=list)
    # The calls of functions with comptime parameters (phase 4a, decisions
    # D-142), for tools: (the callee's name, the signature of the instance
    # it calls, e.g. ``fn zeros(comptime n: usize = 4) [4]u8``).
    instance_calls: list[tuple[Span, str]] = field(default_factory=list)
    # Phase 4b (spec 6.2, decisions D-148): the pre-check functions of the
    # ``pub`` generics (``HFunction.precheck``), never compiled.
    prechecks: list[HFunction] = field(default_factory=list)
    # Phase 4b (decisions D-146): the types made by type-constructor calls,
    # in creation order, and each call of one in a type position (the
    # callee's name, the type), for tools.
    constructed: list[Type] = field(default_factory=list)
    type_calls: list[tuple[Span, Type]] = field(default_factory=list)
    # Uses of the associated constants of constructed types (``Box(u8).K``;
    # decisions D-153), for tools: (the name, the ``resolve.ConstSymbol``).
    member_uses: list[tuple[Span, object]] = field(default_factory=list)
    # Phase 4c (decisions D-154, D-157, D-158), for tools: each reflection
    # member sema answered (the member's name, the type, the member, its
    # value as text -- ``8``, ``"Point"``, ``TypeKind.Struct``,
    # ``comptime-only, 3 entries``), each ``@This()`` and the type it names,
    # each ``@compile_error`` evaluated and its message.
    reflect_uses: list[tuple[Span, Type, str, str]] = field(default_factory=list)
    this_uses: list[tuple[Span, Type]] = field(default_factory=list)
    compile_errors: list[tuple[Span, str]] = field(default_factory=list)
    # Phase 4d (spec 6.1, decisions D-165, D-166): the files ``@embed_file``
    # read, as build inputs -- (printed path, real path, bytes), sorted and
    # without duplicates, like ``link_libs`` the same whatever order the
    # bodies were checked in; and for tools each call sema checked: (the
    # ``@embed_file(..)`` call, its type ``&[N]u8``, the printed path, the
    # real path).
    embedded_files: list[tuple[str, str, int]] = field(default_factory=list)
    embed_uses: list[tuple[Span, Type, str, str]] = field(default_factory=list)
    # Phase 4e, for tools: the comptime-only functions with a checked body
    # (macro functions, functions returning `Tokens` / `type` / ...) and the
    # instances of comptime-only templates (decisions D-179), which are
    # never in ``functions`` (never lowered or compiled); the language
    # server links their locals, field uses and expression types like the
    # others'.
    comptime_fns: list[HFunction] = field(default_factory=list)
    # Macro-made `unsafe` blocks checked outside any function (a constant's
    # initializer), in order of checking (phase 7b, decisions D-439).
    const_unsafe_blocks: list["HBlock"] = field(default_factory=list)
    # Phase 4f (decisions D-180..D-189), for tools: each macro call sema
    # expanded -- (the call's span, its callee's, the macro's signature, the
    # expansion's text, pretty-printed and cut) -- and the spans of the raw
    # `{ ... }` arguments read as `Tokens` (raw token trees: no rename
    # edits inside).
    expansions: list[tuple[Span, Span, str, str]] = field(default_factory=list)
    raw_token_args: list[Span] = field(default_factory=list)
    # Phase 5e (decisions D-249): for tools, the type of each `@type_of(e)`
    # ("type_of") sema checked, by the expression's span.
    type_uses: list[tuple[Span, Type, str]] = field(default_factory=list)
    # Phase 4h (decisions D-202): the function tables of the `dyn I`
    # conversions, one per (concrete type, interface), in creation order
    # (embedded interfaces' tables before the table embedding them).
    vtables: list[HVTable] = field(default_factory=list)
    # For tools (phase 4h): each `dyn` conversion and call through a view
    # sema checked -- (the span, the view type, the erased concrete type or
    # None for an upcast / a call, the member's signature text or "").
    view_uses: list[tuple[Span, Type, Type | None, str]] = field(default_factory=list)
    # Phase 5c (decisions D-235..D-238), for tools: each `linear dyn`
    # conversion (span, the `linear dyn` type, the erased `Box(T)`, "") and
    # consuming call (the member's name span, the type, None, the member).
    ldyn_uses: list[tuple[Span, Type, Type | None, str]] = field(default_factory=list)
    # For tools (phase 5c): each use of an interface member sema resolved
    # (the name, the ``types.InterfaceType``, the member's name), so the
    # language server links a member of another module's interface.
    iface_uses: list[tuple[Span, object, str]] = field(default_factory=list)
    # Phase 4i (decisions D-208), for tools: each name sema resolved in an
    # untaken `comptime if` branch (or a `comptime for` body with no
    # iteration), which has no HIR -- (its span, what it names: a
    # ``resolve.Symbol``, an ``HLocal``, a ``resolve.ConstValue``, a closure
    # capture, or a ``sema.UntakenLocal`` the branch declares, and its
    # definition's span, None if unknown).  A declaration in the branch is
    # listed with its own span as the definition's.  Once per span.
    untaken_uses: list[tuple[Span, object, Span | None]] = field(default_factory=list)
    # Phase 4i review: the spans of ``untaken_uses`` that another instance
    # (or iteration, or the pre-check) type-checks, because it takes the
    # innermost branch holding them -- so tools show them as checked code.
    untaken_checked: list[Span] = field(default_factory=list)
    # Phase 4i review (decisions D-207): the functions whose addresses the
    # values of `pub` constants hold (``pub const F: fn(u32) u32 = rec``,
    # also inside an aggregate), which any client may call at run time --
    # run-time roots of a library without `main`.
    pub_const_fns: list[HFunction] = field(default_factory=list)
    # Phase 5a (spec 7.5, 8.4; decisions D-210, D-213): the tests sema
    # checked (``driver.Options.tests``: `check`, `test`, the language
    # server), and for `charmi0 test` the generated runner
    # ``charmi:test_main(index: u32) i32`` (also in ``functions``), which
    # calls the index-th test and reports its verdict through std.testing's
    # private runner functions; None otherwise.
    tests: list[HTest] = field(default_factory=list)
    test_main: HFunction | None = None
    # Phase 7b (decisions D-431), for `charmi0 audit`: each valid `@link`
    # (its string literal, the library name), the std `@send(cond)` /
    # `@sync(cond)` attributes (attribute span, "send" / "sync", the
    # condition's source text; once per attribute) and each `@export`
    # (its string literal, the C symbol).
    link_uses: list[tuple[Span, str]] = field(default_factory=list)
    send_overrides: list[tuple[Span, str, str]] = field(default_factory=list)
    exports: list[tuple[Span, str]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Expressions


@dataclass(eq=False)
class HExpr:
    ty: Type
    span: Span


@dataclass(eq=False)
class HIntLit(HExpr):
    value: int  # already range-checked against ty
    # Written as a char/byte literal ('a' : u32, b'a' : u8).  It has no
    # implicit conversion (spec 3.4), but `as` converts it to any integer
    # type containing its value (decisions D-062); sema only.
    is_char: bool = False


@dataclass(eq=False)
class HFloatLit(HExpr):
    """A float constant (``ty`` f32/f64; an f32 value is already rounded to
    f32 precision).  ``comptime_float`` only inside sema (decisions D-056)."""

    value: float


@dataclass(eq=False)
class HNullLit(HExpr):
    """``null``: the null value of a nullable raw pointer type ``?*T``
    (decisions D-060)."""


@dataclass(eq=False)
class HBoolLit(HExpr):
    value: bool


@dataclass(eq=False)
class HStrLit(HExpr):
    """Type ``&[N]u8`` with ``N = len(value)`` (spec 2, decisions D-055): a
    shared reference to static bytes.  Codegen stores them NUL-terminated
    (the NUL is not part of ``N``), so ``s.ptr`` can be passed to C.

    Phase 4d (spec 6.1, decisions D-162): ``@embed_file("path")`` is an
    ``HStrLit`` too, over the bytes the compiler read, with ``origin`` the
    embedded file as printed (``src/data/blocks.txt``; "" for a string
    literal).  ``shared``: further origins of the same bytes, when the
    literal was rebuilt from a comptime value whose bytes several sources
    shared (``comptime.to_hir``; D-169).  Nothing downstream looks at
    either but the interpreter's messages: lowering makes the same
    ``cir.Const``, codegen interns the bytes with every other string (one
    ``.str.N`` global per distinct content), the interpreter holds them as
    a static object without a copy."""

    value: bytes
    origin: str = ""
    shared: tuple[str, ...] = ()


@dataclass(eq=False)
class HVoidLit(HExpr):
    """The unit value ``{}`` of type void."""


@dataclass(eq=False)
class HLocalRef(HExpr):
    local: HLocal


@dataclass(eq=False)
class HFnRef(HExpr):
    """A Charmi function used as a value (phase 2e, decisions D-090): ``ty``
    is its ``FnType``.  Made from a free or associated function named
    without a call (``add``, ``Point.new``, ``util.f``) and from a closure
    without captures coerced to a ``fn`` type (``func`` is then the
    closure's call function, which has no receiver; D-091).  Externs,
    ``unsafe fn``s and ``main`` are never values (sema rejects them)."""

    func: "HFunction"


@dataclass(eq=False)
class HExternRef(HExpr):
    """An extern function named without a call (phase 6a, decisions D-333):
    its address, of the ``extern "c" fn`` type ``ty``."""

    ext: "HExtern"


@dataclass(eq=False)
class HField(HExpr):
    base: HExpr  # struct-typed place or value
    index: int
    name: str


@dataclass(eq=False)
class HIndex(HExpr):
    """``base[index]``: element of an array place or value (``base.ty`` an
    ``ArrayType``) or of a slice value (``base.ty`` a ``SliceType``);
    ``index`` is a ``usize``.  A constant index below an array's length is
    a static element (CIR ``ProjIndex``, decisions D-057); any other index
    (a runtime one, every slice index) carries the obligation ``index <
    len`` that the range analysis discharges on CIR (P005, phase 3b,
    decisions D-119), so lowering reaches the element through an
    ``IndexRef``.  ``reported``: sema already reported P005 (a constant
    index past an array's end), so the CIR carries no obligation for it.
    Slice elements are never places one may assign or move out of
    (``[]T`` is a shared borrow)."""

    base: HExpr
    index: HExpr
    reported: bool = False


@dataclass(eq=False)
class HDeref(HExpr):
    """``*r`` for references (safe) or raw pointers (unsafe only).
    ``raw_owned`` (phase 4b, decisions D-150): ``p.read()`` on a raw
    pointer -- the pointee is moved out of memory the pointer owns, which no
    checker tracks (no L011); it is no place (``is_place``) and lowers to
    one ``cir.Assign`` marked ``raw``."""

    base: HExpr
    raw_owned: bool = False


@dataclass(eq=False)
class HAddrOf(HExpr):
    """``&place`` / ``&mut place``.  If ``place`` is not a place expression,
    lowering materializes it into a temporary first."""

    place: HExpr
    mut: bool


@dataclass(eq=False)
class HRawAddr(HExpr):
    """``place.ptr`` for an array place: the address of its first element as
    a raw pointer (``ty`` is ``*T`` or ``*mut T``).  Creates no loan (raw
    pointers are not tracked by the borrow checker; using one is unsafe)."""

    place: HExpr


@dataclass(eq=False)
class HMakeSlice(HExpr):
    """A slice ``[]T`` of ``length`` elements starting at element ``start`` of
    the array that ``ptr`` (a ``&[N]T`` value) points to.  Both the coercion
    ``&[N]T -> []T`` (``start`` 0, ``length`` N) and ``xs[a..b]`` with
    constant bounds (``ptr`` = ``HAddrOf(xs)``) produce it (decisions D-058)."""

    ptr: HExpr
    start: int
    length: int


@dataclass(eq=False)
class HSubslice(HExpr):
    """``xs[lo..hi]`` with bounds the range analysis must prove (phase 3b,
    decisions D-119): ``ty`` is ``[]T``; ``base`` is a ``&[N]T`` (a borrow
    of the array) or a ``[]T`` value; ``lo`` / ``hi`` are ``usize``
    expressions, None when omitted (``0`` / the length).  The obligation
    ``lo <= hi <= len`` is P005 on CIR.  Constant bounds of an array are
    folded by sema into an ``HMakeSlice`` instead."""

    base: HExpr
    lo: "HExpr | None"
    hi: "HExpr | None"


@dataclass(eq=False)
class HTupleLit(HExpr):
    """``(a, b, ...)``: ``ty`` is a ``TupleType``; ``elems[i]`` has type
    ``ty.elems[i]`` (or ``never``)."""

    elems: list[HExpr]


@dataclass(eq=False)
class HArrayLit(HExpr):
    """``[a, b, ...]``: ``ty`` is an ``ArrayType`` of ``len(elems)``."""

    elems: list[HExpr]


@dataclass(eq=False)
class HArrayRepeat(HExpr):
    """``base ** count``: ``base`` is an array ``[M]T`` of a copyable ``T``;
    ``ty`` is ``[M * count]T`` (spec 9.5 ``[0] ** 4096``)."""

    base: HExpr
    count: int


@dataclass(eq=False)
class HBitCast(HExpr):
    """``@bit_cast(T, x)`` (unsafe only): reinterpret the bits of ``expr`` as
    ``ty``.  Both types are plain data of equal size (decisions D-061)."""

    expr: HExpr


@dataclass(eq=False)
class HStatic(HExpr):
    """Read-only static data computed at compile time (phase 4a, decisions
    D-140): ``ty`` is ``&T`` (a pointer to the data, a value of type
    ``T``) or ``[]T`` (the data is a ``[N]T`` array); ``obj`` is the
    frozen ``comptime.MemObject`` (kind "static") holding it.  Made by
    ``comptime.to_hir`` for a shared reference or slice into comptime
    memory, and -- as ``HDeref(HStatic(&T))``, a place one cannot assign or
    move out of -- for an aggregate constant used at run time (one global
    per constant).  Lowering makes it a ``cir.Const`` whose value is
    ``obj``; codegen emits it like a string literal (``static_global``:
    private, ``unnamed_addr``, constant)."""

    obj: object


@dataclass(eq=False)
class HComptimeBuiltin(HExpr):
    """A comptime-only builtin (phase 4a, decisions D-138, D-141): ``name``
    in ``comptime.COMPTIME_BUILTINS`` -- ``@comptime_alloc(T, n)``
    (``type_arg`` is ``T``; ``ty`` ``*mut T``), ``@comptime_free(p)``,
    ``@comptime_slice(p, n)`` (``ty`` ``[]T``), ``@set_eval_quota(n)``
    (``void``), and phase 4b's ``assert_free(T)`` (C010 at ``at`` when
    evaluated, decisions D-149, D-153).  Only comptime code contains the
    allocator builtins (sema
    reports C008 elsewhere); a ``@set_eval_quota`` in run-time code stays,
    with its argument as an ``HIntLit``, so it raises the quota when comptime
    code calls that function, and lowering drops it (decisions D-144).
    Comptime code is lowered only for the linearity and borrow checkers
    (``lower.lower_for_checks``), which see the allocator builtins as uses of
    their arguments."""

    name: str
    args: list[HExpr]
    type_arg: "Type | None" = None
    # ``assert_free`` (phase 4b, decisions D-149): where its C010 is
    # reported -- the instantiating call's type argument (None: its own
    # argument).
    at: "Span | None" = None


@dataclass(eq=False)
class HTypeValue(HExpr):
    """A type used as a value in comptime code (phase 4b, spec 3, 6.1,
    decisions D-145): ``ty`` is ``type``, ``value`` the ``types.Type`` it
    denotes (``u8``, ``[N]T``, ``Pair(i32, u8)``, a type parameter's
    argument).  Only comptime code contains it (C008 elsewhere); comptime
    code is lowered only for the linearity and borrow checkers, which see
    an opaque constant."""

    value: Type


@dataclass(eq=False)
class HTypeExpr(HExpr):
    """A ``struct`` / ``enum`` type expression in comptime code (phase 4b,
    decisions D-145, D-146): each evaluation makes a new nominal type
    (``Checker.make_nominal``) whose field types and associated items are
    checked in ``scope`` (the static scope where it is written) extended
    with the values the comptime ``locals`` visible there have when it is
    evaluated.  ``node`` is the ``ast.StructType`` / ``ast.EnumType``;
    ``module`` the defining ``resolve.ModuleScope``; ``owner`` the enclosing
    struct or enum (``Self`` outside the new type's body); ``exported`` /
    ``package_exported`` whether other modules (its package) may name the
    result (decisions D-146 (c))."""

    node: object
    scope: object
    module: object
    owner: Type | None = None
    locals: list = field(default_factory=list)
    exported: bool = False
    package_exported: bool = False
    # The type constructor's result expression (returned directly or
    # through an immutable local): the type it makes is named after the
    # call and is the call's type under construction (D-146 (a), (d)).
    result: bool = False


@dataclass(eq=False)
class HTypeOp(HExpr):
    """A type built when comptime code runs (phase 4b, decisions D-153): a
    type expression naming a comptime local (``var t: type``), whose value
    is only known then -- ``[n]t`` ("array", ``length`` the element count),
    ``[]t`` ("slice"), ``?t`` ("option"), ``E!t`` ("result", ``operands``
    ``[ok, err]``), ``*mut t`` ("ptr", ``mut``), ``fn(A) R`` ("fn", the
    parameters then the result).  ``operands`` are values of type
    ``type``; ``ty`` is ``type``.  Only comptime code contains it."""

    op: str
    operands: list[HExpr] = field(default_factory=list)
    length: "HExpr | None" = None
    mut: bool = False


@dataclass(eq=False)
class HDynCall(HExpr):
    """A call of a type constructor whose comptime arguments comptime code
    computes (``Wrap(t)`` with ``var t: type``; phase 4b, decisions D-153):
    the instance is chosen when the code runs, from the values of ``args``
    (one per parameter of ``template``, a ``resolve.FnSymbol`` all of whose
    parameters are comptime; ``param_types`` theirs).  ``ty`` is ``type``.
    Only comptime code contains it."""

    template: object
    args: list[HExpr] = field(default_factory=list)
    param_types: list = field(default_factory=list)


@dataclass(eq=False)
class HReflect(HExpr):
    """A reflection member of a type known only while comptime code runs
    (phase 4c, spec 3.2, decisions D-154): ``operand`` is a value of type
    ``type`` (a comptime local, ``f.ty`` of one), ``member`` one of
    ``reflect.MEMBERS`` -- or "satisfies" (phase 4g, decisions D-198) -- and
    ``arg`` the name of ``has(name)`` (a ``[]u8``) or the interface of
    ``satisfies(I)`` (an ``HTypeValue``).
    ``module`` is the ``resolve.ModuleScope`` where it is written (what
    ``fields`` / ``decls`` / ``has`` may see).  The interpreter asks sema
    (``Checker.reflect_dynamic``); a member of a statically known type is
    folded by sema instead.  Only comptime code contains it."""

    member: str
    operand: HExpr
    arg: "HExpr | None" = None
    module: object = None


@dataclass(eq=False)
class HQuoteTok:
    """A literal token of a ``quote`` template: ``tok`` is the
    ``macros.MTok`` made once, at sema, stamped with the quote's hygiene
    context (phase 4e, decisions D-172, D-174)."""

    tok: object


@dataclass(eq=False)
class HQuoteGroup:
    """A balanced group of a template: ``delim`` "Paren" / "Bracket" /
    "Brace", the delimiters' lexer tokens and the inner parts."""

    delim: str
    parts: list
    open_tok: object
    close_tok: object


@dataclass(eq=False)
class HQuoteSplice:
    """``$path``: ``expr`` is the comptime value spliced (checked in the
    enclosing comptime scope; inside a repetition a driving root is the
    repetition's element local), ``kind`` how it is inserted: "tokens"
    (``Tokens``: its trees), "token", "group", "tree" (``TokenTree``), "ast"
    (``Ast(K)``: one invisible group, D-174).  ``span`` covers the ``$``."""

    expr: HExpr
    kind: str
    span: Span
    nl_before: bool = False


@dataclass(eq=False)
class HQuoteRepeat:
    """``$( ... )*`` (decisions D-172): ``drivers`` are the comptime slices
    (``[]T``, ``[N]T``, ``&[N]T``) its splices name, evaluated once, before
    the first iteration; ``elems[i]`` is the local bound to the current
    element of ``drivers[i]`` while ``parts`` are emitted (once per
    element; every driver must have the same length, M004 at
    ``open_span`` otherwise).  ``open_span`` is the ``$(``, ``close_span``
    the ``)*``."""

    parts: list
    drivers: list[HExpr]
    elems: list[HLocal]
    open_span: Span
    close_span: Span


@dataclass(eq=False)
class HQuote(HExpr):
    """``quote { ... }`` (spec 6.4; phase 4e, decisions D-172): ``ty`` is
    ``Tokens``; ``parts`` the template (``HQuoteTok`` / ``HQuoteGroup`` /
    ``HQuoteSplice`` / ``HQuoteRepeat``), built once by sema, so evaluating
    it is linear in the output.  Only comptime code contains it."""

    parts: list


@dataclass(eq=False)
class HMeta(HExpr):
    """A built-in operation on code values (phase 4e, decisions D-173,
    D-176), evaluated by the interpreter (``comptime.Evaluator.ev_meta``):
    ``op`` names it -- the ``Tokens`` methods ("tokens.len", "tokens.get",
    "tokens.slice", "tokens.concat", "tokens.push" (``args[0]`` a ``&mut
    Tokens``), "tokens.span", "tokens.parse" (``kind`` the ``AstKind``),
    "tokens.to_text", "tokens.at" (the ``for`` loop's unchecked element)),
    the field-like members ("token.kind", "token.text", "token.span",
    "token.escaped", "group.delim", "group.tokens", "group.span",
    "span.line", "span.col", "span.file", "ast.kind_of", "ast.children",
    "ast.span"), the ``Ast(K)`` methods ("ast.as_ident", "ast.as_lit",
    "ast.as_call", "ast.as_binary", "ast.as_field", "ast.to_tokens"),
    "token.to_text" / "group.to_text" / "ast.to_text", and ``std.meta.lit``
    ("lit", ``args[0]`` any comptime value, ``ctx`` the hygiene context).
    ``args[0]`` is the receiver; ``ty`` the result type.  Only comptime
    code contains it."""

    op: str
    args: list[HExpr]
    kind: str = ""
    ctx: str = ""


@dataclass(eq=False)
class HIntrinsicCall(HExpr):
    """A run-time call of a std ``@intrinsic`` (phase 5b): ``name`` is one of
    ``sema.RUNTIME_INTRINSICS`` -- "mem.leak" (``args[0]`` consumed, no
    code), "mem.uninit" (an undefined ``ty``), "mem.copy" (``dst: *mut T,
    src: *T, n: usize``: ``llvm.memcpy`` of ``n * type_arg.size`` bytes),
    "mem.set" (``dst: *mut u8, v: u8, n: usize``: ``llvm.memset``),
    "mem.from_raw_parts" / "mem.from_raw_parts_mut" (``p, n``: a slice,
    lowered to a ``cir.MakeSlice``),
    "heap.process_state" (the address of a zero-initialized private
    global), "sys.errno_location" (``*mut i32``: the calling thread's errno,
    a call of the C library function the target's <errno.h> names, D-457) and "crypto.secure_zero" (``buf: []mut u8``: a volatile
    ``llvm.memset`` of it to 0, phase 6f).  ``type_arg`` is the explicit element / value type (``T``),
    None when there is none.  Lowered to ``cir.Intrinsic``; the interpreter
    has no meaning for them (C008)."""

    name: str
    args: list[HExpr]
    type_arg: "T.Type | None" = None


@dataclass(eq=False)
class HVectorOp(HExpr):
    """A ``Vector(N, T)`` operation (spec 3.6; phase 5.3, decisions D-319):
    every lane-wise operator, method, conversion, lane read / write and
    memory access of a vector is one of these, ``op`` naming it (the table
    ``sema.VECTOR_OPS``; ``docs/internals.md`` "Vectors").  ``args`` are
    evaluated left to right; ``extra`` holds what is fixed at compile time:
    the ``tuple[int, ...]`` lane indices of "shuffle" / "swizzle", the
    frozen ``comptime.VVector`` of "const".  ``site`` is where a no-panic
    obligation was written: the index of "extract" / "insert" (P005, the
    lane count is the length) and the operator of "shl" / "shr" (P004 on
    the scalar amount); None for every other operation.  Lowered to
    ``cir.VectorOp`` (the ``?V`` / ``bool`` results through explicit
    control flow); the interpreter evaluates every op but none of the
    unchecked memory ones (``charmi0/simdfold.py``)."""

    op: str
    args: list[HExpr]
    extra: object = None
    site: "Span | None" = None


@dataclass(eq=False)
class HMetaValue(HExpr):
    """A frozen code value (a ``Tokens``, ``Token``, ``Group``, ``Span`` or
    ``Ast(K)``; a ``macros`` object) used in comptime code -- a constant or
    comptime parameter of such a type (phase 4e).  Only comptime code
    contains it."""

    value: object


@dataclass(eq=False)
class HOpaque(HExpr):
    """What the generic pre-check cannot type (phase 4b, spec 6.2,
    decisions D-148): a member, method or operator of a value whose type is
    a ``types.ParamType`` (or the untyped ``ANY_FREE``), and a call of a
    generic whose comptime arguments depend on one.  ``reads`` are borrowed
    for the operation (they must be live, nothing is consumed), ``moves``
    are evaluated by value (consumed when not copyable), then ``forget`` --
    the receiver place of a method call, whose receiver kind is unknown --
    stops being tracked by the linearity checker (``cir.Forget``).  ``ty`` is
    ``ANY_FREE`` (or ``never``); in the definition check of a constrained
    generic (phase 4g, decisions D-196) also the type of a constant member
    of a constrained parameter (``W.BUFFERED``: a ``bool`` known only per
    instance) or ``bool`` for a ``satisfies`` decided per instance.  Only
    pre-check functions contain it."""

    reads: list[HExpr] = field(default_factory=list)
    moves: list[HExpr] = field(default_factory=list)
    forget: "HExpr | None" = None


@dataclass(eq=False)
class HMakeEnum(HExpr):
    """Variant ``variant`` of the enum ``ty`` (an ``EnumType``) with its
    payload (None for a unit variant): ``Some(x)``, ``Ok(v)``, ``E.B(x)``,
    ``E.A``, ``.A``, and the ``T -> ?T`` coercion (spec 3.4).  Values of the
    nullable pointer ``?*T`` are never built this way: ``Some(p)`` is an
    ``HCoerce("ptr")`` and ``None`` an ``HNullLit`` (decisions D-067)."""

    variant: int
    payload: HExpr | None


@dataclass(eq=False)
class HErrWiden(HExpr):
    """Widening into an inferred error set (spec 5.1; phase 3c, decisions
    D-124).  ``ty`` is the set ``S`` (an ``EnumType`` with ``error_set``)
    and ``expr`` a value of a user error enum or of another inferred set
    whose variants are all variants of ``S`` (same name, same payload
    type); or ``ty`` is ``Result(T, S)`` and ``expr`` a ``Result(T, E)``
    whose error side widens like that.  Lowering is a by-value ``match``
    over ``expr``'s variants rebuilding each as the variant of ``S`` with
    the same name, moving the payload, so a linear payload is consumed
    exactly once."""

    expr: HExpr


@dataclass(eq=False)
class HErrorName(HExpr):
    """``error.Name`` (phase 3c, decisions D-124): the payload-less variant
    ``name`` of the inferred error set ``ty`` of the function being
    checked, which the expression adds to that set.  Its index is only
    known once the set is resolved, so lowering looks it up by name."""

    name: str


@dataclass(eq=False)
class HMatchArm:
    """One arm: ``pats`` are its or-free alternatives (``p | q`` expanded
    by sema, in order), all binding the same ``HLocal`` objects; ``body`` is
    evaluated with those bindings in scope."""

    pats: list["HPattern"]
    body: HExpr
    span: Span


@dataclass(eq=False)
class HMatch(HExpr):
    """``match scrutinee { arms }``.  Sema has proved the arms exhaustive
    and each alternative reachable (decisions D-068; arms for uninhabited
    payloads may be absent or present, D-073), so lowering may assume that
    a value that matches no earlier alternative matches the last one.

    ``ref_mode`` "" matches by value: ``scrutinee`` is the matched value (a
    place, or a value lowering puts in a temporary); patterns move or copy
    its parts into their bindings and consume the rest (a linear value bound
    to ``_`` is discarded, L006).  ``ref_mode`` "ref" / "mut" matches through
    a reference (``match &x``, ``match r``, decisions D-069): ``scrutinee``
    is the referent place (an ``HDeref``), bindings are ``&T`` / ``&mut T``
    references to the parts and nothing is consumed.  ``match_span`` is the
    ``match`` keyword (L003 at the join), the ``?`` of a desugared try, or
    the ``??`` of a desugared option default (decisions D-111)."""

    scrutinee: HExpr
    arms: list[HMatchArm]
    match_span: Span
    ref_mode: str = ""


@dataclass(eq=False)
class HIndexGet(HExpr):
    """``xs.get(i)`` (spec 5.3): ``Some(&xs[i])`` if ``index < len`` else
    ``None``; ``ty`` is ``?&T``.  ``base`` is a ``&[N]T`` or a ``[]T`` value,
    ``index`` a ``usize``."""

    base: HExpr
    index: HExpr


@dataclass(eq=False)
class HSliceGet(HExpr):
    """``xs.slice(lo, hi)`` (spec 5.3): ``Some(xs[lo..hi])`` if ``lo <= hi <=
    len`` else ``None``; ``ty`` is ``?[]T``.  ``base`` as in ``HIndexGet``."""

    base: HExpr
    lo: HExpr
    hi: HExpr


@dataclass(eq=False)
class HIntConvert(HExpr):
    """``U.try_from(x)`` (``kind`` "try_from", ``ty`` ``?U``: ``None`` if
    the value of ``x`` does not fit in ``U``) or ``x.truncate(U)`` (``kind``
    "truncate", ``ty`` ``U``: the value wrapped modulo 2^bits(U)).  ``expr``
    is an integer (spec 5.2; decisions D-072)."""

    kind: str
    expr: HExpr


@dataclass(eq=False)
class HNumConvert(HExpr):
    """The numeric conversions of phase 5g (decisions D-269): ``U.try_from(x)``
    (``kind`` "try_from", ``ty`` ``?U``) for ``x`` and ``U`` any pair of
    integer / float types where one of them is a float: ``None`` unless the
    value is exactly representable (NaN, infinities, out-of-range and
    non-integral floats give ``None`` for an integer ``U``; a float ``U``
    refuses a value its mantissa cannot hold; NaN and the infinities convert
    between floats); and ``F.round_from(x)`` (``kind`` "round_from", ``ty``
    ``F``): IEEE round to nearest, ties to even, overflow to infinity.
    Integer-to-integer ``try_from`` stays ``HIntConvert``."""

    kind: str
    expr: HExpr


@dataclass(eq=False)
class HCheckedArith(HExpr):
    """``a.checked_add(b)`` and ``checked_sub/mul/div/rem``: ``op`` in
    {"add", "sub", "mul", "div", "rem"}; ``ty`` is ``?T`` with ``T`` the
    operand type; ``None`` on overflow (and division by zero or MIN / -1)."""

    op: str
    lhs: HExpr
    rhs: HExpr


@dataclass(eq=False)
class HIntOp(HExpr):
    """A built-in integer method that lowers to explicit control flow
    (phase 3a; decisions D-116): ``op`` in

    * ``"saturating_add"`` / ``"saturating_sub"`` / ``"saturating_mul"``:
      ``args`` = [a, b]; the exact result clamped to ``ty``'s bounds;
    * ``"shl_wrapping"`` / ``"shr_wrapping"``: ``args`` = [a, amount]; the
      shift by ``amount & (bits - 1)`` (any integer type for ``amount``);
    * ``"min"`` / ``"max"``: ``args`` = [a, b];
    * ``"clamp"``: ``args`` = [x, lo, hi]; ``x.max(lo).min(hi)`` (``hi``
      when ``lo > hi``: never a panic).

    ``ty`` is the receiver's integer type; every argument but a shift amount
    has that type.  The arguments are evaluated once, left to right."""

    op: str
    args: list[HExpr]


@dataclass(eq=False)
class HCall(HExpr):
    """A direct call.  Method calls (and calls of closures and other values
    with a ``call`` method, ``c(x)``; decisions D-091) are desugared into
    this with the receiver first, adjusted as for any method."""

    func: "HFunction | HExtern"
    args: list[HExpr]  # receiver first for desugared method calls


@dataclass(eq=False)
class HCallIndirect(HExpr):
    """A call through a function value (phase 2e, decisions D-090):
    ``callee`` has a ``FnType`` whose ``params`` the ``args`` match and
    whose ``ret`` is ``ty``.  ``callee`` is evaluated first, then the
    arguments left to right."""

    callee: HExpr
    args: list[HExpr]


# Binary op names.  Arithmetic ops are split by their no-panic obligation
# (spec 5.2), which the range analysis on CIR discharges (``ranges.py``,
# phase 3a; decisions D-113):
#   "add" "sub" "mul"           -- must be proven free of overflow (P001)
#   "add_wrap" "sub_wrap" "mul_wrap" -- `+%` `-%` `*%`: no obligation
#   "div" "rem"                  -- divisor must exclude 0 (P002) and, signed,
#                                   MIN / -1 must be excluded (P003)
#   "shl" "shr"                  -- amount must be in [0, bits) (P004); the
#                                   amount may have any integer type (rhs),
#                                   the result has the type of lhs
#   "and" "or" "xor"             -- bitwise
#   "eq" "ne" "lt" "le" "gt" "ge" -- comparisons (signedness from operand type)
#   "land" "lor"                 -- short-circuit `and`/`or` on bool
#   "fadd" "fsub" "fmul" "fdiv"  -- IEEE float arithmetic (never traps, D-056)
#   "ptr_add" "ptr_sub"          -- `p.add(n)` / `p.sub(n)` on a raw pointer
#                                   (unsafe): lhs ``*T``, rhs usize, result ``*T``
# "and" "or" "xor" also apply to bool (non-short-circuit, D-062); "eq"/"ne"
# also to raw pointers and tuples (elementwise, D-059); comparisons to floats.
# Operands have one type, except the amount of "shl"/"shr" and the usize
# rhs of "ptr_add"/"ptr_sub".
BINOPS = {
    "add", "sub", "mul", "add_wrap", "sub_wrap", "mul_wrap", "div", "rem",
    "shl", "shr", "and", "or", "xor", "eq", "ne", "lt", "le", "gt", "ge",
    "land", "lor", "fadd", "fsub", "fmul", "fdiv", "ptr_add", "ptr_sub",
}


@dataclass(eq=False)
class HBinary(HExpr):
    op: str
    lhs: HExpr
    rhs: HExpr
    # The operator token (``ast.Binary.op_span``).  Lowering uses it as the
    # ``merge_span`` of the join block of ``land``/``lor`` (L003 is reported at
    # the `and`/`or` operator) and as the span of the no-panic obligation of
    # an arithmetic op (``cir.OpSite``, P001-P004); None falls back to ``span``.
    op_span: Span | None = None
    # For an operation desugared from a compound assignment ``place op= v``
    # (``HAssign.compound``): the operator as written (``"+="``), which the
    # P001 message names, and the help line sema chose for it (there is no
    # wrapping compound assignment, so it spells out ``v = v +% a``).
    compound: str = ""
    help: str = ""


@dataclass(eq=False)
class HUnary(HExpr):
    """op in {"not" (bool), "bitnot" (~), "neg" (integer negation: must be
    proven free of overflow, P001 at ``span``), "fneg" (float)}."""

    op: str
    operand: HExpr


@dataclass(eq=False)
class HCast(HExpr):
    """Conversion via ``as`` (lossless only, decisions D-025/D-056/D-060):
    integer widening, ``bool`` -> integer, integer -> float when exact,
    ``f32 -> f64``, ``&T`` -> ``*T`` and raw pointer weakening."""

    expr: HExpr


@dataclass(eq=False)
class HCoerce(HExpr):
    """Implicit coercion of ``expr`` to ``ty``.  kind in
    {"never" (never -> any), "mut_to_shared" (&mut T -> &T),
     "ptr" (raw pointer weakening: ``*mut T -> *T``, ``*T -> ?*T``, D-060;
     also ``Some(p)`` of a ``?*T``, D-067), "range" (phase 3b, D-120:
     between an integer type ``T`` and a ``Range(T, lo, hi)``, or two
     ``Range`` types of one ``T`` -- the value is unchanged; ``checked``
     when it may leave the target's bounds, P008 on CIR), "view_shared"
     (phase 4h, D-200: ``dyn I`` -> ``dyn &I``, a shared reborrow of a view
     place, like ``&mut T -> &T``), "slice_shared" (phase 5b: ``[]mut T``
     -> ``[]T``, a shared reborrow of a place)}.
    ``&[N]T -> []T`` is an ``HMakeSlice`` and ``T -> ?T`` an ``HMakeEnum``,
    not HCoerces."""

    expr: HExpr
    kind: str
    checked: bool = False


# ---------------------------------------------------------------------------
# `dyn I` views (phase 4h, spec 3.5 "`dyn I`", decisions D-200..D-203)


@dataclass(eq=False)
class HVTable:
    """The static function table of the concrete type ``concrete`` for the
    interface ``iface`` (a ``types.InterfaceType``), made once per pair by
    sema after monomorphization (``Checker.vtable_for``, decisions D-202) and
    listed in ``HProgram.vtables`` in creation order.  ``methods`` holds one
    function per method slot (``Checker.view_layout``: the members callable
    through a view, in member-table order): the type's own method, or the
    default instantiated for it; ``consts`` one value per constant slot, as
    a constant HIR expression (a literal, ``HFnRef``, ``HStrLit`` /
    ``HStatic``; a slice or aggregate is ``HDeref(HStatic)`` and its slot
    holds the pointer to that static data); ``embeds`` the table of the same
    type for each directly embedded interface, in listing order.  ``name``
    is the table's global's name before codegen makes it unique
    (``vtable.File.Writer``).  ``complete`` is set once every slot is
    filled: a table whose making failed (a default method whose definition
    check reported an error, such as a C003 or a folded P-code, which do
    not stop lowering) stays incomplete and is not in ``HProgram.vtables``;
    a view made while it was being filled (a default making a view of its
    own type) still names it, and lowering leaves such a view without a
    table, as the program is not compiled (phase 4h review)."""

    concrete: Type
    iface: object
    name: str
    methods: list["HFunction"] = field(default_factory=list)
    method_names: list[str] = field(default_factory=list)
    consts: list[HExpr] = field(default_factory=list)
    const_names: list[str] = field(default_factory=list)
    embeds: list["HVTable"] = field(default_factory=list)
    complete: bool = False
    # Phase 5c (decisions D-237): the consuming entries of a type some
    # `linear dyn I(b)` converts, one per `ViewLayout.consumers` member
    # (generated functions), appended after the embedded-table pointers.
    consumers: list["HFunction"] = field(default_factory=list)
    consumer_names: list[str] = field(default_factory=list)
    has_consumers: bool = False


@dataclass(eq=False)
class HMakeView(HExpr):
    """``dyn I(&x)`` / ``dyn I(&mut x)`` (spec 3.5): the view ``ty`` (a
    ``types.DynType``) of the reference ``ref`` (``&T`` / ``&mut T``; a
    ``&mut`` place is reborrowed, decisions D-006) through ``table``.
    ``table`` is None only in a pre-check or definition check (never
    compiled).  The view holds ``ref``'s loans."""

    ref: HExpr
    table: HVTable | None


@dataclass(eq=False)
class HMakeLinearDyn(HMakeView):
    """``linear dyn I(b)`` (spec 3.5; phase 5c, decisions D-235..D-237):
    the ``types.LinearDynType`` ``ty`` made by moving the ``std.mem.Box(T)``
    value ``ref`` (not a reference here) and pairing its words with
    ``table``, ``T``'s table for ``I`` with its consuming slots."""


@dataclass(eq=False)
class HLinearDynView(HMakeView):
    """The view ``ty`` (``dyn I`` / ``dyn &I``) of the value a ``linear
    dyn I`` owns, made from the reference ``ref`` to it (``&ld`` /
    ``&mut ld``; phase 5c): its data pointer and its own table pointer
    (``table`` is None).  It borrows ``ld`` like any view of ``&ld``."""


@dataclass(eq=False)
class HCallView(HExpr):
    """``v.m(args)`` through a view (spec 3.5 "What it can call"): calls the
    function in method slot ``slot`` of ``view``'s table with the erased
    reference as the receiver.  ``view`` is a view-typed place or value
    (auto-dereferenced); a ``&mut Self`` method (``mut``) reborrows a
    mutable view place, a ``&Self`` one reborrows it shared (D-006).
    ``params`` are the member's parameter types after the receiver (they
    never mention ``Self``), ``ty`` its result; ``iface`` / ``name`` the
    interface and member (for messages and tools)."""

    view: HExpr
    slot: int
    args: list[HExpr]
    iface: object
    name: str
    mut: bool
    params: list[Type] = field(default_factory=list)
    is_unsafe: bool = False
    # Phase 5c (decisions D-237): a consuming call through a `linear dyn`
    # (``view`` is the moved ``linear dyn`` value, ``slot`` its consuming
    # slot, ``ViewLayout.consumers`` order).
    consumes: bool = False


@dataclass(eq=False)
class HViewConst(HExpr):
    """``v.NAME`` for an associated constant read through a view: constant
    slot ``index`` of ``view``'s table.  A scalar or reference constant is
    the slot's value (``ty``); a slice or aggregate one is a pointer to
    static data (``ty`` ``&T``), which sema wraps in an ``HDeref``."""

    view: HExpr
    index: int
    name: str


@dataclass(eq=False)
class HUpcast(HExpr):
    """``dyn J(v)`` for a view ``v`` of an interface that embeds ``J``
    (spec 3.5 "Upcasts"): the view ``ty`` of the same reference through
    the table of ``J``, reached by following ``path`` -- indices into the
    ``embeds`` of each table (empty: ``J`` is ``v``'s interface).  Keeps
    ``v``'s receiver kind; a mutable view place is reborrowed."""

    view: HExpr
    path: list[int] = field(default_factory=list)


@dataclass(eq=False)
class HStructLit(HExpr):
    """All fields present, in declaration order: ``fields[i]`` initializes field i.

    A union literal (phase 6a, decisions D-332) names exactly one member:
    ``union_member`` is its index and ``fields`` holds its one value (-1 for
    a struct)."""

    struct: StructType
    fields: list[HExpr]
    union_member: int = -1


@dataclass(eq=False)
class HBlock(HExpr):
    stmts: list["HStmt"]
    tail: HExpr | None  # None -> value is {} (void), or never if a stmt diverges
    end_span: Span  # closing `}`: scope-end point for StorageDead / L001
    is_unsafe: bool = False
    # Phase 4f (decisions D-188): an `unsafe` block whose `unsafe` keyword a
    # macro's `quote` made (one the caller wrote inside an argument stays
    # the caller's: None).
    macro_origin: MacroOrigin | None = None


@dataclass(eq=False)
class HIf(HExpr):
    """``if_span`` is the span of the ``if`` keyword (L003 is reported there)."""

    cond: HExpr
    then: HBlock
    else_: "HBlock | HIf | None"
    if_span: Span
    # Phase 5.3 (decisions D-325): the condition is a `std.arch.cpu_has` of
    # another architecture's feature, the constant `false`: only the `else`
    # side is lowered (the `then` side was checked, and may call that
    # architecture's `@target_features` functions).
    dead_then: bool = False


@dataclass(eq=False)
class HLoop(HExpr):
    """``loop { ... }``; ty is the break-value type, void, or never if no break."""

    body: HBlock
    kw_span: Span  # the `loop` keyword (L004 reported here)


@dataclass(eq=False)
class HWhile(HExpr):
    cond: HExpr
    body: HBlock
    kw_span: Span  # the `while` keyword (L004 reported here)


@dataclass(eq=False)
class HFor(HExpr):
    """``for pattern in iterable { body }`` (spec 5.3; decisions D-079,
    D-080); ``ty`` is void.  The iterable (or the two bounds) is evaluated
    once, before the loop; a hidden ``usize`` (for ranges: ``elem`` typed)
    counter runs from the start while it is below the length, so every
    element access is in range by construction (no P005, no P001).

    ``kind``:

    * ``"range"``: ``for i in lo..hi``; ``lo`` and ``hi`` have the integer
      type ``elem`` (the loop variable's type), ``iterable`` is None.  Empty
      when ``lo >= hi``; the counter is incremented only after an iteration
      with ``counter < hi``, so it never overflows.
    * ``"array"``: ``iterable`` is an array value or place ``[N]T`` taken by
      value (``elem`` = ``T``): copied if copyable, else moved -- the loop
      takes the elements one by one and must take all of them.
    * ``"view"``: ``iterable`` is a ``[]T`` or ``&[N]T`` value.
    * ``"mut"``: ``iterable`` is a ``&mut [N]T`` value (a ``&mut`` place is
      wrapped by sema in an explicit reborrow ``HAddrOf(HDeref(r), mut)``).
    * ``"tokens"`` (phase 4e, comptime code only): ``iterable`` is a
      ``Tokens`` value, ``elem`` the built-in ``TokenTree``.
    * ``"iter"`` (phase 5d, decisions D-244): ``iterable`` is an iterator
      value, or a reborrowed ``&mut it``, whose type declares ``next(self:
      &mut Self) ?X`` (``elem`` = ``X``).  It is held in ``hidden`` (a
      ``var``); ``step`` is the ``match hidden.next() { Some(pattern) =>
      body, None => break }`` sema built, which lowering runs as the body of
      an endless loop (``continue`` goes back to the ``next()`` call).
      ``body`` is an empty block (the real one is inside ``step``).
    * ``"drain"`` (phase 5d, D-244): ``iterable`` is a by-value iterator
      whose ``next(self: Self)`` returns a two-variant enum ``Item(X,
      Self)`` / ``Done(D)``; ``step`` is ``match hidden.next() {
      Item((pattern, rest)) => { hidden = rest; body }, Done(d) => break d
      }``, and the loop's value (``ty``) is ``D``: every other ``for`` is
      void.  A ``break`` / ``return`` / ``?`` in the body leaves ``hidden``
      live (L001).

    ``pattern`` matches each element; ``mode`` is its binding mode:
    ``"value"`` (copies or moves of the element), ``"ref"`` / ``"mut"``
    (bindings are references into the element, decisions D-069).
    ``index_pat`` is the pattern of the element index for
    ``for (i, x) in xs.enumerate()`` (by value, type ``usize``), else None.
    ``kw_span`` is the ``for`` keyword (L004 at the loop header, L003 at
    the exit).  ``var_ty`` is the loop variable's type for ``"range"``:
    ``Range(elem, lo, hi)`` when both bounds are constants with ``lo <
    hi`` (phase 3b, decisions D-122), else ``elem``; the hidden counter
    keeps the type ``elem`` (it reaches ``hi``)."""

    kind: str
    iterable: HExpr | None
    lo: HExpr | None
    hi: HExpr | None
    elem: Type
    pattern: "HPattern"
    index_pat: "HPattern | None"
    mode: str
    body: HBlock
    kw_span: Span
    var_ty: "Type | None" = None
    hidden: "HLocal | None" = None  # "iter" / "drain": the iterator's local
    step: "HExpr | None" = None  # "iter" / "drain": one round (see above)


@dataclass(eq=False)
class HUnrolled(HExpr):
    """A ``comptime for`` / ``inline for`` (phase 4c, spec 6.1, decisions
    D-156) unrolled by sema: ``blocks[k]`` is the body checked for iteration
    ``k`` (its loop pattern bound to that element as constants), run in
    order; ``ty`` is void.  A ``continue`` in ``blocks[k]`` jumps to
    ``blocks[k + 1]`` (or past the last one), a ``break`` past the last one
    (``HBreak`` / ``HContinue`` target this node); there is no back edge.
    ``kw_span`` is the ``comptime for`` / ``inline for`` keywords (the exit's
    ``merge_span``); ``labels[k]`` names iteration ``k`` (``f = x``) for
    diagnostics; ``bindings`` holds each name of the loop pattern (its span)
    with the type of the constants it binds (for tools, decisions D-161)."""

    blocks: list["HBlock"]
    kw_span: Span
    labels: list[str] = field(default_factory=list)
    bindings: list[tuple[Span, Type]] = field(default_factory=list)


@dataclass(eq=False)
class HBreak(HExpr):
    """ty is never.  ``target`` is the HLoop/HWhile/HFor/HUnrolled being exited."""

    value: HExpr | None
    target: "HLoop | HWhile | HFor | HUnrolled"


@dataclass(eq=False)
class HContinue(HExpr):
    target: "HLoop | HWhile | HFor | HUnrolled"


@dataclass(eq=False)
class HReturn(HExpr):
    value: HExpr | None
    # Phase 5.1 (decisions D-290): an error exit, which runs the pending
    # `errdefer`s -- the failure arm of a `?` / `try`, `return Err(..)`,
    # `return None` in a `?T` function.
    error_exit: bool = False


# ---------------------------------------------------------------------------
# Statements


@dataclass(eq=False)
class HStmt:
    span: Span


@dataclass(eq=False)
class HLet(HStmt):
    pattern: "HPattern"
    init: HExpr


@dataclass(eq=False)
class HAssign(HStmt):
    """``place = value``.  Compound assignments are desugared by sema into
    ``place = place <op> value`` with the op checked like a binary op.

    ``compound`` is True for such a desugared ``place op= v``: ``value`` is
    then an ``HBinary`` whose ``lhs`` reads ``place`` (a simple place, no
    calls).  Lowering evaluates ``v`` (the ``rhs``) first and then reads and
    writes ``place`` with nothing in between, so the read and the write name
    the same place even if ``v`` re-points a reference the place goes through
    (decisions D-050).

    ``raw_owned`` (phase 4b, decisions D-150): ``p.write(x)`` on a raw
    pointer -- ``place`` is ``*p``, memory the pointer owns that holds no
    value, so writing a linear value there overwrites nothing (no L005); it
    lowers to one ``cir.Assign`` marked ``raw``."""

    place: HExpr
    value: HExpr
    compound: bool = False
    raw_owned: bool = False


@dataclass(eq=False)
class HExprStmt(HStmt):
    expr: HExpr  # its value is discarded


@dataclass(eq=False)
class HDefer(HStmt):
    """``defer { body }`` (spec 4.6; decisions D-081): ``body`` (void) runs at
    every exit of the enclosing block that comes after this statement --
    its normal end, ``return``, ``break``, ``continue`` and ``?`` -- in
    reverse order of declaration, interleaved with the ``StorageDead`` of
    the block's locals (a defer runs while every local declared before it
    is still live).  Sema guarantees that ``body`` mentions no linear value
    (L010; places behind a reference are not mentions, D-082), that no
    ``return`` / ``?`` / ``break`` / ``continue`` leaves it (T024), and that
    no jump inside it runs a nested defer (T025, D-082), so lowering may
    copy it to every exit and each copy holds one copy of every nested
    defer."""

    body: HBlock


@dataclass(eq=False)
class HErrDefer(HStmt):
    """``errdefer <call>`` (phase 5.1, decisions D-290): ``call`` (its value
    discarded; sema reports a linear one, L006) runs at the *error exits*
    of the enclosing block that come after this statement -- an
    ``HReturn`` with ``error_exit`` set -- in reverse order of declaration
    together with the block's ``defer`` bodies; its normal end, ``break``
    and ``continue`` skip it.  ``named``: the linear places the call
    moves (a ``self: Self`` receiver, a by-value argument), each a local
    or a field path of one, in evaluation order; the linearity checker
    disarms a copy whose named places were all consumed already (L012 for
    a mix).  Sema guarantees no ``return`` / ``?`` / ``break`` /
    ``continue`` leaves ``call`` (T038)."""

    call: HExpr
    named: list[HExpr]
    kw_span: Span


# ---------------------------------------------------------------------------
# Patterns.  ``ty`` is the type of the value the pattern matches (in a
# by-reference match: of the referent part, decisions D-069).  ``let``
# patterns are irrefutable (sema checks it); ``match`` alternatives are
# or-free (sema expands ``p | q``).


@dataclass(eq=False)
class HPattern:
    span: Span
    ty: Type


@dataclass(eq=False)
class HPatBind(HPattern):
    """Binds the matched part: ``local.ty`` is ``ty`` (by value) or a
    reference to it (by-reference match)."""

    local: HLocal


@dataclass(eq=False)
class HPatLit(HPattern):
    """An integer (also char/byte, negative) or bool literal, or a constant
    of such a type: matches values equal to ``value`` (bool as 0/1)."""

    value: int


@dataclass(eq=False)
class HPatVariant(HPattern):
    """Variant ``variant`` of the enum-like ``ty`` (an ``EnumType`` or
    ``?*T``); ``sub`` matches its payload (None exactly for unit variants)."""

    variant: int
    sub: "HPattern | None"


@dataclass(eq=False)
class HPatWild(HPattern):
    """``_``: discards the matched value (L006 if linear)."""


@dataclass(eq=False)
class HPatTuple(HPattern):
    """Destructures a tuple: ``elems[i]`` is the pattern for element i (same
    arity as ``ty``).  Consumes the value (decisions D-059).
    ``drain_item``: the ``(element, rest)`` payload of a drain ``for``'s
    ``Item`` (phase 5d, D-244), whose element pattern is the loop's own
    (L006 names the loop variable, decisions D-246)."""

    elems: list[HPattern]
    drain_item: bool = False


@dataclass(eq=False)
class HPatStruct(HPattern):
    """Destructures every field: ``fields[i]`` is the pattern for field i
    (omitted fields in the source become HPatWild).  Consumes the value."""

    struct: StructType
    fields: list[HPattern]


def is_place(e: HExpr) -> bool:
    if isinstance(e, HLocalRef):
        return True
    if isinstance(e, HDeref):
        return not e.raw_owned  # `p.read()` is a value (D-150)
    if isinstance(e, HIndex) and isinstance(e.base.ty, SliceType):
        return True  # memory the slice borrows, like `*r` (decisions D-119)
    if isinstance(e, HField) or isinstance(e, HIndex):
        return is_place(e.base)
    return False


def stmt_children(s: HStmt) -> list[HExpr]:
    """The expressions a statement evaluates (a ``defer`` body counts: it
    runs at the scope's exits)."""
    if isinstance(s, HLet):
        return [s.init]
    if isinstance(s, HAssign):
        return [s.place, s.value]
    if isinstance(s, HExprStmt):
        return [s.expr]
    if isinstance(s, HDefer):
        return [s.body]
    if isinstance(s, HErrDefer):
        return [s.call]
    raise TypeError(f"unknown HIR statement {s!r}")


def quote_children(parts: list, out: list[HExpr]) -> None:
    """The expressions of a ``quote`` template, in order: each splice, and
    each repetition's drivers before its parts."""
    for p in parts:
        if isinstance(p, HQuoteSplice):
            out.append(p.expr)
        elif isinstance(p, HQuoteGroup):
            quote_children(p.parts, out)
        elif isinstance(p, HQuoteRepeat):
            for d in p.drivers:
                out.append(d)
            quote_children(p.parts, out)


def expr_children(e: HExpr) -> list[HExpr]:
    """The direct sub-expressions of ``e`` (statements of a block are
    expanded with ``stmt_children``), in evaluation order where it is
    fixed.  Leaves (literals, ``HLocalRef``, ``HContinue``) have none."""
    if isinstance(e, HField) or isinstance(e, HDeref):
        return [e.base]
    if isinstance(e, HIndex):
        return [e.base, e.index]
    if isinstance(e, HAddrOf):
        return [e.place]
    if isinstance(e, HRawAddr):
        return [e.place]
    if isinstance(e, HMakeSlice):
        return [e.ptr]
    if isinstance(e, HSubslice):
        out6: list[HExpr] = [e.base]
        if e.lo is not None:
            out6.append(e.lo)
        if e.hi is not None:
            out6.append(e.hi)
        return out6
    if isinstance(e, HTupleLit) or isinstance(e, HArrayLit):
        return list(e.elems)
    if isinstance(e, HArrayRepeat):
        return [e.base]
    if isinstance(e, HBitCast):
        return [e.expr]
    if isinstance(e, HCall):
        return list(e.args)
    if isinstance(e, HCallIndirect):
        out5: list[HExpr] = [e.callee]
        for a in e.args:
            out5.append(a)
        return out5
    if isinstance(e, HBinary):
        return [e.lhs, e.rhs]
    if isinstance(e, HUnary):
        return [e.operand]
    if isinstance(e, HCast) or isinstance(e, HCoerce):
        return [e.expr]
    if isinstance(e, HMakeView):
        return [e.ref]
    if isinstance(e, HCallView):
        out12: list[HExpr] = [e.view]
        for a in e.args:
            out12.append(a)
        return out12
    if isinstance(e, HViewConst) or isinstance(e, HUpcast):
        return [e.view]
    if isinstance(e, HStructLit):
        return list(e.fields)
    if isinstance(e, HMakeEnum):
        if e.payload is not None:
            return [e.payload]
        return []
    if isinstance(e, HErrWiden):
        return [e.expr]
    if isinstance(e, HMatch):
        out3: list[HExpr] = [e.scrutinee]
        for arm in e.arms:
            out3.append(arm.body)
        return out3
    if isinstance(e, HIndexGet):
        return [e.base, e.index]
    if isinstance(e, HSliceGet):
        return [e.base, e.lo, e.hi]
    if isinstance(e, HIntConvert) or isinstance(e, HNumConvert):
        return [e.expr]
    if isinstance(e, HCheckedArith):
        return [e.lhs, e.rhs]
    if isinstance(e, HVectorOp) or isinstance(e, HIntrinsicCall):
        return list(e.args)
    if isinstance(e, HIntOp):
        return list(e.args)
    if isinstance(e, HComptimeBuiltin):
        return list(e.args)
    if isinstance(e, HTypeOp):
        out8: list[HExpr] = []
        for o in e.operands:
            out8.append(o)
        if e.length is not None:
            out8.append(e.length)
        return out8
    if isinstance(e, HDynCall):
        return list(e.args)
    if isinstance(e, HReflect):
        out9: list[HExpr] = [e.operand]
        if e.arg is not None:
            out9.append(e.arg)
        return out9
    if isinstance(e, HUnrolled):
        out10: list[HExpr] = []
        for b in e.blocks:
            out10.append(b)
        return out10
    if isinstance(e, HMeta):
        return list(e.args)
    if isinstance(e, HQuote):
        out11: list[HExpr] = []
        quote_children(e.parts, out11)
        return out11
    if isinstance(e, HOpaque):
        out7: list[HExpr] = []
        for r in e.reads:
            out7.append(r)
        for m in e.moves:
            out7.append(m)
        return out7
    if isinstance(e, HBlock):
        out: list[HExpr] = []
        for s in e.stmts:
            for c in stmt_children(s):
                out.append(c)
        if e.tail is not None:
            out.append(e.tail)
        return out
    if isinstance(e, HIf):
        out2: list[HExpr] = [e.cond, e.then]
        if e.else_ is not None:
            out2.append(e.else_)
        return out2
    if isinstance(e, HLoop):
        return [e.body]
    if isinstance(e, HWhile):
        return [e.cond, e.body]
    if isinstance(e, HFor):
        out4: list[HExpr] = []
        if e.iterable is not None:
            out4.append(e.iterable)
        if e.lo is not None:
            out4.append(e.lo)
        if e.hi is not None:
            out4.append(e.hi)
        out4.append(e.body)
        return out4
    if isinstance(e, HBreak) or isinstance(e, HReturn):
        if e.value is not None:
            return [e.value]
        return []
    return []


# ---------------------------------------------------------------------------
# `unsafe` sites, for Phase 7's `charmi audit` (phase 4f, decisions D-188)


@dataclass(eq=False)
class UnsafeSite:
    """One ``unsafe`` block or ``unsafe fn`` (``charmi0 audit``, spec 7.1):
    ``kind`` "block" / "fn", its span (the block, or the function's name),
    ``function`` the name of the first function instance holding it (an
    instance's display name, ``List(u8).push``), and ``origin``, set when a
    macro's ``quote`` made the ``unsafe`` keyword.  Phase 7b (decisions
    D-430): one site per (span, origin) however many instances hold it --
    ``instances`` is the number of run-time function instances (closure
    calls included) that do, 0 for a site only the generic pre-check or a
    comptime-only function saw; ``comptime``: only comptime-only functions
    (macros, functions returning ``Tokens`` / ``type``) hold it."""

    kind: str
    span: Span
    function: str
    origin: MacroOrigin | None
    instances: int = 0
    comptime: bool = False
    # How many blocks one expansion made at this span (a macro's `$( unsafe
    # { .. } )*` repeated three times has the same span, three blocks;
    # phase 7b, decisions D-439); 1 for anything else.
    copies: int = 1


def unsafe_site_key(kind: str, span: Span, origin: MacroOrigin | None) -> tuple:
    """What makes two sightings one site: the file, the range and the
    macro-made origin (the macro and the call it expanded at)."""
    if origin is None:
        return (kind, span.file.path, span.start, span.end, "", 0, 0)
    return (kind, span.file.path, span.start, span.end, origin.macro, origin.def_span.start, origin.call.start)


def unsafe_sites(prog: HProgram) -> list[UnsafeSite]:
    """Every ``unsafe`` block and ``unsafe fn`` of the program, once each
    (``UnsafeSite``): first those of the run-time functions (closures
    included) in program order, each function's blocks in source order,
    then those only a generic's pre-check saw (``prechecks``), then those
    only comptime-only functions hold (``comptime_fns``).  The input of
    ``charmi0 audit`` (spec 7.1) and of the language server's lens."""
    out: list[UnsafeSite] = []
    by_key: dict[tuple, UnsafeSite] = {}
    seen_in: dict[tuple, set[int]] = {}
    groups: list[tuple[list[HFunction], str]] = [(prog.functions, "run"), (prog.prechecks, "pre"),
                                                 (prog.comptime_fns, "comptime")]
    for fns, how in groups:
        for fn in fns:
            found: list[tuple[str, Span, MacroOrigin | None]] = []
            if fn.is_unsafe and fn.closure_of is None:
                sp = fn.name_span if fn.name_span is not None else fn.span
                found.append(("fn", sp, fn.macro_origin))
            for b in fn.unsafe_blocks:
                found.append(("block", b.span, b.macro_origin))
            in_fn: dict[tuple, int] = {}
            for kind, sp, origin in found:
                key = unsafe_site_key(kind, sp, origin)
                in_fn[key] = in_fn.get(key, 0) + 1
                site = by_key.get(key)
                if site is None:
                    site = UnsafeSite(kind, sp, fn.name, origin, 0, how == "comptime")
                    by_key[key] = site
                    seen_in[key] = set()
                    out.append(site)
                if how != "comptime":
                    site.comptime = False
                if in_fn[key] > site.copies:
                    site.copies = in_fn[key]
                if how == "run" and id(fn) not in seen_in[key]:
                    seen_in[key].add(id(fn))
                    site.instances += 1
    in_const: dict[tuple, int] = {}
    for b in prog.const_unsafe_blocks:
        origin = b.macro_origin
        if origin is None:
            continue
        key = unsafe_site_key("block", b.span, origin)
        in_const[key] = in_const.get(key, 0) + 1
        site = by_key.get(key)
        if site is None:
            site = UnsafeSite("block", b.span, origin.macro, origin, 0, True)
            by_key[key] = site
            out.append(site)
        if in_const[key] > site.copies:
            site.copies = in_const[key]
    return out


# ---------------------------------------------------------------------------
# The HIR dump (`check --dump-hir`, phase 8g, decisions D-680)

# Fields that refer to a node printed elsewhere: printed as ``Kind@L:C``.
HIR_REF_FIELDS = {("HBreak", "target"), ("HContinue", "target"), ("HFunction", "unsafe_blocks")}
HIR_DUMP_WIDTH = 100


class HirPending:
    """A node ``hir_tree`` has not expanded yet (``ref``: printed as a
    reference; ``full_local``: an ``HLocal`` printed with its fields)."""

    def __init__(self, obj: object, full_local: bool = False):
        self.obj = obj
        self.full_local = full_local


def hir_span(sp: object) -> str:
    if sp is None:
        return "_"
    return f"{sp.line}:{sp.col}"


def hir_head(o: object) -> str:
    name = type(o).__name__
    if name.startswith("H"):
        name = name[1:]
    sp = getattr(o, "span", None)
    if sp is None:
        return name
    return name + "@" + hir_span(sp)


def hir_atom(v: object, ref: bool) -> object:
    """A field value: an atom, a list, or a ``HirPending`` child."""
    from . import types as T
    from .diagnostics import Span as DSpan
    from .lexer import dump_value
    if v is None:
        return "_"
    if isinstance(v, (bool, int, float, str, bytes)):
        return dump_value(v)
    if isinstance(v, T.Type):
        return str(v)
    if isinstance(v, DSpan):
        return hir_span(v)
    if isinstance(v, HLocal):
        return f"{v.name}#{v.id}"
    if isinstance(v, HFunction):
        return "fn:" + v.name
    if isinstance(v, HExtern):
        return "extern:" + v.name
    if isinstance(v, HVTable):
        return "vtable:" + v.name
    if isinstance(v, (list, tuple)):
        return [hir_atom(x, ref) for x in v]
    if isinstance(v, (HExpr, HStmt, HPattern, HMatchArm, HQuoteTok, HQuoteGroup, HQuoteSplice,
                      HQuoteRepeat, MacroOrigin)):
        if ref:
            return hir_head(v)
        return HirPending(v)
    return "#" + type(v).__name__


def hir_fields_tree(o: object, t: list, skip: tuple[str, ...]) -> None:
    """``o``'s fields in declaration order: the required ones positional,
    the defaulted ones as ``(name value)`` when not at their default."""
    import dataclasses
    cls = type(o).__name__
    for f in dataclasses.fields(o):
        if f.name in skip:
            continue
        v = getattr(o, f.name)
        ref = (cls, f.name) in HIR_REF_FIELDS
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
            if cls == "HFunction" and f.name == "params":
                t.append([hir_atom(x, False) for x in v])
            else:
                t.append(hir_atom(v, ref))
            continue
        if f.default_factory is not dataclasses.MISSING:
            dflt = f.default_factory()
        else:
            dflt = f.default
        if type(v) is type(dflt) and v == dflt:
            continue
        if v is None and dflt is None:
            continue
        if cls == "HFunction" and f.name == "locals":
            t.append(["locals"] + [HirPending(x, True) for x in v])
            continue
        t.append([f.name, hir_atom(v, ref)])


def hir_tree(o: object, full_local: bool) -> object:
    if isinstance(o, HLocal):
        t: list = [f"local {o.name}#{o.id}", str(o.ty)]
        if o.mutable:
            t.append("mut")
        if o.is_param:
            t.append("param")
        if o.topic:
            t.append("topic")
        if o.hygiene != 0:
            t.append(f"hygiene={o.hygiene}")
        return t
    t = [hir_head(o)]
    skip: tuple[str, ...] = ("span",)
    if isinstance(o, (HExpr, HPattern)):
        t.append(str(o.ty))
        skip = ("span", "ty")
    elif isinstance(o, HFunction):
        t = ["fn", dump_text(o.name)]
        skip = ("name", "span")
    hir_fields_tree(o, t, skip)
    return t


def dump_text(s: str) -> str:
    from .lexer import dump_value
    return dump_value(s)


def hir_expand(top: list) -> list:
    """Expands every ``HirPending`` in ``top`` (a work list, no recursion)."""
    work: list[list] = [top]
    while len(work) > 0:
        lst = work.pop()
        i = 0
        while i < len(lst):
            x = lst[i]
            if isinstance(x, HirPending):
                x = hir_tree(x.obj, x.full_local)
            lst[i] = x
            if isinstance(x, list):
                work.append(x)
            i += 1
    return top


def program_trees(prog: HProgram) -> list:
    """The top-level entries of the HIR dump, in ``HProgram`` order."""
    out: list = []
    for fn in prog.functions:
        out.append(HirPending(fn))
    for ext in prog.externs:
        t: list = ["extern", dump_text(ext.name), [str(p) for p in ext.params], str(ext.ret)]
        if ext.variadic:
            t.append("variadic")
        if ext.abi != "c":
            t.append(["abi", dump_text(ext.abi)])
        if ext.stack_hint != -1:
            t.append(["stack_hint", str(ext.stack_hint)])
        out.append(t)
    for st in prog.structs:
        out.append(["struct", str(st)])
    if prog.main is not None:
        out.append(["main", dump_text(prog.main.name)])
    if len(prog.link_libs) > 0:
        out.append(["link_libs"] + [dump_text(s) for s in prog.link_libs])
    for en in prog.enums:
        out.append(["enum", str(en)])
    if not prog.lowerable:
        out.append(["lowerable", "false"])
    for fn in prog.prechecks:
        out.append(["precheck", HirPending(fn)])
    for vt in prog.vtables:
        t = ["vtable", dump_text(vt.name), str(vt.concrete),
             ["methods"] + [hir_atom(m, True) for m in vt.methods],
             ["method_names"] + [dump_text(n) for n in vt.method_names],
             ["consts"] + [HirPending(c) for c in vt.consts],
             ["const_names"] + [dump_text(n) for n in vt.const_names],
             ["embeds"] + [hir_atom(e, True) for e in vt.embeds]]
        if vt.has_consumers:
            t.append(["consumers"] + [hir_atom(m, True) for m in vt.consumers])
            t.append(["consumer_names"] + [dump_text(n) for n in vt.consumer_names])
        out.append(t)
    for ts in prog.tests:
        out.append(["test", dump_text(ts.name), dump_text(ts.module), "fn:" + ts.function.name, hir_span(ts.span)])
    if prog.test_main is not None:
        out.append(["test_main", dump_text(prog.test_main.name)])
    for fn in prog.pub_const_fns:
        out.append(["pub_const_fn", dump_text(fn.name)])
    for path, real, size in prog.embedded_files:
        out.append(["embedded_file", dump_text(path), str(size)])
    for b in prog.const_unsafe_blocks:
        out.append(["const_unsafe_block", hir_head(b)])
    return out


def format_program(prog: HProgram) -> str:
    """`check --dump-hir` (phase 8g, decisions D-680): one S-expression
    per top-level entry (``program_trees``), pretty-printed like
    ``--emit-ast`` (``parser.format_pretty``, width 100).  A node is
    ``Kind@LINE:COL`` (the class name without its ``H``), its type for an
    expression or pattern, its required fields in declaration order, then
    each defaulted field not at its default as ``(name value)``.  Values:
    ``lexer.dump_value`` for scalars and text, ``str`` of a type,
    ``LINE:COL`` of a span, ``name#id`` of a local (a function's
    ``locals`` in full), ``fn:NAME`` / ``extern:NAME`` / ``vtable:NAME``
    for a function, extern or table, ``Kind@LINE:COL`` for a reference to
    a node printed elsewhere (a ``break`` target, a function's unsafe
    blocks), ``#Class`` for comptime objects."""
    from .parser import format_pretty
    out: list[str] = []
    for t in hir_expand(program_trees(prog)):
        out.append(format_pretty(t, 0, HIR_DUMP_WIDTH) + "\n")
    return "".join(out)
