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
