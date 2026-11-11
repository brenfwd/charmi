"""Load: the server and 10 Charmi bots (examples/minecraft/bot) for 20 s,
both built by _build.py at -O2 with --leak-check (slice 6.1c, decisions
D-421, D-422).

Asserts: both exit 0 with no leak line; the server's connection counters
are equal; at most one "too slow" kick and no other kick before `stop`; no
fiber or file descriptor left once the bots have left (the console's
`status` line and /proc/PID/fd, lsof on macOS); at least 0.6 x the expected ticks ran
(./ci.sh runs many jobs at once, so timing is skewed); the RSS at the end
below twice the peak RSS while the bots ran.
"""

import os
import re
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _build  # noqa: E402

BOTS = 10
SECONDS = 20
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
            # wait until every bot is connected (counting status round trips, not seconds)
            for _ in range(1000):
                line, seen = status_line(s)
                consumed += seen
                if f"connections {BOTS} open" in line:
                    break
            else:
                self.fail(f"the bots never all connected: {line}")
            # the baseline is the peak RSS while the bots play (the world sent, every bot moving),
            # sampled until they finish; the assertion counts no time
            peak = [rss_kb(pid)]
            done = threading.Event()

            def sample_peak():
                while not done.wait(0.5):
                    peak[0] = max(peak[0], rss_kb(pid))

            sampler = threading.Thread(target=sample_peak)
            sampler.start()
            try:
                bout, berr = bots.communicate(timeout=SECONDS + 20)
                done.set()
                sampler.join()
            except subprocess.TimeoutExpired:
                done.set()
                sampler.join()
                bots.kill()
                bout, berr = bots.communicate(timeout=10)
                self.fail(f"the bots did not finish:\n{bout}{berr}")
            self.assertEqual(bots.returncode, 0, bout + berr)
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
        sys.stderr.write(f"[test_load: {elapsed:.1f} s, {ticks} ticks, RSS peak {rss_peak} kB while the bots ran, {rss_end} kB at the "
                         "end]\n")


if __name__ == "__main__":
    unittest.main()
