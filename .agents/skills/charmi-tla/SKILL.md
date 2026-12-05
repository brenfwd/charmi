---
name: charmi-tla
description: Find concurrency and protocol bugs in Charmi with TLA+ model checking (`./x tla check`): when a spec is worth writing, how to write and run one in specs/tla/, keeping the state space small, and mapping a counterexample trace back to code. Use when changing std.sync (channels, select, wait lists, pool, fibers), a lock-free or multi-step protocol, or a state machine in tools/coord (the queue runner), or when a race or "stuck" bug is reported there.
---

# TLA+ for Charmi

**When:** code where several threads, fibers or processes share state and the bug would be an interleaving
(lost wake-up, double receive, a lane stuck or wrongly blamed): std/sync, the scheduler, tools/coord's queue.  Not
for sequential logic; a unit test is cheaper there.  Specs live in `specs/tla/<area>/` (`Spec.tla`, a
`MCSpec.tla` of small constants, `MCSpec_<model>.cfg` each), with a README table mapping spec names to code.

**Run:** `./x tla check specs/tla/<area>/MCSpec.tla` checks every model (TLC, 4 workers, 4 GB heap, in
charmi.slice; `--cfg` for one).  No toolchain: `./x tla install`.  `./x tla sany` parses only.

**Write it so it finds bugs:**
- One atomic action per lock hold (`enter()`..`leave()`); a lock-free step (a futex wait, `delist_all` visiting
  one arm) is its own action, so TLC interleaves the rest there.
- Model the code as it is, line for line (`Decide` mirrors `decide`); name actions after the functions.
- The environment (a probe's outcome, a send that may come) is `\E x \in S : ...`: TLC tries them all.
- Deadlock checking finds lost wake-ups only if waiting is a disabled action: no "spurious wake" escape in the
  models that check deadlock.
- State-history flags (`lostRed`) turn "never happened" into an invariant.
- Prove it has teeth: break one line in a scratch copy (e.g. `seal()` wakes nobody) and see a trace.

**Keep it small:** 2-3 processes, 1-2 channels, cap 1-2, 3-4 items.  Most bugs show at depth < 20.  A model past
~1M distinct states or a minute: shrink constants, add symmetry, or bound a counter, before raising workers.

**A violation:** the trace prints each step's action (`<SendWake(2) line 120 ...>`) and the variables it changed.
Map each action to its function through the area README, write the sequence as a unit or `./x try` test, then fix
the code (a separate small lane), update the spec to the fix and re-run.  A violated invariant the code means
(a docstring that overstates) is fixed in the docstring and the invariant, and said in the README.
