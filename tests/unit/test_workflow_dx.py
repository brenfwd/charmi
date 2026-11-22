"""Unit tests for the holistic workflow & DX tooling (`./x`, `tools/preflight.py`, `tools/doctor.py`,
`tests/charmc/golden.py` `<std>` filtering, `tools/wasm_seed.py --restamp`, and `tools/coord/*`; D-2480..D-2487).

No compiler builds and no wall-clock timing assertions.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "tools", "coord"),
           os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import chain_hash  # noqa: E402
import clean_wave  # noqa: E402
import decisions  # noqa: E402
import doctor  # noqa: E402
import merge_queue as coord_queue  # noqa: E402
import preflight  # noqa: E402
import run_tests  # noqa: E402
import wasm_seed  # noqa: E402
from tests.charmc import golden  # noqa: E402


def _git_init(repo: str) -> None:
    subprocess.run(["git", "init", "-q", "-b", "master"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)


def _write(path: str, content: str, executable: bool = False) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    if executable:
        os.chmod(path, 0o755)


class XWrapperTests(unittest.TestCase):
    def test_help_and_run_path(self) -> None:
        x_bin = os.path.join(ROOT, "x")
        p = subprocess.run([x_bin, "--help"], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        for subcmd in ("check", "dev", "fmt", "test", "preflight", "seed-step", "gate", "land", "queue", "clean-wave", "doctor", "grep", "changed"):
            self.assertIn(f"./x {subcmd}", p.stdout)

        env = dict(os.environ, CHARMI_X_NO_SLICE="1")
        r = subprocess.run([x_bin, "run", "--", "sh", "-c", "printf '%s' \"$PATH\""],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(".local/bin", r.stdout)


class PreflightTests(unittest.TestCase):
    def setUp(self) -> None:  # lint runs real unittest subprocesses on the real tree: tested in test_xlint
        patcher = unittest.mock.patch.object(preflight.lint, "run_lint", return_value=0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_tracked_scratch_fails_while_untracked_passes(self) -> None:
        with tempfile.TemporaryDirectory() as repo:
            _git_init(repo)
            _write(os.path.join(repo, ".gitignore"), "scratch/\n")
            _write(os.path.join(repo, "README.md"), "hi\n")
            subprocess.run(["git", "add", ".gitignore", "README.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)

            # Untracked scratch file is allowed
            _write(os.path.join(repo, "scratch", "notes.md"), "local scratch\n")
            self.assertEqual(preflight.run_preflight(repo, skip_fmt=True, skip_seed=True, quiet=True), 0)

            # Force-tracked scratch file fails immediately
            subprocess.run(["git", "add", "-f", "scratch/notes.md"], cwd=repo, check=True)
            self.assertEqual(preflight.run_preflight(repo, skip_fmt=True, skip_seed=True, quiet=True), 1)

    def test_fmt_and_stage1_seed_checks(self) -> None:
        with tempfile.TemporaryDirectory() as repo, tempfile.TemporaryDirectory() as cache_d:
            _git_init(repo)
            _write(os.path.join(repo, "std", "mem.charmi"), "const X: i32 = 1\n")
            _write(os.path.join(repo, "charmc", "src", "main.charmi"), "pub fn main() void {}\n")
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
            base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()

            log_file = os.path.join(cache_d, "calls.log")
            fake_cc = os.path.join(cache_d, "fake-charmc")
            _write(
                fake_cc,
                f"#!/bin/sh\necho \"$@\" >> '{log_file}'\n"
                "if [ \"$1\" = fmt ] && [ \"$FAKE_FMT_FAIL\" = 1 ]; then exit 1; fi\n"
                "if [ \"$1\" = check ] && [ \"$FAKE_CHECK_FAIL\" = 1 ]; then exit 1; fi\n"
                "exit 0\n",
                executable=True,
            )
            s1_dir = os.path.join(cache_d, "s1", "abc")
            with open(fake_cc, encoding="utf-8") as fh:
                _write(os.path.join(s1_dir, "charmc"), fh.read(), executable=True)

            # Modify std/ without refreshing wasm seed -> stage1 check runs
            _write(os.path.join(repo, "std", "mem.charmi"), "const X: i32 = 2\n")
            old_env = dict(os.environ)
            try:
                os.environ["CHARMC"] = fake_cc
                os.environ["CHARMI_WASM_STAGE1_CACHE"] = os.path.join(cache_d, "s1")
                os.environ["CHARMI_WASM_HEAD"] = os.path.join(cache_d, "empty-head")
                # the seed-keyed stage 1 (D-3276) of this fake tree is the cached fake compiler
                stage1 = mock.patch.object(preflight, "find_stage1_compiler", return_value=os.path.join(s1_dir, "charmc"))
                stage1.start()
                self.addCleanup(stage1.stop)

                os.environ["FAKE_FMT_FAIL"] = "1"
                self.assertEqual(preflight.run_preflight(repo, base=base_sha, quiet=True), 1)

                os.environ["FAKE_FMT_FAIL"] = "0"
                os.environ["FAKE_CHECK_FAIL"] = "1"
                self.assertEqual(preflight.run_preflight(repo, base=base_sha, quiet=True), 1)

                os.environ["FAKE_CHECK_FAIL"] = "0"
                self.assertEqual(preflight.run_preflight(repo, base=base_sha, quiet=True), 0)
            finally:
                os.environ.clear()
                os.environ.update(old_env)


class DoctorTmpSweepTests(unittest.TestCase):
    def test_clean_stale_tmp_respects_age_and_open_fds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_root:
            stale_dir = os.path.join(tmp_root, "charmi-ci.stale1")
            fresh_dir = os.path.join(tmp_root, "charmi-ci.fresh1")
            active_dir = os.path.join(tmp_root, "charmi-ci.active1")
            for d in (stale_dir, fresh_dir, active_dir):
                _write(os.path.join(d, "stage.log"), "hello\n")

            old_ts = time.time() - 7200  # 2 hours ago
            for d in (stale_dir, active_dir):
                os.utime(os.path.join(d, "stage.log"), (old_ts, old_ts))
                os.utime(d, (old_ts, old_ts))

            fd = os.open(os.path.join(active_dir, "stage.log"), os.O_RDONLY)
            try:
                res = doctor.clean_stale_tmp(tmp_root=tmp_root, min_age_minutes=60.0, dry_run=False)
            finally:
                os.close(fd)

            self.assertEqual(res["removed"], [stale_dir])
            self.assertFalse(os.path.exists(stale_dir))
            self.assertTrue(os.path.exists(fresh_dir))
            if os.path.isdir("/proc"):
                self.assertIn(active_dir, res["skipped_active"])
                self.assertTrue(os.path.exists(active_dir))


class GoldenStdFilterTests(unittest.TestCase):
    def test_filter_user_dump_excludes_std_while_keeping_user_items(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            user_src = os.path.join(d, "hello.charmi")
            _write(user_src, 'extern "c" { fn puts(s: *u8) i32 }\npub fn main() void {}\n')
            user_case = golden.Case("run/hello.charmi", user_src, d, False)
            std_case = golden.Case("std/io.charmi", os.path.join(d, "io.charmi"), d, False)

            mod_out = (
                "module hello path=hello.charmi\n"
                "module std.io path=$STD/io.charmi\n"
                "module std.mem path=$STD/mem.charmi\n"
            )
            self.assertEqual(golden.filter_user_dump(user_case, "modules", mod_out), "module hello path=hello.charmi\n")
            self.assertEqual(golden.filter_user_dump(std_case, "modules", mod_out), mod_out)

            cir_out = (
                'extern "c" fn @puts(s: *u8) i32\n\n'
                'extern "c" fn @write(fd: i32, buf: *u8, n: usize) isize\n\n'
                "vtable @vt_std = std.fs.File as std.io.Writer {\n  write: @charmi.std.fs:write\n}\n\n"
                "vtable @vt_user = MyBuf as std.io.Writer {\n  write: @charmi.hello:write\n}\n\n"
                "fn @charmi.std.io:println() void {\n  bb0:\n    return\n}\n\n"
                "fn @charmi.hello:main() void {\n  bb0:\n    call @puts(null)\n    return\n}\n"
            )
            filtered = golden.filter_user_dump(user_case, "cir", cir_out)
            self.assertIn("fn @charmi.hello:main()", filtered)
            self.assertIn("vtable @vt_user = MyBuf as std.io.Writer", filtered)
            self.assertIn('extern "c" fn @puts', filtered)
            self.assertNotIn("fn @charmi.std.io:println", filtered)
            self.assertNotIn("vtable @vt_std", filtered)
            self.assertNotIn('extern "c" fn @write', filtered)
            self.assertEqual(golden.filter_user_dump(std_case, "cir", cir_out), cir_out)

    def test_filter_user_dump_keeps_std_generics_instantiated_for_user_types(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            user_src = os.path.join(d, "gen.charmi")
            _write(user_src, "import std.collections.List\nconst P = struct { x: i32 }\npub fn main() i32 { 0 }\n")
            case = golden.Case("run/gen.charmi", user_src, d, False)
            cir_out = (
                "fn @charmi.std.collections:std.collections.List(P).init(%a.0: std.mem.Allocator) -> "
                "std.collections.List(P) {\n  bb0:\n    return\n}\n\n"
                "fn @charmi.std.collections:std.collections.List(u32).init(%a.0: std.mem.Allocator) -> "
                "std.collections.List(u32) {\n  bb0:\n    return\n}\n\n"
                "fn @charmi.gen:main() i32 {\n  bb0:\n    return\n}\n"
            )
            filtered = golden.filter_user_dump(case, "cir", cir_out)
            self.assertIn("List(P).init", filtered)
            self.assertNotIn("List(u32).init", filtered)
            self.assertIn("fn @charmi.gen:main", filtered)
            # A user type's name in a std signature (not in the instantiation) does not keep the function.
            sig_only = "fn @charmi.std.io:std.io.use(%x.0: P) -> void {\n  bb0:\n    return\n}\n"
            self.assertEqual(golden.filter_user_dump(case, "cir", sig_only), "")

    def test_golden_update_with_k_keeps_unselected_goldens(self) -> None:
        # `golden.py --update -k CASE` rewrites CASE's golden only; an unfiltered update prunes stale ones.
        with tempfile.TemporaryDirectory() as d:
            selected = [("cir", "reject/a.charmi"), ("cir", "run/b.charmi")]
            corpus = [golden.Case(c, os.path.join(d, c), d, False) for _, c in selected]
            path_of = {c: os.path.join(d, "cir", c + ".txt") for _, c in selected}
            stale = os.path.join(d, "cir", "run/gone.charmi.txt")
            for p in [*path_of.values(), stale]:
                _write(p, "old\n")
            with mock.patch.object(golden, "GOLDENS", d), \
                    mock.patch.object(golden, "GOLDEN_CASES", selected), \
                    mock.patch.object(golden, "cases", lambda: corpus), \
                    mock.patch.object(golden, "golden_file", lambda m, c: os.path.join(d, m, c + ".txt")), \
                    mock.patch.object(golden, "dump", lambda c, m: f"new {c.name}\n"), \
                    mock.patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(golden.main(["--update", "-k", "a.charmi", "-j", "1"]), 0)
                with open(path_of["reject/a.charmi"]) as f:
                    self.assertEqual(f.read(), "new reject/a.charmi\n")
                with open(path_of["run/b.charmi"]) as f:
                    self.assertEqual(f.read(), "old\n")
                self.assertTrue(os.path.exists(stale))
                self.assertEqual(golden.main(["--update", "-j", "1"]), 0)
                self.assertFalse(os.path.exists(stale))


class DecisionsAndSeedManifestTests(unittest.TestCase):
    def test_unassigned_decisions_auto_numbered(self) -> None:
        with tempfile.TemporaryDirectory() as repo:
            _write(os.path.join(repo, "docs", "decisions.md"), "# Decisions\n\n## D-2499 Prior note\n\nText.\n")
            p1 = decisions.create_note(repo, "alpha", "Alpha decision")
            p2 = decisions.create_note(repo, "beta", "Beta decision")
            with open(p1, "a", encoding="utf-8") as f:
                f.write("Body of alpha referencing D-XXXX.\n")
            with open(p2, "a", encoding="utf-8") as f:
                f.write("Body of beta.\n")
            assigned = decisions.assign_unassigned(repo, commit=False)
            self.assertEqual(assigned, [
                ("docs/decisions/unassigned/alpha.md", ["D-2500", "D-2501"]),
                ("docs/decisions/unassigned/beta.md", ["D-2502"]),
            ])
            self.assertFalse(os.path.exists(p1))
            self.assertFalse(os.path.exists(p2))
            with open(os.path.join(repo, "docs", "decisions.md"), encoding="utf-8") as f:
                merged = f.read()
            self.assertIn("### D-2500: Alpha decision", merged)
            self.assertIn("### D-2502: Beta decision", merged)

    def test_source_tree_hash_and_wasm_seed_restamp(self) -> None:
        with tempfile.TemporaryDirectory() as repo:
            _git_init(repo)
            _write(os.path.join(repo, "charmc", "charmi.toml"), "[package]\nname = \"charmc\"\n")
            _write(os.path.join(repo, "charmc", "src", "main.charmi"), "pub fn main() void {}\n")
            _write(os.path.join(repo, "std", "mem.charmi"), "pub const N: usize = 1\n")
            _write(os.path.join(repo, "docs", "notes.md"), "v1\n")
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "c1"], cwd=repo, check=True)
            c1 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
            t1 = chain_hash.source_tree_hash(repo)
            self.assertEqual(chain_hash.source_tree_hash_at_ref(repo, c1), t1)

            # Editing docs/ does NOT change source_tree_hash
            _write(os.path.join(repo, "docs", "notes.md"), "v2\n")
            subprocess.run(["git", "add", "docs/notes.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "c2-docs"], cwd=repo, check=True)
            c2 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(chain_hash.source_tree_hash(repo), t1)

            manifest = os.path.join(repo, "bootstrap", "charmc.wasm.txt")
            _write(manifest, f"commit {c1}\ntree {t1}\nsha256 deadbeef\n")
            self.assertEqual(wasm_seed.restamp(c2, root=repo, manifest_path=manifest), 0)
            with open(manifest, encoding="utf-8") as f:
                self.assertIn(f"commit {c2}\n", f.read())

            # Editing std/ changes source_tree_hash -> restamp refuses!
            _write(os.path.join(repo, "std", "mem.charmi"), "pub const N: usize = 2\n")
            subprocess.run(["git", "add", "std/mem.charmi"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "c3-std"], cwd=repo, check=True)
            c3 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
            self.assertNotEqual(wasm_seed.restamp(c3, root=repo, manifest_path=manifest), 0)


class RebaseAutoQueueAndCleanWaveTests(unittest.TestCase):
    def test_rebase_auto_resolves_logs_and_goldens_keeping_setext_headings(self) -> None:
        with tempfile.TemporaryDirectory() as repo:
            _git_init(repo)
            _write(os.path.join(repo, "docs", "decisions.md"), "# Decisions\n\nSetext\n=======\n\nBase.\n")
            _write(os.path.join(repo, "editors", "vscode", "test", "grammar", "spec", "a.txt"), "cir a 111\n")
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)

            # Branch lane edits llm.md, decisions.md, and grammar/spec/a.txt
            subprocess.run(["git", "checkout", "-qb", "lane"], cwd=repo, check=True)
            _write(os.path.join(repo, "docs", "decisions.md"), "# Decisions\n\nSetext\n=======\n\nBase.\n## D-100 Lane\n")
            _write(os.path.join(repo, "editors", "vscode", "test", "grammar", "spec", "a.txt"), "cir a 222\n")
            _write(os.path.join(repo, "lane_only.txt"), "ok\n")
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "lane work"], cwd=repo, check=True)

            # Master deletes docs/llm.md, appends to decisions.md, updates grammar/spec/a.txt
            subprocess.run(["git", "checkout", "-q", "master"], cwd=repo, check=True)
            _write(os.path.join(repo, "docs", "decisions.md"), "# Decisions\n\nSetext\n=======\n\nBase.\n## D-99 Master\n")
            _write(os.path.join(repo, "editors", "vscode", "test", "grammar", "spec", "a.txt"), "cir a 333\n")
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "master move"], cwd=repo, check=True)

            subprocess.run(["git", "checkout", "-q", "lane"], cwd=repo, check=True)
            r = subprocess.run(
                ["sh", os.path.join(ROOT, "tools", "coord", "rebase_auto.sh"), "--no-fetch", "master"],
                cwd=repo, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(os.path.join(repo, "docs", "decisions.md"), encoding="utf-8") as f:
                dec = f.read()
            self.assertIn("Setext\n=======\n", dec)
            self.assertNotIn("<<<<<<<", dec)
            self.assertIn("## D-99 Master", dec)
            self.assertIn("## D-100 Lane", dec)
            with open(os.path.join(repo, "editors", "vscode", "test", "grammar", "spec", "a.txt"), encoding="utf-8") as f:
                self.assertEqual(f.read(), "cir a 333\n")

    def test_queue_micro_batch_isolates_culprit_and_merges_clean_lanes(self) -> None:
        with tempfile.TemporaryDirectory() as repo:
            _git_init(repo)
            _write(os.path.join(repo, "ok.txt"), "base\n")
            subprocess.run(["git", "add", "ok.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)

            for name, bad in (("lane-a", False), ("lane-b", True), ("lane-c", False)):
                subprocess.run(["git", "checkout", "-qb", name, "master"], cwd=repo, check=True)
                _write(os.path.join(repo, f"{name}.txt"), "bad\n" if bad else "good\n")
                subprocess.run(["git", "add", f"{name}.txt"], cwd=repo, check=True)
                subprocess.run(["git", "commit", "-qm", name], cwd=repo, check=True)

            subprocess.run(["git", "checkout", "-qb", "integ", "master"], cwd=repo, check=True)
            gate_cmd = f"{sys.executable} -c \"import os, sys; sys.exit(1 if os.path.exists('lane-b.txt') else 0)\""
            rc = coord_queue.main(["--root", repo, "--target", "master", "--gate-cmd", gate_cmd, "lane-a", "lane-b", "lane-c"])
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.exists(os.path.join(repo, "lane-a.txt")))
            self.assertFalse(os.path.exists(os.path.join(repo, "lane-b.txt")))
            self.assertTrue(os.path.exists(os.path.join(repo, "lane-c.txt")))

    def test_clean_wave_deletes_merged_and_keeps_unmerged(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            bare = os.path.join(d, "origin.git")
            subprocess.run(["git", "init", "-q", "--bare", "-b", "master", bare], check=True)
            repo = os.path.join(d, "charmi")
            os.makedirs(repo)
            _git_init(repo)
            subprocess.run(["git", "remote", "add", "origin", bare], cwd=repo, check=True)
            _write(os.path.join(repo, "f.txt"), "1\n")
            subprocess.run(["git", "add", "f.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
            subprocess.run(["git", "push", "-q", "-u", "origin", "master"], cwd=repo, check=True)

            # Merged branch (ancestor)
            subprocess.run(["git", "checkout", "-qb", "merged-lane", "master"], cwd=repo, check=True)
            _write(os.path.join(repo, "m.txt"), "merged\n")
            subprocess.run(["git", "add", "m.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "merged work"], cwd=repo, check=True)
            subprocess.run(["git", "push", "-q", "origin", "merged-lane", "HEAD:refs/heads/wip/merged-lane"], cwd=repo, check=True)
            subprocess.run(["git", "update-ref", "refs/wip/merged-lane-head", "HEAD"], cwd=repo, check=True)

            subprocess.run(["git", "checkout", "-q", "master"], cwd=repo, check=True)
            subprocess.run(["git", "merge", "-q", "--no-ff", "merged-lane", "-m", "Merge merged-lane"], cwd=repo, check=True)
            subprocess.run(["git", "push", "-q", "origin", "master"], cwd=repo, check=True)

            # Unmerged branch (must be kept!)
            subprocess.run(["git", "checkout", "-qb", "active-lane", "master"], cwd=repo, check=True)
            _write(os.path.join(repo, "unmerged.txt"), "wip\n")
            subprocess.run(["git", "add", "unmerged.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "active work"], cwd=repo, check=True)
            subprocess.run(["git", "push", "-q", "origin", "active-lane"], cwd=repo, check=True)
            subprocess.run(["git", "checkout", "-q", "master"], cwd=repo, check=True)

            log_dir = os.path.join(d, "logs")
            res = clean_wave.execute_cleanup(repo, target_ref="origin/master", wave_label="wtest", log_dir=log_dir, remove_worktrees=False, grace_hours=0)
            deleted_names = [n for n, _, _ in res["deleted"]]
            kept_names = [n for n, _, _ in res["kept"]]
            self.assertEqual(deleted_names, ["merged-lane", "wip/merged-lane"])
            self.assertEqual(kept_names, ["active-lane"])
            self.assertTrue(os.path.isfile(res["record_path"]))
            wip_ref = subprocess.run(["git", "rev-parse", "-q", "--verify", "refs/wip/merged-lane-head"], cwd=repo, capture_output=True)
            self.assertNotEqual(wip_ref.returncode, 0)


class CacheSmokeTests(unittest.TestCase):
    def test_select_cache_smoke_is_deterministic_and_balanced(self) -> None:
        all_cases = run_tests.discover(run_tests.TESTS_DIR)
        sample1 = run_tests.select_cache_smoke(all_cases)
        sample2 = run_tests.select_cache_smoke(all_cases)
        self.assertEqual([c.name for c in sample1], [c.name for c in sample2])
        self.assertGreaterEqual(len(sample1), 24)
        self.assertLessEqual(len(sample1), 32)
        kinds = {c.kind for c in sample1}
        self.assertEqual(kinds, {"run", "reject", "test"})
        self.assertTrue(any(c.kind == "run" and not c.multi for c in sample1))
        self.assertTrue(any(c.multi for c in sample1))


if __name__ == "__main__":
    unittest.main()
