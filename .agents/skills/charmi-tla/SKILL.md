---
name: charmi-tla
description: >-
  Find concurrency and protocol bugs in Charmi with TLA+ model checking (`./x tla check`): when a spec is worth
  writing, how to write and run one in specs/tla/, keeping the state space small, and mapping a counterexample
  trace back to code.  Use when changing std.sync (channels, select, wait lists, locks), the fiber scheduler, the
  thread pool, the build cache or another multi-step protocol, or when a race or a "stuck" bug is reported there.
---

# TLA+ for Charmi

**When:** code where several threads, fibers or processes share state and the bug would be an interleaving (a
lost wake-up, a double receive, a cache entry overwritten or read half-written): `std/sync`, the fiber scheduler,
the build cache.  Not for sequential logic: a unit test is cheaper there.  Specs live in `specs/tla/<area>/`
(`Spec.tla`, an `MCSpec.tla` of small constants, one `MCSpec_<model>.cfg` per model), and
[specs/tla/README.md](../../../specs/tla/README.md) maps each spec to its code.

**Run:** `./x tla check specs/tla/<area>/MCSpec.tla` checks every model (TLC, 4 workers, a 4 GB heap, inside the
memory cap; `--cfg FILE` for one model, `--deep` for the larger `*_deep.cfg` models).  Without the toolchain:
`./x tla install`.  `./x tla sany SPEC` parses only.

**Write it so it finds bugs:**

- One atomic action per lock hold (`enter()` .. `leave()`); a lock-free step (a futex wait, `delist_all` visiting
  one arm) is its own action, so TLC interleaves everything else there.
- Model the code as it is, line for line (`Decide` mirrors `decide`), and name actions after the functions.
- The environment (a probe's outcome, a send that may come) is `\E x \in S : ...`: TLC tries them all.
- Deadlock checking finds lost wake-ups only if waiting is a disabled action: no "spurious wake" escape in the
  models that check deadlock.
- A state-history flag (set when a wake-up is dropped, say) turns "never happened" into an invariant.
- Prove it has teeth: break one line in a scratch copy (for example make `seal()` wake nobody) and see a trace.

**Keep it small:** 2 or 3 processes, 1 or 2 channels, capacity 1 or 2, 3 or 4 items.  Most bugs show at depth
below 20.  A model past about a million distinct states, or a minute: shrink the constants, add symmetry, or bound
a counter, before raising the workers.

**A violation:** the trace prints each step's action (`<SendWake(2) line 120 ...>`) and the variables it changed.
Map each action to its function through the area's README, write the sequence as a unit test or a `./x try`
probe, then fix the code in its own change, update the spec to the fix and run it again.  When the violated
invariant was only what a doc comment claimed, fix the comment and the invariant, and say so in the README.
