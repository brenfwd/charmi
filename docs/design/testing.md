# Testing

Runner: `charmi test` (`charmc/src/tools/testrun.charmi`, `doctest.charmi`); library:
`std.testing`, `std.sim`, `std.time` (manual clock).

## The rule

- A test is a `test "name" { ... }` block in the module it tests, with that module's private items in scope.  It may
  take no parameter, `env: Env`, `alloc: Allocator`, or both; any other parameter list is X0002.  Its body is a
  `!void` body, so `?` works.  An `Env` parameter is a fresh environment, consumed like any linear parameter; the
  `Allocator` is the process allocator.
- **Each test runs in its own process.**  A failure, a crash or a leak cannot leak into another test.
- **Leaks fail the test.**  After a test returns `Ok` the runner reads the allocator's live blocks; any makes it fail
  with `leaked N allocations (B bytes)`.  A failed test reports its error, not its leaks.
- **Doc examples are tests.**  A fenced block in a `///` comment with an empty or `charmi` info string is compiled and
  run as a test named `doc: NAME (line N)`, in its module's scope; any other info string is shown only.  The
  source is rewritten before parsing without adding or removing a line or column, so a diagnostic points at the
  line the user wrote.  An unclosed fence is a failing test at its line.
- **Order and selection.**  `--filter`, `--exact`, `--list`, `--fail-fast`.  `--shuffle` runs in a random order and
  prints the seed first; `--seed N` repeats it (and implies `--shuffle`).  `--jobs N` runs a workspace's members N at
  a time and prints their output in member order, so output does not depend on which finished first.
- **Time is injected.**  `time.manual_clock()` makes a clock a test drives: it moves only by `advance`, by a
  `sleep` (which advances and returns at once), or when an idle fiber scheduler jumps to its first timer.  Timers
  fire in (deadline, spawn order) whatever the machine's speed.
- **Deterministic simulation.**  `charmi test --sim [--seed N]` passes a seed to each test process
  (`std.sim.seed()`); the fiber scheduler seeds itself from it and picks the next fiber at random from the run
  queue, so every interleaving point of a fiber program (they switch only where they park) is covered.  A failure
  prints `replay: charmi test FILES --sim --seed 0xN --exact --filter "name"`.  Without `--sim` the queue is FIFO.
  Planned rungs: a virtual `env.clock()`, fault knobs, `--seeds N` with kept regression seeds, in-memory network and
  file system behind `Env`, and record/replay of every `Env` result.
- **Compiler and repository tests.**  Programs that must run live in `tests/run`, programs that must be rejected in
  `tests/reject` with the diagnostic they expect, language-server tests in `tests/lsp`.  No test asserts a measured
  duration or sleeps for another process; tests synchronize on events or inject a clock.
- **Gate tiers.**  The pre-push gate runs the stages a change affects (an oracle skips programs whose compiler
  inputs did not change); the full tier runs on the trunk after each push.  The performance stage runs serially
  and last, because its budgets need the machine to themselves.  The full gate took 36 to 47 minutes under load;
  affected-stage selection brought a front-end-only change to about 15.

## Why

- One process per test keeps a crash, a leaked allocation or global state from corrupting the next test, and makes a
  failing test reproducible alone (a replay line names one test and one seed).
- Leak checking in the runner turns the allocator's accounting (exact when no allocation is in flight) into a property every test gets for free.
- Doc examples as tests need no wrapper `main`, keep exact spans in diagnostics and cost no extra compile.  Rejected:
  rustdoc-style separate programs and hidden `#` lines (what the reader sees is what runs).
- A manual clock and a seeded scheduler make timing and interleaving a function of inputs, not of the machine, so a
  test never needs a wall-clock assertion.

## Alternatives rejected

- **A `Clock` interface (dyn) taken by the scheduler.**  Every clock read becomes an indirect call and the clock's
  `Sync` story changes.
- **A separate `ManualClock` type.**  The scheduler's clock field and every user of it would need a sum type.
- **An environment variable for shuffling.**  More to remember than `--shuffle` and `--seed`, which follow Go's
  `-shuffle=on|N` and Cargo's `--shuffle`.
- **Running every stage on every push.**  Too slow at the rate lanes gate.

## Consequences

- `--sim` covers only fiber scheduling and the manual clock for now; code that reads the OS clock, network or file
  system through `Env` is not yet simulated.
- A manual clock is meaningful only when every waiter is on one scheduler; tests that wait on other threads use no
  timers.  `--sim` does not randomize timer ties; a `test sim "name" (world)` block was deferred.
- A decimal `--seed` also shuffles test order; a replay tolerates that because each test runs in its own process.

## What would change the answer

The simulation rungs listed above are the planned growth.  Per-test processes are the isolation guarantee; dropping
them would need another way to keep one test's crash or leak from reaching the next.
