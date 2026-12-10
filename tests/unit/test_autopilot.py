"""tools/coord/autopilot.py: when to install, seed and try a phase-B branch, and the passes against a fake git and ./x
(no real pushes, no clock)."""

import datetime
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "coord"))
import autopilot as ap  # noqa: E402
import queue_runner  # noqa: E402
import known_good as kg  # noqa: E402

TRUNK_REF = ap.ORIGIN_TRUNK
OK = ap.Result(0, "")


class DecisionTests(unittest.TestCase):
    def test_install_first_time(self):
        self.assertTrue(ap.should_install("b", "", []))

    def test_install_only_for_compiler_inputs(self):
        self.assertTrue(ap.should_install("b", "a", ["std/x.charmi"]))
        self.assertTrue(ap.should_install("b", "a", ["docs/a.md", "pkg/web/src/a.charmi"]))
        self.assertEqual(ap.should_install("b", "a", ["docs/a.md", "tools/coord/x.py"]), "")

    def test_install_nothing_when_unmoved(self):
        self.assertEqual(ap.should_install("a", "a", ["charmc/src/x.charmi"]), "")

    def seed(self, **kw):
        args = dict(green_sha="g", seed_base="s", trunk_sha="t", descends=True, phaseb_waiting=True, trigger=False,
                    attempted=[], seed_queued=False)
        args.update(kw)
        return ap.should_seed(args.pop("green_sha"), args.pop("seed_base"), args.pop("trunk_sha"), **args)

    def test_seed_when_phaseb_waits(self):
        self.assertEqual(self.seed(), "phase-B branch waiting")

    def test_seed_by_trigger_without_phaseb(self):
        self.assertEqual(self.seed(phaseb_waiting=False, trigger=True), "manual trigger")

    def test_no_seed_without_reason_or_when_stale(self):
        self.assertEqual(self.seed(phaseb_waiting=False), "")
        self.assertEqual(self.seed(green_sha="s"), "")
        self.assertEqual(self.seed(descends=False), "")
        self.assertEqual(self.seed(attempted=["g"]), "")
        self.assertEqual(self.seed(seed_queued=True), "")

    def test_seed_is_cut_from_green_even_when_the_trunk_moved_past_it(self):
        self.assertEqual(self.seed(green_sha="g", trunk_sha="newer"), "phase-B branch waiting")

    def test_phaseb_candidates(self):
        branches = {"b-phaseb": "t1", "a-phaseb": "t2", "done-phaseb": "t3", "held-phaseb": "t4", "red-phaseb": "t5"}
        out = ap.phaseb_candidates(branches, lambda n: n != "done-phaseb", {"held-phaseb"}, {"red-phaseb": "t5@S"}, "S")
        self.assertEqual(out, ["a-phaseb", "b-phaseb"])

    def test_skip_list_and_superseded(self):
        branches = {"a-phaseb": "t1", "a-phaseb-2": "t2", "b-phaseb": "t3", "det-phaseb": "t4", "c-phaseb-x": "t5"}
        merged = {"a-phaseb-2"}
        out = ap.phaseb_candidates(branches, lambda n: n not in merged, set(), {}, "S", frozenset({"det-phaseb"}))
        self.assertEqual(out, ["b-phaseb", "c-phaseb-x"])

    def test_parse_skip(self):
        text = "# c\ndet-math-phaseb # note\n\n  x-phaseb  \n"
        self.assertEqual(ap.parse_skip(text), {"det-math-phaseb", "x-phaseb"})

    def test_red_branch_retried_when_seed_or_tip_moves(self):
        branches = {"red-phaseb": "t5"}
        self.assertEqual(ap.phaseb_candidates(branches, lambda n: True, set(), {"red-phaseb": "t5@S"}, "S2"), ["red-phaseb"])
        self.assertEqual(ap.phaseb_candidates({"red-phaseb": "t6"}, lambda n: True, set(), {"red-phaseb": "t5@S"}, "S"), ["red-phaseb"])

    def test_master_ci_line(self):
        self.assertEqual(ap.parse_master_ci("abc GREEN\n"), ("abc", "GREEN"))
        self.assertEqual(ap.parse_master_ci(""), ("", ""))


class FakeWorld:
    """A scripted git and ./x: `rules` maps a predicate on the command line to a Result; every command is recorded."""

    def __init__(self):
        self.calls: list[tuple[list[str], str]] = []
        self.rules: list[tuple[str, ap.Result]] = []
        self.refs = {TRUNK_REF: "t" * 40}

    def when(self, needle: str, code: int = 0, out: str = ""):
        self.rules.append((needle, ap.Result(code, out)))

    def run(self, cmd, cwd, timeout, stdin=""):
        self.calls.append((list(cmd), cwd))
        line = " ".join(cmd)
        for needle, res in self.rules:
            if needle in line:
                return res
        if cmd[:2] == ["git", "rev-parse"] and "--verify" in cmd:
            return ap.Result(0, self.refs.get(cmd[-1], "") + "\n") if cmd[-1] in self.refs else ap.Result(1, "")
        return OK

    def ran(self, needle: str) -> bool:
        return any(needle in " ".join(c) for c, _ in self.calls)


class PassBase(unittest.TestCase):
    """The scripted world (fake git and ./x, a temp main checkout) the install tests run against."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = os.path.join(self.tmp.name, "coord")
        os.makedirs(home)
        self.main = os.path.join(self.tmp.name, "charmi")
        os.makedirs(os.path.join(self.main, "build", "bin"))
        with open(os.path.join(self.main, "build", "bin", "charmc"), "w") as f:
            f.write("old")
        queue_dir = os.path.join(self.tmp.name, "queue")
        patched = mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": queue_dir})
        patched.start()
        self.addCleanup(patched.stop)
        self.world = FakeWorld()
        self.clock = datetime.datetime(2026, 11, 30, 5, 0, 0, tzinfo=datetime.timezone.utc)
        self.master_ci = os.path.join(self.tmp.name, "latest")
        self.free_gb = 64.0
        self.env = ap.Env(home, self.main, self.master_ci, run=self.world.run, now=lambda: self.clock,
                          free_gb=lambda: self.free_gb, known_good_dir=os.path.join(self.tmp.name, "known-good"),
                           bin_dir=os.path.join(self.tmp.name, "bin"))
        self.trunk = "t" * 40

    def log_text(self) -> str:
        with open(self.env.log_file) as f:
            return f.read()

    def charmc(self) -> str:
        with open(os.path.join(self.main, "build", "bin", "charmc")) as f:
            return f.read()

class PassTests(PassBase):
    def test_install_skipped_when_checkout_dirty(self):
        self.world.when("diff --name-only", out="std/a.charmi\n")
        self.world.when(f"{self.main} branch", out=ap.TRUNK + "\n")
        self.world.when(f"{self.main} blocking-changes", out="foo\n")
        state = {"installed": "a" * 40}
        ap.install_pass(self.env, state)
        self.assertIn("SKIPPED install", self.log_text())
        self.assertFalse(self.world.ran("fast-forward"))
        self.assertEqual(state["installed"], "a" * 40)

    def test_install_moves_clean_detached_checkout(self):
        self.world.when("diff --name-only", out="charmc/src/a.charmi\n")
        self.world.when("try run", 0, "smoke ok\n")  # `branch` prints nothing: detached HEAD / jj @ on no bookmark
        state = {"installed": "a" * 40}
        ap.install_pass(self.env, state)
        self.assertTrue(self.world.ran(f"checkout-trunk {ap.TRUNK}"))
        self.assertIn("MOVED main checkout from a detached HEAD", self.log_text())

    def test_main_clears_stale_locks_before_the_first_git_command(self):
        order = []
        with mock.patch.object(ap.vcs, "clear_stale_locks", side_effect=lambda cwd: order.append("clear")), \
                mock.patch.object(ap, "reexec_from_trunk", side_effect=lambda *a: order.append("reexec")), \
                mock.patch.object(ap, "run_passes", return_value=0):
            self.assertEqual(ap.main(["run"]), 0)
        self.assertEqual(order, ["clear", "reexec"])

    def test_reexec_runs_the_trunk_snapshot_once(self):
        with mock.patch.dict(os.environ), mock.patch.object(ap.subprocess, "run") as run, \
                mock.patch.object(ap.os, "execv") as execv, mock.patch.object(ap.os.path, "exists", return_value=True):
            os.environ.pop(ap.SNAPSHOT_ENV, None)
            run.return_value.returncode = 0
            ap.reexec_from_trunk(["run"], self.env)
            snap = os.environ[ap.SNAPSHOT_ENV]
            self.assertIn(f"git archive {ap.ORIGIN_TRUNK} tools", run.call_args[0][0])
            self.assertEqual(execv.call_args[0][1][-2:], [os.path.join(snap, "tools", "coord", "autopilot.py"), "run"])
            execv.reset_mock()
            ap.reexec_from_trunk(["run"], self.env)  # already the snapshot: no second exec
            execv.assert_not_called()

    def test_install_moves_clean_checkout_off_lane_branch(self):
        self.world.when("diff --name-only", out="charmc/src/a.charmi\n")
        self.world.when(f"{self.main} branch", out="infra-loop\n")
        self.world.when("try run", 0, "smoke ok\n")
        state = {"installed": "a" * 40}
        ap.install_pass(self.env, state)
        self.assertTrue(self.world.ran(f"checkout-trunk {ap.TRUNK}"))
        self.assertIn(f"MOVED main checkout from infra-loop to {ap.TRUNK}", self.log_text())
        self.assertEqual(state["installed"], self.trunk)

    def test_install_off_trunk_with_changes_skips_and_files_bug_once(self):
        import queue_runner as qr
        bugs = os.path.join(self.tmp.name, "bugs.jsonl")
        self.world.when("diff --name-only", out="charmc/src/a.charmi\n")
        self.world.when(f"{self.main} branch", out="infra-loop\n")
        self.world.when(f"{self.main} status", out="foo\n")
        state = {"installed": "a" * 40}
        old, qr.BUGS_JSONL = qr.BUGS_JSONL, bugs
        self.addCleanup(setattr, qr, "BUGS_JSONL", old)
        ap.install_pass(self.env, state)
        ap.install_pass(self.env, state)
        self.assertFalse(self.world.ran("checkout-trunk"))
        self.assertIn("SKIPPED install", self.log_text())
        with open(bugs) as f:
            self.assertEqual(len(f.read().splitlines()), 1)

    def test_install_ok_records_sha(self):
        self.world.when("diff --name-only", out="charmc/src/a.charmi\n")
        self.world.when(f"{self.main} branch", out=ap.TRUNK + "\n")
        self.world.when("smoke ok", 0, "smoke ok")
        self.world.when("try run", 0, "smoke ok\n")
        state = {"installed": "a" * 40}
        ap.install_pass(self.env, state)
        self.assertEqual(state["installed"], self.trunk)
        self.assertIn("INSTALLED", self.log_text())
        self.assertTrue(self.world.ran("publish_o2.sh") and self.world.ran("./x bootstrap"))

    def test_failed_smoke_restores_previous_compiler(self):
        self.world.when("diff --name-only", out="std/a.charmi\n")
        self.world.when(f"{self.main} branch", out=ap.TRUNK + "\n")
        self.world.when("./x bootstrap", 0, "")

        def bootstrap_replaces(cmd, cwd, timeout, stdin=""):
            if cmd[:2] == ["./x", "bootstrap"]:
                with open(os.path.join(self.main, "build", "bin", "charmc"), "w") as f:
                    f.write("new")
            return self.world.run(cmd, cwd, timeout, stdin)

        self.env.run = bootstrap_replaces
        self.world.when("try run", 1, "boom")
        state = {"installed": "a" * 40}
        ap.install_pass(self.env, state)
        self.assertEqual(self.charmc(), "old")
        self.assertEqual(state["installed"], "a" * 40)
        self.assertIn("previous compiler kept", self.log_text())

    def install_with_canary(self, changed: str, code: int, out: str = "") -> dict:
        """An install whose bootstrap leaves a "new" compiler and whose canary run exits `code`."""
        self.world.when("diff --name-only", out=changed)
        self.world.when(f"{self.main} branch", out=ap.TRUNK + "\n")
        self.world.when("canary.py", code, out)
        self.world.when("try run", 0, "smoke ok\n")

        def bootstrap_replaces(cmd, cwd, timeout, stdin=""):
            if cmd[-2:] == ["./x", "bootstrap"]:
                with open(os.path.join(self.main, "build", "bin", "charmc"), "w") as f:
                    f.write("new")
            return self.world.run(cmd, cwd, timeout, stdin)

        self.env.run = bootstrap_replaces
        state = {"installed": "a" * 40}
        ap.install_pass(self.env, state)
        return state

    def test_new_canary_errors_hold_the_install(self):
        report = "canary tuff: 51 errors (baseline 1, tip abc), 50 new, 140 s\n  src/a.charmi:3: B0103 bad\n"
        state = self.install_with_canary("charmc/src/checkers/borrow.charmi\n", 1, report)
        self.assertEqual(self.charmc(), "old")
        self.assertEqual(state["installed"], "a" * 40)
        self.assertIn(f"INSTALL HELD {self.trunk[:9]} canary: 50 new errors (tuff)", self.log_text())
        with open(queue_runner.bugs_path()) as f:
            self.assertIn("canary-held-" + self.trunk[:9], f.read())

    def test_clean_canary_installs(self):
        state = self.install_with_canary("std/a.charmi\n", 0, "canary tuff: 1 errors (baseline 1, tip abc), 0 new, 140 s\n")
        self.assertEqual(self.charmc(), "new")
        self.assertEqual(state["installed"], self.trunk)

    def test_install_gate_runs_a_small_test_window_and_logs_the_canary(self):
        out = "canary tuff: 1 errors (baseline 1, tip abc), 0 new, 9 s\nCANARY tuff 4m12s main+6 tests ok\n"
        self.install_with_canary("std/a.charmi\n", 0, out)
        argv = next(c for c, _ in self.world.calls if "canary.py" in " ".join(c))
        self.assertEqual(argv[argv.index("--test-files") + 1], str(ap.GATE_TEST_FILES))
        self.assertEqual(argv[argv.index("--test-budget") + 1], str(ap.GATE_TEST_BUDGET))
        self.assertIn(f"CANARY {self.trunk[:9]} tuff 4m12s main+6 tests ok", self.log_text())

    def test_canary_that_cannot_run_does_not_hold(self):
        state = self.install_with_canary("std/a.charmi\n", 2)
        self.assertEqual(state["installed"], self.trunk)

    def test_canary_is_skipped_when_no_checker_sema_or_std_changed(self):
        state = self.install_with_canary("charmc/src/lsp/a.charmi\n", 1, "canary tuff: 9 errors (baseline 1, tip a), 8 new, 1 s\n")
        self.assertEqual(state["installed"], self.trunk)
        self.assertFalse(self.world.ran("canary.py"))

    def test_install_ignores_a_move_without_compiler_inputs(self):
        self.world.when("diff --name-only", out="docs/a.md\n")
        state = {"installed": "a" * 40}
        ap.install_pass(self.env, state)
        self.assertFalse(self.world.ran("fast-forward"))
        self.assertEqual(state["installed"], self.trunk)

    def test_seed_pass_never_pushes_the_trunk_and_queues_priority(self):
        green = "g" * 40
        with open(self.master_ci, "w") as f:
            f.write(green + " GREEN\n")
        self.world.when("show", out="commit " + "s" * 40 + "\n")
        self.world.when("for-each-ref", out="origin/x-phaseb 1\n")
        self.world.when("cherry", out="+ abc\n")
        self.world.when("diff --name-only " + green + " HEAD", out="bootstrap/charmc.wasm.txt\nthird_party/deps.toml\n")
        self.world.when("try run", 0, "smoke ok\n")
        state = {}
        ap.seed_pass(self.env, state)
        pushes = [c for c, _ in self.world.calls if c[:2] == ["git", "push"]]
        self.assertEqual(len(pushes), 1)
        self.assertEqual(pushes[0][-1], state["seed_branch"])
        self.assertNotIn(ap.TRUNK, pushes[0])
        self.assertFalse(any("--force" in c or "-f" in c for c in pushes[0]))
        self.assertTrue(self.world.ran("queue add " + state["seed_branch"] + " --priority"))
        self.assertIn(green, state["seed_attempted"])

    def test_seed_commit_touching_charmc_is_refused(self):
        green = "g" * 40
        with open(self.master_ci, "w") as f:
            f.write(green + " GREEN\n")
        self.world.when("show", out="commit " + "s" * 40 + "\n")
        self.world.when("for-each-ref", out="origin/x-phaseb 1\n")
        self.world.when("cherry", out="+ abc\n")
        self.world.when("diff --name-only " + green + " HEAD", out="charmc/src/a.charmi\n")
        ap.seed_pass(self.env, {})
        self.assertFalse(self.world.ran("git push"))
        self.assertIn("SKIPPED seed", self.log_text())

    def seed_setup(self, green: str = "g" * 40) -> None:
        with open(self.master_ci, "w") as f:
            f.write(green + " GREEN\n")
        self.world.when("show", out="commit " + "s" * 40 + "\n")
        self.world.when("for-each-ref", out="origin/x-phaseb 1\n")
        self.world.when("cherry", out="+ abc\n")

    def test_seed_failure_logs_files_a_bug_and_is_not_retried(self):
        self.seed_setup()
        self.world.when("seed-step", 137, "Killed\n")
        state = {}
        ap.seed_pass(self.env, state)
        self.assertIn("SEED FAILED " + "g" * 9, self.log_text())
        self.assertIn("exit 137", self.log_text())
        self.assertIn("g" * 40, state["seed_attempted"])
        with open(os.path.join(self.tmp.name, "queue", "bugs.jsonl")) as f:
            self.assertEqual(sum("autopilot-seed-failed-" + "g" * 9 in line for line in f), 1)
        self.world.calls.clear()
        ap.seed_pass(self.env, state)
        self.assertFalse(self.world.ran("seed-step"))

    def test_seed_attempt_is_saved_before_the_build(self):
        self.seed_setup()
        self.world.when("seed-step", 1, "x")
        ap.seed_pass(self.env, {})
        self.assertIn("g" * 40, self.env.load_state()["seed_attempted"])

    def test_seed_waits_for_free_memory(self):
        self.seed_setup()
        self.free_gb = 3.0
        state = {}
        ap.seed_pass(self.env, state)
        self.assertFalse(self.world.ran("seed-step"))
        self.assertIn("SEED WAIT", self.log_text())
        self.assertEqual(state.get("seed_attempted"), [])

    def test_builds_run_in_their_own_memory_scope(self):
        self.seed_setup()
        ap.seed_pass(self.env, {})
        build = [c for c, _ in self.world.calls if "seed-step" in c or "bootstrap" in c]
        self.assertTrue(build)
        for c in build:
            self.assertEqual(c[:len(ap.HEAVY_SCOPE)], ap.HEAVY_SCOPE)
        self.assertIn("MemoryMax=8G", ap.HEAVY_SCOPE)

    def test_seed_waits_on_red_master_ci(self):
        with open(self.master_ci, "w") as f:
            f.write("g" * 40 + " RED\n")
        ap.seed_pass(self.env, {})
        self.assertFalse(self.world.ran("seed-step"))

    def test_phaseb_conflict_is_skipped_and_the_next_branch_still_runs(self):
        self.world.when("for-each-ref", out="origin/a-phaseb 1\norigin/b-phaseb 2\n")
        self.world.when("cherry", out="+ abc\n")
        self.world.when("show", out="commit " + "s" * 40 + "\n")
        self.world.when("merge --no-ff --no-edit origin/a-phaseb", 1, "CONFLICT in x")
        self.world.when("try run", 0, "smoke ok\n")
        state = {}
        ap.phaseb_pass(self.env, state)
        log = self.log_text()
        self.assertIn("SKIPPED phaseb a-phaseb: conflict", log)
        self.assertIn("QUEUED b-phaseb priority", log)
        self.assertTrue(self.world.ran("merge --abort"))
        self.assertFalse(self.world.ran("queue add a-phaseb"))
        self.assertEqual(state["phaseb_attempted"]["a-phaseb"], "1@" + "s" * 40)

    def test_phaseb_red_smoke_is_not_queued(self):
        self.world.when("for-each-ref", out="origin/a-phaseb 1\n")
        self.world.when("cherry", out="+ abc\n")
        self.world.when("show", out="commit S\n")
        self.world.when("ci.sh --smoke", 1, "FAIL")
        ap.phaseb_pass(self.env, {})
        self.assertFalse(self.world.ran("queue add"))
        self.assertIn("ci --smoke red", self.log_text())

    def test_phaseb_leaves_queue_lanes_alone(self):
        qdir = os.path.join(self.env.coord_home, "queue", "pending")
        os.makedirs(qdir)
        with open(os.path.join(qdir, "1-a-phaseb.json"), "w") as f:
            json.dump({"lane": "a-phaseb"}, f)
        self.world.when("for-each-ref", out="origin/a-phaseb 1\n")
        self.world.when("cherry", out="+ abc\n")
        self.world.when("show", out="commit S\n")
        ap.phaseb_pass(self.env, {})
        self.assertFalse(self.world.ran("merge"))

    def test_landed_logged_once_for_a_queued_branch(self):
        state = {"queued": {"b-phaseb": "tip"}}
        ap.landed_pass(self.env, state)
        self.assertEqual(state["queued"], {})
        self.assertIn("LANDED b-phaseb", self.log_text())

    def test_log_lines_are_utc_and_waves_get_the_event(self):
        self.env.log("INSTALLED", "x", waves=True)
        with open(self.env.waves_file) as f:
            self.assertTrue(f.read().startswith("2026-11-30T05:00:00Z INSTALLED x"))

    def test_the_install_holds_the_lock_and_builds_o2_once(self):
        import fcntl
        held = []

        def run(cmd, cwd, timeout, stdin=""):
            if "publish_o2.sh" in " ".join(cmd):
                with open(os.path.join(self.env.coord_home, "autopilot.lock"), "w") as other:
                    try:
                        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        held.append(True)  # the install pass is the one holding it
            return self.world.run(cmd, cwd, timeout, stdin)
        self.env.run = run
        self.world.when("diff --name-only", out="charmc/src/a.charmi\n")
        self.world.when(f"{self.main} branch", out=ap.TRUNK + "\n")
        self.world.when("try run", 0, "smoke ok\n")
        self.env.save_state({"installed": "a" * 40})
        ap.run_passes(self.env, ["install"])
        self.assertEqual(held, [True])
        self.assertEqual(sum("publish_o2.sh" in " ".join(c) for c, _ in self.world.calls), 1)
        self.assertEqual(self.env.load_state()["installed"], self.trunk)

    def test_wrappers_exec_the_checkout_tool_instead_of_copying_it(self):
        bin_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_dir)
        stale = os.path.join(bin_dir, "charmi-master-ci")
        with open(stale, "w") as f:
            f.write("#!/bin/sh\n# an old copy\n")
        ap.install_wrapper(bin_dir, "charmi-master-ci", "/co/tools/master_ci.sh")
        with open(stale) as f:
            self.assertEqual(f.read(), '#!/bin/sh\nexec sh "/co/tools/master_ci.sh" "$@"\n')
        self.assertTrue(os.access(stale, os.X_OK))

    def test_second_run_is_refused_by_the_lock(self):
        import fcntl
        with open(os.path.join(self.env.coord_home, "autopilot.lock"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            ap.run_passes(self.env, ["install"])
        self.assertIn("BUSY", self.log_text())
        self.assertFalse(self.world.ran("fetch"))


class KnownGoodTests(PassBase):
    """The known-good copy after an install (tools/coord/known_good.py); inherits PassTests' fake world."""

    def setUp(self):
        super().setUp()
        self.kg = self.env.known_good_dir
        os.makedirs(os.path.join(self.main, "std"))
        with open(os.path.join(self.main, "std", "mem.charmi"), "w") as f:
            f.write("std")
        os.makedirs(os.path.join(self.main, "pkg", "web", "src"))
        with open(os.path.join(self.main, "pkg", "web", "src", "web.charmi"), "w") as f:
            f.write("pkg")

    def install(self, compiler: str = "new") -> None:
        with open(os.path.join(self.main, "build", "bin", "charmc"), "w") as f:
            f.write(compiler)
        with open(os.path.join(self.main, "build", "bin", "charmi"), "w") as f:
            f.write("charmi " + compiler)
        self.world.when("diff --name-only", out="charmc/src/a.charmi\n")
        self.world.when(f"{self.main} branch", out=ap.TRUNK + "\n")
        self.world.when("try run", 0, "smoke ok\n")
        ap.install_pass(self.env, {"installed": "a" * 40})

    def test_install_publishes_charmc_and_std_and_points_current(self):
        self.install()
        ident = kg.current(self.kg)
        self.assertEqual(len(ident), 12)
        self.assertEqual(open(os.path.join(self.kg, "current", "bin", "charmc")).read(), "new")
        self.assertTrue(os.path.isfile(os.path.join(self.kg, "current", "std", "mem.charmi")))
        self.assertEqual(open(os.path.join(self.kg, "current", "INSTALL")).read(), f"charmc={ident} std={self.trunk}\n")
        self.assertTrue(os.path.isfile(os.path.join(self.kg, "README")))
        self.assertEqual(open(os.path.join(self.kg, "current", "bin", "charmi")).read(), "charmi new")
        self.assertTrue(os.path.isfile(os.path.join(self.kg, "current", "pkg", "web", "src", "web.charmi")))
        self.assertIn(f"KNOWN-GOOD {self.trunk[:9]} {ident}", self.log_text())

    def test_bin_link_goes_through_current_and_a_flip_keeps_a_process_in_one_tree(self):
        """~/.local/bin/charmc -> <base>/current/bin/charmc; charmc takes its std from its own real path, resolved once."""
        self.install("one")
        first = kg.current(self.kg)
        for name in ("charmc", "charmi"):
            self.assertEqual(os.readlink(os.path.join(self.env.bin_dir, name)), os.path.join(self.kg, "current", "bin", name))
        bin_link = os.path.join(self.env.bin_dir, "charmc")
        exe = os.path.realpath(bin_link)  # what /proc/self/exe gives a process started now
        self.install("two")  # flips `current` between the process's two lookups
        self.assertNotEqual(kg.current(self.kg), first)
        std_of = lambda exe_path: os.path.join(os.path.dirname(os.path.dirname(exe_path)), "std")
        self.assertEqual(std_of(exe), os.path.join(self.kg, first, "std"))
        self.assertEqual(open(exe).read(), "one")
        self.assertTrue(os.path.isfile(os.path.join(std_of(exe), "mem.charmi")))
        new_exe = os.path.realpath(bin_link)
        self.assertEqual(open(new_exe).read(), "two")
        self.assertEqual(os.path.dirname(os.path.dirname(new_exe)), os.path.join(self.kg, kg.current(self.kg)))

    def test_failed_smoke_publishes_nothing(self):
        self.world.when("diff --name-only", out="std/a.charmi\n")
        self.world.when(f"{self.main} branch", out=ap.TRUNK + "\n")
        self.world.when("try run", 1, "boom")
        ap.install_pass(self.env, {"installed": "a" * 40})
        self.assertEqual(kg.entries(self.kg), [])

    def test_keeps_the_last_three_and_current_even_when_older(self):
        for n in range(5):
            self.install(f"compiler {n}")
            os.utime(os.path.join(self.kg, kg.current(self.kg), "INSTALL"), (1000 + n, 1000 + n))
        self.assertEqual(len(kg.entries(self.kg)), 3)
        newest, pinned = kg.entries(self.kg)[0], kg.entries(self.kg)[-1]
        kg.set_current(self.kg, pinned)
        kg.prune(self.kg, keep=1)
        self.assertEqual(set(kg.entries(self.kg)), {newest, pinned})
        self.assertEqual(kg.current(self.kg), pinned)

    def test_set_pins_by_prefix_and_rejects_unknown(self):
        self.install("one")
        first = kg.current(self.kg)
        self.install("two")
        self.assertNotEqual(kg.current(self.kg), first)
        self.assertEqual(kg.main(["--set", first[:6]], self.kg), 0)
        self.assertEqual(kg.current(self.kg), first)
        self.assertEqual(kg.main(["--set", "zzzz"], self.kg), 1)
        self.assertEqual(kg.current(self.kg), first)

    def test_publish_failure_is_logged_not_fatal(self):
        shutil.rmtree(os.path.join(self.main, "std"))
        self.install()
        self.assertIn("KNOWN-GOOD FAILED", self.log_text())

    def test_install_tool_prune_ignores_known_good(self):
        """tools/install.py prune looks at `<share>/*/INSTALL`: `known-good` has none of its own."""
        import install as install_tool
        self.install()
        share = os.path.dirname(self.kg)
        os.makedirs(os.path.join(share, "sha1"))
        open(os.path.join(share, "sha1", "INSTALL"), "w").close()
        install_tool.prune(share, 0, current="sha1")
        self.assertEqual(len(kg.entries(self.kg)), 1)


class CopyAtomicTests(unittest.TestCase):
    def test_replaces_a_binary_a_child_is_executing(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            busy, src = os.path.join(d, "charmc"), os.path.join(d, "new")
            shutil.copy2(shutil.which("sleep"), busy)
            with open(src, "wb") as f:
                f.write(b"new")
            old_inode = os.stat(busy).st_ino
            child = subprocess.Popen([busy, "60"])
            try:
                ap.copy_atomic(src, busy)
                self.assertNotEqual(os.stat(busy).st_ino, old_inode)  # a new file: the child keeps the old one
                self.assertIsNone(child.poll())
                with open(busy, "rb") as f:
                    self.assertEqual(f.read(), b"new")
                self.assertEqual(os.listdir(d).count("charmc.tmp%d" % os.getpid()), 0)
            finally:
                child.kill()
                child.wait()

    def test_replaces_a_symlink_without_writing_through(self):
        with tempfile.TemporaryDirectory() as d:
            target, link, src = (os.path.join(d, n) for n in ("target", "charmc", "new"))
            for path, text in ((target, "t"), (src, "n")):
                with open(path, "w") as f:
                    f.write(text)
            os.symlink(target, link)
            ap.copy_atomic(src, link)
            self.assertFalse(os.path.islink(link))
            with open(target) as f:
                self.assertEqual(f.read(), "t")


if __name__ == "__main__":
    unittest.main()


class InstallBusyCompilerTests(PassBase):
    """The install entry point while a child process executes build/bin/charmc (a symlink to the cached binary)."""

    def test_failed_step_restores_over_a_running_compiler(self):
        import subprocess
        target = os.path.join(self.tmp.name, "wasm-bin-charmc")
        shutil.copy2(shutil.which("sleep"), target)
        link = os.path.join(self.main, "build", "bin", "charmc")
        os.unlink(link)
        os.symlink(target, link)
        self.world.when("diff --name-only", out="charmc/src/a.charmi\n")
        self.world.when("publish_o2", 1, "boom")
        child = subprocess.Popen([link, "60"])
        try:
            ap.install_pass(self.env, {"installed": "a" * 40})
        finally:
            child.kill()
            child.wait()
        self.assertIn("previous compiler kept", self.log_text())
        self.assertFalse(os.path.islink(link))
        self.assertTrue(os.path.exists(target))  # the running binary was never written


class RunPassesLogTests(PassBase):
    def test_a_crashing_pass_logs_its_traceback(self):
        with mock.patch.dict(ap.PASSES, {"install": mock.Mock(side_effect=OSError(26, "Text file busy"))}):
            ap.run_passes(self.env, ["install"])
        self.assertIn("Traceback", self.log_text())


class SnapshotImportTests(unittest.TestCase):
    def test_imports_from_git_archive_snapshot(self):
        """The unit runs `python3 -I` on a `git archive` copy of tools/: every sibling import must resolve there."""
        import subprocess
        with tempfile.TemporaryDirectory() as snap:
            subprocess.run(f"git archive HEAD tools | tar -x -C {snap}", shell=True, cwd=ROOT, check=True)
            script = os.path.join(snap, "tools", "coord", "autopilot.py")
            r = subprocess.run([sys.executable, "-I", script, "status", "--help"], capture_output=True, text=True,
                               cwd=snap)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_unit_logs_a_crash(self):
        unit = open(os.path.join(ROOT, "tools", "coord", "systemd", "charmi-autopilot.service")).read()
        self.assertIn("AUTOPILOT CRASH", unit)
