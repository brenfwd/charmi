# driver/build/: building a package

Layer 8.  Depends on: every layer below, `jobs`, `driver/session`, `driver/cache`.  Milestone 1 (one
package, the development profile, host target), 4 (profiles, cross targets), 6 (steps, generators, C sources).
Behaviour: section 7.6 and 8.3 of the specification, the tooling documentation, and
`compiler/inventory/std-contract.md` sections 3-5.

## Owns

- The commands `check`, `build`, `run` and their flags (every flag the inventory lists, each implemented or
  explicitly reported as not available: no flag is silently ignored).
- **Profiles**: development, release, small and user-defined ones with inheritance; optimization level, debug
  information, back end choice, leak checking, sanitizers.
- **Targets**: the host and cross targets; where their C runtime and vendored libraries come from (the
  toolchain cache that the repository's setup builds); `--cpu` and features, with `native` resolved once here.
- **Outputs**: `target/<profile>/<triple>/` layout, the executable, and the `--emit-*` artifacts.  `--emit-llvm`
  for a native-backend build says that the build used the native back end and how to get LLVM output.
- **Build steps and generators** (section 7.6).  The steps of `@embed_dir` calls run (`steps`, `stepkey`).  Left:
  `[[build.step]]` entries of a manifest, which are read and never run (`compiler/charmi.toml` has one, whose copy
  `./x` makes).  They run before the program is read, since `@embed_file` can name what they make: from
  `pkg.assemble_parts`, which has the manifests, their positions and `runs_steps`, on `steps.Runner` with a
  `StepView` whose directory is the package's.  First the copy in `compiler/charmi.toml` must replace its output in
  one step: the land gate's `test` and `selfbuild` compile the compiler side by side, uncached, so each would delete
  the tree the other reads.  Also left: a step of a member of the workspace whose root is above the package built (refused unless
  `allow_dep_steps` lists it); the language server's note at a directory whose step would run; generators.
- **C in a package**: compiling C sources and linking vendored C libraries as the documentation describes;
  **header probing** (section 8.3: facts taken from the target's C headers by running the preprocessor or
  compiling a probe, cached).
- **Shard assignment** for the back ends: functions grouped by module and stable hash into a number of shards
  suited to the profile.
- Status lines and progress on a terminal, `--verbose`, the JSON event stream.  `--timings` prints the stages
  (`parse`, `sema`, then `analyses` or `code`; `driver.session.timings`) and `CHARMI_PHASE_TIMES` appends their
  JSON line; still to do from docs/tooling.md: `sema`'s steps, its ten slowest bodies and modules, and the cache
  and work counters in the JSON line.
- **The start-up module and the link** (specification 10.3.1 rule 11, 8.3): `compiler/runtime/start.charmi` is
  added to the module set of every program that links (it is outside the package's `src/`, so the compiler's
  own build never compiles it) and compiled by the program's back end; its object is `Request.runtime` of
  `backend.link.plan`.  The generated C `main` (`sema/entry`) calls its `start_up(main_stack, run, arg)`.  The
  driver fills the rest of the `Request` (objects in shard order, `@link` names in module order, the vendored
  libraries of the target's cache, `--link-arg` words, `--main-stack`, `--no-pie`, debug information, LTO, the
  output), the `Roots` (the target's LLVM-libc `lib`, the deps cache, the SDK and compiler-rt on macOS), the
  `Linker` (`CHARMI_LINKER=cc` gives `Driver` with `$CC`, `zig cc -target T` for a cross target, `clang` or
  `cc`) and the `extern "c"` functions (`ExternDecl`), runs `backend.link.run.link`, prints the plan's text
  under `--verbose`, and turns `Reported` diagnostics into places.  Acceptance moved here: hello-world and a
  program using each vendored library build as static-pie executables that start at `charmi_entry` and run
  (needs the lowering of 10.1's `start.*` and `rt.*` intrinsics), and `backend.link.stack.frame_sizes` feeds
  the stack-bound check.
- **The start-up module** (spec 10.3.1 rule 11): the compiler's `runtime/start.charmi` is added to every program
  it links, at the path `sema.builtin.intrinsics.START_UP_MODULE` (`charmi.start`), in the package
  `project.refs.START_UP_PACKAGE`, which only the compiler supplies: no dependency may take the name, and a
  module of the package's own roots below `charmi` is refused, so no other module can claim the path.  Its
  root is looked up before the package's own roots.

## Invariants

- What gets built depends on the settings and the sources only; the layout under `targets/` is a function of
  them.
- Every external program this directory runs (a C compiler, a build step) is recorded with its inputs in the
  input log.

## Acceptance

- The build-related command-line suites (class a of the test inventory) with the new binary.
- Each flag in the inventory has a test or an entry in a table of flags with the reason it has none.
- Cross-building the corpus's portable subset for each target and running it where an emulator or host is
  available.

## Not implemented yet in the object path (each stops the build as not implemented, naming it)

- Generic instances and `dyn` views are built: instances are reached, lowered and named as functions; method tables
  are defined from `Satisfies` fillers (`compile.add_table`), with the tables of embedded interfaces.
- Method tables: an interface default method as a filler, and an associated constant (the evaluator's `const_value`
  is not wired: `sema.wire` owns it).
- Analyses (`driver.build.analyze`): per function, with no callee summaries (`NoCallees`) and no consumer names; the
  diagnostics of a function the analyses reject stop the build instead of being rendered.  The scheduler over the
  call graph (summaries bottom-up) and the rendering belong to the build's later stage.
- Data objects of lowered functions, function values in frozen objects, `for` over arrays, slices and iterators and
  generic types written as type functions (`sema/body`, the evaluator).
- Borrow promises (`driver.build.analyze.BorrowCallees`): only a function's own `@noescape` parameters are
  promised.  The promises of an interface member it implements ("implements `Sink.put`") and of a `fn` type it
  is coerced to ("is used as `fn(..)`"), which `analysis.borrow.env.Promise` documents and
  `sema/iface/satisfy` hands to the analysis, are never collected, so those B0103 cases are not checked.  B0103
  names an instance by its template alone, without its arguments (`Sink.helper`, not
  `Sink.helper(Self = Box)`).
- Found by probing programs (owners named): a `const` whose value is not a type (`ConstValue` is not provided by the wiring: `sema/consteval`), `for` over a
  slice (`sema/body` part 6), generic types as type functions (evaluator).

## M3: std through the new compiler (what remains)

`charmi check` of a program that imports std now loads `$CHARMI_STDLIB` as the `std` package (the program's
view has the `std` root after its own; the autoloaded modules of `sema.builtin.prelude.AUTOLOAD` are started)
and checks the program's own functions.  `CHARMI_SURVEY=1 charmi check FILE` (`driver/build/survey.charmi`)
asks every function of every loaded package in its own run and prints the stops grouped by reason, with the
first function of each; `CHARMI_SURVEY=TEXT` limits it to functions whose path contains TEXT and prints each.
The survey counts a root as clean when it stops nowhere and adds no error diagnostic (the session keeps the
diagnostics of earlier roots, so a root's own are the new ones; the first error's code is its group).
`TargetArch` and `TargetOs` are declared for `std.target` by `driver/session/served` (the program appends the
text of `sema.builtin.platform.declarations()` to the module's source, by its name, so embedded data is never
served).  `target.arch` / `target.os` themselves stop as "compile-time
builtins and reflection" (`std.target::is_linux`, 7 roots plus `std.bench::start_batch` and one more).
Last survey (2,550 functions of std; 1,692 clean), by owner module, most roots first.  Before this lane: 1,607
clean, 160 internal errors "the recovery of a cycle asked for a member of the cycle" (the evaluator's whole-pool
cover asked for the inferred error set of the function being checked, `sema/queries/facts` `facts_of`), and 37
N0001 on `TargetOs`:

- `sema/generic` + `sema/body` (body part 6): members of type functions are definition-checked (`List(T).push`,
  `Self` and the type function's parameters; a `pub` member of a `pub` type function, duck mode).  Survey before this
  lane: 2,550 roots, 1,482 clean (about 530 members had an empty check), 40 N0001 (38 on `T` not in scope in a member
  signature), 26 "generic methods", 19 "type declarations written as values", 19 "a declaration where a value is
  expected"; after: 1,343 clean, 0 member N0001, 34 "generic methods" (the calls of one member from another, e.g.
  `Self.init(..)`: the instance of a member needs the receiver type's arguments, `sema/body/generic_call`), 1,035
  "method macros" (the bodies now run up to their first `assert`/`println`), no new error codes.  Left: 6 "compile-time
  parameters typed by another parameter" (`std.collections::dedup_by`: a call that infers a closure bound), 2 "generic
  functions" (a type function written as a parameter type), value-parameter templates (`comptime N: usize`: they
  stay unchecked, needs an opaque value), enum/union/interface type functions (only a struct's parts are read).
- `sema/generic` + `sema/body`, generic methods: done (`body/generic_call` with a receiver or an owner type: the type
  function's arguments come first in the instance's; a method with compile-time parameters of its own; `Self.f(..)`
  and `Box(u8).f(..)` as callee paths; the receiver's borrow of a type function's `&Self` method read from the written
  form, `resolve/member`).
- Deferred calls: done.  A macro body's call of a plain function whose compile-time parameters are all values it
  computes (`format.width_names(f)` in `std.str::fmt`) is a call of the template itself (`generic_call.call_deferred`);
  `QueryHost.callee` answers `Template(mask)`, `QueryHost.instance` names the instance, and a run that meets an
  instance outside its set stops with `WAIT` and goes on with it included (`Reach.want`, `eval.add_wanted`).
  Left: a deferred callee with type or interface parameters, a method, an enclosing type function, or defaults.
  `comptime assert_free(T)` is honoured by the definition check (`Cx.assume_free`, `body/assumed`): the false L0106 on
  `StaticMap.get` is gone.  Survey of `examples/01_hello.charmi` (2,550 roots): before 1,494 clean (947 roots stopped at
  the deferred call), after 1,805.  `main` of `01_hello` now stops at the next ones:
  - Done: `comptime if` in a macro's own body is an ordinary `if` (`body/region.branches_at_run`); `quote { $widths $id, }`
    needed nothing more (its M0004 was the cascade of the failed `id`); `Some((a, b))` over a tuple payload
    (`pattern/check.tuple_payload`); a compile-time-only function (a tuple or `comptime_int`/`type`/code result) is
    compile-time code (`macro_body.in_comptime_only_fn`), so `format.parse_into` checks.
  - Next stop (21 roots, `main` of `01_hello` and the macro roots): lowering `format.parse_into` meets `@comptime_alloc`,
    `@comptime_free`, `@comptime_slice`.  The interpreter runs them as `MachineOp` declarations named `interp::...`
    (`interp/kit`); `sema/lower/call` must emit a call of such a declaration and the session's host must answer
    `callee` with `Machine(op)`: a question for the design owner (who names the declarations).
  - then the survey's other groups: 537 "constants in a block", 98 "compile-time integers wider than 128 bits", 21 "the
    compile-time-only built-in types", 10 "a module or a type member named as a value", 6 "compile-time parameters typed by
    another parameter", 5 N0003.
- `sema/entry`: done: the `entry` query (slot 17) judges `main` and reports T0501 in its own buffer (`charmi check` asks it through `Session.check_entry`); the C entry builds the `Env` (`std.env::from_os`), calls `main`, finishes a lent `Env` and maps `Ok`/`Err` to `start_ok(false)` / `start_err(VARIANT NAME)`.  Left: the `format` and `///` error texts of rule 8, `--leak-check`, a linear-payload error (rule 10), `main` in a library or test build.
- `sema/errset` + `sema/decl` (inferred sets, `!T`): done (`error_set`, the set's shape, `.InferredSet` bodies, `?`/`Err`/tail widening); the `main` of `examples/01_hello.charmi` now checks as far as `println` (method macros).  What is left is in `sema/errset/TODO.md`.
- `sema/body` loops: done for arrays, slices, lists, iterators, `iter()` and `.enumerate()` (`sema/body/foreach.charmi`); left: drains (`next(self: Self)`), patterns beyond names and flat tuples, `for try`, `inline for`.
- `sema/body` calls: type values written in a body are done (`typevalue.charmi`); 24 "the compile-time-only built-in types" now stop first (`std.collections::List.sort_by`: `Range(..)` constants, `sema/consteval`), 13 "the
  default of an associated constant" (`std.io::OpError.format`), 1 "an associated item named as a value"
  (`std.time.tzif::interval_at`), 10 "type declarations written as values" (`std.sync.cancel::Cancel.cancel`),
  2 "types written as values" (`std.heap.gpa::Gpa.allocator`).
- `sema/body` statements: 38 "a declaration where a value is expected" (`std.collections::list_helpers`: a
  `test`-style item inside a body), 1 "string patterns" (`std.time.core::parse_nanos`).
- `sema/consteval`/`sema/macro`/`sema/closure`: 7 "the compile-time-only built-in types"
  (`std.math::kind_is`), 2 "types written in a macro expansion" (`std.meta::RfPair.deinit`), 1 `comptime for`
  (`std.meta.build::shape_named`), 4 "embedded files and assert_free" (`std.time.tzdata::version`).
- Open: `match lib.CONST { 5 => .., _ => .. }` over a module constant gives "no tree" with no diagnostic
  (`sema/pattern`); some survey roots stop as a bug that a lone run of the same root does not (`std.heap.gpa::state_at`
  in a full survey, clean alone): a stale reason or a state left by an earlier stop, to find.
- `driver/session` `run_roots`: the serial retry after a real stop re-asks every root; a lowering whose parked
  tree is gone now checks again (`sema/wire/body.charmi take_tree`), which may report the check's diagnostics a
  second time (not probed).

## Hello through real std: stops, in the order met

`charmi run` of `pub fn main(env: &Env) !void { env.stdout().write_all("Hello\n")? }` with `$CHARMI_STDLIB`:

- Done: `heap.leak_checked` (std.heap `process_stats`) and `build.profile` are answered by the consteval host from the
  session's settings (`sema/consteval/build_facts`); a call of a `Const` intrinsic with a compile-time argument
  (`target.has_feature`) goes through `host_call` like the `Host` ones.  `build.feature`,
  `package_name`, `program_name`, `package_version` and `option` still stop as "compile-time builtins and reflection": they
  need the calling package's manifest (the answer depends on the caller, not on the session).
- Done: `[_]` in the type of a `let`, `var` or `const` counts the array literal (`closure/written.type_of_initialized`);
  `runtime/start.charmi` writes its tables with `[_]` and picks its CPU detection with `comptime if target.is_x86_64()`.
  The `a64_features` branch compiles for aarch64 (not run here).
- Done: a bare `.Variant` beside an operand of an enum type takes its type (`c == .Green`), on either side (`body/ops`).
- Done: an intrinsic with a `comptime T: type` parameter (`sys.atomic_load(usize, p, order)`): `body/host_call.charmi`
  `op_call` takes the type, makes the `OfT`, `PtrOfT`, `PtrMutOfT`, `SliceOfT` and `MutSliceOfT` shapes of it, drops it
  from the operands and folds a compile-time number (the ordering) to its constant.  A `pub(package) extern "c" { .. }`
  block gives its functions its visibility (`index/items`).  A `let` that destructures a linear struct or tuple
  consumes it whatever its fields bind (`sema/lower/pattern`).  `lir/lower_system` lowers `bench.state`,
  `heap.process_state`, `heap.c_state`, `heap.tls_stripe`, `fiber.tls_slot` (zeroed shared data), `heap.c_free`,
  `heap.c_max_align`, `sys.errno_location` and `valgrind.request`.  The real-std `Hello` program builds and runs
  (`build_test` "a real-std main writes Hello to standard output").
- Done: `target.arch == .X86_64` at compile time (`interp/decode` compares the tag of a payload-free enum);
  a module constant in a match pattern is compared (`sema/pattern/check` `constant_pattern`: an integer or `bool`
  constant of the matched type); `build.Profile.Debug` written through a module name is a value (`body/modpath`).
- Not lowered yet by the native back end (stop "an intrinsic whose run-time symbol is not named yet"): `sys.c_layout`,
  `sys.spawn_addchdir`, `arch.cpu_has`, `bench.keep_addr` and the other `x86.*`, `aarch64.*` operations.
- Done: the analyses' diagnostics of a function (P0001, B0001, ...) are rendered in full, with their labels, notes
  and help, and stop the build (`build/analyze.charmi`).
- Open: `const ROWS: [_]T = [..]` used from a function of the body fixtures' harness reports "depends on itself" (the
  stand-in `const_value`; the driver builds it).
- Done: a written type's expressions in region code (`@type_of(args)` as a type function's argument in a `fmt`
  expansion) are checked in place (`body/region.leaf_value`), so `fmt(..)` and `println` with arguments type-check;
  an expression check that stops no longer ends as "a region left open" (`body/job.expression_here`); a macro member
  of an interface is no slot of a `dyn` view (`decl/typedecl`).
- Done: an interface's default method is an instance `(decl, [.., Self])`: `Self` is the argument after the method's own
  compile-time ones (`tyexpr/declared.member_self`).  `Writer.twice(&mut s, 1)` and a call inside another default method
  (`self.write_all(..)`, `body/method.default_sibling_call`) make it (`body/generic_call.default_call`); a `dyn` method
  table slot is filled by the same instance (`driver/build/compile.default_instance`).  `dyn I(value)` builds a view
  (`body/view.view_value`).  Open: `W.method(x)` on a type-valued parameter or local is N0004 "no method on type `type`".
- Done: the silent `failed` of `Formatted.write_to` was a constant of a type function's type (`const SHAPE = parsed(F).0`
  read as `Self.SHAPE`): it was checked as a plain declaration, where the function's parameters are unbound, and
  its report was lost.  `Self.N` on a type a type function made is now the instance `(N, the type's arguments)`
  (`body/names.constant_item`; `body/job.check_here` checks it as a constant, `constant_body` binds the enclosing
  parameters; `wire/body.head_of`).  A constant that is a type body keeps its plain declaration.  Found by marking each silent
  `error_node` with its position (probe, removed): `cx.fail()` itself is by design silent when the failure's owner
  reported it (an instance's signature, a default); the lost report here was the unbound parameter's.
- Done: `@field(x, name)` with a name computed at compile time (`A.fields[i].name`, `body/builtin_calls.field_of`
  via `region.leaf_value`); a field of a constant struct or tuple is a constant (`body/place.folded_field`: `sl.spec`
  for a `comptime for` variable); a variant pattern written through a module path (`utf8.Piece.Valid(v)`,
  `sema/pattern/check.names_in_module`); `cir/program.constants` counts a slice constant's frozen object; a stop in the
  object phase names the function (`Findings.lowering`, `compile.name_lowering`).
- Done: `examples/01_hello.charmi` builds and prints.  A type function's integer-literal argument takes the parameter's
  type (`tyexpr/calls.typed_literal`: `Box(5)` is `Box(5usize)`); an integer constant converts to a `Range` that holds
  it, T0401 otherwise (`body/convert.fold_into_range`); an inferred set with a payload member has an enum shape
  (`decl/typedecl.error_set_decl`) and lowering defines its members' source and payload types
  (`wire/body.ensure_member_facts`); `Ok(void)` is widened and taken without a payload place
  (`lower/convert.result_widen`, `lower/pattern.take_payload`).
- Open: `W.method(x)` on a type-valued
  parameter (N0004) is not on this path and is still open.

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`compiler/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "a function value in a frozen object": not handled yet (object); owner: `driver/build`.

## LLVM back end in the driver (what remains)

Done: `build` and `run` choose the back end from the resolved optimization level and `--backend native|llvm`
(`driver/build/backend.charmi`: native at -O0 where the target supports it, LLVM at every other level; native
at an optimized level is refused with status 2 and a line naming `--backend llvm`).  Flags: `--release`,
`--profile NAME`, `-O0 -O1 -O2 -O3 -Os`, `--backend` (spec 7.6 names the first four; `--backend` is the
contract's, `backend/TODO.md`).  `llvm_object.charmi` lowers the reached functions into one shard, defines the
method tables, runs LLVM and returns the object; the start-up module and the C `main` go through it as for
the native path.  Tests: `backend_test` (std-free, sret, method tables, real `examples/01_hello.charmi` on
both back ends at -O0/-O2: same stdout and status).  Back-end gaps fixed on the way: the bitcode type table
now precedes the attribute groups (`sret(T)`), an empty byte string is `zeroinitializer`.

- `test` command: not in the CLI yet (`driver/test`); it takes the same flags when it arrives.
- Shards: one shard per program; the contract's stable-hash shards, `available_externally` imports and parallel
  LLVM jobs are not wired (`Shard.push_import`).  Functions are lowered in discovery order, not sorted by symbol.
- Trap messages: the LLVM path prints `PATH:LINE:COL: ` but not the operator of an overflow
  (``arithmetic overflow in `+` ``, `driver/build/operators`), which the native path has; stderr only.
- Targets: both paths are x86-64 Linux; `--target`, `--cpu`, `--target-features`, `--emit-llvm` and cross links
  are not parsed.
- Debug information: `-g` and `--debug-prefix-map FROM=TO` (build and run) write line tables and functions
  through `backend/dwarf` on the native path (`driver.build.debug`); the LLVM path says "not implemented: `-g`
  with the LLVM back end" (status 70) until `backend/llvm` has its metadata (its TODO, "debug information").
  Local variables and types: `backend/dwarf/TODO.md`.
- `llvm_program_object` takes the analyses (`llvm_analyses`) separately: borrow summaries are per parameter and
  `lower_function` keeps its arguments as far as they can tell (`@noescape` on `x: &In` in `backend/llvm/lower`
  fails B0103), so lowering beside `Findings` is refused; the C entry lives in `Reached` for the same reason.

## Gaps tests/unit skips

What tests/unit tests and this directory does not do yet: each row is skipped by `@gap` on the tests
that need it (tests/unit/gaps.py).  A row goes, with its decorators, when the work lands.
- gap: I0101 when the compiler runs out of memory
- gap: ICE: a file outside every source root, or an unreadable one
- gap: `--leak-check` with the platform allocator
- gap: `--link-arg` and the FFI options
- gap: linking with the vendored libraries of a target (F0201, F0202)
- gap: package entry: `main` override, missing entry, `-I`
- gap: start-up: leak check flag, closed stdout and SIGPIPE
- gap: the start-up package sees `std.target`; `--stdlib` module names
