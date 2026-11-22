# 59. Deterministic simulation

`charmi test --sim` runs each test as a deterministic simulation: every `fiber.Scheduler` the test makes picks its
next runnable fiber with a generator seeded from the run's seed, instead of first in, first out. A test with fibers
explores another interleaving per seed, and the same seed gives the same interleaving, bit for bit. Time is virtual
with `time.manual_clock()`: a scheduler with nothing to run jumps it to the first timer.

```charmi
import std.fiber
import std.heap
import std.sync
import std.testing
import std.time

test "the consumer waits for the producer" {
    let clock = time.manual_clock()  // virtual time: no wall clock is read
    defer time.retire_manual_clock(clock)
    let s = fiber.Scheduler.init(heap.page(), &clock)?  // seeded under --sim
    let value = sync.Atomic(u64).init(0)
    let seen = sync.Atomic(u64).init(0)
    let producer = s.spawn(65536, fn |&value| () { value.store(42, .Relaxed) })
    let consumer = s.spawn(65536, fn |&value, &seen| () {
        while value.load(.Relaxed) == 0 { fiber.yield_now() }  // wait for it, whoever runs first
        seen.store(value.load(.Relaxed), .Relaxed)
    })
    match producer { Ok(h) => h.join(), Err((_, f)) => f() }
    match consumer { Ok(h) => h.join(), Err((_, f)) => f() }
    s.close()
    let _ = value.into_inner()
    testing.expect_eq(42, seen.into_inner())?
}

pub fn main() void {}  // only tests here
```

```console
$ charmi test 59-deterministic-simulation.charmi --sim --seed 0x5EED
sim seed: 0x5EED (replay with --sim --seed 0x5EED)
test 59-deterministic-simulation: "the consumer waits for the producer" ... ok

test result: ok. 1 passed; 0 failed; 0 filtered out
```

- Without the `while` loop the test is flaky in the usual way, except that a first-in first-out scheduler always
  runs the producer first, so it never fails without `--sim`. Under `--sim` some seeds run the consumer first, and
  the failure names the seed and the command that replays it:

```text
sim seed: 0x3 (replay with --sim --seed 0x3)
test 59-deterministic-simulation: "the consumer waits for the producer" ... FAILED
  replay: charmi test 59-deterministic-simulation.charmi --sim --seed 0x3 --exact --filter "the consumer waits for the producer"
```

- Without `--seed`, `--sim` draws a new seed on every run, so CI explores new interleavings and a failure in its
  log is replayed by copying the command.
- A test that wants one interleaving whatever the flags passes the seed itself:
  `fiber.Scheduler.init_seeded(heap.page(), &clock, 7)`. `sim.seed()` (`import std.sim`) is the run's seed, or
  `None` without `--sim`.
- Only what goes through a `Scheduler` and a manual clock is simulated so far; a simulated `env.clock()`,
  network and file system are the next rungs (decision deterministic-sim).

Previous: [Valgrind client requests](56-valgrind.md) | [Index](README.md) | Next: [Build artifacts](60-build-artifacts.md)
