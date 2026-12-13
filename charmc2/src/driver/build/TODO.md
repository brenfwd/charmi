# driver/build/: building a package

Layer 8.  Depends on: every layer below, `jobs`, `driver/session`, `driver/cache`.  Milestone 1 (one
package, the development profile, host target), 4 (profiles, cross targets), 6 (steps, generators, C sources).
Behaviour: section 7.6 and 8.3 of the specification, the tooling documentation, and
`charmc2/inventory/std-contract.md` sections 3-5.

## Owns

- The commands `check`, `build`, `run` and their flags (every flag the inventory lists, each implemented or
  explicitly reported as not available: no flag is silently ignored).
- **Profiles**: development, release, small and user-defined ones with inheritance; optimization level, debug
  information, back end choice, leak checking, sanitizers.
- **Targets**: the host and cross targets; where their C runtime and vendored libraries come from (the
  toolchain cache that the repository's setup builds); `--cpu` and features, with `native` resolved once here.
- **Outputs**: `target/<profile>/<triple>/` layout, the executable, and the `--emit-*` artifacts.  `--emit-llvm`
  for a native-backend build says that the build used the native back end and how to get LLVM output.
- **Build steps and generators** (section 7.6): running them, their keys and their part in the input log.
- **C in a package**: compiling C sources and linking vendored C libraries as the documentation describes;
  **header probing** (section 8.3: facts taken from the target's C headers by running the preprocessor or
  compiling a probe, cached).
- **Shard assignment** for the back ends: functions grouped by module and stable hash into a number of shards
  suited to the profile.
- Status lines and progress on a terminal, `--verbose`, `--timings`, the JSON event stream.
- **The start-up module and the link** (specification 10.3.1 rule 11, 8.3): `charmc2/runtime/start.charmi` is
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
- Found by probing programs (owners named): `Some(x)` as a call or a pattern and `?T` constructors (`sema/errset`),
  a `const` whose value is not a type (`ConstValue` is not provided by the wiring: `sema/consteval`), `for` over a
  slice (`sema/body` part 6), generic types as type functions (evaluator).
