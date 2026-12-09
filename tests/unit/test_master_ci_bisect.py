"""tools/master_ci.sh's bisect decisions: when it stops (a fix is queued, a newer master waits, master is GREEN), which
stage it bisects with (the cheapest failing one), the walk itself, and the RED verdict that is written first.  The
functions are taken out of the script and run alone, with fakes for git, the queue and the build; nothing waits."""

import contextlib
import os
import select
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "tools", "master_ci.sh")

# ci.sh's table of master-ci 2676fa4b4 (the red run that took 3 h to bisect)
TABLE_2676 = """ci.sh stage                result  seconds
  cross (aarch64 Linux + macOS, wasm32-wasi) FAIL    2801
  charmc-build             PASS    0
  charmc                   FAIL    635
  corpus + variants + unit FAIL    5439
  static (LLVM-libc)       FAIL    280
  std -O0                  FAIL    28
  std -O2 -g               PASS    103
  examples                 FAIL    3165
  llvm (std.llvm)          FAIL    9
  lsp                      PASS    2724
"""


def source(*names):
    with open(SCRIPT, encoding="utf-8") as f:
        text = f.read()
    return "\n".join(re.search(rf"^{name}\(\) \{{.*?^\}}", text, re.M | re.S).group(0) for name in names)


def sh(script, **env):
    return subprocess.run(["sh", "-c", script], cwd=ROOT, env={**os.environ, **env}, capture_output=True, text=True,
                          timeout=120, check=False)


class TmpCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.queue = os.path.join(self.tmp, "queue")
        self.verdicts = os.path.join(self.tmp, "master-ci")
        for d in ("pending", "train", "gating", "needs-author"):
            os.makedirs(os.path.join(self.queue, d))
        os.makedirs(self.verdicts)

    def put(self, directory, name, body):
        with open(os.path.join(self.queue, directory, name), "w", encoding="utf-8") as f:
            f.write(body)

    def lane(self, directory, lane, extra=""):
        self.put(directory, f"0001-{lane}.json", '{\n "lane": "%s",\n "path": "fast"%s\n}' % (lane, extra))


class FixQueuedTest(TmpCase):
    SHA = "2676fa4b4d41e663862955c3b810a9a549779ba0"

    def fix_queued(self):
        out = sh(f'QUEUE="{self.queue}"\n{source("fix_queued")}\nfix_queued {self.SHA}')
        return out.stdout.strip() if out.returncode == 0 else None

    def test_a_lane_named_for_the_sha_prefix_is_a_fix_in_any_queue_directory(self):
        self.assertIsNone(self.fix_queued())
        for directory in ("pending", "train", "gating"):
            self.lane(directory, "masterci-fix-2676")
            self.assertEqual(self.fix_queued(), "masterci-fix-2676", directory)
            os.remove(os.path.join(self.queue, directory, "0001-masterci-fix-2676.json"))

    def test_a_suffix_after_the_prefix_is_allowed_but_another_sha_or_a_short_prefix_is_not(self):
        self.lane("pending", "masterci-fix-2676-b")
        self.assertEqual(self.fix_queued(), "masterci-fix-2676-b")
        os.remove(os.path.join(self.queue, "pending", "0001-masterci-fix-2676-b.json"))
        self.lane("pending", "masterci-fix-2677")
        self.lane("train", "masterci-fix-26")
        self.lane("gating", "masterci-fix")
        self.assertIsNone(self.fix_queued())

    def test_the_fixes_field_of_an_entry_names_the_sha(self):
        self.lane("pending", "some-lane", ',\n "fixes": "2676fa4b4"')
        self.assertEqual(self.fix_queued(), "some-lane")
        self.lane("train", "other", ',\n "fixes": ""')
        os.remove(os.path.join(self.queue, "pending", "0001-some-lane.json"))
        self.assertIsNone(self.fix_queued())

    def test_a_lane_held_for_its_author_is_not_a_queued_fix(self):
        self.lane("needs-author", "masterci-fix-2676")
        self.assertIsNone(self.fix_queued())


class BisectStopTest(TmpCase):
    SHA = "aaaaaaaaaaaa"
    NEXT = "bbbbbbbbbbbb"

    def stop(self, fake_fix="return 1", next_sha=None, verdict=None, deferred=None, cap=None):
        """Runs bisect_stop with a fake fix_queued and a fake `newest`; returns (stopped, reason)."""
        if verdict:
            with open(os.path.join(self.verdicts, f"{self.NEXT}.out"), "w", encoding="utf-8") as f:
                f.write(f"master-ci\n{self.NEXT} {verdict}\n")
        if deferred is not None:
            with open(os.path.join(self.verdicts, "deferred"), "w", encoding="utf-8") as f:
                f.write(f"{deferred}\n")
        script = (f'O="{self.verdicts}"\nnewest() {{ echo {next_sha or self.SHA}; }}\nrecord_if_gated() {{ :; }}\n'
                  f"fix_queued() {{ {fake_fix}; }}\n{source('superseded', 'bisect_stop')}\nbisect_stop {self.SHA}")
        env = {"MASTER_CI_DEFER_MAX": str(cap)} if cap else {}
        out = sh("BISECT_DEFER_MAX=${MASTER_CI_DEFER_MAX:-2}\n" + script, **env)
        return out.returncode == 0, out.stdout.strip()

    def deferred(self):
        with open(os.path.join(self.verdicts, "deferred"), encoding="utf-8") as f:
            return int(f.read())

    def test_nothing_to_stop_for(self):
        self.assertEqual(self.stop(), (False, ""))

    def test_a_queued_fix_stops_it(self):
        self.assertEqual(self.stop(fake_fix="echo masterci-fix-aaaa"), (True, "stopped: fix queued (masterci-fix-aaaa)"))

    def test_a_newer_master_never_stops_the_bisect(self):
        for _ in range(3):  # 10 of 11 REDs named no culprit while a newer master could defer the bisect (2026-12-07)
            self.assertEqual(self.stop(next_sha=self.NEXT), (False, ""))

    def test_a_newer_master_with_a_verdict_is_not_run_first(self):
        self.assertEqual(self.stop(next_sha=self.NEXT, verdict="RED std"), (False, ""))  # `exec $0` would skip it

    def test_the_wall_time_cap_stops_it_even_with_nothing_else_to_stop_for(self):
        script = (f'O="{self.verdicts}"\nBISECT_SECONDS=60\nbisect_t0=$(( $(date +%s) - 61 ))\n'
                  f"superseded() {{ return 1; }}\n{source('bisect_stop')}\nbisect_stop {self.SHA}")
        out = sh(script)
        self.assertEqual(out.returncode, 0)
        self.assertIn("wall-time cap of 60 s", out.stdout)

    def test_inside_the_wall_time_cap_it_goes_on(self):
        script = (f'O="{self.verdicts}"\nBISECT_SECONDS=600\nbisect_t0=$(date +%s)\n'
                  f"superseded() {{ return 1; }}\n{source('bisect_stop')}\nbisect_stop {self.SHA}")
        self.assertEqual(sh(script).returncode, 1)

    def test_a_newer_green_master_ends_it_without_counting(self):
        self.assertEqual(self.stop(next_sha=self.NEXT, verdict="GREEN"),
                         (True, f"stopped: master is GREEN again at {self.NEXT}"))
        self.assertFalse(os.path.exists(os.path.join(self.verdicts, "deferred")))


class ResolvedOnNewestTest(TmpCase):
    """resolved_on_newest with a fake `newest` and bisect_check: a failure that passes on a newer trunk is resolved."""

    def resolved(self, newest, check_rc):
        script = (f'O="{self.verdicts}"\nnewest() {{ echo {newest}; }}\n'
                  f'bisect_check() {{ echo "$1 $2 $3" > "$O/check"; return {check_rc}; }}\n'
                  f"{source('resolved_on_newest')}\nresolved_on_newest aaaa \"corpus std\" 1")
        out = sh(script)
        return out.returncode == 0, out.stdout.strip()

    def test_a_pass_on_the_newest_trunk_resolves_it(self):
        ok, out = self.resolved("bbbb", 0)
        self.assertEqual((ok, out), (True, "bbbb"))
        with open(os.path.join(self.verdicts, "check"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "bbbb corpus std 1")

    def test_a_failure_or_a_stopped_check_on_the_newest_trunk_does_not(self):
        for rc in (1, 2):
            self.assertFalse(self.resolved("bbbb", rc)[0])

    def test_the_failing_sha_being_the_newest_is_not_re_run(self):
        ok, _ = self.resolved("aaaa", 0)
        self.assertFalse(ok)
        self.assertFalse(os.path.exists(os.path.join(self.verdicts, "check")))


class StepRunTest(TmpCase):
    """step_run with a fake runner (a process that never ends), a fake clock (sleep is a no-op; bisect_stop says stop on
    its Nth look) and a stubbed systemctl: a stop kills the runner and its children, whatever the step is building."""

    def alive(self, path):
        """Whether the pid in `path` is still running once a pending SIGTERM had its chance: step_run waits for the
        runner only, so a killed grandchild may not have been scheduled to exit yet under load (master-ci).  A pidfd
        becomes readable when the process exits (a zombie included); the timeout only stops a hung test."""
        with open(path, encoding="utf-8") as f:
            pid = int(f.read())
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            return False
        try:
            return not select.select([fd], [], [], 30)[0]
        finally:
            os.close(fd)

    def test_a_stop_ends_a_step_in_progress_and_kills_its_process_group(self):
        script = (f'O="{self.verdicts}"\nBISECT_UNIT=u\nsha=aaaa\nc=""\nbisect_note=""\n'
                  f"sleep() {{ :; }}\nsystemctl() {{ echo \"$*\" > \"$O/systemctl\"; }}\n"
                  f'mkfifo "$O/ready"\n'
                  f'bisect_stop() {{ echo look >> "$O/looks"; [ "$(wc -l < "$O/looks")" -ge 3 ] && {{ read -r _ < "$O/ready"; echo cap; }}; }}\n'
                  f"{source('step_run')}\nSTEP_TICK=1\nSTEP_CHECK_TICKS=2\n"
                  f"step_run sh -c 'echo $$ > {self.tmp}/runner; sh -c \"echo \\$\\$ > {self.tmp}/child; echo > {self.verdicts}/ready; exec tail -f /dev/null\" & wait'\n"
                  f'echo "rc=$? note=$bisect_note"')
        out = sh(script)
        self.assertEqual(out.stdout.strip().splitlines()[-1], "rc=125 note=cap", out.stderr)
        with open(os.path.join(self.verdicts, "systemctl"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "--user stop u.scope")
        for name in ("runner", "child"):
            self.assertFalse(self.alive(os.path.join(self.tmp, name)), name)

    def test_a_step_that_ends_by_itself_keeps_its_status(self):
        script = (f'BISECT_UNIT=u\nsha=aaaa\nc=""\nbisect_stop() {{ return 1; }}\n{source("step_run")}\n'
                  f"STEP_TICK=1\nSTEP_CHECK_TICKS=2\nstep_run sh -c 'sleep 1; exit 7'\necho \"rc=$?\"")
        self.assertEqual(sh(script).stdout.strip(), "rc=7")


class SlotWaitTest(TmpCase):
    """take_slots bisect SHA while the queue is never idle (blocking always answers): it must give up, not starve."""
    SHA = "aaaaaaaaaaaa"
    NEXT = "bbbbbbbbbbbb"

    def wait(self, fix="return 1", next_sha=None, verdict=None, cap=None):
        """Returns (rc, SLOT_NOTE, loops of `sleep`)."""
        if verdict:
            with open(os.path.join(self.verdicts, f"{self.NEXT}.out"), "w", encoding="utf-8") as f:
                f.write(f"master-ci\n{self.NEXT} {verdict}\n")
        script = (f'O="{self.verdicts}"\nT="{self.tmp}"\nSLOT_WAIT_MAX={cap or 1800}\nSLOT_NOTE=""\nmem_wait() {{ :; }}\n'
                  f'newest() {{ echo {next_sha or self.SHA}; }}\nrecord_if_gated() {{ :; }}\nfix_queued() {{ {fix}; }}\n'
                  'blocking() { echo busy; }\nqueue_waiting() { return 0; }\nsleeps=0\nsleep() { sleeps=$((sleeps + 1)); }\n'
                  f"{source('superseded', 'take_slots')}\ntake_slots bisect {self.SHA}\nrc=$?\n"
                  'echo "$rc|$SLOT_NOTE|$sleeps"')
        rc, note, sleeps = sh(script).stdout.strip().split("|")
        return int(rc), note, int(sleeps)

    def test_a_newer_master_without_a_verdict_does_not_end_the_wait(self):
        self.assertEqual(self.wait(next_sha=self.NEXT, cap=60),
                         (0, "no idle queue after 60 s: bisecting without the slots", 2))

    def test_a_queued_fix_ends_the_wait(self):
        self.assertEqual(self.wait(fix="echo masterci-fix-aaaa"), (1, "fix queued (masterci-fix-aaaa)", 1))

    def test_a_green_master_ends_the_wait(self):
        self.assertEqual(self.wait(next_sha=self.NEXT, verdict="GREEN")[:2], (1, f"master is GREEN again at {self.NEXT}"))

    def test_the_wait_is_capped(self):
        self.assertEqual(self.wait(cap=90), (0, "no idle queue after 90 s: bisecting without the slots", 3))

    def test_a_newer_master_with_a_verdict_does_not_end_it(self):
        self.assertEqual(self.wait(next_sha=self.NEXT, verdict="RED std", cap=60),
                         (0, "no idle queue after 60 s: bisecting without the slots", 2))

    def test_the_run_mode_never_waits(self):
        out = sh(f'T="{self.tmp}"\n{source("take_slots")}\ntake_slots run; echo $?')
        self.assertEqual(out.stdout.strip(), "0")


class StageChoiceTest(unittest.TestCase):
    def costs(self):
        script = (f"{source('stage_of', 'stage_costs')}\ncat > \"$0.table\" <<'EOF'\n{TABLE_2676}EOF\n"
                  'stage_costs "$0.table"')
        with tempfile.TemporaryDirectory() as tmp:
            out = sh(script.replace('"$0.table"', f'"{tmp}/t"'))
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_costs_list_the_failing_stages_cheapest_first(self):
        rows = [line.split() for line in self.costs().splitlines()]
        self.assertEqual(rows[0], ["llvm", "9"])
        self.assertIn(["std", "28"], rows)
        self.assertEqual([r[0] for r in rows], ["llvm", "std", "static", "charmc", "cross", "examples", "corpus"][:len(rows)])
        self.assertNotIn("lsp", [r[0] for r in rows])  # passing rows are not listed

    def choose(self, stages, costs):
        return sh(f'{source("cheapest_stage")}\ncheapest_stage "{costs}" "{stages}"').stdout.strip()

    def test_the_cheapest_of_the_stages_to_bisect_is_chosen(self):
        costs = self.costs()
        self.assertEqual(self.choose("cross charmc corpus static std examples llvm", costs), "llvm")
        self.assertEqual(self.choose("cross charmc corpus static std examples", costs), "std")  # 28 s, not 7 stages
        self.assertEqual(self.choose("corpus examples", costs), "examples")
        self.assertEqual(self.choose("lsp", costs), "")  # not in the table: the caller bisects with all of them


class WalkTest(TmpCase):
    """bisect_walk over a real first-parent history c1..c6 (green = c0), with a fake bisect_check: every commit from
    c4 on fails.  The binary search names the first failing commit after the newest passing one."""

    def run_walk(self, first_failing, checks=None, stop_at=None):
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(repo)
        git = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, check=True,
                                        env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x",
                                             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}).stdout.strip()
        git("init", "-q")
        for i in range(7):
            git("commit", "-q", "--allow-empty", "-m", f"c{i}")
        shas = git("rev-list", "--reverse", "HEAD").split()
        names = "\n".join(f"{s} c{i}" for i, s in enumerate(shas))
        fake = (f'bisect_check() {{ n=$(echo "{names}" | grep "^$1 " | cut -d" " -f2 | tr -d c); echo "$1 $2" >> "$O/checks"\n'
                f'  [ -n "{stop_at or ""}" ] && [ "$n" = "{stop_at or ""}" ] && return 2\n  [ "$n" -ge {first_failing} ] && return 1; return 0; }}')
        script = (f'R="{repo}"\nO="{self.verdicts}"\ngood={shas[0]}\nsha={shas[6]}\nsteps=0\nSTEPS={checks or 8}\nstopped=""\n'
                  f"bisect_note=\"\"\nyield_between_steps() {{ :; }}\nbisect_stop() {{ return 1; }}\n{fake}\n"
                  f"{source('bisect_walk')}\nbisect_walk {shas[6]} std \"\"\n"
                  f'echo "culprit=$(echo "{names}" | grep "^$culprit " | cut -d" " -f2) stopped=$stopped steps=$steps note=$bisect_note"')
        out = sh(script)
        self.assertEqual(out.returncode, 0, out.stderr)
        with open(os.path.join(self.verdicts, "checks"), encoding="utf-8") as f:
            tested = [line.split()[0] for line in f.read().splitlines()]
        return out.stdout.strip().splitlines()[-1], [names.split("\n")[shas.index(t)].split()[1] for t in tested]

    def test_the_search_halves_the_range_to_the_first_failing_commit(self):
        result, tested = self.run_walk(first_failing=4)
        self.assertEqual(result, "culprit=c4 stopped= steps=2 note=")
        self.assertEqual(tested, ["c3", "c4"])  # the red head c6 is not re-run

    def test_every_culprit_position_is_found_in_three_steps(self):
        for first in range(1, 7):
            with self.subTest(first=first):
                result, tested = self.run_walk_fresh(first)
                self.assertTrue(result.startswith(f"culprit=c{first} stopped= "), result)
                self.assertLessEqual(len(tested), 3)

    def run_walk_fresh(self, first):
        shutil.rmtree(os.path.join(self.tmp, "repo"), ignore_errors=True)
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(self.verdicts, "checks"))
        return self.run_walk(first_failing=first)

    def test_a_stop_inside_a_step_names_no_culprit(self):
        result, _ = self.run_walk(first_failing=2, stop_at=3)
        self.assertEqual(result, "culprit=c6 stopped=1 steps=1 note=")

    def test_the_step_cap_ends_the_search_unnamed(self):
        result, tested = self.run_walk(first_failing=1, checks=1)
        self.assertEqual(result, "culprit=c3 stopped=1 steps=1 note=stopped after 1 steps")
        self.assertEqual(tested, ["c3"])


class ScriptShapeTest(unittest.TestCase):
    def setUp(self):
        with open(SCRIPT, encoding="utf-8") as f:
            self.text = f.read()

    def test_a_red_verdict_is_written_to_latest_before_the_bisect_takes_the_slots(self):
        write = self.text.index('echo "$sha RED $fail" > "$O/latest"')
        self.assertLess(write, self.text.index("take_slots bisect \"$sha\""))
        self.assertLess(self.text.index('echo "$sha" > "$O/full.stamp"'), write)
        self.assertNotIn('RED $fail" > "$O/$sha.out"', self.text)  # <sha>.out is the finished run: skip_run keys on it

    def test_bisect_steps_run_at_weight_one_below_the_runs_and_with_two_jobs(self):
        self.assertRegex(self.text, r"BISECT_WEIGHT=\$\{MASTER_CI_BISECT_WEIGHT:-1\}")
        self.assertIn("-p CPUWeight=$BISECT_WEIGHT -p IOWeight=$BISECT_WEIGHT", self.text)
        self.assertIn("CHARMI_CI_JOBS=2", self.text)
        self.assertIn("--unit=$BISECT_UNIT", self.text)
        steps = [line for line in self.text.splitlines() if "step_run env" in line]
        self.assertEqual(len(steps), 3)  # the stages, the failing corpus tests alone, the bootstrap
        for line in steps:
            self.assertIn("$BISECT_SCOPE", line)
            self.assertNotIn("$SCOPE ", line)

    def test_a_step_that_is_stopped_stops_its_scope_unit(self):
        self.assertIn('systemctl --user stop "$BISECT_UNIT.scope"', self.text)

    def test_the_restart_into_the_newest_master_runs_the_script_with_sh(self):
        self.assertIn('exec sh "$0"', self.text)  # the checkout's file is 644: `exec "$0"` was Permission denied
        self.assertNotRegex(self.text, r'exec "\$0"')

    def test_a_bisects_head_build_is_a_stoppable_step(self):
        build = self.text[self.text.index("checkout() {"):self.text.index("# interp_audit")]
        self.assertIn('step_run nice -n 10 "$HOME/.local/bin/charmc-slot"', build)
        self.assertIn('[ "$rc" -ne 125 ] || return 2', self.text)

    def test_the_bootstrap_bisects_alone_only_when_no_ci_stage_failed(self):
        self.assertIn('by=$ci_stages; rest=""; rest_bs=""; walk_bs=$bs', self.text)
        self.assertIn('rest_bs=$bs\n            walk_bs=""', self.text)


if __name__ == "__main__":
    unittest.main()
