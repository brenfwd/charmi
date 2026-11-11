"""The Minecraft server's protocol layer, status and login, driven by the
independent client (tests/minecraft/mcclient.py) over loopback.

Each test starts the server (`--port 0`) under a timeout, with 5 s socket
timeouts, and ends it with `stop` or the end of stdin: exit 0, equal
connection counters, no leak line (the binary is built with --leak-check).
"""

import http.server
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _build  # noqa: E402
import mcclient  # noqa: E402
from mcclient import Disconnected  # noqa: E402


def setUpModule():
    mcclient.self_test()
    _build.binary()


class StatusTest(unittest.TestCase):
    def test_status_fields_and_pong(self):
        with _build.Server("--motd", "Hello é", "--max-players", "7") as s:
            doc, echoed = mcclient.status(s.port)
            self.assertTrue(echoed)
            self.assertEqual(doc["version"], {"name": "1.21.1", "protocol": 767})
            self.assertEqual(doc["players"], {"max": 7, "online": 0, "sample": []})
            self.assertEqual(doc["description"], {"text": "Hello é"})
            self.assertIs(doc["enforcesSecureChat"], False)
            _build.check_clean_exit(self, s.stop())

    def test_legacy_ping_closed_without_reply(self):
        with _build.Server() as s:
            c = socket.create_connection(("127.0.0.1", s.port), timeout=5)
            c.sendall(b"\xfe\x01\xfa")
            self.assertEqual(c.recv(4096), b"")
            c.close()
            doc, echoed = mcclient.status(s.port)
            self.assertTrue(echoed)
            _build.check_clean_exit(self, s.stop())

    def test_sample_lists_a_logged_in_player(self):
        # a player that stays in Login Success (does not acknowledge) is
        # online: the sample shows it
        with _build.Server() as s:
            c = mcclient.Client(s.port)
            c.handshake(2)
            c.send(mcclient.pid("login", "toServer", "login_start"), mcclient.string("Ada") + mcclient.offline_uuid("Ada"))
            seen = []
            while True:
                packet_id, payload = c.recv()
                seen.append(packet_id)
                if packet_id == mcclient.pid("login", "toClient", "compress"):
                    c.threshold, _ = mcclient.read_varint(payload)
                if packet_id == mcclient.pid("login", "toClient", "success"):
                    break
            doc, _ = mcclient.status(s.port)
            self.assertEqual(doc["players"]["online"], 1)
            self.assertEqual(len(doc["players"]["sample"]), 1)
            self.assertEqual(doc["players"]["sample"][0]["name"], "Ada")
            u = mcclient.offline_uuid("Ada").hex()
            self.assertEqual(doc["players"]["sample"][0]["id"], f"{u[:8]}-{u[8:12]}-{u[12:16]}-{u[16:20]}-{u[20:]}")
            c.close()
            for _ in range(200):  # the server notices the close on its own schedule: count polls, not seconds
                doc, _ = mcclient.status(s.port)
                if doc["players"]["online"] == 0:
                    break
            self.assertEqual(doc["players"]["online"], 0)
            _build.check_clean_exit(self, s.stop())


class OfflineLoginTest(unittest.TestCase):
    def check_login(self, threshold, expect_compression):
        with _build.Server("--compression-threshold", str(threshold)) as s:
            r = mcclient.login(s.port, "Notch")
            self.assertEqual(r.uuid.hex(), "b50ad385829d3141a2167e7d7539ba7f")
            self.assertEqual(r.name, "Notch")
            self.assertEqual(r.properties, [])
            self.assertIs(r.strict, True)
            self.assertEqual(r.compression, expect_compression)
            self.assertEqual(r.first_config, "feature_flags")
            _build.check_clean_exit(self, s.stop())

    def test_threshold_256(self):
        self.check_login(256, 256)

    def test_threshold_0_compresses_everything(self):
        self.check_login(0, 0)

    def test_compression_off(self):
        self.check_login(-1, None)

    def test_bad_names_and_transfer(self):
        with _build.Server() as s:
            with self.assertRaises(Disconnected):
                mcclient.login(s.port, "abcdefghijklmnopq")
            with self.assertRaises(Disconnected) as cm:
                mcclient.login(s.port, "a-b")
            self.assertEqual(cm.exception.reason, "Invalid username")
            c = mcclient.Client(s.port)
            c.handshake(3)
            packet_id, payload = c.recv()
            self.assertEqual(packet_id, mcclient.pid("login", "toClient", "disconnect"))
            self.assertEqual(mcclient.read_disconnect_json(payload), "Transfers are not accepted")
            self.assertTrue(c.closed())
            c.close()
            with self.assertRaises(Disconnected) as cm:
                mcclient.login(s.port, "Notch", protocol=766)
            self.assertIn("Outdated client", cm.exception.reason)
            # the server is still fine
            self.assertEqual(mcclient.login(s.port, "Ok_1").name, "Ok_1")
            _build.check_clean_exit(self, s.stop())


class FakeSession:
    """A session server: `join` (POST, the client's side) records a hash,
    `hasJoined` (GET, the server's side) answers 200 with a profile when it
    matches, else 204."""

    def __init__(self, hold=False, props=None):
        self.joined = {}
        self.queries = []
        self.asked = threading.Event()  # set by the first hasJoined query
        self.hold = hold  # `hasJoined` is not answered until close()
        self.release = threading.Event()
        if props is None:
            props = [{"name": "textures", "value": "dGV4dHVyZXM=", "signature": "c2ln"}]
        self.props = props
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(n))
                fake.joined[body["selectedProfile"]] = body["serverId"]
                self.send_response(204)
                self.end_headers()

            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(url.query)
                name = q.get("username", [""])[0]
                sid = q.get("serverId", [""])[0]
                fake.queries.append((url.path, name, sid))
                fake.asked.set()
                if fake.hold:
                    fake.release.wait(60)  # hang guard: close() sets it; the asker is long gone
                    return
                if url.path == "/session/minecraft/hasJoined" and fake.joined.get(name) == sid:
                    body = json.dumps({
                        "id": "069a79f444e94726a5befca90e38aaf5",
                        "name": name,
                        "properties": fake.props,
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(204)
                    self.end_headers()

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def join(self, name, hash_text):
        data = json.dumps({"accessToken": "x", "selectedProfile": name, "serverId": hash_text}).encode()
        import urllib.request
        req = urllib.request.Request(self.url + "/session/minecraft/join", data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()

    def close(self):
        self.release.set()
        self.httpd.shutdown()
        self.httpd.server_close()


@unittest.skipIf(shutil.which("curl") is None, "online mode runs `curl`, which is not on PATH")
class OnlineLoginTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeSession()

    def tearDown(self):
        self.fake.close()

    def test_online_login_forwards_the_profile(self):
        with _build.Server("--online", "--session-url", self.fake.url) as s:
            r = mcclient.login(s.port, "Notch", join=lambda h: self.fake.join("Notch", h))
            self.assertTrue(r.encrypted)
            self.assertEqual(r.uuid.hex(), "069a79f444e94726a5befca90e38aaf5")
            self.assertEqual(r.name, "Notch")
            self.assertEqual(r.properties, [("textures", "dGV4dHVyZXM=", "c2ln")])
            self.assertEqual(r.compression, 256)
            self.assertEqual(r.first_config, "feature_flags")
            path, name, sid = self.fake.queries[-1]
            self.assertEqual((path, name), ("/session/minecraft/hasJoined", "Notch"))
            self.assertEqual(sid, self.fake.joined["Notch"])
            _build.check_clean_exit(self, s.stop())

    def test_hash_mismatch_is_refused(self):
        with _build.Server("--online", "--session-url", self.fake.url) as s:
            with self.assertRaises(Disconnected) as cm:
                mcclient.login(s.port, "Notch", join=lambda h: self.fake.join("Notch", "wrong" + h))
            self.assertEqual(cm.exception.reason, "Failed to verify username!")
            _build.check_clean_exit(self, s.stop())

    def test_wrong_token_and_short_secret(self):
        with _build.Server("--online", "--session-url", self.fake.url) as s:
            with self.assertRaises(Disconnected) as cm:
                mcclient.login(s.port, "Notch", bad_token=True)
            self.assertEqual(cm.exception.reason, "Invalid verify token")
            with self.assertRaises(Disconnected) as cm:
                mcclient.login(s.port, "Notch", secret=os.urandom(15))
            self.assertEqual(cm.exception.reason, "Invalid shared secret")
            _build.check_clean_exit(self, s.stop())


@unittest.skipIf(shutil.which("curl") is None, "online mode runs `curl`, which is not on PATH")
class StopDuringSessionCheckTest(unittest.TestCase):
    def test_stop_kills_the_check(self):
        fake = FakeSession(hold=True)
        try:
            with _build.Server("--online", "--session-url", fake.url) as s:
                result = {}

                def client():
                    try:
                        mcclient.login(s.port, "Notch", join=lambda h: fake.join("Notch", h))
                        result["r"] = "logged in"
                    except Disconnected as e:
                        result["r"] = e.reason
                    except OSError as e:
                        result["r"] = repr(e)

                th = threading.Thread(target=client)
                th.start()
                self.assertTrue(fake.asked.wait(30), "the server never asked the session server")
                rc = s.stop()
                th.join(10)
                _build.check_clean_exit(self, rc)
                self.assertEqual(result.get("r"), "Server closed")
        finally:
            fake.close()


@unittest.skipIf(shutil.which("curl") is None, "online mode runs `curl`, which is not on PATH")
class SessionReplyTest(unittest.TestCase):
    def test_a_reply_bigger_than_a_pipe_buffer(self):
        # 6.1a review #2: the server read curl's output only after curl
        # exited, so a reply over the pipe's 64 KiB left curl blocked in
        # write() until the login timeout.  Three 30,000-byte properties.
        props = [{"name": f"p{i}", "value": chr(65 + i) * 30000, "signature": "s"} for i in range(3)]
        fake = FakeSession(props=props)
        try:
            with _build.Server("--online", "--session-url", fake.url) as s:
                r = mcclient.login(s.port, "Notch", join=lambda h: fake.join("Notch", h))
                self.assertEqual([(n, len(v)) for n, v, _ in r.properties], [("p0", 30000), ("p1", 30000),
                                                                             ("p2", 30000)])
                _build.check_clean_exit(self, s.stop())
        finally:
            fake.close()

    def test_login_timeout_during_the_check(self):
        # 6.1a review #2: the deadline passing mid-check gave "Server closed".
        fake = FakeSession(hold=True)
        try:
            with _build.Server("--online", "--session-url", fake.url, "--login-timeout-ms", "1000") as s:
                with self.assertRaises(Disconnected) as cm:
                    mcclient.login(s.port, "Notch", join=lambda h: fake.join("Notch", h))
                self.assertEqual(cm.exception.reason, "Took too long to log in")
                _build.check_clean_exit(self, s.stop())
        finally:
            fake.close()


class UsageTest(unittest.TestCase):
    def run_server(self, *args):
        return subprocess.run([_build.binary(), "--port", "0", *args], input="stop\n", capture_output=True,
                              text=True, timeout=20)

    def test_unknown_option_last(self):
        # 6.1a review #4: an unknown last option said "missing its value".
        for args in (["--bogus"], ["--bogus", "x"], ["--online", "--bogus"]):
            p = self.run_server(*args)
            self.assertEqual(p.returncode, 2, args)
            self.assertTrue(p.stderr.startswith("error: unknown option `--bogus`\n"), (args, p.stderr))
        p = self.run_server("--motd")
        self.assertEqual(p.returncode, 2)
        self.assertTrue(p.stderr.startswith("error: `--motd` needs a value (it is the last word)\n"), p.stderr)

    def test_long_motd(self):
        # 6.1a review #3: a MOTD making the status response too long was
        # accepted, and every status request was then closed unanswered.
        p = self.run_server("--motd", "x" * 1025)
        self.assertEqual(p.returncode, 2)
        self.assertTrue(p.stderr.startswith("error: `--motd` is longer than 1024 bytes\n"), p.stderr)
        with _build.Server("--motd", "\x01" * 1024) as s:
            st, ok = mcclient.status(s.port)
            self.assertTrue(ok)
            self.assertEqual(st["description"]["text"], "\x01" * 1024)
            _build.check_clean_exit(self, s.stop())


class FiberTest(unittest.TestCase):
    def test_a_slow_client_stalls_only_its_fiber(self):
        with _build.Server() as s:
            slow = socket.create_connection(("127.0.0.1", s.port), timeout=5)
            full = mcclient.varint(767) + mcclient.string("localhost") + struct.pack(">H", 25565) + mcclient.varint(1)
            frame = mcclient.varint(len(full) + 1) + mcclient.varint(0) + full
            slow.sendall(frame[:len(frame) // 2])
            for _ in range(20):  # each answers while the half-sent handshake still stalls its fiber
                _, echoed = mcclient.status(s.port)
                self.assertTrue(echoed)
            slow.close()
            _build.check_clean_exit(self, s.stop())


class ShutdownTest(unittest.TestCase):
    def test_stop_disconnects_everyone(self):
        with _build.Server() as s:
            idle = [socket.create_connection(("127.0.0.1", s.port), timeout=5) for _ in range(5)]
            mcclient.status(s.port)  # answered after the five connections: they are accepted
            n = _build.check_clean_exit(self, s.stop())
            self.assertEqual(n, 6)
            for c in idle:
                self.assertEqual(c.recv(10), b"")
                c.close()

    def test_end_of_input_stops(self):
        with _build.Server() as s:
            mcclient.status(s.port)
            r = mcclient.login(s.port, "Bob", ack=False)
            self.assertEqual(r.name, "Bob")
            n = _build.check_clean_exit(self, s.eof())
            self.assertEqual(n, 2)

    def test_console_commands(self):
        with _build.Server("--max-players", "3") as s:
            s.command("list")
            s.command("nope")
            rc, out, err = s.stop()
            self.assertIn("There are 0 of a max of 3 players online", out)
            self.assertIn("Unknown command", out)
            _build.check_clean_exit(self, (rc, out, err))


if __name__ == "__main__":
    unittest.main()
