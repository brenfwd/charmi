"""tools/coord/canary.py: the downstream canary's snapshots, baselines, error keys and exit status, with fake compilers."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tools", "coord"))
import canary  # noqa: E402

APP_SRC = 'fn a() {}\n    let x: i32 = "a"\nfn b() {}\n'


def diag(code: str, line: int, msg: str = "bad") -> str:
    return json.dumps({"type": "diagnostic", "level": "error", "code": code, "message": msg, "file": "src/m.charmi", "line": line})


def fake_compiler(path: str, diags: list[str], finish: bool = True) -> str:
    """A `charmc` that prints `diags` (and `finished` when `finish`) whatever it is asked."""
    lines = diags + ([json.dumps({"type": "finished", "status": "failed", "exit": 1})] if finish else [])
    with open(path, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\ncat <<'END'\n" + "\n".join(lines) + "\nEND\n")
    os.chmod(path, 0o755)
    return path


class CanaryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        self.src = os.path.join(t, "app")
        os.makedirs(os.path.join(self.src, "charmi", "src"))
        self.write_app(APP_SRC)
        for argv in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", self.src, *argv], check=True)
        self.app = canary.App("app", self.src, "charmi")
        self.state = os.path.join(t, "state")
        self.installed = fake_compiler(os.path.join(t, "installed"), [diag("T0001", 2)])
        for name, value in (("INSTALLED", self.installed), ("SCOPE", [])):
            old = getattr(canary, name)
            setattr(canary, name, value)
            self.addCleanup(setattr, canary, name, old)

    def write_app(self, text: str) -> None:
        with open(os.path.join(self.src, "charmi", "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "app"\n')
        with open(os.path.join(self.src, "charmi", "src", "m.charmi"), "w", encoding="utf-8") as f:
            f.write(text)

    def run_canary(self, compiler: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = canary.run((self.app,), compiler, "", self.state, 60)
        return code, out.getvalue()

    def test_same_errors_as_baseline_are_not_new(self):
        code, out = self.run_canary(fake_compiler(os.path.join(self.tmp.name, "c"), [diag("T0001", 2)]))
        self.assertEqual(code, 0, out)
        self.assertIn("1 errors (baseline 1", out)

    def test_new_error_exits_1_and_lists_it(self):
        code, out = self.run_canary(fake_compiler(os.path.join(self.tmp.name, "c"), [diag("T0001", 2), diag("B0002", 1, "false borrow")]))
        self.assertEqual(code, 1)
        self.assertIn("1 new", out)
        self.assertIn("src/m.charmi:1: B0002 false borrow", out)

    def test_at_most_ten_new_errors_are_shown(self):
        code, out = self.run_canary(fake_compiler(os.path.join(self.tmp.name, "c"), [diag("B0002", 1, f"m{i}") for i in range(14)]))
        self.assertEqual(code, 1)
        self.assertEqual(out.count("B0002"), canary.MAX_SHOWN)
        self.assertIn("and 4 more", out)

    def test_error_key_survives_line_shifts(self):
        errors, finished = canary.parse_errors(diag("T0001", 2) + "\n", os.path.join(self.src, "charmi"))
        self.assertFalse(finished)
        self.assertEqual(errors[0].key, ("T0001", "src/m.charmi", 'let x: i32 = "a"'))
        shifted, _ = canary.parse_errors(diag("T0001", 9) + "\n", os.path.join(self.src, "charmi"))
        self.assertEqual(len(canary.new_errors(errors, errors)), 0)
        self.assertEqual(shifted[0].key[:2], errors[0].key[:2])

    def test_second_copy_of_a_known_error_is_new(self):
        err = canary.Err("T1", "f", 1, "x", "m")
        self.assertEqual(canary.new_errors([err, err], [err]), [err])

    def test_generator_killed_for_memory_is_infra_not_new(self):
        """K0203 `exit status 9` is the host killing a generator child for memory: retried once, then reported as
        INFRA and not counted (the Tuff loot_table hold, 2026-12-09)."""
        runs = os.path.join(self.tmp.name, "runs")
        killed = diag("K0203", 0, "generator `loot_table` failed (exit status 9)")
        path = fake_compiler(os.path.join(self.tmp.name, "c"), [diag("T0001", 2), killed])
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"echo run >> {runs}\n")
        code, out = self.run_canary(path)
        self.assertEqual(code, 0, out)
        self.assertIn("INFRA (not counted, killed for memory twice)", out)
        with open(runs, encoding="utf-8") as f:
            self.assertEqual(len(f.read().splitlines()), 2)  # the first check and its one retry

    def test_checks_run_with_caches_off(self):
        """Both compilers check cold: the compiler-keyed caches would replay the baseline's warm entries only."""
        seen = os.path.join(self.tmp.name, "env")
        path = fake_compiler(os.path.join(self.tmp.name, "c"), [diag("T0001", 2)])
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"echo \"$CHARMI_NO_CACHE\" > {seen}\n")
        self.run_canary(path)
        with open(seen, encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "1")

    def test_compiler_that_does_not_finish_is_red(self):
        code, out = self.run_canary(fake_compiler(os.path.join(self.tmp.name, "c"), [diag("T0001", 2)], finish=False))
        self.assertEqual(code, 1)
        self.assertIn(canary.INCOMPLETE, out)

    def test_baseline_is_retaken_when_the_app_tip_moves(self):
        self.run_canary(self.installed)
        base = canary.load_baseline(os.path.join(self.state, "app"))
        self.assertEqual(base["count"], 1)
        fake_compiler(self.installed, [diag("T0001", 2), diag("T0001", 1)])  # the app now has one more error of its own
        self.write_app("fn a() { let y: i32 = 1 }\n" + APP_SRC)
        subprocess.run(["git", "-C", self.src, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "y"], check=True)
        code, out = self.run_canary(self.installed)
        self.assertEqual(code, 0, out)
        self.assertEqual(canary.load_baseline(os.path.join(self.state, "app"))["count"], 2)

    def test_snapshot_is_only_taken_when_the_tip_moves(self):
        snap, tip = canary.refresh_snapshot(self.app, self.state)
        marker = os.path.join(snap, "marker")
        open(marker, "w").close()
        self.assertEqual(canary.refresh_snapshot(self.app, self.state), (snap, tip))
        self.assertTrue(os.path.exists(marker))

    def test_app_without_a_package_is_skipped(self):
        os.remove(os.path.join(self.src, "charmi", "charmi.toml"))
        subprocess.run(["git", "-C", self.src, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "z"], check=True)
        code, out = self.run_canary(self.installed)
        self.assertEqual(code, 0)
        self.assertIn("skipped", out)

    def test_fridgie_package_is_the_repository_root(self):
        fridgie = next(a for a in canary.APPS if a.name == "fridgie")
        self.assertEqual(fridgie.subdir, "")
        self.assertTrue(os.path.isfile(os.path.join(os.path.expanduser(fridgie.source), "charmi.toml")) or not os.path.isdir(os.path.expanduser(fridgie.source)))

    def test_root_package_snapshot(self):
        os.rename(os.path.join(self.src, "charmi", "charmi.toml"), os.path.join(self.src, "charmi.toml"))
        subprocess.run(["git", "-C", self.src, "add", "-A"], check=True)
        subprocess.run(["git", "-C", self.src, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "root"], check=True)
        snap, _ = canary.refresh_snapshot(canary.App("root", self.src, ""), self.state)
        self.assertTrue(canary.has_package(snap))

    def test_new_error_counts_read_the_report(self):
        report = "canary tuff: 51 errors (baseline 1, tip abc), 50 new, 140 s\n  x\ncanary fridgie: 0 errors (baseline 0, tip d), 0 new, 9 s\n"
        self.assertEqual(canary.new_error_counts(report), [("tuff", 50)])

    def test_baseline_compiler_takes_the_baseline(self):
        prev = fake_compiler(os.path.join(self.tmp.name, "prev"), [diag("T0001", 2)])
        new = fake_compiler(os.path.join(self.tmp.name, "new"), [diag("T0001", 2), diag("B0002", 1)])
        fake_compiler(self.installed, [])  # the installed compiler (already the new one) must not take it
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = canary.run((self.app,), new, "", self.state, 60, False, prev)
        self.assertEqual(code, 1, out.getvalue())
        self.assertEqual(canary.load_baseline(os.path.join(self.state, "app"))["count"], 1)

    def add_test_files(self, n: int) -> None:
        for i in range(n):
            with open(os.path.join(self.src, "charmi", "src", f"f{i:02}_tests.charmi"), "w", encoding="utf-8") as f:
                f.write('test "t" {\n    let x = 1\n}\n')
        os.makedirs(os.path.join(self.src, "charmi", "tests"))
        with open(os.path.join(self.src, "charmi", "tests", "it.charmi"), "w", encoding="utf-8") as f:
            f.write("fn it() {}\n")
        subprocess.run(["git", "-C", self.src, "add", "-A"], check=True)
        subprocess.run(["git", "-C", self.src, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "tests"], check=True)

    def run_with_tests(self, compiler: str, size: int = 100) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = canary.run((self.app,), compiler, "", self.state, 60, False, "", (size, 600, 2))
        return code, out.getvalue()

    def test_snapshot_holds_the_test_files_and_finds_them(self):
        self.add_test_files(3)
        snap, _ = canary.refresh_snapshot(self.app, self.state)
        self.assertEqual(canary.test_files(snap), ["src/f00_tests.charmi", "src/f01_tests.charmi", "src/f02_tests.charmi", "tests/it.charmi"])

    def test_new_error_in_a_test_file_is_found(self):
        self.add_test_files(25)  # three chunks
        bad = json.dumps({"type": "diagnostic", "level": "error", "code": "B0101", "message": "false", "file": "src/f03_tests.charmi", "line": 2})
        code, out = self.run_with_tests(fake_compiler(os.path.join(self.tmp.name, "c"), [diag("T0001", 2), bad]))
        self.assertEqual(code, 1, out)
        self.assertIn("src/f03_tests.charmi:2: B0101 false", out)
        self.assertIn("26/26 of 26 test files checked", out)
        self.assertTrue(canary.new_error_counts(out))  # the fake prints it in every chunk, so the count is per chunk

    def test_test_file_errors_of_the_baseline_are_not_new(self):
        self.add_test_files(2)
        bad = json.dumps({"type": "diagnostic", "level": "error", "code": "B0101", "message": "false", "file": "src/f00_tests.charmi", "line": 2})
        fake_compiler(self.installed, [diag("T0001", 2), bad])
        code, out = self.run_with_tests(fake_compiler(os.path.join(self.tmp.name, "c"), [diag("T0001", 2), bad]))
        self.assertEqual(code, 0, out)

    def test_window_rotates_and_reports_coverage(self):
        self.add_test_files(5)  # 6 test files
        _, out = self.run_with_tests(self.installed, size=4)
        self.assertIn("4/4 of 6 test files checked (next window at 4)", out)
        _, out = self.run_with_tests(self.installed, size=4)
        self.assertIn("next window at 2", out)
        files = canary.test_files(canary.refresh_snapshot(self.app, self.state)[0])
        self.assertEqual(canary.rotating_window(files, 4, 4), (files[4:] + files[:2], 2))

    def test_summary_line_names_time_and_coverage(self):
        self.add_test_files(5)
        _, out = self.run_with_tests(self.installed, size=4)
        self.assertRegex(out, r"(?m)^CANARY app 0m\d\ds main\+4 tests ok$")
        self.assertEqual(canary.summary_line("tuff", 252, 6, "2 new"), "CANARY tuff 4m12s main+6 tests 2 new")
        self.assertEqual(canary.new_error_counts(out), [])  # the summary is not an error-count line

    def small_chunks(self) -> None:
        old = canary.CHUNK
        canary.CHUNK = 1
        self.addCleanup(setattr, canary, "CHUNK", old)

    def test_no_chunk_starts_after_the_budget_but_the_first_runs(self):
        self.add_test_files(2)
        self.small_chunks()
        snap, _ = canary.refresh_snapshot(self.app, self.state)
        found, skipped = canary.check_test_chunks(self.installed, "", snap, canary.test_files(snap), 60, 1, time.monotonic() - 1)
        self.assertEqual((len(found), len(skipped)), (1, 2))

    def test_spent_budget_still_checks_one_chunk_in_each_phase(self):
        self.add_test_files(2)
        new = fake_compiler(os.path.join(self.tmp.name, "new"), [diag("T0001", 2)])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            canary.run((self.app,), new, "", self.state, 60, False, self.installed, (100, 0, 1))
        self.assertIn("main+3 tests ok", out.getvalue())

    def test_skipped_files_are_logged(self):
        self.add_test_files(2)
        self.small_chunks()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            canary.run((self.app,), self.installed, "", self.state, 60, False, "", (100, 0, 1))
        self.assertIn("tests skipped: 2 files, budget 0 s", out.getvalue())

    def test_tests_run_beside_main_with_two_jobs(self):
        self.add_test_files(2)
        _, out = self.run_with_tests(self.installed)
        self.assertIn("main+3 tests ok", out)

    def test_paths_that_trigger_the_note(self):

        self.assertTrue(canary.touches_canary_paths(["charmc/src/checkers/borrow.charmi"]))
        self.assertTrue(canary.touches_canary_paths(["std/mem.charmi"]))
        self.assertFalse(canary.touches_canary_paths(["docs/x.md", "charmc/src/lsp/a.charmi"]))


class AdmissionTest(unittest.TestCase):
    """The memory admission of heavy checks, with a fake runner, fake MemAvailable and a fake sleep."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.peak = os.path.join(self.tmp.name, "peak")
        self.ran: list[list[str]] = []
        self.sleeps = 0

    def admission(self, avail_kb, limit=1, peak_kb=3_000_000):
        def runner(argv, cwd):
            self.ran.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", ""), peak_kb

        def sleep(_secs):
            self.sleeps += 1

        return canary.Admission(limit, avail=avail_kb, sleep=sleep, runner=runner)

    def test_waits_until_the_default_peak_plus_margin_is_available(self):
        levels = iter([1_000_000, 5_000_000, canary.DEFAULT_PEAK_KB + canary.MARGIN_KB])
        adm = self.admission(lambda: next(levels))
        self.assertIsNotNone(adm.run(["c"], self.tmp.name, self.peak))
        self.assertEqual((self.sleeps, len(self.ran)), (2, 1))

    def test_measured_peak_is_kept_and_sets_the_next_need(self):
        adm = self.admission(lambda: 3_000_000 + canary.MARGIN_KB)
        adm.run(["c"], self.tmp.name, self.peak)  # the default need (4 GB) is above this, so it only runs once memory allows
        self.assertEqual(self.sleeps, canary.ADMIT_POLLS)
        adm = self.admission(lambda: canary.DEFAULT_PEAK_KB + canary.MARGIN_KB)
        adm.run(["c"], self.tmp.name, self.peak)
        self.assertEqual(canary.Admission.peak_kb(self.peak), 3_000_000)
        adm = self.admission(lambda: 3_000_000 + canary.MARGIN_KB)  # now exactly the measured peak plus the margin
        self.assertIsNotNone(adm.run(["c"], self.tmp.name, self.peak))
        self.assertEqual(self.sleeps, canary.ADMIT_POLLS)

    def test_never_enough_memory_means_no_start(self):
        adm = self.admission(lambda: 0)
        self.assertIsNone(adm.run(["c"], self.tmp.name, self.peak))
        self.assertEqual((self.sleeps, self.ran), (canary.ADMIT_POLLS, []))

    def test_limit_one_never_overlaps(self):
        from concurrent.futures import ThreadPoolExecutor
        live = []
        worst = []

        def runner(argv, cwd):
            live.append(1)
            worst.append(len(live))
            live.pop()
            return subprocess.CompletedProcess(argv, 0, "", ""), 1

        adm = canary.Admission(1, avail=lambda: 1 << 40, sleep=lambda s: None, runner=runner)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda i: adm.run(["c"], self.tmp.name, self.peak), range(8)))
        self.assertEqual(max(worst), 1)

    def test_run_measured_reports_output_and_a_peak(self):
        done, peak = canary.run_measured(["sh", "-c", "echo hi"], self.tmp.name)
        self.assertEqual((done.returncode, done.stdout), (0, "hi\n"))
        self.assertGreater(peak, 0)

    def test_scope_runs_at_low_weight(self):
        self.assertIn("CPUWeight=20", canary.SCOPE)
        self.assertIn("IOWeight=20", canary.SCOPE)


class BaselineCacheTest(CanaryTest):
    def test_baseline_is_kept_for_the_same_compiler_and_dropped_for_another(self):
        self.run_canary(self.installed)
        base_path = os.path.join(self.state, "app")
        self.assertEqual(canary.load_baseline(base_path)["compiler"], canary.compiler_id(self.installed))
        calls = []
        real = canary.check
        canary.check = lambda *a, **k: (calls.append(a), real(*a, **k))[1]
        self.addCleanup(setattr, canary, "check", real)
        self.run_canary(self.installed)
        self.assertEqual(calls, [])  # same compiler sha and tip: no old-compiler run
        fake_compiler(self.installed, [diag("T0001", 2), diag("T0002", 1)])  # a new baseline compiler
        self.run_canary(self.installed)
        self.assertEqual(len(calls), 1)


class ToolchainPathTest(unittest.TestCase):
    def test_bun_dir_is_first_on_path(self):
        with unittest.mock.patch.dict(os.environ, {"PATH": "/usr/bin"}):
            canary.with_toolchain_path()
            canary.with_toolchain_path()
            self.assertEqual(os.environ["PATH"], os.path.expanduser("~/.bun/bin") + os.pathsep + "/usr/bin")


if __name__ == "__main__":
    unittest.main()
