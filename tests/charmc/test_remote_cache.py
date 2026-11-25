"""charmc's remote build cache (spec 8.7 "Remote cache")
 from the outside, with no network: a ``file://`` directory
in a temporary directory, or a stdlib HTTP server on 127.0.0.1 started and
stopped by the test.

* without ``CHARMI_REMOTE_CACHE`` nothing changes (no state file, nothing
  printed);
* a writer (``CHARMI_REMOTE_CACHE_WRITE=1``, what CI sets) uploads the
  local entries byte for byte to ``<URL>/<ns>/<key>``; a reader in another
  directory with its own empty cache gets them, and the same output;
* reading is the default, writing is not: a reader never changes the remote;
* an entry that does not match its key or content hash (flipped, truncated)
  is a warning and a miss, and the build still succeeds;
* a remote that is down is one warning per command and a local build;
* ``CHARMI_NO_REMOTE_CACHE=1`` and ``--no-cache`` bypass the remote;
* bad settings are refused before any compile, with a ``= help:`` line;
* the bearer token reaches the server as a header and nowhere else (not in
  messages, not in the cache);
* concurrent writers leave whole entries.

    uv run python -m unittest tests.charmc.test_remote_cache   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import http.server
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests.charmc.test_buildcache import EXPECTED, charmc, make_package  # noqa: E402

TIMEOUT = 300.0
REMOTE_ENV = ("CHARMI_REMOTE_CACHE", "CHARMI_REMOTE_CACHE_WRITE", "CHARMI_NO_REMOTE_CACHE",
              "CHARMI_REMOTE_CACHE_TOKEN", "CHARMI_REMOTE_CACHE_HEADERS", "CHARMI_NO_CACHE",
              "CHARMI_CACHE_MAX", "CHARMI_CACHE_ONLY")
MAGIC = b"charmc-cache\0"


def remote_entries(base: str) -> dict[str, bytes]:
    """``ns/key`` -> bytes of every entry below a file:// remote."""
    out: dict[str, bytes] = {}
    for ns in ("obj", "build", "check"):
        d = os.path.join(base, ns)
        if os.path.isdir(d):
            for f in os.listdir(d):
                with open(os.path.join(d, f), "rb") as fh:
                    out[f"{ns}/{f}"] = fh.read()
    return out


def local_entry(xdg: str, ns: str, key: str) -> bytes | None:
    p = os.path.join(xdg, "charmi", ns, key[:2], key + ".entry")
    if not os.path.exists(p):
        return None
    with open(p, "rb") as f:
        return f.read()


class Store(http.server.BaseHTTPRequestHandler):
    """A remote cache server: PUT stores, GET / HEAD return, by path; it
    records each request's method, path and Authorization header."""

    def log_message(self, *args) -> None:  # quiet
        pass

    def _auth(self) -> None:
        self.server.seen.append((self.command, self.path, self.headers.get("Authorization")))
        self.server.seen_headers.append((self.command, self.path, dict(self.headers)))

    def _overlap(self, kind: str) -> None:
        """Counts this request as in flight; while the server's ``gate[kind]``
        is not used up, holds it until a second one of the kind is in flight
        too (an event, capped at 30 s only so that a serial client fails the
        test instead of hanging it)."""
        s = self.server
        with s.lock:
            s.inflight[kind] += 1
            s.peak[kind] = max(s.peak[kind], s.inflight[kind])
            if s.inflight[kind] >= 2:
                s.met[kind].set()
            gated = s.gate[kind] > 0
            if gated:
                s.gate[kind] -= 1
        if gated:
            s.met[kind].wait(30)

    def _done(self, kind: str) -> None:
        with self.server.lock:
            self.server.inflight[kind] -= 1

    def do_GET(self) -> None:
        if self.path == "/_link_hook":
            s = self.server
            s.link_entered.set()
            s.obj_put_seen.wait(15)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        self._overlap("GET")
        try:
            self._get()
        finally:
            self._done("GET")

    def _get(self) -> None:
        self._auth()
        if self.server.oversize:
            self.send_response(200)
            self.send_header("Content-Length", str(256 * 1024 * 1024 + 1))
            self.end_headers()
            return
        if self.server.redirect_to:
            self.send_response(302)
            self.send_header("Location", self.server.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.server.fail:
            self.send_response(getattr(self.server, "fail_code", 500))
            self.end_headers()
            return
        body = self.server.blobs.get(self.path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        declared = len(body)
        if self.server.truncate_get:
            declared = len(body) + 10
        self.send_response(200)
        self.send_header("Content-Length", str(declared))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self) -> None:
        self._auth()
        body = self.server.blobs.get(self.path)
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()

    def do_PUT(self) -> None:
        self._overlap("PUT")
        try:
            self._put()
        finally:
            self._done("PUT")

    def _put(self) -> None:
        self._auth()
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n)
        s = self.server
        with s.lock:
            s.events.append(("start", self.path))
        try:
            self._store(body)
        finally:
            with s.lock:
                s.events.append(("end", self.path))

    def _store(self, body: bytes) -> None:
        s = self.server
        if s.overlap_link and "/obj/" in self.path:
            s.obj_put_seen.set()
            s.link_entered.wait(15)
            s.released.append(s.link_entered.is_set() and s.obj_put_seen.is_set())
        if self.server.fail_put and self.server.fail_put in self.path:
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.server.blobs[self.path] = body
        self.send_response(201)
        self.send_header("Content-Length", "0")
        self.end_headers()


class Server:
    def __init__(self) -> None:
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Store)
        self.httpd.blobs = {}
        self.httpd.seen = []
        self.httpd.seen_headers = []
        self.httpd.fail = False
        self.httpd.oversize = False
        self.httpd.redirect_to = ""
        self.httpd.truncate_get = False
        self.httpd.fail_put = ""
        self.httpd.overlap_link = False
        self.httpd.link_entered = threading.Event()
        self.httpd.obj_put_seen = threading.Event()
        self.httpd.released = []
        self.httpd.events = []
        self.httpd.lock = threading.Lock()
        self.httpd.inflight = {"GET": 0, "PUT": 0}
        self.httpd.peak = {"GET": 0, "PUT": 0}
        self.httpd.gate = {"GET": 0, "PUT": 0}
        self.httpd.met = {"GET": threading.Event(), "PUT": threading.Event()}
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/cache"

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class RemoteCase(unittest.TestCase):
    """Two "machines": checkouts A and B of the package in different
    directories, each with its own local cache, and one remote."""

    def setUp(self) -> None:
        if shutil.which("curl") is None:
            self.skipTest("curl is not installed")
        self.tmp = tempfile.mkdtemp(prefix="charmc-remote-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.remote = os.path.join(self.tmp, "remote")
        os.mkdir(self.remote)
        self.url = "file://" + self.remote
        self.a = make_package(os.path.join(self.tmp, "a"))
        self.b = make_package(os.path.join(self.tmp, "machine-b", "elsewhere"))
        self.xa = os.path.join(self.tmp, "xdg-a")
        self.xb = os.path.join(self.tmp, "xdg-b")
        os.mkdir(self.xa)
        os.mkdir(self.xb)

    def run_on(self, pkg: str, xdg: str, extra: dict[str, str] | None = None,
               args: list[str] | None = None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in REMOTE_ENV}
        env["XDG_CACHE_HOME"] = xdg
        env.update(extra or {})
        exe = os.path.join(pkg, "out", "app")
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        if os.path.exists(exe):
            os.remove(exe)
        argv = [charmc()] + (args if args is not None else ["build", "src/main.charmi", "-o", "out/app"])
        p = subprocess.run(argv, cwd=pkg, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=TIMEOUT)
        if p.returncode == 0 and args is None:
            r = subprocess.run([exe], capture_output=True, timeout=60)
            self.assertEqual(r.stdout.decode(), EXPECTED)
        return p

    def write_remote(self, extra: dict[str, str] | None = None) -> None:
        """Machine A builds with writes on: the remote gets its entries."""
        env = {"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_WRITE": "1"}
        env.update(extra or {})
        p = self.run_on(self.a, self.xa, env)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertEqual(p.stderr, b"")


class FileRemote(RemoteCase):
    def test_no_remote_changes_nothing(self) -> None:
        p = self.run_on(self.a, self.xa)
        self.assertEqual((p.returncode, p.stderr), (0, b""))
        self.assertFalse(os.path.exists(os.path.join(self.xa, "charmi", "remote-state")))
        self.assertEqual(remote_entries(self.remote), {})

    def test_writer_uploads_local_entries_byte_for_byte(self) -> None:
        self.write_remote()
        got = remote_entries(self.remote)
        self.assertTrue(any(k.startswith("obj/") for k in got), sorted(got))
        self.assertTrue(any(k.startswith("build/") for k in got), sorted(got))
        for name, data in got.items():
            ns, key = name.split("/")
            self.assertTrue(data.startswith(MAGIC), name)
            self.assertEqual(local_entry(self.xa, ns, key), data, name)
        # Only the entries every checkout shares: one `build` entry (the
        # checkout's own key stays local).
        self.assertEqual(len([k for k in got if k.startswith("build/")]), 1, sorted(got))
        self.assertFalse([f for f in os.listdir(os.path.join(self.remote, "obj")) if ".tmp-" in f])

    def test_other_checkout_reads_and_keeps_entries(self) -> None:
        self.write_remote()
        before = remote_entries(self.remote)
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stderr.decode())
        # B's local cache now holds the remote's entries a build needs (its
        # `build` entry hit, so no `check` entry), byte for byte, and B
        # (read-only: no write flag) did not change the remote.
        for name, data in before.items():
            if name.startswith("check/"):
                continue
            ns, key = name.split("/")
            self.assertEqual(local_entry(self.xb, ns, key), data, name)
        self.assertEqual(remote_entries(self.remote), before)

    def test_reader_never_writes(self) -> None:
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stderr.decode())
        self.assertEqual(remote_entries(self.remote), {})

    def plant(self, change) -> list[str]:
        """Machine A writes, then every remote entry is changed by
        ``change(bytes) -> bytes``; the entries' names."""
        self.write_remote()
        names = sorted(remote_entries(self.remote))
        for name in names:
            path = os.path.join(self.remote, name)
            with open(path, "rb") as f:
                data = f.read()
            with open(path, "wb") as f:
                f.write(change(data))
        return names

    def assertBadEntryWarning(self, names: list[str]) -> None:
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        err = p.stderr.decode()
        build = [n for n in names if n.startswith("build/")][0]
        self.assertIn(
            f"warning: remote cache {self.url}: entry {build} does not match its key or content hash; ignored\n"
            "  = help: the entry was altered or its writer is broken: delete it on the server (CI writes it again), "
            "or set CHARMI_NO_REMOTE_CACHE=1\n",
            err)
        self.assertEqual(err.count("warning:"), 1, err)
        # Nothing bad was kept locally.
        ns, key = build.split("/")
        with open(os.path.join(self.remote, build), "rb") as f:
            self.assertNotEqual(local_entry(self.xb, ns, key), f.read())

    def test_flipped_byte_is_a_warning_and_a_miss(self) -> None:
        self.assertBadEntryWarning(self.plant(lambda d: d[:-1] + bytes([d[-1] ^ 1])))

    def test_truncated_entry_is_a_warning_and_a_miss(self) -> None:
        self.assertBadEntryWarning(self.plant(lambda d: d[: len(d) // 2]))

    def test_entry_under_another_key_is_refused(self) -> None:
        self.write_remote()
        got = remote_entries(self.remote)
        objs = [k for k in got if k.startswith("obj/")]
        build = [k for k in got if k.startswith("build/")][0]
        # A valid entry renamed to another key (a lying remote): its header
        # names the other key.
        with open(os.path.join(self.remote, build), "wb") as f:
            f.write(got[objs[0]])
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertIn(f"warning: remote cache {self.url}: entry {build} does not match its key or content hash",
                      p.stderr.decode())

    def test_missing_remote_is_one_warning(self) -> None:
        gone = os.path.join(self.tmp, "no-such-dir")
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": "file://" + gone})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertEqual(
            p.stderr.decode(),
            f"warning: remote cache file://{gone} unavailable (no directory {gone}); continuing locally\n"
            "  = help: check the URL in CHARMI_REMOTE_CACHE, or set CHARMI_NO_REMOTE_CACHE=1 to build without it\n")

    def test_unreachable_remote_is_off_after_one_try(self) -> None:
        gone = os.path.join(self.tmp, "no-such-dir")
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": "file://" + gone})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        with open(os.path.join(self.xb, "charmi", "remote-state")) as f:
            pid, failures, hits, misses, down, up, nonce = f.read().split()
        # Off at the first failure: no further request was made (no miss).
        self.assertEqual((failures, hits, misses, down, up), ("2", "0", "0", "0", "0"))

    def test_programs_do_not_see_the_credentials(self) -> None:
        prog = os.path.join(self.tmp, "env.charmi")
        with open(prog, "w") as f:
            f.write('extern "c" {\n    fn getenv(name: *u8) ?*u8\n    fn puts(s: *u8) i32\n}\n\n'
                    'pub fn main() i32 {\n'
                    '    let t = unsafe { getenv("CHARMI_REMOTE_CACHE_TOKEN".ptr) }\n'
                    '    let o = unsafe { getenv("OTHER_VAR".ptr) }\n'
                    '    unsafe { puts(if t.is_some() { "token: yes".ptr } else { "token: no".ptr }) }\n'
                    '    unsafe { puts(if o.is_some() { "other: yes".ptr } else { "other: no".ptr }) }\n'
                    '    0\n}\n')
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_TOKEN": "s3cr3t",
                                          "OTHER_VAR": "1"}, ["run", prog])
        self.assertEqual((p.returncode, p.stdout.decode()), (0, "token: no\nother: yes\n"), p.stderr.decode())

    def test_tests_with_a_fuzz_seed_do_not_see_the_credentials(self) -> None:
        # --seed passes CHARMI_FUZZ_* to the test binary, which takes the other copy of the child environment.
        prog = os.path.join(self.tmp, "env_test.charmi")
        with open(prog, "w") as f:
            f.write('import std.testing\n\n'
                    'extern "c" {\n    fn getenv(name: *u8) ?*u8\n}\n\n'
                    'test "no credentials" {\n'
                    '    testing.expect(unsafe { getenv("CHARMI_REMOTE_CACHE_TOKEN".ptr) }.is_none())?\n'
                    '    testing.expect(unsafe { getenv("CHARMI_REMOTE_CACHE_HEADERS".ptr) }.is_none())?\n'
                    '    testing.expect(unsafe { getenv("OTHER_VAR".ptr) }.is_some())?\n'
                    '}\n')
        headers = os.path.join(self.tmp, "headers")
        with open(headers, "w") as f:
            f.write("X-Key: s3cr3t\n")
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_TOKEN": "s3cr3t",
                                          "CHARMI_REMOTE_CACHE_HEADERS": headers, "OTHER_VAR": "1"},
                        ["test", prog, "--seed", "1"])
        self.assertEqual(p.returncode, 0, p.stdout.decode() + p.stderr.decode())

    def test_no_remote_cache_and_no_cache_bypass_it(self) -> None:
        self.plant(lambda d: d[:-1] + bytes([d[-1] ^ 1]))
        for extra, args in (({"CHARMI_NO_REMOTE_CACHE": "1"}, None),
                            ({}, ["build", "src/main.charmi", "-o", "out/app", "--no-cache"]),
                            ({"CHARMI_NO_CACHE": "1"}, None)):
            env = {"CHARMI_REMOTE_CACHE": self.url}
            env.update(extra)
            p = self.run_on(self.b, self.xb, env, args)
            self.assertEqual((p.returncode, p.stderr.decode()), (0, ""), (extra, args))

    def test_cache_stats_shows_the_last_command(self) -> None:
        self.write_remote()
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual(p.returncode, 0)
        st = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url}, ["cache", "stats"])
        lines = [l for l in st.stdout.decode().splitlines() if l.startswith("remote: ")]
        self.assertEqual(len(lines), 1, st.stdout.decode())
        self.assertRegex(lines[0], r"^remote: file://\S+; last command: [1-9][0-9]* hits, [0-9]+ misses, "
                                   r"[0-9]+ \S+ down, 0 bytes up, 0 failures$")
        # Without a remote and no record: no line.
        st = self.run_on(self.a, os.path.join(self.tmp, "fresh-xdg"), {}, ["cache", "stats"])
        self.assertNotIn("remote:", st.stdout.decode())

    def test_the_journal_is_sent_and_removed(self) -> None:
        self.write_remote()
        pending = os.path.join(self.xa, "charmi", "remote-pending")
        self.assertEqual([f for f in os.listdir(pending)] if os.path.isdir(pending) else [], [])
        for key, data in remote_entries(self.remote).items():
            ns, name = key.split("/")
            self.assertEqual(local_entry(self.xa, ns, name.removesuffix(".entry")), data, key)
        st = self.run_on(self.a, self.xa, {"CHARMI_REMOTE_CACHE": self.url}, ["cache", "stats"])
        up = [l for l in st.stdout.decode().splitlines() if l.startswith("remote: ")]
        self.assertEqual(len(up), 1, st.stdout.decode())
        self.assertNotRegex(up[0], r" 0 bytes up,")

    @staticmethod
    def dead_pid() -> int:
        """The pid of a process that has exited and been reaped."""
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        return child.pid

    def test_a_dead_commands_journal_is_sent_by_the_next_writer(self) -> None:
        self.write_remote()
        ns, name = next(k.split("/") for k in remote_entries(self.remote) if k.startswith("obj/"))
        key = name.removesuffix(".entry")
        shutil.rmtree(os.path.join(self.remote, "obj"))
        pending = os.path.join(self.xa, "charmi", "remote-pending")
        os.makedirs(pending, exist_ok=True)
        local = os.path.join(self.xa, "charmi", ns, key[:2], key + ".entry")
        dead = os.path.join(pending, f"{self.dead_pid()}-1")
        live = os.path.join(pending, f"{os.getpid()}-1")
        for path in (dead, live):
            with open(path, "w") as f:
                f.write(f"{ns}\t{key}\t{local}\n")
        p = self.run_on(self.a, self.xa, {"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_WRITE": "1"})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertEqual(local_entry(self.xa, ns, key), remote_entries(self.remote).get(f"{ns}/{name}"))
        self.assertFalse(os.path.exists(dead), "a dead command's journal is consumed")
        self.assertTrue(os.path.exists(live), "a live command's journal is left alone")

    def test_a_dead_writers_tmp_file_is_swept_and_a_live_ones_kept(self) -> None:
        for ns in ("obj", "build"):
            os.makedirs(os.path.join(self.remote, ns))
        dead = os.path.join(self.remote, "obj", f"ab12.tmp-{self.dead_pid()}-1f")
        live = os.path.join(self.remote, "build", f"cd34.tmp-{os.getpid()}-1f")
        other = os.path.join(self.remote, "obj", "ef56.tmp-notapid")
        for path in (dead, live, other):
            with open(path, "w") as f:
                f.write("partial")
        self.write_remote()
        self.assertFalse(os.path.exists(dead))
        self.assertTrue(os.path.exists(live))
        self.assertTrue(os.path.exists(other))

    @staticmethod
    def writer_identity() -> str:
        """The identity charmc puts in the names of its journals and tmp files."""
        with open("/proc/sys/kernel/hostname") as f:
            host = f.read().split("\n")[0][:64]
        ident = "".join(c if c.isascii() and (c.isalnum() or c in ".-") else "_" for c in host) or "host"
        try:
            ident += "_" + "".join(c for c in os.readlink("/proc/self/ns/pid") if c.isdigit())
        except OSError:
            pass
        return ident

    @unittest.skipUnless(os.path.exists("/proc/sys/kernel/hostname"), "identity comes from /proc")
    def test_a_foreign_writers_files_are_left_alone_whatever_their_pid(self) -> None:
        for ns in ("obj", "build"):
            os.makedirs(os.path.join(self.remote, ns))
        dead = self.dead_pid()
        foreign = os.path.join(self.remote, "obj", f"ab12.tmp-otherhost_4026@{dead}-1f")
        ours = os.path.join(self.remote, "build", f"cd34.tmp-{self.writer_identity()}@{dead}-1f")
        for path in (foreign, ours):
            with open(path, "w") as f:
                f.write("partial")
        self.write_remote()
        self.assertTrue(os.path.exists(foreign), "another host's tmp file is not swept by pid")
        self.assertFalse(os.path.exists(ours), "a tmp file of this identity with a dead pid is swept")

    @unittest.skipUnless(os.path.exists("/proc/sys/kernel/hostname"), "identity comes from /proc")
    def test_a_foreign_writers_journal_is_not_adopted(self) -> None:
        self.write_remote()
        ns, name = next(k.split("/") for k in remote_entries(self.remote) if k.startswith("obj/"))
        key = name.removesuffix(".entry")
        shutil.rmtree(os.path.join(self.remote, "obj"))
        pending = os.path.join(self.xa, "charmi", "remote-pending")
        os.makedirs(pending, exist_ok=True)
        local = os.path.join(self.xa, "charmi", ns, key[:2], key + ".entry")
        foreign = os.path.join(pending, f"otherhost_4026@{self.dead_pid()}-1")
        ours = os.path.join(pending, f"{self.writer_identity()}@{self.dead_pid()}-2")
        for path in (foreign, ours):
            with open(path, "w") as f:
                f.write(f"{ns}\t{key}\t{local}\n")
        p = self.run_on(self.a, self.xa, {"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_WRITE": "1"})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertTrue(os.path.exists(foreign), "another host's journal is left for its owner")
        self.assertFalse(os.path.exists(ours), "a journal of this identity with a dead pid is adopted")

    def test_without_write_nothing_is_queued(self) -> None:
        p = self.run_on(self.a, self.xa, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertFalse(os.path.exists(os.path.join(self.xa, "charmi", "remote-pending")))
        self.assertEqual(remote_entries(self.remote), {})

    def test_concurrent_writers_leave_whole_entries(self) -> None:
        c = make_package(os.path.join(self.tmp, "c"))
        xc = os.path.join(self.tmp, "xdg-c")
        os.mkdir(xc)
        env = {k: v for k, v in os.environ.items() if k not in REMOTE_ENV}
        env.update({"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_WRITE": "1"})
        procs = []
        for pkg, xdg in ((self.a, self.xa), (c, xc)):
            e = dict(env, XDG_CACHE_HOME=xdg)
            os.makedirs(os.path.join(pkg, "out"), exist_ok=True)
            procs.append(subprocess.Popen([charmc(), "build", "src/main.charmi", "-o", "out/app"], cwd=pkg,
                                          env=e, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE))
        for p in procs:
            _out, err = p.communicate(timeout=TIMEOUT)
            self.assertEqual((p.returncode, err), (0, b""))
        for name, data in remote_entries(self.remote).items():
            self.assertTrue(data.startswith(MAGIC), name)
            ns, key = name.split("/")
            # The last writer's whole entry (a `build` entry's input log
            # differs between checkouts; either is valid for the key).
            self.assertIn(data, (local_entry(self.xa, ns, key), local_entry(xc, ns, key)), name)
        for ns in ("obj", "build"):
            self.assertFalse([f for f in os.listdir(os.path.join(self.remote, ns)) if ".tmp-" in f])

    def test_verbose_names_the_downloaded_entries(self) -> None:
        self.write_remote()
        build = ["build", "src/main.charmi", "-o", "out/app", "-v"]
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url}, build)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertRegex(p.stderr.decode(), r"(?m)^ +Downloaded [1-9][0-9]* cache entr(y|ies) \([0-9]+ \S+\)$")
        # A local hit downloads nothing: no line.
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url}, build)
        self.assertNotIn("Downloaded", p.stderr.decode())
        # Without -v the status is not shown (stderr is a pipe).
        shutil.rmtree(self.xb)
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual((p.returncode, p.stderr), (0, b""))

    def test_state_names_the_command_by_a_nonce(self) -> None:
        self.write_remote()
        with open(os.path.join(self.xa, "charmi", "remote-state")) as f:
            words = f.read().split()
        self.assertEqual(len(words), 7, words)
        self.assertTrue(all(w.isdigit() for w in words), words)
        self.assertGreater(int(words[6]), 0)

    def verify(self, xdg: str, extra: list[str] | None = None, pkg: str | None = None,
               env: dict[str, str] | None = None):
        return self.run_on(pkg or self.b, xdg, env or {}, ["cache", "verify"] + (extra or []))

    def read_through_b(self) -> None:
        self.write_remote()
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stderr.decode())

    def test_verify_without_a_record(self) -> None:
        p = self.verify(self.xb)
        self.assertEqual(p.returncode, 0)
        self.assertIn("nothing to verify", p.stdout.decode())
        self.assertFalse(os.path.exists(os.path.join(self.xb, "charmi", "remote-hits")))

    def test_no_remote_records_no_hits(self) -> None:
        self.run_on(self.b, self.xb)
        self.assertFalse(os.path.exists(os.path.join(self.xb, "charmi", "remote-hits")))

    def test_verify_accepts_honest_entries(self) -> None:
        self.read_through_b()
        p = self.verify(self.xb, ["--all"])
        self.assertEqual(p.returncode, 0, p.stdout.decode() + p.stderr.decode())
        self.assertRegex(p.stdout.decode(), r"verified [1-9][0-9]* entries of 1 commands: [1-9][0-9]* identical, 0 different")
        # The rebuild left nothing behind and did not touch the executable's path.
        self.assertEqual([d for d in os.listdir(os.path.join(self.xb, "charmi")) if d.startswith("verify-")], [])
        self.assertFalse(os.path.exists(os.path.join(self.b, "out", "app")))

    def test_verify_samples(self) -> None:
        self.read_through_b()
        p = self.verify(self.xb, ["--sample", "1"])
        self.assertEqual(p.returncode, 0, p.stdout.decode() + p.stderr.decode())
        self.assertIn("of 1 commands", p.stdout.decode())

    def plant_in_remote(self) -> None:
        """Replaces one object on the remote by another with a valid hash."""
        import hashlib
        planted = ""
        for name in sorted(remote_entries(self.remote)):
            if not name.startswith("obj/"):
                continue
            path = os.path.join(self.remote, name)
            with open(path, "rb") as f:
                data = f.read()
            head = b"\0".join(data.split(b"\0", 4)[:4]) + b"\0"
            payload = data.split(b"\0", 4)[4][65:]
            # One letter of a message string the object holds: the object still links.
            at = payload.find(b"cannot start the main thread")
            self.assertGreaterEqual(at, 0)
            payload = payload[:at] + b"k" + payload[at + 1:]
            with open(path, "wb") as f:
                f.write(head + hashlib.sha256(payload).hexdigest().encode() + b"\0" + payload)
            planted = name
        self.assertTrue(planted)

    def test_verify_catches_a_planted_entry(self) -> None:
        """A writer with a valid hash but another object: what the key check cannot see."""
        self.write_remote()
        self.plant_in_remote()
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url}, ["build", "src/main.charmi", "-o", "out/app"])
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        v = self.verify(self.xb, ["--all"])
        self.assertEqual(v.returncode, 1, v.stdout.decode() + v.stderr.decode())
        self.assertRegex(v.stderr.decode(), r"MISMATCH obj/[0-9a-f]{64}: the entry from the remote has sha256 [0-9a-f]{64}, "
                                            r"a local rebuild made [0-9a-f]{64}\n")
        self.assertIn("  = help: delete the entries named above on the remote", v.stderr.decode())

    def evict_local(self, xdg: str) -> None:
        for ns in ("obj", "build"):
            shutil.rmtree(os.path.join(xdg, "charmi", ns), ignore_errors=True)

    def test_verify_checks_an_evicted_hit_against_the_remote(self) -> None:
        self.read_through_b()
        self.evict_local(self.xb)
        remote = {"CHARMI_REMOTE_CACHE": self.url}
        v = self.verify(self.xb, ["--all"], env=remote)
        self.assertEqual(v.returncode, 0, v.stdout.decode() + v.stderr.decode())
        self.assertRegex(v.stdout.decode(), r"verified [1-9][0-9]* entries of 1 commands: [1-9][0-9]* identical, 0 different")
        # Verify's own reads are not hits: the log did not grow.
        log = os.path.join(self.xb, "charmi", "remote-hits")
        with open(log) as f:
            before = f.read()
        self.verify(self.xb, ["--all"], env=remote)
        with open(log) as f:
            self.assertEqual(f.read(), before)
        # Without the remote's URL the evicted entries are only "not checked".
        v = self.verify(self.xb, ["--all"])
        self.assertRegex(v.stdout.decode(), r"verified 0 entries of 1 commands: 0 identical, 0 different, [1-9]")

    def test_verify_catches_a_planted_entry_that_was_evicted(self) -> None:
        self.read_through_b()
        self.plant_in_remote()
        self.evict_local(self.xb)
        v = self.verify(self.xb, ["--all"], env={"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual(v.returncode, 1, v.stdout.decode() + v.stderr.decode())
        self.assertRegex(v.stderr.decode(), r"MISMATCH obj/[0-9a-f]{64}")

    def test_verify_rebuilds_run_and_test_commands_without_running_them(self) -> None:
        self.write_remote()
        for command, extra in (("run", ["--", "program-argument"]), ("test", [])):
            shutil.rmtree(self.xb, ignore_errors=True)
            os.mkdir(self.xb)
            p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url}, [command, "src/main.charmi"] + extra)
            self.assertEqual(p.returncode, 0, p.stderr.decode())
            with open(os.path.join(self.xb, "charmi", "remote-hits")) as f:
                first = f.readline().rstrip("\n").split("\t")
            # The program's own arguments (after `--`) are not recorded.
            self.assertEqual(first, ["cmd", self.b, command, "src/main.charmi"], first)
            v = self.verify(self.xb, ["--all"])
            self.assertEqual(v.returncode, 0, command + v.stdout.decode() + v.stderr.decode())
            self.assertIn("of 1 commands", v.stdout.decode())
            self.assertNotIn("could not be rebuilt", v.stdout.decode())

    def test_verify_arguments(self) -> None:
        p = self.verify(self.xb, ["--bogus"])
        self.assertEqual(p.returncode, 2)
        self.assertIn("error: `cache verify` takes `--sample N` or `--all`", p.stderr.decode())


class Settings(RemoteCase):
    """`[cache] remote` in charmi.toml and the flags."""

    def set_manifest(self, pkg: str, table: str) -> None:
        path = os.path.join(pkg, "charmi.toml")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n[cache]\n" + table)

    def test_manifest_remote_and_flags(self) -> None:
        # CI: the URL from charmi.toml, writes from the flag.
        self.set_manifest(self.a, f'remote = "{self.url}"\n')
        p = self.run_on(self.a, self.xa, {}, ["build", "src/main.charmi", "-o", "out/app", "--remote-cache-write"])
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stderr.decode())
        got = remote_entries(self.remote)
        self.assertTrue(any(k.startswith("build/") for k in got), sorted(got))
        # A laptop: the same charmi.toml, nothing else; it reads.
        self.set_manifest(self.b, f'remote = "{self.url}"\n')
        p = self.run_on(self.b, self.xb)
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stderr.decode())
        for name, data in got.items():
            ns, key = name.split("/")
            # The manifest holds the remote's path, which under a TMPDIR below $HOME pins the build entry to
            # this checkout's anchors: B misses it and stores its own.  Objects carry no paths.
            if ns == "obj":
                self.assertEqual(local_entry(self.xb, ns, key), data, name)
        self.assertEqual(remote_entries(self.remote), got)

    def test_environment_wins_and_no_remote_cache_flag(self) -> None:
        self.set_manifest(self.b, 'remote = "file:///no/such/charmi/remote"\n')
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stderr.decode())
        shutil.rmtree(os.path.join(self.xb, "charmi", "build"), True)
        p = self.run_on(self.b, self.xb, {}, ["build", "src/main.charmi", "-o", "out/app", "--no-remote-cache"])
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stderr.decode())

    def test_credential_in_the_manifest_is_k0001(self) -> None:
        self.set_manifest(self.b, 'remote = "https://cache.example.com/c"\ntoken = "s3cr3t"\n')
        p = self.run_on(self.b, self.xb)
        err = p.stderr.decode()
        self.assertEqual(p.returncode, 1, err)
        self.assertIn("error[K0001]: `cache.token` in `charmi.toml` would put a credential in charmi.toml, which is "
                      "committed", err)
        self.assertIn("= help: set CHARMI_REMOTE_CACHE_TOKEN (a bearer token) or CHARMI_REMOTE_CACHE_HEADERS (a "
                      "header file) in the environment: a CI secret, or your shell profile", err)
        self.assertNotIn("s3cr3t", err.replace('token = "s3cr3t"', ""))

    def test_plain_http_in_the_manifest_is_k0001(self) -> None:
        self.set_manifest(self.b, 'remote = "http://cache.example.com/c"\n')
        p = self.run_on(self.b, self.xb)
        err = p.stderr.decode()
        self.assertEqual(p.returncode, 1, err)
        self.assertIn("error[K0001]: `cache.remote` in `charmi.toml` uses plain http to `cache.example.com`, which is "
                      "not this machine", err)
        self.assertIn("= help: use https://cache.example.com/c", err)

    def test_variants_read_the_manifest_remote(self) -> None:
        self.write_remote()
        self.set_manifest(self.b, f'remote = "{self.url}"\n')
        out = os.path.join(self.b, "vout")
        p = self.run_on(self.b, self.xb, {}, ["build", "src/main.charmi", "--variants", "-O0;-O2", "-o", out])
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        st = self.run_on(self.b, self.xb, {}, ["cache", "stats"])
        self.assertRegex(st.stdout.decode(), r"remote: [^\n]*last command: [1-9][0-9]* hits")


class Refusals(RemoteCase):
    def refused(self, extra: dict[str, str]) -> str:
        p = self.run_on(self.b, self.xb, extra)
        self.assertEqual(p.returncode, 2, p.stderr.decode())
        self.assertFalse(os.path.exists(os.path.join(self.b, "out", "app")))
        return p.stderr.decode()

    def test_plain_http_to_a_public_host(self) -> None:
        self.assertEqual(
            self.refused({"CHARMI_REMOTE_CACHE": "http://cache.example.com/charmi"}),
            "error: CHARMI_REMOTE_CACHE=`http://cache.example.com/charmi` uses plain http to `cache.example.com`, "
            "which is not this machine\n"
            "  = help: use https://cache.example.com/charmi\n")

    def test_write_without_a_remote(self) -> None:
        want = ("error: writing to the remote cache (--remote-cache-write, CHARMI_REMOTE_CACHE_WRITE=1) needs a "
                "remote cache\n"
                "  = help: set `[cache] remote = \"https://...\"` in the workspace's charmi.toml or "
                "CHARMI_REMOTE_CACHE=URL\n")
        self.assertEqual(self.refused({"CHARMI_REMOTE_CACHE_WRITE": "1"}), want)
        p = self.run_on(self.b, self.xb, {}, ["build", "src/main.charmi", "-o", "out/app", "--remote-cache-write"])
        self.assertEqual((p.returncode, p.stderr.decode()), (2, want))

    def test_password_after_a_slash_is_not_echoed(self) -> None:
        err = self.refused({"CHARMI_REMOTE_CACHE": "https://ci:pa/ss@cache.example.com/c"})
        self.assertNotIn("pa/ss", err)
        self.assertIn("holds a user name or password", err)

    def test_password_in_the_url_is_not_echoed(self) -> None:
        err = self.refused({"CHARMI_REMOTE_CACHE": "https://ci:hunter2@cache.example.com/c"})
        self.assertEqual(
            err,
            "error: CHARMI_REMOTE_CACHE=`https://cache.example.com/c` holds a user name or password\n"
            "  = help: give the credential in CHARMI_REMOTE_CACHE_TOKEN (a bearer token) or in a header file "
            "named by CHARMI_REMOTE_CACHE_HEADERS\n")
        self.assertNotIn("hunter2", err)

    def test_not_a_url(self) -> None:
        self.assertEqual(
            self.refused({"CHARMI_REMOTE_CACHE": "s3://bucket/c"}),
            "error: CHARMI_REMOTE_CACHE=`s3://bucket/c` is not a remote cache URL\n"
            "  = help: give https://HOST/PATH, file:///DIRECTORY, or http://localhost:PORT/PATH\n")

    def test_relative_file_url(self) -> None:
        self.assertEqual(
            self.refused({"CHARMI_REMOTE_CACHE": "file://cache"}),
            "error: CHARMI_REMOTE_CACHE=`file://cache` is not an absolute file:// path\n"
            "  = help: write file:///DIRECTORY (three slashes: an absolute path)\n")

    def test_query_is_refused_without_echoing_it(self) -> None:
        err = self.refused({"CHARMI_REMOTE_CACHE": "https://b.example.com/c?X-Sig=secret"})
        self.assertNotIn("secret", err)
        self.assertTrue(err.startswith("error: CHARMI_REMOTE_CACHE=`https://b.example.com/c` has a query"), err)

    def test_write_must_be_1(self) -> None:
        self.assertEqual(
            self.refused({"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_WRITE": "false"}),
            "error: CHARMI_REMOTE_CACHE_WRITE=`false` is not `1` or `0`\n"
            "  = help: set CHARMI_REMOTE_CACHE_WRITE=1 to turn it on, or leave it unset\n")
        self.assertIn("error: CHARMI_NO_REMOTE_CACHE=`yes` is not `1` or `0`",
                      self.refused({"CHARMI_REMOTE_CACHE": self.url, "CHARMI_NO_REMOTE_CACHE": "yes"}))

    def test_missing_header_file(self) -> None:
        gone = os.path.join(self.tmp, "no-headers")
        self.assertEqual(
            self.refused({"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_HEADERS": gone}),
            f"error: CHARMI_REMOTE_CACHE_HEADERS=`{gone}` names no readable file\n"
            "  = help: name a file of `Header: value` lines, one per line, or unset CHARMI_REMOTE_CACHE_HEADERS\n")

    def test_private_looking_names_are_not_private(self) -> None:
        for host in ("10.1.evil.com", "192.168.evil.com", "127.0.0.1.evil.com", "localhost.evil.com",
                     "10.0.0.5", "192.168.1.2", "127.0.0.256"):
            err = self.refused({"CHARMI_REMOTE_CACHE": f"http://{host}/c"})
            self.assertIn("which is not this machine\n", err)

    def test_long_value_is_not_echoed_whole(self) -> None:
        err = self.refused({"CHARMI_REMOTE_CACHE": "ghp_" + "x" * 60})
        self.assertIn("`ghp_xxxx...` is not a remote cache URL", err)

    def test_no_remote_cache_wins_over_a_bad_setting(self) -> None:
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": "s3://x", "CHARMI_NO_REMOTE_CACHE": "1"})
        self.assertEqual((p.returncode, p.stderr.decode()), (0, ""))


class HttpRemote(RemoteCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = Server()
        self.addCleanup(self.server.stop)
        self.url = self.server.url

    def test_write_then_read_with_a_token(self) -> None:
        self.write_remote({"CHARMI_REMOTE_CACHE_TOKEN": "s3cr3t-token"})
        blobs = dict(self.server.httpd.blobs)
        self.assertTrue(any(k.startswith("/cache/obj/") for k in blobs), sorted(blobs))
        self.assertTrue(any(k.startswith("/cache/build/") for k in blobs), sorted(blobs))
        self.assertTrue(all(auth == "Bearer s3cr3t-token" for _m, _p, auth in self.server.httpd.seen))
        self.server.httpd.seen.clear()
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stderr.decode())
        self.assertFalse([m for m, _p, _a in self.server.httpd.seen if m == "PUT"])
        for path, data in blobs.items():
            ns, key = path.split("/")[-2:]
            if ns == "check":
                continue
            self.assertEqual(local_entry(self.xb, ns, key), data, path)
        # The token is nowhere in either cache.
        for xdg in (self.xa, self.xb):
            for dirpath, _d, files in os.walk(xdg):
                for f in files:
                    with open(os.path.join(dirpath, f), "rb") as fh:
                        self.assertNotIn(b"s3cr3t-token", fh.read(), f)

    def test_a_writer_that_hits_uploads_nothing(self) -> None:
        self.write_remote()
        self.server.httpd.seen.clear()
        shutil.rmtree(os.path.join(self.xa, "charmi"))
        self.write_remote()
        self.assertEqual([m for m, _p, _a in self.server.httpd.seen if m != "GET"], [])

    def test_a_writer_uploads_only_what_it_compiled(self) -> None:
        self.write_remote()
        # The `build` entry gone from the remote: the compile runs, its
        # objects come from the remote, only the `build` entry is uploaded.
        for k in [k for k in self.server.httpd.blobs if "/build/" in k]:
            del self.server.httpd.blobs[k]
        self.server.httpd.seen.clear()
        shutil.rmtree(os.path.join(self.xa, "charmi"))
        self.write_remote()
        puts = [p for m, p, _a in self.server.httpd.seen if m == "PUT"]
        self.assertFalse([p for p in puts if "/obj/" in p], puts)
        self.assertTrue([p for p in puts if "/build/" in p], puts)

    def test_uploads_run_side_by_side(self) -> None:
        # The first two PUTs are held until both are in flight at once: a
        # client that sends them one after another never gets there.
        self.server.httpd.gate["PUT"] = 2
        self.write_remote()
        self.assertGreaterEqual(self.server.httpd.peak["PUT"], 2)
        blobs = self.server.httpd.blobs
        self.assertTrue(any("/obj/" in k for k in blobs) and any("/build/" in k for k in blobs), sorted(blobs))

    def test_objects_upload_while_it_links(self) -> None:
        # The `obj` (and `check`) entries are sent while the link
        # runs.  The linker wrapper calls `/_link_hook` (blocked until an
        # `/obj/` PUT arrives) and the server holds `/obj/` PUT until
        # `/_link_hook` has arrived: neither can finish unless they run at
        # the same time.  The `build` entry (stored after the link) is a
        # later batch.
        real = shutil.which("clang") or shutil.which("cc") or "cc"
        port = self.server.httpd.server_address[1]
        wrapper = os.path.join(self.tmp, "clang-linkcc.py")  # static links need a clang-named driver
        with open(wrapper, "w", encoding="utf-8") as f:
            f.write(
                f"#!{sys.executable}\n"
                "import os, sys, urllib.request\n"
                "if any(a.endswith('out/app') for a in sys.argv[1:]):\n"
                f"    urllib.request.urlopen('http://127.0.0.1:{port}/_link_hook', timeout=15).read()\n"
                f"os.execv({real!r}, [{real!r}] + sys.argv[1:])\n"
            )
        os.chmod(wrapper, 0o755)
        self.server.httpd.overlap_link = True
        self.write_remote({"CC": wrapper, "CHARMI_LINKER": "cc"})  # the default link is in process: no $CC
        self.assertTrue(self.server.httpd.released, self.server.httpd.events)
        self.assertTrue(all(self.server.httpd.released), self.server.httpd.released)
        ev = self.server.httpd.events
        last_obj_end = max(i for i, (k, p) in enumerate(ev) if k == "end" and "/obj/" in p)
        first_build = min(i for i, (k, p) in enumerate(ev) if k == "start" and "/build/" in p)
        self.assertLess(last_obj_end, first_build, ev)

    def test_a_cold_build_asks_for_both_build_keys_side_by_side(self) -> None:
        # The build entry's two keys (the shared one and the one with the
        # command's spelling) are asked together: the first two GETs are
        # held until both are in flight.
        self.server.httpd.gate["GET"] = 2
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stderr.decode())
        self.assertGreaterEqual(self.server.httpd.peak["GET"], 2)
        builds = [p for m, p, _a in self.server.httpd.seen if m == "GET" and "/build/" in p]
        self.assertEqual(len(builds), 2, builds)

    def test_a_prefetched_hit_is_kept_and_verified(self) -> None:
        self.write_remote()
        # Both entries are there, so a reader's two requests are one hit and
        # one miss, and the build entry is a local hit afterwards.
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stderr.decode())
        for path, data in self.server.httpd.blobs.items():
            ns, key = path.split("/")[-2:]
            if ns == "build":
                self.assertEqual(local_entry(self.xb, ns, key), data, path)
        # A flipped byte in a prefetched entry is the one warning of a bad entry.
        for path in [k for k in self.server.httpd.blobs if "/build/" in k]:
            b = bytearray(self.server.httpd.blobs[path])
            b[-1] ^= 1
            self.server.httpd.blobs[path] = bytes(b)
        shutil.rmtree(os.path.join(self.xb, "charmi"))
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertEqual(p.stderr.decode().count("does not match its key or content hash"), 1,
                         p.stderr.decode())

    def test_one_failed_upload_of_a_batch_is_one_warning(self) -> None:
        self.server.httpd.fail_put = "/obj/"
        env = {"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_WRITE": "1"}
        p = self.run_on(self.a, self.xa, env)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertEqual(
            p.stderr.decode(),
            f"warning: remote cache {self.url} unavailable (HTTP 500 on upload); continuing locally\n"
            "  = help: check the URL in CHARMI_REMOTE_CACHE, or set CHARMI_NO_REMOTE_CACHE=1 to build without it\n")
        blobs = self.server.httpd.blobs
        self.assertTrue(any("/build/" in k for k in blobs), sorted(blobs))
        self.assertFalse(any("/obj/" in k for k in blobs), sorted(blobs))

    def test_server_error_is_one_warning_then_off(self) -> None:
        self.write_remote()
        self.server.httpd.fail = True
        self.server.httpd.seen.clear()
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertEqual(
            p.stderr.decode(),
            f"warning: remote cache {self.url} unavailable (HTTP 500); continuing locally\n"
            "  = help: check the URL in CHARMI_REMOTE_CACHE, or set CHARMI_NO_REMOTE_CACHE=1 to build without it\n")
        self.assertLessEqual(len(self.server.httpd.seen), 2)

    def test_rejected_token_names_the_token(self) -> None:
        self.server.httpd.fail = True
        self.server.httpd.fail_code = 403
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_TOKEN": "t"})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertEqual(
            p.stderr.decode(),
            f"warning: remote cache {self.url} unavailable (HTTP 403); continuing locally\n"
            "  = help: the server refused the credential: check CHARMI_REMOTE_CACHE_TOKEN (or the "
            "CHARMI_REMOTE_CACHE_HEADERS file); a reader needs no write permission\n")

    def test_refused_connection_is_one_warning(self) -> None:
        self.server.stop()
        self.addCleanup(lambda: None)
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertEqual(
            p.stderr.decode(),
            f"warning: remote cache {self.url} unavailable (could not connect); continuing locally\n"
            "  = help: check the URL in CHARMI_REMOTE_CACHE, or set CHARMI_NO_REMOTE_CACHE=1 to build without it\n")

    def test_headers_file_sends_custom_headers_and_is_hidden_from_programs(self) -> None:
        hf = os.path.join(self.tmp, "headers.txt")
        with open(hf, "w", encoding="utf-8") as f:
            f.write("X-Cache-Role: ci-writer\nX-Custom-Key: topsecret\n")
        self.write_remote({"CHARMI_REMOTE_CACHE_HEADERS": hf})
        puts = [(m, hdrs) for m, _p, hdrs in self.server.httpd.seen_headers if m == "PUT"]
        self.assertTrue(puts)
        for _m, hdrs in puts:
            low = {k.lower(): v for k, v in hdrs.items()}
            self.assertEqual(low.get("x-cache-role"), "ci-writer")
            self.assertEqual(low.get("x-custom-key"), "topsecret")
        self.server.httpd.seen_headers.clear()
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_HEADERS": hf})
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stderr.decode())
        gets = [(m, hdrs) for m, _p, hdrs in self.server.httpd.seen_headers if m == "GET"]
        self.assertTrue(gets)
        for _m, hdrs in gets:
            low = {k.lower(): v for k, v in hdrs.items()}
            self.assertEqual(low.get("x-custom-key"), "topsecret")
        prog = os.path.join(self.tmp, "hdr_env.charmi")
        with open(prog, "w", encoding="utf-8") as f:
            f.write('extern "c" {\n    fn getenv(name: *u8) ?*u8\n    fn puts(s: *u8) i32\n}\n\n'
                    'pub fn main() i32 {\n'
                    '    let h = unsafe { getenv("CHARMI_REMOTE_CACHE_HEADERS".ptr) }\n'
                    '    unsafe { puts(if h.is_some() { "hdrs: yes".ptr } else { "hdrs: no".ptr }) }\n'
                    '    0\n}\n')
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_HEADERS": hf},
                        ["run", prog])
        self.assertEqual((p.returncode, p.stdout.decode()), (0, "hdrs: no\n"), p.stderr.decode())

    def test_oversize_content_length_is_refused_without_downloading(self) -> None:
        self.server.httpd.oversize = True
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertEqual(
            p.stderr.decode(),
            f"warning: remote cache {self.url} unavailable (an entry is larger than the 256 MiB cap); "
            "continuing locally\n"
            "  = help: check the URL in CHARMI_REMOTE_CACHE, or set CHARMI_NO_REMOTE_CACHE=1 to build without it\n")

    def test_redirect_is_not_followed(self) -> None:
        target = Server()
        self.addCleanup(target.stop)
        self.server.httpd.redirect_to = target.url + "/elsewhere"
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url, "CHARMI_REMOTE_CACHE_TOKEN": "s3cr3t"})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertEqual(
            p.stderr.decode(),
            f"warning: remote cache {self.url} unavailable (HTTP 302 (a redirect: redirects are not followed)); "
            "continuing locally\n"
            "  = help: check the URL in CHARMI_REMOTE_CACHE, or set CHARMI_NO_REMOTE_CACHE=1 to build without it\n")
        self.assertEqual(target.httpd.seen, [])

    def test_http_truncated_body_is_warning_and_miss(self) -> None:
        self.write_remote()
        self.server.httpd.truncate_get = True
        p = self.run_on(self.b, self.xb, {"CHARMI_REMOTE_CACHE": self.url})
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertIn(f"warning: remote cache {self.url} unavailable (", p.stderr.decode())
        self.assertEqual(p.stderr.decode().count("warning:"), 1, p.stderr.decode())


if __name__ == "__main__":
    unittest.main()
