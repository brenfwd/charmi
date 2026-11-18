"""LLVM-libc's `getaddrinfo` resolver (third_party/patches/llvm-libc/0007-*.patch; D-3006, D-3007).

The resolver's source is the patch's new file `libc/src/netdb/linux/getaddrinfo.cpp`.  These tests
extract it, build it against the host C library with stand-ins for the few LLVM-libc internals it
includes (tests/libc_resolver/shim) and run tests/libc_resolver/resolver_test.cpp, which `#include`s
it, so a change to the patch is tested without rebuilding LLVM-libc.  No network: DNS goes to a fake
server on 127.0.0.1 (UDP and TCP on one OS-chosen port, bound before the test binary starts).

* UnitTests: the EDNS0 OPT record in a query, a reply to it, FORMERR as "no EDNS", the RFC 6724
  policy table and ordering rules (the RFC's own examples), `AI_ADDRCONFIG` filtering.
* FakeServerTests: an answer over UDP with an OPT record sent; a truncated UDP answer taken again
  over TCP; the truncated answer used when TCP does not work; a server that rejects the OPT record
  (FORMERR) and is asked again without it; NXDOMAIN.
"""

from __future__ import annotations

import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest

# The resolver is LLVM-libc's Linux code (raw syscalls): its harness builds only for Linux.
LINUX_ONLY = unittest.skipUnless(sys.platform.startswith("linux"), "LLVM-libc's resolver is Linux code")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PATCH = os.path.join(ROOT, "third_party", "patches", "llvm-libc", "0007-libc-Implement-getaddrinfo-and-freeaddrinfo-for-Linu.patch")
HARNESS = os.path.join(ROOT, "tests", "libc_resolver")
NEW_FILES = ("libc/src/netdb/linux/getaddrinfo.cpp", "libc/src/netdb/addrinfo_node.h")

RUN_TIMEOUT_S = 60  # only stops a hung test binary


def new_file_from_patch(patch: str, path: str) -> str:
    """The contents of the file a unified diff creates at `path`."""
    lines = patch.split("\n")
    start = lines.index("+++ b/" + path)
    body = []
    for line in lines[start + 2 :]:  # past the `@@ -0,0 +1,N @@` line
        if not line.startswith("+"):
            break
        body.append(line[1:])
    return "\n".join(body) + "\n"


def build_harness(out_dir: str) -> str | None:
    """The test binary, or None when there is no C++ compiler."""
    cxx = shutil.which("clang++") or shutil.which("g++")
    if cxx is None:
        return None
    with open(PATCH, encoding="utf-8") as f:
        patch = f.read()
    for path in NEW_FILES:
        dest = os.path.join(out_dir, "src", path.split("libc/src/", 1)[1])
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            f.write(new_file_from_patch(patch, path))
    binary = os.path.join(out_dir, "resolver_test")
    cmd = [cxx, "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror=shadow", "-Werror", "-I", out_dir,
           "-I", os.path.join(HARNESS, "shim"), os.path.join(HARNESS, "resolver_test.cpp"), "-o", binary]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=RUN_TIMEOUT_S * 4)
    if r.returncode != 0:
        raise AssertionError("the resolver does not build against the host libc:\n" + r.stderr[-3000:])
    return binary


# -- a fake DNS server ---------------------------------------------------------------------------

TYPE_A = 1
TYPE_AAAA = 28
FLAG_QR_RD_RA = 0x8180
FLAG_TC = 0x0200
RCODE_FORMERR = 1
RCODE_NXDOMAIN = 3
EDNS_PAYLOAD = 1232


class Query:
    def __init__(self, data: bytes):
        self.id = struct.unpack(">H", data[:2])[0]
        arcount = struct.unpack(">H", data[10:12])[0]
        labels = []
        at = 12
        while data[at] != 0:
            labels.append(data[at + 1 : at + 1 + data[at]].decode())
            at += 1 + data[at]
        self.name = ".".join(labels)
        self.qtype = struct.unpack(">H", data[at + 1 : at + 3])[0]
        self.question = data[12 : at + 5]
        rest = data[at + 5 :]
        # The payload size the OPT record advertises, if the query has one.
        self.opt_payload = struct.unpack(">H", rest[3:5])[0] if arcount and rest[1:3] == b"\x00\x29" else None


def reply(query: Query, rcode: int = 0, truncated: bool = False, addresses: tuple[str, ...] = ()) -> bytes:
    flags = FLAG_QR_RD_RA | (FLAG_TC if truncated else 0) | rcode
    out = struct.pack(">HHHHHH", query.id, flags, 1, len(addresses), 0, 0) + query.question
    for a in addresses:
        out += b"\xc0\x0c" + struct.pack(">HHIH", TYPE_A, 1, 60, 4) + socket.inet_aton(a)
    return out


class FakeDns:
    """UDP and TCP on one port of 127.0.0.1.  `events` lists (transport, name, qtype, OPT payload)."""

    def __init__(self, behaviours):
        self.behaviours = behaviours  # name -> function(Query, transport) -> bytes | None
        self.events: list[tuple[str, str, int, int | None]] = []
        self.udp, self.tcp = self._bind_pair()
        self.port = self.udp.getsockname()[1]
        self._stopping = False
        self.threads = [threading.Thread(target=self._serve_udp), threading.Thread(target=self._serve_tcp)]

    @staticmethod
    def _bind_pair():
        for _ in range(50):
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.bind(("127.0.0.1", 0))
            tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                tcp.bind(("127.0.0.1", udp.getsockname()[1]))
            except OSError:
                udp.close()
                tcp.close()
                continue
            tcp.listen(4)
            return udp, tcp
        raise RuntimeError("no free UDP+TCP port pair")

    def __enter__(self):
        for t in self.threads:
            t.start()
        return self

    def __exit__(self, *exc):
        # Each serving thread is blocked in a receive or an accept: one more message wakes it.
        self._stopping = True
        wake = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        wake.sendto(b"", ("127.0.0.1", self.port))
        wake.close()
        socket.create_connection(("127.0.0.1", self.port)).close()
        for t in self.threads:
            t.join()
        self.udp.close()
        self.tcp.close()

    def _answer(self, data: bytes, transport: str) -> bytes | None:
        query = Query(data)
        self.events.append((transport, query.name, query.qtype, query.opt_payload))
        return self.behaviours[query.name](query, transport)

    def _serve_udp(self):
        while True:
            data, peer = self.udp.recvfrom(4096)
            if self._stopping:
                return
            out = self._answer(data, "udp")
            if out is not None:
                self.udp.sendto(out, peer)

    def _serve_tcp(self):
        while True:
            conn, _ = self.tcp.accept()
            with conn:
                if self._stopping:
                    return
                conn.settimeout(RUN_TIMEOUT_S)
                head = conn.recv(2, socket.MSG_WAITALL)
                data = conn.recv(struct.unpack(">H", head)[0], socket.MSG_WAITALL)
                out = self._answer(data, "tcp")
                if out is not None:
                    conn.sendall(struct.pack(">H", len(out)) + out)


def a_only(*addresses):
    """Answers A queries with `addresses`, AAAA with an empty NOERROR."""
    return lambda q, transport: reply(q, addresses=addresses if q.qtype == TYPE_A else ())


BEHAVIOURS = {
    "plain.test": a_only("192.0.2.1"),
    # Too big for UDP: TC over UDP, the whole answer over TCP.
    "big.test": lambda q, t: reply(q, truncated=True) if t == "udp" else reply(q, addresses=("192.0.2.2", "192.0.2.3")),
    # An old server: it does not know the OPT record.
    "old.test": lambda q, t: reply(q, rcode=RCODE_FORMERR) if q.opt_payload is not None else reply(q, addresses=("192.0.2.4",)),
    # TC and no TCP, no address: a failure to retry (EAI_AGAIN), not "no such name".
    "tcdead.test": lambda q, t: reply(q, truncated=True) if t == "udp" else None,
    "gone.test": lambda q, t: reply(q, rcode=RCODE_NXDOMAIN),
    # TC with an address over UDP, and TCP closed without an answer: the UDP answer is used.
    "notcp.test": lambda q, t: reply(q, truncated=True, addresses=("192.0.2.5",)) if t == "udp" else None,
}


@LINUX_ONLY
class FakeServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="libc-resolver-")
        cls.binary = build_harness(cls.dir)
        if cls.binary is None:
            raise unittest.SkipTest("no C++ compiler")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def lookup(self, server: FakeDns, name: str, families: str = "4") -> tuple[str, list[str]]:
        r = subprocess.run([self.binary, "dns", str(server.port), name, families], capture_output=True, text=True,
                           timeout=RUN_TIMEOUT_S)
        self.assertEqual(r.returncode, 0, r.stderr)
        words = r.stdout.split()
        self.assertEqual(words[0], "rc")
        return words[1], words[2:]

    def test_an_answer_over_udp_with_an_opt_record(self):
        with FakeDns(BEHAVIOURS) as server:
            rc, addresses = self.lookup(server, "plain.test", "46")
        self.assertEqual((rc, addresses), ("0", ["192.0.2.1"]))
        self.assertEqual(sorted((t, q) for t, _, q, _ in server.events), [("udp", TYPE_A), ("udp", TYPE_AAAA)])
        self.assertEqual({payload for _, _, _, payload in server.events}, {EDNS_PAYLOAD})

    def test_a_truncated_answer_is_asked_again_over_tcp(self):
        with FakeDns(BEHAVIOURS) as server:
            rc, addresses = self.lookup(server, "big.test")
        self.assertEqual((rc, addresses), ("0", ["192.0.2.2", "192.0.2.3"]))
        self.assertEqual([e[0] for e in server.events], ["udp", "tcp"])

    def test_a_truncated_answer_is_used_when_tcp_does_not_work(self):
        with FakeDns(BEHAVIOURS) as server:
            rc, addresses = self.lookup(server, "notcp.test")
        self.assertEqual((rc, addresses), ("0", ["192.0.2.5"]))
        self.assertEqual([e[0] for e in server.events], ["udp", "tcp"])

    def test_a_server_that_rejects_the_opt_record_is_asked_without_it(self):
        with FakeDns(BEHAVIOURS) as server:
            rc, addresses = self.lookup(server, "old.test")
        self.assertEqual((rc, addresses), ("0", ["192.0.2.4"]))
        self.assertEqual([e[3] for e in server.events], [EDNS_PAYLOAD, None])

    def test_a_truncated_answer_without_tcp_or_addresses_is_a_retryable_failure(self):
        with FakeDns(BEHAVIOURS) as server:
            rc, addresses = self.lookup(server, "tcdead.test")
        self.assertEqual((rc, addresses), ("AGAIN", []))

    def test_no_such_name(self):
        with FakeDns(BEHAVIOURS) as server:
            rc, addresses = self.lookup(server, "gone.test")
        self.assertEqual((rc, addresses), ("NONAME", []))


@LINUX_ONLY
class UnitTests(unittest.TestCase):
    def test_wire_format_ordering_and_addrconfig(self):
        with tempfile.TemporaryDirectory(prefix="libc-resolver-") as d:
            binary = build_harness(d)
            if binary is None:
                self.skipTest("no C++ compiler")
            r = subprocess.run([binary, "unit"], capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
