"""`charmi test --sim [--seed N]` (decision deterministic-sim, std.sim), from the outside: a seeded fiber
scheduler per test, the seed printed, and a failure replayed exactly by the command printed under it.

    uv run python -m unittest tests.charmc.test_sim   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 300.0

# "consumer sees the producer's value" is the flaky concurrent test: it forgot to wait for the producer, and
# passes only when the producer happens to run first, which a first-in first-out scheduler always does.
# "trace" always fails, and its message is the interleaving of three fibers as a nine-digit number.
MAIN = """import std.fiber
import std.heap
import std.sync
import std.testing
import std.time

pub fn main(env: Env) !void {
    env.finish()
    Ok()
}

fn note(log: &sync.Atomic(u64), k: u64) void {
    let v = log.load(.Relaxed)
    log.store(v *% 10 +% k, .Relaxed)
}

test "consumer sees the producer's value" {
    let clock = time.manual_clock()
    defer time.retire_manual_clock(clock)
    let s = fiber.Scheduler.init(heap.page(), &clock)?
    let value = sync.Atomic(u64).init(0)
    let seen = sync.Atomic(u64).init(0)
    let producer = s.spawn(65536, fn |&value| () { value.store(42, .Relaxed) })
    let consumer = s.spawn(65536, fn |&value, &seen| () { seen.store(value.load(.Relaxed), .Relaxed) })
    match producer { Ok(h) => h.join(), Err((_, f)) => f() }
    match consumer { Ok(h) => h.join(), Err((_, f)) => f() }
    s.close()
    let _ = value.into_inner()
    testing.expect_eq(u64, 42, seen.into_inner())?
}

test "trace" {
    let clock = time.manual_clock()
    defer time.retire_manual_clock(clock)
    let s = fiber.Scheduler.init(heap.page(), &clock)?
    let log = sync.Atomic(u64).init(0)
    let a = s.spawn(65536, fn |&log| () {
        for _ in 0..3 {
            note(&log, 1)
            fiber.yield_now()
        }
    })
    let b = s.spawn(65536, fn |&log| () {
        for _ in 0..3 {
            note(&log, 2)
            fiber.yield_now()
        }
    })
    let c = s.spawn(65536, fn |&log| () {
        for _ in 0..3 {
            note(&log, 3)
            fiber.yield_now()
        }
    })
    match a { Ok(h) => h.join(), Err((_, f)) => f() }
    match b { Ok(h) => h.join(), Err((_, f)) => f() }
    match c { Ok(h) => h.join(), Err((_, f)) => f() }
    s.close()
    testing.expect_eq(u64, 0, log.into_inner())?
}
"""

CONSUMER = "consumer sees the producer's value"


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


if not _available():
    raise unittest.SkipTest("no charmc built (uv run python tests/charmc/wasm_build.py)")


class TestSim(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="charmi-sim-")
        cls.pkg = os.path.join(cls.tmp, "simpkg")
        os.makedirs(os.path.join(cls.pkg, "src"))
        with open(os.path.join(cls.pkg, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "simpkg"\n')
        with open(os.path.join(cls.pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(MAIN)
        env = {k: v for k, v in os.environ.items() if k != "CHARMI_SIM_SEED"}
        cls.env = dict(env, HOME=cls.tmp, XDG_CACHE_HOME=os.path.join(cls.tmp, ".cache"))

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def charmi_test(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*_compiler.command(), "test", *args], cwd=self.pkg, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def consumer(self, *args: str) -> subprocess.CompletedProcess:
        return self.charmi_test("--exact", "--filter", CONSUMER, *args)

    def trace(self, seed: int) -> str:
        r = self.charmi_test("--sim", "--seed", hex(seed), "--exact", "--filter", "trace")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        m = re.search(r"actual:? *`?(\d+)", r.stdout) or re.search(r"\b([123]{9})\b", r.stdout)
        self.assertIsNotNone(m, r.stdout)
        return m.group(1)

    def test_without_sim_the_flaky_test_always_passes(self) -> None:
        # Before: first in, first out runs the producer first every time; the bug never shows.
        r = self.consumer()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("sim seed", r.stdout)

    def test_an_ambient_seed_does_not_simulate_a_plain_run(self) -> None:
        # Only --sim sets the seed: one left in the shell must not reorder a plain run's fibers.
        for seed in range(1, 9):
            r = subprocess.run([*_compiler.command(), "test", "--exact", "--filter", CONSUMER], cwd=self.pkg,
                               env=dict(self.env, CHARMI_SIM_SEED=hex(seed)), stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_failing_seed_prints_the_command_that_replays_it(self) -> None:
        # After: some seed runs the consumer first; its output names the seed and the replay command.
        failing = None
        passing = None
        for seed in range(1, 17):
            r = self.consumer("--sim", "--seed", hex(seed))
            self.assertTrue(r.stdout.startswith(f"sim seed: 0x{seed:X} (replay with --sim --seed 0x{seed:X})\n"),
                            r.stdout)
            if r.returncode == 1 and failing is None:
                failing = (seed, r)
            if r.returncode == 0:
                passing = seed
        self.assertIsNotNone(failing, "no seed in 1..16 ran the consumer first")
        self.assertIsNotNone(passing, "no seed in 1..16 ran the producer first")
        seed, r = failing
        m = re.search(r"^  replay: (charmi test .*)$", r.stdout, re.M)
        self.assertIsNotNone(m, r.stdout)
        replay = shlex.split(m.group(1))
        self.assertEqual(replay[2:], ["--sim", "--seed", f"0x{seed:X}", "--exact", "--filter", CONSUMER])
        self.assertIn("--filter 'consumer sees the producer'\\''s value'", m.group(1))
        # The printed command fails the same way, every time.
        for _ in range(2):
            again = self.charmi_test(*replay[2:])
            self.assertEqual(again.returncode, 1, again.stdout)
            self.assertEqual(again.stdout, r.stdout)

    def test_the_same_seed_gives_the_same_interleaving(self) -> None:
        first = self.trace(0x5EED)
        self.assertEqual(sorted(first), sorted("123123123"))
        self.assertEqual(self.trace(0x5EED), first)
        self.assertEqual(self.trace(0x5EED), first)

    def test_seeds_explore_different_interleavings(self) -> None:
        traces = {self.trace(seed) for seed in range(1, 9)}
        self.assertGreaterEqual(len(traces), 3, traces)

    def test_sim_without_seed_draws_one_and_prints_it(self) -> None:
        r = self.consumer("--sim")
        self.assertRegex(r.stdout, r"^sim seed: 0x[0-9A-F]{1,8} \(replay with --sim --seed 0x[0-9A-F]{1,8}\)\n")

    def test_help(self) -> None:
        r = subprocess.run([*_compiler.command(), "help", "test"], capture_output=True, text=True, timeout=TIMEOUT)
        self.assertIn("--sim runs each test as a deterministic", r.stdout)


if __name__ == "__main__":
    unittest.main()
