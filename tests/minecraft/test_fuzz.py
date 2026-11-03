"""Malformed input against the Minecraft server: 2,000 seeded cases, each at
most 4 KiB, at most 50 at a time, from openings that stop in the handshake,
status, login, configuration and play states (6.1b: Client Information,
Known Packs, the acknowledgement, then play packets, valid or with random
IDs and payloads).  A malformed packet must disconnect only
its own connection: after every batch a status ping still works, and at the
end `stop` exits 0 with equal counters and no leak (the binary is built with
--leak-check).  Then 200 idle connections must all be dropped by
`--login-timeout-ms 500`.
"""

import os
import random
import socket
import struct
import sys
import time
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _build  # noqa: E402
import mcclient  # noqa: E402
from mcclient import pid, string, varint  # noqa: E402

CASES = 2000
BATCH = 200
PARALLEL = 50
MAX_CASE = 4096


def frame(packet_id, payload=b""):
    body = varint(packet_id) + payload
    return varint(len(body)) + body


def handshake(next_state=1, host="localhost", protocol=767):
    return frame(pid("handshaking", "toServer", "set_protocol"),
                 varint(protocol) + string(host) + struct.pack(">H", 25565) + varint(next_state))


def cframe(packet_id, payload=b""):
    """A frame after Set Compression (threshold 256): data length 0."""
    body = b"\x00" + varint(packet_id) + payload
    assert len(body) < 256
    return varint(len(body)) + body


def config_opening(name="Fuzzer"):
    """Login, then the configuration state up to its acknowledgement."""
    c = lambda n, p=b"": cframe(pid("configuration", "toServer", n), p)  # noqa: E731
    start = frame(pid("login", "toServer", "login_start"), string(name) + mcclient.offline_uuid(name))
    return (handshake(2) + start + cframe(pid("login", "toServer", "login_acknowledged"))
            + c("settings", mcclient.client_information(2)) + c("custom_payload", string("minecraft:brand") + string("x"))
            + c("select_known_packs", mcclient.known_packs([("minecraft", "core", "1.21.1")])) + c("finish_configuration"))


def play_packets():
    p = lambda n, b=b"": cframe(pid("play", "toServer", n), b)  # noqa: E731
    return (p("teleport_confirm", varint(1)) + p("position", struct.pack(">ddd?", 9.5, -60.0, 8.5, True))
            + p("look", struct.pack(">ff?", 90.0, 10.0, True)) + p("chat_message", string("hi") + bytes(17) + varint(0) + bytes(3))
            + p("chat_command", string("help")) + p("held_item_slot", struct.pack(">h", 3))
            + p("block_dig", varint(0) + mcclient.position(8, -61, 8) + b"\x01" + varint(1))
            + p("block_place", varint(0) + mcclient.position(8, -61, 8) + varint(1) + struct.pack(">fff?", 0.5, 1, 0.5, False)
                + varint(2))
            + p("keep_alive", struct.pack(">q", 5)) + p("arm_animation", varint(0)))


def valid_sequences():
    """Well-formed client openings, which the mutations start from."""
    ping = frame(pid("status", "toServer", "ping"), struct.pack(">q", 7))
    status_req = frame(pid("status", "toServer", "ping_start"))
    start = frame(pid("login", "toServer", "login_start"), string("Fuzzer") + mcclient.offline_uuid("Fuzzer"))
    return [
        handshake(1) + status_req + ping,
        handshake(1) + ping,
        handshake(2) + start,
        handshake(2) + start + frame(pid("login", "toServer", "login_acknowledged")),
        config_opening(),
        config_opening() + play_packets(),
    ]


def six_byte_varint():
    return b"\x80\x80\x80\x80\x80\x01"


def make_case(rng, kind, seqs):
    base = rng.choice(seqs)
    if kind == "truncate":
        return base[:rng.randrange(0, len(base))]
    if kind == "flip":
        b = bytearray(base)
        for _ in range(rng.randrange(1, 6)):
            i = rng.randrange(len(b))
            b[i] ^= 1 << rng.randrange(8)
        return bytes(b)
    if kind == "splice":
        other = rng.choice(seqs)
        return base[:rng.randrange(len(base))] + other[rng.randrange(len(other)):]
    if kind == "varint6":
        if rng.random() < 0.5:
            return six_byte_varint() + base
        return frame(0, six_byte_varint() + b"\x00" * 8)
    if kind == "over_cap":
        n = rng.choice([2049, 3000, 2097152])
        return varint(n) + b"\x00" * min(n, MAX_CASE - 8)
    if kind == "no_uuid":
        return handshake(2) + frame(pid("login", "toServer", "login_start"), string("Fuzzer"))
    if kind == "next_state":
        return handshake(rng.choice([0, 3, 4, 99, -1])) + frame(0)
    if kind == "bad_utf8":
        bad = rng.choice([b"\xc3\x28", b"\xff\xfe", b"\xed\xa0\x80", b"a\x80"])
        payload = varint(767) + varint(len(bad)) + bad + struct.pack(">H", 25565) + varint(1)
        return frame(0, payload)
    if kind == "legacy":
        return b"\xfe\x01" + bytes(rng.randrange(256) for _ in range(rng.randrange(0, 40)))
    if kind == "random":
        return bytes(rng.randrange(256) for _ in range(rng.randrange(1, 200)))
    if kind == "zero_frame":
        return b"\x00" + base
    if kind in ("config_random", "play_random"):
        # a packet of a random ID with a random payload in configuration
        # (before the acknowledgement) or in play
        opening = config_opening(f"F{rng.randrange(10000)}")
        if kind == "config_random":
            opening = opening[:-len(cframe(pid("configuration", "toServer", "finish_configuration")))]
        out = opening
        for _ in range(rng.randrange(1, 4)):
            payload = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 60)))
            out += cframe(rng.randrange(0, 0x3C), payload)
        return out
    raise AssertionError(kind)


KINDS = ["truncate", "flip", "splice", "varint6", "over_cap", "no_uuid", "next_state", "bad_utf8", "legacy", "random",
         "zero_frame", "config_random", "play_random", "play_random"]


def run_case(port, data, half_open):
    """Sends `data`; returns once the server closed the connection or after
    a short wait (a valid-but-incomplete opening waits for more)."""
    assert len(data) <= MAX_CASE
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        s.settimeout(0.3)
        try:
            s.sendall(data)
            if not half_open:
                s.shutdown(socket.SHUT_WR)
            while s.recv(65536):
                pass
        except (socket.timeout, ConnectionResetError, BrokenPipeError):
            pass
    finally:
        s.close()


def login_to_compression(port):
    """A client after Set Compression and Login Success (threshold 256)."""
    c = mcclient.Client(port)
    c.handshake(2)
    c.send(pid("login", "toServer", "login_start"), string("Zipper") + mcclient.offline_uuid("Zipper"))
    while True:
        packet_id, payload = c.recv()
        if packet_id == pid("login", "toClient", "compress"):
            c.threshold, _ = mcclient.read_varint(payload)
        elif packet_id == pid("login", "toClient", "success"):
            return c


def disconnect_reason(c):
    packet_id, payload = c.recv()
    assert packet_id == pid("login", "toClient", "disconnect"), packet_id
    return mcclient.read_disconnect_json(payload)


class FuzzTest(unittest.TestCase):
    def test_malformed_input(self):
        t0 = time.time()
        rng = random.Random(61001)
        seqs = valid_sequences()
        with _build.Server("--login-timeout-ms", "2000") as s:
            with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
                done = 0
                while done < CASES:
                    jobs = []
                    for _ in range(BATCH):
                        kind = KINDS[rng.randrange(len(KINDS))]
                        data = make_case(rng, kind, seqs)
                        jobs.append(pool.submit(run_case, s.port, data, rng.random() < 0.2))
                    for j in jobs:
                        j.result()
                    done += BATCH
                    doc, echoed = mcclient.status(s.port)
                    self.assertTrue(echoed, f"status after {done} cases")
                    self.assertEqual(doc["version"]["protocol"], 767)
            # after Set Compression, instead of Login Acknowledged:
            # a data length below the threshold ...
            c = login_to_compression(s.port)
            body = varint(10) + zlib.compress(varint(3))
            c.raw(varint(len(body)) + body)
            self.assertEqual(disconnect_reason(c), "OutOfRange")
            c.close()
            # ... and a zlib bomb past its declared length
            c = login_to_compression(s.port)
            bomb = zlib.compress(varint(3) + b"\x00" * 100000, 9)
            body = varint(300) + bomb
            self.assertLessEqual(len(body), MAX_CASE)
            c.raw(varint(len(body)) + body)
            self.assertEqual(disconnect_reason(c), "LimitExceeded")
            c.close()
            n = _build.check_clean_exit(self, s.stop())
            self.assertEqual(n, CASES + CASES // BATCH + 2)
        self.assertLess(time.time() - t0, 15.0)

    def test_idle_connections_time_out(self):
        with _build.Server("--login-timeout-ms", "500") as s:
            socks = [socket.create_connection(("127.0.0.1", s.port), timeout=5) for _ in range(200)]
            t0 = time.time()
            for c in socks:
                c.settimeout(3)
                self.assertEqual(c.recv(16), b"")
                c.close()
            elapsed = time.time() - t0
            self.assertLess(elapsed, 3.0)
            doc, echoed = mcclient.status(s.port)
            self.assertTrue(echoed)
            n = _build.check_clean_exit(self, s.stop())
            self.assertEqual(n, 201)


if __name__ == "__main__":
    unittest.main()
