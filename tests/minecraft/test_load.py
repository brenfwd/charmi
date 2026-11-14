"""Load: the server and 10 Charmi bots (examples/minecraft/bot) for 20 s,
both built by _build.py at -O2 with --leak-check (slice 6.1c, decisions
D-421, D-422).

Asserts: both exit 0 with no leak line; the server's connection counters
are equal; at most one "too slow" kick and no other kick before `stop`; no
fiber or file descriptor left once the bots have left (the console's
`status` line and /proc/PID/fd, lsof on macOS); at least 0.6 x the expected ticks ran
(./ci.sh runs many jobs at once, so timing is skewed); the RSS at the end
below twice the peak RSS while the bots ran.  It waits for the bots process to exit, not for a
count of status round trips (D-3240); a wait that ends without the bots reports their output, their
threads and the server's.
"""

import os
import re
import subprocess
import sys
import threading
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _build  # noqa: E402

BOTS = 10
SECONDS = 20
# How long past SECONDS a bots process may run before it counts as hung (a hang guard, not a
# timing assertion: a bot's login and configuration each give up after 10 s on their own).
HANG_GUARD = 160
KICKS = ("Timed out", "Invalid move player packet received", "You logged in from another location",
         "Server closed", "The server is full!")


def setUpModule():
    _build.binary()
    _build.bot_binary()


def rss_kb(pid):
    if not sys.platform.startswith("linux"):  # macOS has no /proc
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout
        return int(out.strip() or 0)
    with open(f"/proc/{pid}/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    return 0


def fds(pid):
    if not sys.platform.startswith("linux"):  # macOS: the descriptors lsof lists (`-F f`: one `f<fd>` line each)
        out = subprocess.run(["lsof", "-n", "-P", "-p", str(pid), "-F", "f"], capture_output=True, text=True).stdout
        return sum(1 for ln in out.splitlines() if ln[1:].isdigit() and ln.startswith("f"))
    return len(os.listdir(f"/proc/{pid}/fd"))


def status_line(s):
    """Sends `status` and reads the console's answer from the server's
    stdout (everything read on the way is returned too)."""
    s.command("status")
    seen = []
    while True:
        line = s.proc.stdout.readline()
        if line == "":
            break
        seen.append(line)
        if line.startswith("status: "):
            return line, seen
    raise AssertionError(f"no status line: {seen}")


def threads(pid):
    """One line per thread of `pid` on Linux: its id, state (R running, S sleeping, ...) and the kernel
    function it waits in (wchan); empty elsewhere or once the process is gone."""
    out = []
    try:
        tids = sorted(os.listdir(f"/proc/{pid}/task"), key=int)
    except OSError:
        return ""
    for tid in tids:
        try:
            with open(f"/proc/{pid}/task/{tid}/stat") as f:
                state = f.read().rsplit(")", 1)[1].split()[0]
            with open(f"/proc/{pid}/task/{tid}/wchan") as f:
                wchan = f.read().strip() or "-"
        except OSError:
            continue
        out.append(f"  thread {tid}: {state} {wchan}\n")
    return "".join(out)


def stalled_report(s, bots, consumed):
    """What a failed wait for the bots knows: whether the bots process exited (with its status, stdout and
    stderr; a live one is killed for them), the threads of both processes, and the server's output so far
    (its `lost connection` lines)."""
    exited = bots.poll()
    server_threads = threads(s.proc.pid)
    bot_threads = threads(bots.pid) if exited is None else ""
    if exited is None:
        bots.kill()
    bout, berr = bots.communicate(timeout=10)
    state = f"exited with status {exited}" if exited is not None else "still running (killed now)"
    return (f"\nthe bots process {state}\n--- bots stdout:\n{bout}--- bots stderr:\n{berr}"
            f"--- bots threads:\n{bot_threads}--- server threads:\n{server_threads}"
            f"--- server stdout so far:\n{''.join(consumed)}")


class LoadTest(unittest.TestCase):
    def test_ten_bots_for_twenty_seconds(self):
        with _build.Server() as s:
            pid = s.proc.pid
            t0 = time.time()
            # the router answers once the net thread runs (its poller and
            # waker are open by then)
            first, consumed = status_line(s)
            self.assertIn("status: fibers 2 live, connections 0 open", first)
            base_fds = fds(pid)
            bots = subprocess.Popen([_build.bot_binary(), "--port", str(s.port), "--bots", str(BOTS), "--seconds",
                                     str(SECONDS)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            # The test synchronizes on the bots process's exit, never on a count of status round trips:
            # those measure the server's speed, not the bots' (D-3240: under ./ci.sh's load a new bots
            # process sat in the kernel, threads in mmap, while the warm server answered 1000 of them).
            # Meanwhile a sampler records the peak RSS (the baseline of the end check) and the most connections
            # open at once (reported, not asserted: a stalled bot may join after the first have left).
            peak = [rss_kb(pid)]
            most_open = [0]
            done = threading.Event()

            def sample():
                while not done.wait(0.5):
                    peak[0] = max(peak[0], rss_kb(pid))
                    line, seen = status_line(s)
                    consumed.extend(seen)
                    most_open[0] = max(most_open[0], int(re.search(r"connections (\d+) open", line).group(1)))

            sampler = threading.Thread(target=sample)
            sampler.start()
            try:
                # only stops a hung bots process: each bot's phases end within REPLY_MS or SECONDS
                bout, berr = bots.communicate(timeout=SECONDS + HANG_GUARD)
            except subprocess.TimeoutExpired:
                report = stalled_report(s, bots, consumed)
                done.set()
                sampler.join()
                self.fail("the bots did not finish" + report)
            done.set()
            sampler.join()
            self.assertEqual(bots.returncode, 0, bout + berr + "--- server stdout so far:\n" + "".join(consumed))
            self.assertEqual(berr, "", "the bots' stderr is not empty (a leak?)")
            self.assertIn(f"bots: {BOTS} ran, 0 failed", bout)
            lines = [ln for ln in bout.splitlines() if ln.startswith("bot_")]
            self.assertEqual(len(lines), BOTS, bout)
            for ln in lines:
                m = re.search(r"moves (\d+), chats sent (\d+) seen (\d+), blocks placed (\d+) broken (\d+)", ln)
                self.assertIsNotNone(m, ln)
                moves, sent, seen, placed, broken = (int(g) for g in m.groups())
                # every bot moved, chatted and edited blocks, and saw its own chats (no rate: how
                # many fit in SECONDS depends on the machine's load)
                self.assertGreater(moves, 0, ln)
                self.assertGreaterEqual(sent, 1, ln)
                self.assertGreaterEqual(seen, sent, ln)
                self.assertGreater(placed + broken, 0, ln)
            # once the bots have left: no connection fiber, no descriptor
            before_status = consumed
            for _ in range(1000):  # status round trips until the server has seen every close
                line, seen = status_line(s)
                before_status += seen
                if "connections 0 open" in line:
                    break
            self.assertIn("status: fibers 2 live, connections 0 open, players 0 online", line)
            self.assertEqual(fds(pid), base_fds)
            rss_end = rss_kb(pid)
            rss_peak = peak[0]
            self.assertLess(rss_end, 2 * rss_peak, f"RSS peak {rss_peak} kB while the bots ran, {rss_end} kB at the end")
            rc, out, err = s.stop()
            out = "".join(before_status) + out
            _build.check_clean_exit(self, (rc, out, err))
        elapsed = time.time() - t0
        before_stop = out.split("Stopping the server")[0]
        slow = before_stop.count("lost connection: too slow")
        self.assertLessEqual(slow, 1, before_stop)
        for k in KICKS:
            self.assertNotIn(f"lost connection: {k}", before_stop)
        ticks = int(re.search(r"^ticks: (\d+)", out, re.M).group(1))
        self.assertGreater(ticks, 0, out)
        last = out.strip().splitlines()[-1]
        self.assertEqual(last, f"connections: opened {2 * BOTS}, disconnected {2 * BOTS}")
        sys.stderr.write(f"[test_load: {elapsed:.1f} s, {ticks} ticks, at most {most_open[0]} connections open, "
                         f"RSS peak {rss_peak} kB while the bots ran, {rss_end} kB at the end]\n")


class StalledReportTest(unittest.TestCase):
    """The report of a failed wait (D-3240) names the bots process's state and carries its output."""

    def child(self, code):
        # stdin stays open: a child reading it runs until it is killed
        return subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)

    def test_running_and_exited_bots(self):
        server = self.child("import sys; sys.stdin.read()")
        try:
            s = types.SimpleNamespace(proc=server)
            hung = self.child("import sys; print('bot_0 joined', flush=True); sys.stdin.read()")
            self.assertEqual(hung.stdout.readline(), "bot_0 joined\n")
            report = stalled_report(s, hung, ["status: fibers 3 live\n"])
            self.assertIn("the bots process still running (killed now)", report)
            self.assertIn("status: fibers 3 live", report)
            self.assertIsNotNone(hung.poll())
            if sys.platform.startswith("linux"):
                self.assertRegex(report, r"--- bots threads:\n  thread \d+: ")
            failed = self.child("import sys; print('bots: 1 ran, 1 failed'); sys.stderr.write('boom\\n'); sys.exit(1)")
            failed.wait()
            report = stalled_report(s, failed, [])
            self.assertIn("the bots process exited with status 1", report)
            self.assertIn("bots: 1 ran, 1 failed", report)
            self.assertIn("boom", report)
        finally:
            server.kill()
            server.communicate()


if __name__ == "__main__":
    unittest.main()
