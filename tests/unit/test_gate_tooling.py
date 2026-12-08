"""Regression tests for the gate and tooling findings of fix wave 19 lane B (docs/checklists/fix19b-gate-tooling.md)
docs-only detection, the perf retry, clean_wave safety, `./x test -k`, the systemd-run fallback and
preflight's SKIP lines.  Temporary git repos only; no wall-clock assertions.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "tools", "coord")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import affected  # noqa: E402
import clean_wave  # noqa: E402
import preflight  # noqa: E402
from xcli import common  # noqa: E402

COORD = os.path.join(ROOT, "tools", "coord")
LIB_SH = os.path.join(COORD, "lib.sh")


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def init_repo(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    git(path, "init", "-q", "-b", "master")
    git(path, "config", "user.email", "t@example.com")
    git(path, "config", "user.name", "T")
    return path


def commit_file(repo: str, rel: str, text: str, msg: str | None = None) -> str:
    full = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(text)
    git(repo, "add", rel)
    git(repo, "commit", "-qm", msg or f"edit {rel}")
    return git(repo, "rev-parse", "HEAD")


def sh(script: str, env: dict[str, str] | None = None, cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, timeout=60, cwd=cwd,
                          env=dict(os.environ, **(env or {})))


class DocsOnlyTests(unittest.TestCase):
    """B1: "docs only: no CI" follows tools/affected.py, not a `^docs/` regex."""

    def ci_paths(self, *paths: str) -> list[str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(affected.main(["--ci-paths", *paths]), 0)
        return out.getvalue().split()

    def test_docs_that_tests_read_are_not_docs_only(self) -> None:
        read = ["docs/spec/03-type-system.md", "docs/bootstrap.md", "docs/internals/03-lexer.md", "docs/minecraft-protocol.md"]
        self.assertEqual(self.ci_paths(*read), read)

    def test_pure_documentation_is_docs_only(self) -> None:
        self.assertEqual(self.ci_paths("docs/notes.md", "CLAUDE.md", "README.md", "AGENTS.md", "docs/decisions.md"), [])

    def test_lib_ci_paths_in_a_repo(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            repo = init_repo(os.path.join(d, "r"))
            shutil.copytree(os.path.join(ROOT, "tools"), os.path.join(repo, "tools"),
                            ignore=shutil.ignore_patterns("__pycache__", "coord"))
            base = commit_file(repo, "docs/notes.md", "a\n")
            only_notes = commit_file(repo, "docs/other.md", "b\n")
            with_spec = commit_file(repo, "docs/spec/03-type-system.md", "c\n")
            run = lambda a, b: sh(f'. "{LIB_SH}"; ci_paths {a} {b}', cwd=repo).stdout.split()  # noqa: E731
            self.assertEqual(run(base, only_notes), [])
            self.assertEqual(run(base, with_spec), ["docs/spec/03-type-system.md"])
            shutil.rmtree(os.path.join(repo, "tools"))
            # No affected.py: every changed path counts, so CI is never skipped by mistake.
            self.assertEqual(run(base, only_notes), ["docs/other.md"])

    def test_scripts_use_the_shared_mapping(self) -> None:
        for name in ("gate.sh", "push.sh", "gatepush.sh"):
            with open(os.path.join(COORD, name), encoding="utf-8") as f:
                self.assertNotIn("^docs/", f.read(), name)


class NoChangeGateTests(unittest.TestCase):
    """A gate of a HEAD with no change from origin/<trunk> (the eviction bisect's probe of the trunk alone) answers
    at once: it does not wait for the gate lock or master-ci, which held one such probe for 96 min (2026-11-25)."""

    def test_no_change_does_not_wait_for_the_gate_lock(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        origin = os.path.join(tmp.name, "origin.git")
        git(tmp.name, "init", "-q", "--bare", "-b", "master", origin)
        repo = init_repo(os.path.join(tmp.name, "repo"))
        commit_file(repo, "charmc/src/a.charmi", "fn a() {}\n")
        git(repo, "remote", "add", "origin", origin)
        git(repo, "push", "-q", "origin", "master")
        home = os.path.join(tmp.name, "home")
        waiting = os.path.join(home, ".cache", "charmi-tmp", "master-ci", "waiting")
        os.makedirs(os.path.dirname(waiting))
        open(waiting, "w").close()  # master-ci waits for the slots: every gate with work to do holds off
        env = {"HOME": home, "LANE": "nochange", "CHARMI_SOURCE_ROOT": tmp.name}
        out = sh(f"sh {os.path.join(COORD, 'gate.sh')} full", env=env, cwd=repo)  # its timeout stops a hung gate
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("VERIFY docs=0 bootstrap=0", out.stdout)


class PerfRetryTests(unittest.TestCase):
    def test_failed_perf_retry_fails_the_gate(self) -> None:
        with open(os.path.join(COORD, "gate.sh"), encoding="utf-8") as f:
            text = f.read()
        branch = text[text.index("PERF RETRY 1 PASS"):text.index("PERF RETRY 1 FAIL")]
        fail_to_end = text[text.index("PERF RETRY 1 FAIL"):text.index('tail -22 "$L/g-main.log"')]
        self.assertEqual(branch.count("a=0"), 0, "a=0 is set only before the PASS echo")
        self.assertNotIn("a=0", fail_to_end, "a failed retry must leave the gate verdict failed")
        self.assertNotIn("PERF WARN", text)


def shell_function(text: str, name: str) -> str:
    """The text of the top-level shell function NAME in TEXT, from `NAME() {` to its closing `}` line."""
    start = text.index(f"\n{name}() {{\n") + 1
    return text[start:text.index("\n}\n", start) + 3]


class UnfinishedStageReportTests(unittest.TestCase):
    """A gate that times out names its hung stages (queue train ffe52282e, 2026-11-23: full=124 and no trace)."""

    def test_gate_signals_ci_sh_alone(self) -> None:
        with open(os.path.join(COORD, "gate.sh"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn('timeout --foreground -k 120 "$tmo" $main', text)

    def test_stop_all_reports_running_stages_with_their_processes(self) -> None:
        with open(os.path.join(ROOT, "ci.sh"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("unfinished_report", shell_function(text, "stop_all"))
        functions = shell_function(text, "descendants") + shell_function(text, "unfinished_report")
        with tempfile.TemporaryDirectory() as logs:
            for name, label, rc in (("done", "finished stage", "0"), ("hung", "hung stage", "")):
                with open(os.path.join(logs, f"{name}.label"), "w", encoding="utf-8") as f:
                    f.write(label + "\n")
                with open(os.path.join(logs, f"{name}.log"), "w", encoding="utf-8") as f:
                    f.write(f"last line of {name}\n")
                if rc:
                    with open(os.path.join(logs, f"{name}.rc"), "w", encoding="utf-8") as f:
                        f.write(rc + "\n")
            # The hung stage is a subshell blocked on a pipe that never gets a byte.
            script = functions + (
                f'logs={logs}\nstages=" done hung"\nmkfifo "$logs/never"\n'
                '( exec 3<>"$logs/never"; read -r _ <&3 ) &\npid_hung=$!\n'
                'unfinished_report\nkill "$pid_hung"\n'
            )
            out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=60).stdout
        self.assertIn("==== ci.sh: UNFINISHED hung stage", out)
        self.assertIn("last line of hung", out)
        self.assertNotIn("finished stage", out)
        self.assertRegex(out, r"(?m)^\s*\d+ S")  # the stage's process: its pid, its state, the rest of its ps row


class CleanWaveSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        self.bare = os.path.join(d, "origin.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "master", self.bare], check=True)
        self.repo = init_repo(os.path.join(d, "charmi"))
        git(self.repo, "remote", "add", "origin", self.bare)
        commit_file(self.repo, "f.txt", "1\n")
        git(self.repo, "push", "-q", "-u", "origin", "master")
        self.logs = os.path.join(d, "logs")

    def merged_lane(self, name: str) -> None:
        """A remote branch `name` whose commit is on master."""
        git(self.repo, "checkout", "-qb", name, "master")
        commit_file(self.repo, f"{name}.txt", "x\n")
        git(self.repo, "push", "-q", "origin", name)
        git(self.repo, "checkout", "-q", "master")
        git(self.repo, "merge", "-q", "--no-ff", name, "-m", f"merge {name}")
        git(self.repo, "push", "-q", "origin", "master")

    def clean(self, *lanes: str, grace_hours: float = 0, remove_worktrees: bool = False) -> dict:
        return clean_wave.execute_cleanup(self.repo, wave_label="t", log_dir=self.logs, only_names=list(lanes) or None,
                                          remove_worktrees=remove_worktrees, grace_hours=grace_hours)

    def local_exists(self, name: str) -> bool:
        return subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/heads/{name}"], cwd=self.repo,
                              capture_output=True).returncode == 0

    def test_local_branch_with_unpushed_commits_survives(self) -> None:
        self.merged_lane("lane")
        git(self.repo, "checkout", "-q", "lane")
        commit_file(self.repo, "unpushed.txt", "precious\n")
        git(self.repo, "checkout", "-q", "master")
        res = self.clean("lane")
        self.assertEqual([n for n, _, _ in res["deleted"]], ["lane"])
        self.assertTrue(self.local_exists("lane"), "unpushed local commits were lost")
        self.assertEqual(res["kept_local"], ["lane"])

    def test_merged_local_branch_is_deleted(self) -> None:
        self.merged_lane("lane")
        self.clean("lane")
        self.assertFalse(self.local_exists("lane"))

    def test_worktree_with_untracked_files_is_not_removed(self) -> None:
        self.merged_lane("lane")
        wt = os.path.join(self.tmp.name, "charmi-lane")
        git(self.repo, "worktree", "add", "-q", "--detach", wt, "master")
        with open(os.path.join(wt, "new.txt"), "w", encoding="utf-8") as f:
            f.write("untracked work\n")
        res = self.clean("lane", remove_worktrees=True)
        self.assertEqual(res["removed_worktrees"], [])
        self.assertTrue(os.path.exists(os.path.join(wt, "new.txt")))
        os.remove(os.path.join(wt, "new.txt"))
        res = self.clean("lane", remove_worktrees=True)
        self.assertEqual(res["removed_worktrees"], [wt])

    def test_sweep_keeps_lanes_with_a_live_worktree(self) -> None:
        self.merged_lane("busy")
        self.merged_lane("done")
        wt = os.path.join(self.tmp.name, "charmi-busy")
        git(self.repo, "worktree", "add", "-q", "--detach", wt, "master")
        res = self.clean()
        self.assertEqual([n for n, _, _ in res["deleted"]], ["done"])
        self.assertEqual([(n, why) for n, _, why in res["kept"]], [("busy", "live worktree")])
        # Naming the lane explicitly is the coordinator's decision: then it is cleaned.
        self.assertEqual([n for n, _, _ in self.clean("busy")["deleted"]], ["busy"])

    def test_sweep_keeps_lanes_with_a_recent_wip_snapshot(self) -> None:
        self.merged_lane("lane")
        git(self.repo, "push", "-q", "origin", "lane:refs/heads/wip/lane")
        snapshot_time = int(git(self.repo, "log", "-1", "--format=%ct", "origin/wip/lane"))
        to_delete, kept = clean_wave.plan_cleanup(self.repo, now=snapshot_time + 60, grace_hours=1)
        self.assertEqual(to_delete, [])
        self.assertEqual({why for _, _, why in kept}, {"recent wip snapshot"})
        to_delete, _ = clean_wave.plan_cleanup(self.repo, now=snapshot_time + 7200, grace_hours=1)
        self.assertEqual([n for n, _, _ in to_delete], ["lane", "wip/lane"])


class CleanWaveProtectedRefTests(CleanWaveSafetyTests):
    """Never-selected refs (integ, seed-*, queued lanes, phase-b) and a remote that refuses a delete."""

    def setUp(self) -> None:
        super().setUp()
        self.queue = os.path.join(self.tmp.name, "queue")
        for kind in ("pending", "train"):
            os.makedirs(os.path.join(self.queue, kind))
        patcher = mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": self.queue})
        patcher.start()
        self.addCleanup(patcher.stop)

    def queue_lane(self, kind: str, lane: str) -> None:
        with open(os.path.join(self.queue, kind, f"1-{lane}.json"), "w", encoding="utf-8") as f:
            json.dump({"lane": lane}, f)

    def test_protected_queued_and_phaseb_refs_are_never_selected(self) -> None:
        for name in ("integ", "queue", "seed-3", "wip/main", "wip/queue", "q-pending", "q-train", "x-phaseb", "plain"):
            self.merged_lane(name)
        self.queue_lane("pending", "q-pending")
        self.queue_lane("train", "q-train")
        to_delete, kept = clean_wave.plan_cleanup(self.repo)
        self.assertEqual([n for n, _, _ in to_delete], ["plain"])
        self.assertEqual({n for n, _, _ in kept}, {"q-pending", "q-train", "x-phaseb"})

    def test_refused_ref_is_reported_and_the_rest_deleted(self) -> None:
        for name in ("a", "b", "c"):
            self.merged_lane(name)
        real_delete = clean_wave.vcs.push_delete

        def remote_refusing_b(names: list[str], root: str, remote: str = "origin") -> subprocess.CompletedProcess[str]:
            if "b" in names:  # a protected branch fails its whole push
                return subprocess.CompletedProcess(names, 1, "", "error: protected branch b\n! [remote rejected] b")
            return real_delete(names, root, remote)

        with mock.patch.object(clean_wave.vcs, "push_delete", remote_refusing_b):
            res = self.clean()
        self.assertEqual([n for n, _ in res["failed"]], ["b"])
        remote = git(self.repo, "ls-remote", "--heads", "origin")
        self.assertIn("refs/heads/b", remote)
        self.assertNotIn("refs/heads/a", remote)
        self.assertNotIn("refs/heads/c", remote)


class XTestArgsTests(unittest.TestCase):
    """B4: `-k VALUE` pairs stay with the unittest modules; the gate's GATE_TESTS split the same way."""

    def route(self, *args: str) -> str:
        env = dict(os.environ, CHARMI_X_NO_SLICE="1", CHARMI_X_DRY_RUN="1")
        p = subprocess.run([os.path.join(ROOT, "x"), "test", *args], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def test_k_value_does_not_leave_unittest_mode(self) -> None:
        # (a pattern no corpus test name contains: one that does is also a corpus filter)
        self.assertEqual(self.route("tests.unit.test_x", "-k", "no_corpus_xyzzy"),
                         "unittest tests.unit.test_x -k 'no_corpus_xyzzy'")
        self.assertEqual(self.route("tests/unit/test_x.py", "-v", "-k", "a b"), "unittest tests.unit.test_x -v -k 'a b'")

    def test_k_value_with_a_quote_is_escaped(self) -> None:
        self.assertEqual(self.route("tests.unit.test_x", "-k", "it's"), "unittest tests.unit.test_x -k 'it'\\''s'")

    def test_corpus_filters_still_go_to_run_tests(self) -> None:
        self.assertEqual(self.route("-k", "abi_spilled"), "run_tests -k abi_spilled")

    def test_mixed_targets_split_per_runner(self) -> None:
        self.assertEqual(self.route("tests.unit.test_x", "run/hello.charmi"),
                         "unittest tests.unit.test_x\nrun_tests -k run/hello.charmi")
        self.assertEqual(self.route("std.str", "charmc/src/frontend/lexer.charmi", "abi_spilled", "-k", "alias_before_struct",
                                    "tests.charmc.test_remote_cache", "-k", "fuzz_seed"),
                         "charmc test std/str.charmi\ncharmc test charmc/src/frontend/lexer.charmi <llvm link words>\n"
                         "run_tests -k abi_spilled -k alias_before_struct\n"
                         "unittest tests.charmc.test_remote_cache -k 'fuzz_seed'")

    def test_targets_that_select_no_test_fail_with_one_line(self) -> None:
        env = dict(os.environ, CHARMI_X_NO_SLICE="1", CHARMI_X_DRY_RUN="1")
        p = subprocess.run([os.path.join(ROOT, "x"), "test", "-k", "-k", "abi_spilled", "no_corpus_xyzzy"], env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stderr), (1, "x test: FAILED: no test matched -k -k, -k no_corpus_xyzzy\n"))

    def test_the_gate_runs_lane_tests_with_x_test(self) -> None:
        with open(os.path.join(ROOT, "ci.sh"), encoding="utf-8") as f:
            body = f.read().split("lane_tests() {", 1)[1].split("\n}", 1)[0]
        self.assertIn("./x test $GATE_TESTS", body)

    def test_bare_module_names_resolve_to_their_package(self) -> None:
        self.assertEqual(self.route("test_xcli_nav", "test_remote_cache"),
                         "unittest tests.unit.test_xcli_nav tests.charmc.test_remote_cache")
        self.assertEqual(self.route("test_remote_cache.py", "-k", "fuzz_seed"),
                         "unittest tests.charmc.test_remote_cache -k 'fuzz_seed'")

    def test_unknown_bare_module_is_an_error(self) -> None:
        env = dict(os.environ, CHARMI_X_NO_SLICE="1", CHARMI_X_DRY_RUN="1")
        p = subprocess.run([os.path.join(ROOT, "x"), "test", "test_no_such_module"], env=env, capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(p.returncode, 2)
        self.assertIn("no module tests/*/test_no_such_module.py", p.stderr)

    def test_dotted_module_with_k_goes_to_unittest(self) -> None:
        self.assertEqual(self.route("tests.charmc.test_remote_cache", "-k", "fuzz_seed"),
                         "unittest tests.charmc.test_remote_cache -k 'fuzz_seed'")


@unittest.skipUnless(sys.platform.startswith("linux"), "charmi_scope is a no-op off Linux (no systemd)")
class ScopeHelperTests(unittest.TestCase):
    """B5: one charmi_scope helper that falls back when systemd-run cannot start a scope."""

    def scope(self, shim: str | None, cgroup_text: str = "0::/user.slice/x\n", arg: str = "",
              mem: str = "") -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as d:
            bindir = os.path.join(d, "bin")
            os.makedirs(bindir)
            if shim is None:  # a PATH with the tools lib.sh needs, but no systemd-run
                for tool in ("uname", "grep"):
                    os.symlink(shutil.which(tool), os.path.join(bindir, tool))
            else:
                path = os.path.join(bindir, "systemd-run")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(shim)
                os.chmod(path, 0o755)
            cgroup = os.path.join(d, "cgroup")
            with open(cgroup, "w", encoding="utf-8") as f:
                f.write(cgroup_text)
            env = {"CHARMI_CGROUP_FILE": cgroup, "PATH": bindir if shim is None else bindir + ":/usr/bin:/bin"}
            if mem:
                env["CHARMI_MEMORY_MAX"] = mem
            return sh(f'. "{LIB_SH}"; charmi_scope {arg}; echo "[$SCOPE]"', env=env)

    def test_missing_user_bus_falls_back_with_a_warning(self) -> None:
        p = self.scope("#!/bin/sh\necho 'Failed to connect to user scope bus' >&2\nexit 1\n")
        self.assertEqual(p.stdout.strip(), "[]")
        self.assertIn("WITHOUT the 8G memory cap", p.stderr)

    def test_working_systemd_run_gives_the_slice_prefix(self) -> None:
        p = self.scope("#!/bin/sh\nexit 0\n")
        self.assertTrue(p.stdout.startswith("[systemd-run --user --scope -q --slice=charmi.slice"), p.stdout)
        self.assertIn("MemoryMax=8G", p.stdout)
        self.assertEqual(p.stderr, "")

    def test_a_raised_cap_for_lto_links_gets_its_own_scope(self) -> None:
        in_slice = "0::/user.slice/charmi.slice/run-1.scope\n"
        p = self.scope("#!/bin/sh\nexit 0\n", in_slice, mem="14G")
        self.assertIn("MemoryMax=14G", p.stdout)
        refused = self.scope("#!/bin/sh\nexit 0\n", mem="64G")
        self.assertIn("not one of", refused.stderr)

    def test_already_in_the_slice_needs_no_scope_unless_nested(self) -> None:
        in_slice = "0::/user.slice/charmi.slice/run-1.scope\n"
        self.assertEqual(self.scope("#!/bin/sh\nexit 0\n", in_slice).stdout.strip(), "[]")
        self.assertIn("systemd-run", self.scope("#!/bin/sh\nexit 0\n", in_slice, "nested").stdout)

    def test_no_systemd_run_is_silent(self) -> None:
        p = self.scope(None)
        self.assertEqual((p.stdout.strip(), p.stderr), ("[]", ""))

    def test_every_script_uses_the_helper(self) -> None:
        for rel in (os.path.join("tools", "coord", n) for n in
                    ("gate.sh", "devbuild.sh", "regen.sh", "publish_o2.sh")):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("--slice=charmi.slice", text, rel)
            self.assertIn("charmi_scope", text, rel)


class ChecklistMergeTests(unittest.TestCase):
    def test_two_lanes_ticking_neighbouring_items_merge_cleanly(self):
        with tempfile.TemporaryDirectory() as top:
            def git(*argv):
                return subprocess.run(["git", "-C", top, "-c", "user.name=t", "-c", "user.email=t@example.com", *argv],
                                      capture_output=True, text=True, check=False)
            os.makedirs(os.path.join(top, "docs", "checklists"))
            shutil.copy(os.path.join(ROOT, ".gitattributes"), top)
            plan = os.path.join(top, "docs", "checklists", "plan.md")

            def write(lines):
                with open(plan, "w", encoding="utf-8") as f:
                    f.write("".join(line + "\n" for line in lines))
            items = ["- [ ] a", "- [ ] b", "- [ ] c"]
            git("init", "-q", "-b", "main")
            git("config", "merge.checklist.driver",
                f"python3 -I {os.path.join(ROOT, 'tools', 'coord', 'checklist_merge.py')} %O %A %B")
            write(items)
            git("add", "-A")
            git("commit", "-qm", "base")
            git("checkout", "-qb", "one")
            write(["- [x] a", *items[1:]])
            git("commit", "-qam", "one")
            git("checkout", "-q", "main")
            write([items[0], "- [x] b", items[2]])
            git("commit", "-qam", "two")
            self.assertEqual(git("merge", "-q", "one").returncode, 0)
            with open(plan, encoding="utf-8") as f:
                self.assertEqual(f.read(), "- [x] a\n- [x] b\n- [ ] c\n")
            git("checkout", "-qb", "four", "HEAD~2")  # base again: two lanes appending their own sections at the end
            write([*items, "#### four", "- [ ] d"])
            git("commit", "-qam", "four")
            git("checkout", "-qb", "five", "HEAD~1")
            write([*items, "#### five", "- [ ] e"])
            git("commit", "-qam", "five")
            self.assertEqual(git("merge", "-q", "four").returncode, 0)
            with open(plan, encoding="utf-8") as f:
                self.assertEqual(f.read(), "".join(line + "\n" for line in
                                                   [*items, "#### five", "- [ ] e", "#### four", "- [ ] d"]))
            git("checkout", "-qb", "three", "HEAD~2")  # base again: changing a line "one" changed still conflicts
            write(["- [x] a (other note)", *items[1:]])
            git("commit", "-qam", "three")
            self.assertNotEqual(git("merge", "-q", "one").returncode, 0)
class CachedCompilerTests(unittest.TestCase):
    """build/dev/charmc counts as this tree's compiler only while no charmc/src file is newer than it."""

    def test_a_dev_compiler_older_than_the_sources_is_not_current(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "build", "dev"))
            os.makedirs(os.path.join(root, "charmc", "src"))
            dev = os.path.join(root, "build", "dev", "charmc")
            source = os.path.join(root, "charmc", "src", "fmt.charmi")
            for path in (dev, source):
                with open(path, "w", encoding="utf-8") as f:
                    f.write("#!/bin/sh\n")
            os.chmod(dev, 0o755)
            os.utime(dev, (1000, 1000))
            os.utime(source, (2000, 2000))
            env = {"CHARMC": "", "CHARMI_WASM_HEAD": os.path.join(root, "none"), "HOME": root}
            with mock.patch.dict(os.environ, env):
                self.assertNotEqual(preflight.find_cached_compiler(root), (dev, True))
                os.utime(dev, (3000, 3000))
                self.assertEqual(preflight.find_cached_compiler(root), (dev, True))


class CiCacheTests(unittest.TestCase):
    def test_the_llvm_libc_cache_stays_visible_after_ci_isolates_its_cache(self):
        # ci.sh gives each run an empty $XDG_CACHE_HOME; the LLVM-libc cache (including llvm-libc-wasm) lives
        # in the caller's, so ci.sh must export CHARMI_LLVM_LIBC_CACHE from caller_xdg_cache.
        with open(os.path.join(ROOT, "ci.sh"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("CHARMI_LLVM_LIBC_CACHE=${caller_xdg_cache:-$HOME/.cache}/charmc/llvm-libc", text)
        self.assertIn("export CHARMI_LLVM_LIBC_CACHE", text)


class PreflightFmtOutputTests(unittest.TestCase):
    def test_skipped_files_are_left_out_and_errors_kept(self) -> None:
        text = ("skipped tests/reject/a.charmi\nerror: tests/reject/b.charmi not formatted: it has syntax errors\n"
                "skipped tests/reject/c.charmi\n2 of 9 files would be reformatted\n")
        self.assertEqual(preflight.without_skipped_lines(text),
                         "error: tests/reject/b.charmi not formatted: it has syntax errors\n"
                         "2 of 9 files would be reformatted\n")


class PreflightSkipTests(unittest.TestCase):
    """B6: a skipped check is reported, not hidden behind "preflight: ok"."""

    def setUp(self) -> None:  # lint runs real unittest subprocesses on the real tree: tested in test_xlint
        patcher = mock.patch.object(preflight.lint, "run_lint", return_value=0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_preflight(self, **kw) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(preflight, "find_cached_compiler", return_value=("", False)), \
                mock.patch("style_lint.build_dev", return_value=""), \
                mock.patch.object(preflight, "find_stage1_compiler", return_value=""), \
                mock.patch.object(preflight, "exact_wasm_head_cached", return_value=False), \
                mock.patch.object(preflight, "check_scratch_tracked", return_value=[]), \
                mock.patch.object(preflight, "changed_files", return_value=["charmc/src/x.charmi"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = preflight.run_preflight(ROOT, base="HEAD", **kw)
        return rc, out.getvalue(), err.getvalue()

    def test_missing_compilers_print_skip_lines(self) -> None:
        rc, out, err = self.run_preflight()
        self.assertEqual(rc, 0)
        self.assertRegex(err, r"preflight: SKIP fmt")
        self.assertRegex(err, r"preflight: SKIP seed compatibility check")
        self.assertIn("2 check(s) skipped", out)

    def test_a_stale_cached_compiler_is_never_used_for_fmt(self) -> None:
        stale = "/stale/charmc"
        with mock.patch.object(preflight, "find_cached_compiler", return_value=(stale, False)), \
                mock.patch("style_lint.build_dev", return_value="/tree/build/dev/charmc") as build:
            self.assertEqual(preflight.fmt_compiler(ROOT), ("/tree/build/dev/charmc", True))
        build.assert_called_once()
        with mock.patch.object(preflight, "find_cached_compiler", return_value=("/cur/charmc", True)), \
                mock.patch("style_lint.build_dev") as build:
            self.assertEqual(preflight.fmt_compiler(ROOT), ("/cur/charmc", True))
        build.assert_not_called()

    def test_explicit_skips_are_not_reported(self) -> None:
        rc, out, err = self.run_preflight(skip_fmt=True, skip_seed=True, quiet=True)
        self.assertEqual((rc, err), (0, ""))
        self.assertNotIn("skipped", out)


class Stage1SeedTests(unittest.TestCase):
    """Preflight's seed check runs the stage-1 compiler of THIS tree's seed, not the newest cached one."""

    def setUp(self) -> None:  # lint runs real unittest subprocesses on the real tree: tested in test_xlint
        patcher = mock.patch.object(preflight.lint, "run_lint", return_value=0)
        patcher.start()
        self.addCleanup(patcher.stop)


    def test_stage1_comes_from_the_seed_keyed_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "key1", "charmc")
            os.makedirs(os.path.dirname(fake))
            with open(fake, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n")
            os.chmod(fake, 0o755)
            newer = os.path.join(tmp, "key2", "charmc")  # a newer seed's compiler: must not be picked
            os.makedirs(os.path.dirname(newer))
            shutil.copy(fake, newer)
            os.utime(newer, (2_000_000_000, 2_000_000_000))
            os.makedirs(os.path.join(tmp, "root", "bootstrap"))
            with open(os.path.join(tmp, "root", "bootstrap", "wasm_bootstrap.sh"), "w", encoding="utf-8") as f:
                f.write(f'[ "$1" = --print-stage1 ] && echo "wasm_bootstrap: facts" >&2 && echo {fake}\n')
            self.assertEqual(preflight.find_stage1_compiler(os.path.join(tmp, "root")), fake)

    def test_uncached_seed_is_empty_not_a_newer_compiler(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "bootstrap"))
            with open(os.path.join(tmp, "bootstrap", "wasm_bootstrap.sh"), "w", encoding="utf-8") as f:
                f.write(f"echo {tmp}/none/charmc\n")
            self.assertEqual(preflight.find_stage1_compiler(tmp), "")

    def test_real_script_names_the_seed_cache_entry(self) -> None:
        # The real script: its --print-stage1 path is <cache>/<key>/charmc, a key of the seed and host.
        with tempfile.TemporaryDirectory() as cache, tempfile.TemporaryDirectory() as out:
            env = dict(os.environ, CHARMI_WASM_STAGE1_CACHE=cache)
            r = subprocess.run(["sh", os.path.join(ROOT, "bootstrap", "wasm_bootstrap.sh"), "--print-stage1",
                                "--out", out], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True)
            if r.returncode != 0 and "llvm-config" in r.stderr:
                self.skipTest("no LLVM 22 on this host")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertRegex(r.stdout.strip(), re.escape(cache) + r"/[0-9a-f]{16}/charmc$")

    def test_seed_check_runs_check_with_that_compiler(self) -> None:
        # A std change is checked through the compiler entry point, not file by file.
        entry = "charmc/src/main.charmi"
        for changed in (["charmc/src/main.charmi"], ["std/io.charmi"]):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as cache:
                calls: list[list[str]] = []
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}), \
                        mock.patch.object(preflight, "find_cached_compiler", return_value=("", False)), \
                        mock.patch.object(preflight, "find_stage1_compiler", return_value="/x/stage1/charmc"), \
                        mock.patch.object(preflight, "exact_wasm_head_cached", return_value=False), \
                        mock.patch.object(preflight, "check_scratch_tracked", return_value=[]), \
                        mock.patch.object(preflight.session_trailer, "offending_commits", return_value=[]), \
                        mock.patch.object(preflight, "changed_files", return_value=changed), \
                        mock.patch.object(preflight.subprocess, "run",
                                          side_effect=lambda cmd, **kw: calls.append(cmd) or mock.Mock(returncode=1)), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = preflight.run_preflight(ROOT, base="HEAD", skip_fmt=True)
                self.assertEqual(rc, 1)
                self.assertEqual(calls[0][:3], ["/x/stage1/charmc", "check", entry])


class RebaseMarkerTests(unittest.TestCase):
    def test_setext_underline_in_a_log_survives_conflict_resolution(self) -> None:
        # Covered end to end by tests/unit/test_workflow_dx.py (rebase_auto); here the marker filter alone.
        with open(os.path.join(COORD, "rebase_auto.sh"), encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn('ln == "=======\\n"', text)
        self.assertTrue(re.search(r"inside and ln\.rstrip", text))


# A stand-in for the previous charmc: `build ... -o OUT` writes OUT.  The first run to start announces itself on
# the `started` FIFO and blocks on `release` until the test lets it go; then it fails if its own executable was
# removed or rewritten meanwhile (a real charmc dies with SIGSEGV when that happens).
FAKE_CHARMC = """#!/bin/sh
me=$(cat "$0")
while [ "$1" != -o ]; do shift; done
if mkdir "$SYNC/first" 2>/dev/null; then
    echo started > "$SYNC/started"
    read -r _ < "$SYNC/release"
fi
[ -f "$0" ] && [ "$(cat "$0")" = "$me" ] || { echo "my executable changed under me" >&2; exit 1; }
echo built > "$2"
"""


class DevbuildConcurrencyTests(unittest.TestCase):
    """Two `./x dev` runs in one worktree (2026-11-24): the second used to overwrite and then delete the
    build/dev/charmc.prev the first was executing, and the first died with SIGSEGV."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = init_repo(os.path.join(self.tmp, "repo"))
        coord = os.path.join(self.repo, "tools", "coord")
        os.makedirs(coord)
        for name in ("devbuild.sh", "lib.sh", "trunk.sh", "vcs.sh", "charmc-slot"):
            shutil.copy2(os.path.join(COORD, name), coord)
        for name in ("TRUNK", "vcs.py", "session_trailer.py"):  # vcs.sh runs tools/vcs.py
            shutil.copy2(os.path.join(ROOT, "tools", name), os.path.join(self.repo, "tools"))
        with open(os.path.join(self.repo, "tools", "llvm_config.py"), "w", encoding="utf-8") as f:
            f.write("print('')\n")
        os.makedirs(os.path.join(self.repo, "charmc"))
        commit_file(self.repo, "README", "x\n")
        self.sync = os.path.join(self.tmp, "sync")
        os.makedirs(self.sync)
        for fifo in ("started", "release"):
            os.mkfifo(os.path.join(self.sync, fifo))
        cgroup = os.path.join(self.tmp, "cgroup")
        with open(cgroup, "w", encoding="utf-8") as f:
            f.write("0::/user.slice/charmi.slice/test.scope\n")  # already capped: charmi_scope adds no wrapper
        self.env = dict(os.environ, SYNC=self.sync, CHARMI_CGROUP_FILE=cgroup,
                        CHARMC_SLOT_DIR=os.path.join(self.tmp, "slots"),
                        CHARMC_SLOTS="3", CHARMC_SLOT_RESERVE="0")  # master-ci exports RESERVE=2: one slot, a deadlock

    def fake_charmc(self, name: str, extra: str) -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(FAKE_CHARMC + extra)
        os.chmod(path, 0o755)
        return path

    def devbuild(self, prev: str) -> subprocess.Popen[str]:
        return subprocess.Popen([os.path.join(self.repo, "tools", "coord", "devbuild.sh"), prev], cwd=self.repo,
                                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_a_second_run_leaves_the_first_runs_compiler_alone(self) -> None:
        first = self.devbuild(self.fake_charmc("prev1", "# first\n"))
        with open(os.path.join(self.sync, "started"), encoding="utf-8") as f:
            f.read()  # the first run's compiler is executing and blocked
        second = self.devbuild(self.fake_charmc("prev2", "# second\n"))
        out2, _ = second.communicate(timeout=60)
        self.assertEqual(second.returncode, 0, out2)
        with open(os.path.join(self.sync, "release"), "w", encoding="utf-8") as f:
            f.write("go\n")
        out1, _ = first.communicate(timeout=60)
        self.assertEqual(first.returncode, 0, out1)
        dev = os.path.join(self.repo, "build", "dev")
        with open(os.path.join(dev, "charmc"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "built\n")
        self.assertEqual(sorted(os.listdir(dev)), ["charmc", "charmc.src"])  # each run's private directory is gone


class DevbuildCompilerChoiceTests(DevbuildConcurrencyTests):
    """build/dev/charmc compiles the next tree only when it was built from an ancestor of HEAD.  A queue worktree
    reset to the next batch's merge kept the last batch's dev compiler, which had an evicted lane's language change
    and the same trunk base, and rejected charmc/src with I0002 on `fmt.cli.main` (2026-12-06)."""

    def tagged_charmc(self, path: str, tag: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\nwhile [ "$1" != -o ]; do shift; done\necho {tag} > "$2"\n')
        os.chmod(path, 0o755)

    def build_with_dev_from(self, dev_head: str) -> str:
        home = os.path.join(self.tmp, "home")
        self.tagged_charmc(os.path.join(home, ".cache", "charmi-ci", "charmc-O2", "latest", "charmc"), "trunk")
        dev = os.path.join(self.repo, "build", "dev")
        self.tagged_charmc(os.path.join(dev, "charmc"), "dev")
        with open(os.path.join(dev, "charmc.src"), "w", encoding="utf-8") as f:
            f.write(f"src k\nbase b\nhead {dev_head}\n")
        done = subprocess.run([os.path.join(self.repo, "tools", "coord", "devbuild.sh")], cwd=self.repo,
                              env=dict(self.env, HOME=home), capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(os.path.join(dev, "charmc"), encoding="utf-8") as f:
            return f.read().strip()

    def test_a_dev_compiler_of_another_branch_is_not_used(self) -> None:
        git(self.repo, "checkout", "-qb", "other")
        other = commit_file(self.repo, "lane.txt", "evicted lane\n")
        git(self.repo, "checkout", "-q", "master")
        self.assertEqual(self.build_with_dev_from(other), "trunk")

    def test_an_edit_during_the_compile_leaves_the_binary_stale(self) -> None:
        commit_file(self.repo, "charmc/src/a.charmi", "// v1\n")
        edited = os.path.join(self.repo, "charmc", "src", "a.charmi")
        # The fake compiler "edits" the file mid-run, one second after the run's start marker (no sleeps).
        prev = os.path.join(self.tmp, "editing-charmc")
        with open(prev, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nwhile [ "$1" != -o ]; do shift; done\necho built > "$2"\n'
                    f'echo "// v2" > {edited}\n'
                    f'touch -d "@$(( $(stat -c %Y "$(dirname "$0")/start") + 1 ))" {edited}\n')
        os.chmod(prev, 0o755)
        done = subprocess.run([os.path.join(self.repo, "tools", "coord", "devbuild.sh"), prev], cwd=self.repo,
                              env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        dev = os.path.join(self.repo, "build", "dev", "charmc")
        self.assertEqual(common.stale_source(dev, self.repo), edited)

    def test_a_dev_compiler_of_an_ancestor_is_reused(self) -> None:
        self.assertEqual(self.build_with_dev_from(git(self.repo, "rev-parse", "HEAD")), "dev")


if __name__ == "__main__":
    unittest.main()
