"""examples/raft_kv over real processes: three nodes on 127.0.0.1 and a client (examples/raft_kv/README.md).

* get / put / cas through the leader, with the client following redirects;
* the leader is killed (SIGKILL): the client's retries reach the new leader and nothing committed is lost;
* the killed node restarts from its write-ahead log (it recovers its entries) and serves again;
* SIGTERM stops every node gracefully (exit status 0, a "stopping" line).

The deterministic simulation (drops, reordering, partitions, crashes, torn writes; safety and linearizability
checks) is the package's `charmi test`, run by examples/check.py.  Nothing here waits for a time: each step waits
for a line a process prints or for a process to exit; the timeouts only stop a hung run.
"""

from __future__ import annotations

import os
import queue
import signal
import socket
import subprocess
import tempfile
import threading
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLE = os.path.join(ROOT, "examples", "raft_kv")
BUILD_TIMEOUT = 900
CLIENT_TIMEOUT = 300
LINE_TIMEOUT = 30


def free_ports(n: int) -> list[int]:
    socks = []
    for _ in range(n):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        socks.append(s)
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


class Node:
    """One `raft_kv serve` process whose stdout lines are read into a queue."""

    def __init__(self, exe: str, ports: str, ident: int, wal: str) -> None:
        self.proc = subprocess.Popen([exe, "serve", ports, str(ident), wal], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True)
        self.lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.put(line.rstrip("\n"))
        self.proc.stdout.close()
        self.lines.put(None)

    def wait_line(self, prefix: str) -> str:
        """The first line starting with `prefix` (a line, not a time, ends the wait)."""
        seen = []
        while True:
            line = self.lines.get(timeout=LINE_TIMEOUT)
            if line is None:
                raise AssertionError(f"node exited before {prefix!r}; it printed {seen}")
            seen.append(line)
            if line.startswith(prefix):
                return line

    def stop(self, sig: int) -> int:
        if self.proc.poll() is None:
            self.proc.send_signal(sig)
        return self.proc.wait(timeout=LINE_TIMEOUT)


class RaftKvProcesses(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="charmi-raft-kv-")
        cls.exe = os.path.join(cls.tmp.name, "raft_kv")
        proc = subprocess.run(compiler.command() + ["build", "-o", cls.exe], cwd=EXAMPLE, capture_output=True,
                              text=True, timeout=BUILD_TIMEOUT)
        if proc.returncode != 0:
            raise AssertionError(f"building examples/raft_kv failed:\n{proc.stdout}{proc.stderr}")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def client(self, ports: str, *ops: str) -> list[str]:
        # The client retries until this test's own timeout: a slow machine is no failure.
        patience = str(CLIENT_TIMEOUT * 1000)
        proc = subprocess.run([self.exe, "client", "--deadline-ms", patience, ports, *ops], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=CLIENT_TIMEOUT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc.stdout.splitlines()

    def test_cluster_survives_leader_crash_and_restart(self) -> None:
        ports = ",".join(str(p) for p in free_ports(3))
        wal = [os.path.join(self.tmp.name, f"n{i}.wal") for i in range(3)]
        nodes = [Node(self.exe, ports, i, wal[i]) for i in range(3)]
        try:
            for n in nodes:
                n.wait_line("node ")  # recovered: listening
            out = self.client(ports, "put", "a", "1", "get", "a", "cas", "a", "1", "2", "get", "a",
                              "cas", "a", "1", "3", "get", "nope")
            results = [line.rsplit(" (node ", 1)[0] for line in out]
            self.assertEqual(results, ["put a: ok", "get a: 1", "cas a: ok", "get a: 2", "cas a: mismatch",
                                       "get nope: not found"])
            leader = int(out[-1].rsplit("(node ", 1)[1].rstrip(")"))

            # The leader dies without warning: what it committed survives on the others.
            nodes[leader].stop(signal.SIGKILL)
            out = self.client(ports, "put", "b", "7", "get", "a", "get", "b")
            self.assertEqual([line.rsplit(" (node ", 1)[0] for line in out], ["put b: ok", "get a: 2", "get b: 7"])
            self.assertNotIn(f"(node {leader})", " ".join(out))

            # It comes back from its log.
            nodes[leader] = Node(self.exe, ports, leader, wal[leader])
            line = nodes[leader].wait_line(f"node {leader}: recovered")
            entries = int(line.split(", ")[1].split(" ")[0])
            self.assertGreater(entries, 0, line)
            out = self.client(ports, "get", "b", "put", "c", "9", "get", "c")
            self.assertEqual([line.rsplit(" (node ", 1)[0] for line in out], ["get b: 7", "put c: ok", "get c: 9"])
        finally:
            codes = [n.stop(signal.SIGTERM) for n in nodes]
        self.assertEqual(codes, [0, 0, 0])
        for i, n in enumerate(nodes):
            rest = []
            while (line := n.lines.get(timeout=LINE_TIMEOUT)) is not None:
                rest.append(line)
            self.assertTrue(any(line.startswith(f"node {i}: ") and "stopping" in line for line in rest), rest)


if __name__ == "__main__":
    unittest.main()
