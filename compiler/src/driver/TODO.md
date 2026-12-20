# driver/: running a compile

Layer 8.  Depends on: every layer below.  Milestones 1 (a session that checks, builds and runs one package), 6
(everything else).  Behaviour visible to users comes from `docs/` (the tooling chapter), section 7.6 and 8.7 of
the specification, and `compiler/inventory/std-contract.md` sections 4-6 (commands, flags, the project model,
output formats).  Subdirectories: `session/`, `cache/`, `build/`, `pkg/`, `test/`.

The driver is the only directory (with `source/`) that performs effects: reads and writes files, starts
processes, uses the network, and owns the clock.  Only `jobs/` starts threads; it reads the clock the driver lends
it for `Stats` only, and no scheduling decision depends on time.  Everything below it is a function of its inputs, which
is what lets the driver schedule, cache and cancel freely.

## Responsibilities by subdirectory

- `session/`: one compile from settings to results: which stages run, in what order of dependencies, with which
  capabilities; the long-lived form used by the daemon and the language server.
- `cache/`: what is remembered between compiles, locally and through the remote cache.
- `build/`: profiles, targets, build steps and generators, C sources and vendored libraries, header probing,
  output placement, the commands `build`, `run`, `check`.
- `pkg/`: obtaining packages: fetch, verify, select versions, write the lock.
- `test/`: `test`, `bench`, `fuzz` and doc tests.

## Rules

- **Capabilities are created here and passed down.**  A stage that needs to read a file receives a
  `source.Loader`; nothing below the driver sees the environment.
- **Every effect is logged** in the session's input log (files read, directories listed, processes run with
  their inputs, environment values consulted), because the cache's correctness and `--emit-deps` both rest on
  that log being complete.
- **Output discipline**: results are written to a temporary name and renamed; nothing is written for a compile
  that fails unless the user asked for it; standard output carries only what the command is defined to print.
- **Memory**: the session has a budget; when the budget is exceeded the scheduler stops starting jobs of the
  heavy classes until memory is returned, instead of failing.

## Acceptance

The command-line suites the test inventory classes as behaviour (class a), with the new binary; the edit and
re-check suite with its budgets (`cache/`); the full CI at milestone 8.
