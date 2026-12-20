# dev/: the small commands around the edit loop

Layer 10.  Depends on: `driver/`, `project`, `cli` conventions.  Milestone 7 (`new` in milestone 6).
Behaviour: their sections in `docs/tooling.md` and getting-started, and the command-line suites for them.

## Owns

- `charmi new`: the project templates the documentation lists; what it writes is tested byte for byte, and
  every template builds and passes its own tests with the new compiler.
- `charmi watch`: rebuild or re-test on change, using a long-lived session (it must not start a fresh compile
  per change); the ignore rules as documented.
- `charmi target list|add|remove` and the toolchain cache's management commands.
- `charmi cache` (the user side of `driver/cache`), `charmi doctor` or its documented equivalent (what is
  installed, what is missing, how to fix it).
- The debugger helpers the documentation describes (pretty-printer scripts for the debuggers, the command that
  starts a debugger on a built program).
- `charmi help env`: the table of settings and environment variables from `project/`.

## Invariants

- Each command is one entry in `cli/`'s table and one module here; none parses arguments itself.

## Acceptance

- Their command-line suites with the new binary; template goldens; a watch test that edits a file and observes
  exactly one rebuild.
