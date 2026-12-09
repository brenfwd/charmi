"""Remote fetched build inputs, ``[[build.fetch]]``: downloaded once into
``$XDG_CACHE_HOME/charmi/fetch/<sha256>``, verified by SHA-256, read via ``@embed_file(fetch = "name")``
and ``input.fetched("name")``, and served offline with ``--offline``.  Uses a local ``std.http`` test
server (no network access).

    uv run python -m unittest tests.charmc.test_fetch   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_charmi_cmd import CharmiTest, TIMEOUT  # noqa: E402

HTTP_SERVER_SRC = """import std.collections.List
import std.fiber.Scheduler
import std.http
import std.http.Options
import std.io.IoError
import std.mem
import std.os.signal.Signal
import std.sync.Atomic
import std.sync.Channel
import std.sync.Ordering

const STACK: usize = 262144

const State = struct {
    env: &Env,
    dir: []u8,
    hits_dir: []u8,
    seq: Atomic(usize),
}

fn push_dec(out: &mut List(u8), n_in: usize) !void {
    var n = n_in
    if n == 0 {
        out.push(48)?
        return Ok()
    }
    var rev: [32]u8 = [0u8] ** 32
    var k: usize = 0
    while n > 0 and k < 32 {
        rev[k] = 48 +% (n % 10).truncate(u8)
        n = n / 10
        k += 1
    }
    while k > 0 {
        k -= 1
        if k < 32 { out.push(rev[k])? }
    }
    Ok()
}

fn record_hit(st: &State, req: &http.Request, rel: []u8) !void {
    let id = st.seq.fetch_add(1, Ordering.SeqCst)
    defer var hit_path = List(u8).init(req.allocator())
    hit_path.extend_from_slice(st.hits_dir)?
    hit_path.push(47)?
    push_dec(&mut hit_path, id)?
    let _ = st.env.fs().write_file(hit_path.as_slice(), rel)
}

fn valid_rel(rel: []u8) bool {
    rel.len > 0 and mem.index_of(u8, rel, '/').is_none() and rel != ".."
}

fn serve_file(st: &State, req: &http.Request, res: &mut http.Response) !void {
    let raw = req.path
    let rel = if mem.starts_with(u8, raw, "/") { raw.slice(1, raw.len) ?? "" } else { raw }
    if not valid_rel(rel) {
        let _ = res.status(400)
        res.text("bad path")?
        return Ok()
    }
    record_hit(st, req, rel)?
    defer var path = List(u8).init(req.allocator())
    path.extend_from_slice(st.dir)?
    path.push(47)?
    path.extend_from_slice(rel)?
    match st.env.fs().read_file(req.allocator(), path.as_slice()) {
        Ok(data) => {
            defer data.deinit()
            res.bytes("application/octet-stream", data.as_slice())?
        },
        Err(_) => {
            let _ = res.status(404)
            res.text("not found")?
        },
    }
    Ok()
}

fn serve_chunked(st: &State, req: &http.Request, res: &mut http.Response) !void {
    let rel = req.param("name") ?? ""
    if not valid_rel(rel) {
        let _ = res.status(400)
        res.text("bad path")?
        return Ok()
    }
    record_hit(st, req, rel)?
    defer var path = List(u8).init(req.allocator())
    path.extend_from_slice(st.dir)?
    path.push(47)?
    path.extend_from_slice(rel)?
    match st.env.fs().read_file(req.allocator(), path.as_slice()) {
        Ok(data) => {
            defer data.deinit()
            res.stream("application/octet-stream")?
            let s = data.as_slice()
            var off: usize = 0
            while off < s.len {
                let end = if off +% 4096 < s.len { off +% 4096 } else { s.len }
                let _ = res.write(s.slice(off, end) ?? "")?
                off = end
            }
        },
        Err(_) => {
            let _ = res.status(404)
            res.text("not found")?
        },
    }
    Ok()
}

fn serve_redir(st: &State, req: &http.Request, res: &mut http.Response) !void {
    let name = req.param("name") ?? ""
    if not valid_rel(name) {
        let _ = res.status(400)
        res.text("bad path")?
        return Ok()
    }
    record_hit(st, req, name)?
    defer var loc = List(u8).init(req.allocator())
    loc.push(47)?
    loc.extend_from_slice(name)?
    res.redirect_with(302, loc.as_slice())
    Ok()
}

fn serve_redir_private(st: &State, req: &http.Request, res: &mut http.Response) !void {
    record_hit(st, req, "redir-private")?
    res.redirect_with(302, "http://10.0.0.1/secret")
    Ok()
}

fn serve_redir_meta(st: &State, req: &http.Request, res: &mut http.Response) !void {
    record_hit(st, req, "redir-meta")?
    res.redirect_with(302, "http://169.254.169.254/latest/meta-data/")
    Ok()
}

fn serve_redir_loopback(st: &State, req: &http.Request, res: &mut http.Response) !void {
    record_hit(st, req, "redir-loopback")?
    res.redirect_with(302, "http://[::1]:1/secret")
    Ok()
}

fn serve_partial(st: &State, req: &http.Request, res: &mut http.Response) !void {
    record_hit(st, req, "partial")?
    res.stream("application/octet-stream")?
    let _ = res.write("partial-bytes")?
    Err(IoError.BrokenPipe)
}

const ROUTES = (
    http.get("/redir/{name}", serve_redir),
    http.get("/redir-private", serve_redir_private),
    http.get("/redir-meta", serve_redir_meta),
    http.get("/redir-loopback", serve_redir_loopback),
    http.get("/partial", serve_partial),
    http.get("/chunked/{name}", serve_chunked),
    http.get("/{*path}", serve_file),
)

pub fn main(env: Env) !void {
    defer env.finish()
    let args = env.args()
    let dir = args.get(1) ?? "."
    let hits_dir = args.get(2) ?? "."
    defer var stops = Channel(Signal).init(env.allocator(), 1)?
    let (_stop, rx) = stops.split()
    defer var rx = rx
    defer var srv = http.Server.bind(&env, "127.0.0.1:0", Options.default().any_host())?
    let addr = srv.local_addr()?
    var out = env.stdout()
    out.print("PORT={}\\n", addr.port())?
    out.flush()?
    defer let sched = Scheduler.init(env.allocator(), env.clock())?
    var state = State {
        env: &env,
        dir: dir,
        hits_dir: hits_dir,
        seq: Atomic(usize).init(0),
    }
    let server = sched.spawn_or_defer(STACK, fn |&mut srv, &state, &mut rx| () {
        srv.run(&state, ROUTES, &mut rx)
    })
    server.join()
    let State { seq, .. } = state
    seq.deinit()
    Ok()
}
"""


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FetchTest(CharmiTest):
    server_bin: str = ""
    server_tmp: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.server_tmp = tempfile.mkdtemp(prefix="charmi-fetch-srv-")
        src = os.path.join(cls.server_tmp, "server.charmi")
        exe = os.path.join(cls.server_tmp, "server")
        with open(src, "w", encoding="utf-8") as f:
            f.write(HTTP_SERVER_SRC)
        r = subprocess.run(
            [*_compiler.command(), "build", src, "-o", exe],
            cwd=cls.server_tmp,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        )
        if r.returncode != 0:
            raise RuntimeError(f"failed to build test HTTP server:\n{r.stderr}\n{r.stdout}")
        cls.server_bin = exe

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.server_tmp, ignore_errors=True)
        super().tearDownClass()

    def setUp(self) -> None:
        super().setUp()
        self.phase = os.path.join(self.tmp, "phase.jsonl")
        self.srv_dir = os.path.join(self.tmp, "srv")
        os.makedirs(self.srv_dir, exist_ok=True)
        self.hits_dir = os.path.join(self.tmp, "hits")
        os.makedirs(self.hits_dir, exist_ok=True)
        self.srv_proc = subprocess.Popen(
            [self.server_bin, self.srv_dir, self.hits_dir],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert self.srv_proc.stdout is not None
        line = self.srv_proc.stdout.readline().strip()
        if not line.startswith("PORT="):
            err = self.srv_proc.stderr.read() if self.srv_proc.stderr else ""
            self.srv_proc.kill()
            raise RuntimeError(f"test server failed to start: {line!r} stderr={err!r}")
        self.port = int(line.split("=", 1)[1])

    def tearDown(self) -> None:
        if self.srv_proc.poll() is None:
            self.srv_proc.terminate()
            try:
                self.srv_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.srv_proc.kill()
                self.srv_proc.wait()
        if self.srv_proc.stdout is not None:
            self.srv_proc.stdout.close()
        if self.srv_proc.stderr is not None:
            self.srv_proc.stderr.close()
        super().tearDown()

    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def serve(self, name: str, data: bytes) -> tuple[str, str]:
        path = os.path.join(self.srv_dir, name)
        with open(path, "wb") as f:
            f.write(data)
        return f"http://127.0.0.1:{self.port}/{name}", sha256_hex(data)

    def hit_count(self) -> int:
        return len(os.listdir(self.hits_dir))

    def charmi(self, *args: str, cwd: str | None = None, env_extra: dict | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["CHARMI_PHASE_TIMES"] = self.phase
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env.update(env_extra or {})
        return subprocess.run(
            [*_compiler.command(), *args],
            cwd=cwd or self.work,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        )

    def counters(self) -> dict:
        with open(self.phase, "r", encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
        return json.loads(lines[-1]).get("counters", {})

    def fetch_cache_dir(self) -> str:
        return os.path.join(self.home, ".cache", "charmi", "fetch")

    def cache_file(self, sha: str) -> str:
        return os.path.join(self.fetch_cache_dir(), sha)

    def tmp_files(self) -> list[str]:
        d = self.fetch_cache_dir()
        if not os.path.isdir(d):
            return []
        return [f for f in os.listdir(d) if ".tmp." in f]

    def test_fetch_caches_by_sha256_and_embed_file_reads_it(self) -> None:
        payload = b"hello-from-local-http\n"
        url, sha = self.serve("data.txt", payload)
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "greet"\nurl = "{url}"\nsha256 = "{sha}"\n',
        )
        self.write(
            "app/src/main.charmi",
            'const DATA: []u8 = @embed_file(fetch = "greet")\n'
            "pub fn main(env: Env) !void {\n"
            "    errdefer env.finish()\n"
            "    var out = env.stdout()\n"
            "    out.print(DATA)?\n"
            "    env.finish()\n"
            "    Ok()\n"
            "}\n",
        )
        app = os.path.join(self.work, "app")
        r1 = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertTrue(os.path.isfile(self.cache_file(sha)))
        self.assertEqual(self.tmp_files(), [])
        self.assertEqual(self.hit_count(), 1)

        exe = os.path.join(app, "target", "dev", "app")
        run = subprocess.run([exe], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "hello-from-local-http\n")

        # Second build (even with --no-cache and without --allow-host) uses the fetch cache without hitting the server.
        r2 = self.charmi("build", "--no-cache", cwd=app)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.hit_count(), 1)

    def test_hash_mismatch_fails_naming_both_hashes_and_does_not_cache(self) -> None:
        payload = b"actual-bytes"
        url, actual = self.serve("bad.bin", payload)
        wrong = "0" * 64
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "bad"\nurl = "{url}"\nsha256 = "{wrong}"\n',
        )
        self.write(
            "app/src/main.charmi",
            'const DATA: []u8 = @embed_file(fetch = "bad")\n'
            "pub fn main(env: Env) !void {\n"
            "    let _ = DATA\n"
            "    env.finish()\n"
            "    Ok()\n"
            "}\n",
        )
        app = os.path.join(self.work, "app")
        r = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[K0207]:", r.stderr)
        self.assertIn(wrong, r.stderr)
        self.assertIn(actual, r.stderr)
        self.assertFalse(os.path.exists(self.cache_file(wrong)))
        self.assertFalse(os.path.exists(self.cache_file(actual)))
        self.assertEqual(self.tmp_files(), [])

    def test_offline_with_and_without_cache(self) -> None:
        payload = b"offline-ok"
        url, sha = self.serve("off.txt", payload)
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "off"\nurl = "{url}"\nsha256 = "{sha}"\n',
        )
        self.write(
            "app/src/main.charmi",
            'const DATA: []u8 = @embed_file(fetch = "off")\n'
            "pub fn main(env: Env) !void {\n"
            "    errdefer env.finish()\n"
            "    var out = env.stdout()\n"
            "    out.print(DATA)?\n"
            "    env.finish()\n"
            "    Ok()\n"
            "}\n",
        )
        app = os.path.join(self.work, "app")
        # Missing from cache + --offline fails cleanly without touching the server.
        r_miss = self.charmi("build", "--offline", cwd=app)
        self.assertNotEqual(r_miss.returncode, 0)
        self.assertIn("error[K0207]:", r_miss.stderr)
        self.assertIn("charmi build", r_miss.stderr)
        self.assertEqual(self.hit_count(), 0)

        # Populate the cache online, then build with --offline --no-cache.
        r_ok = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertEqual(self.hit_count(), 1)

        r_off = self.charmi("build", "--offline", "--no-cache", cwd=app)
        self.assertEqual(r_off.returncode, 0, r_off.stderr)
        self.assertEqual(self.hit_count(), 1)

    def test_generator_input_fetched_reruns_when_sha256_changes(self) -> None:
        url1, sha1 = self.serve("v1.txt", b"alpha")
        url2, sha2 = self.serve("v2.txt", b"beta")
        self.write(
            "app/src/tools/gen.charmi",
            "import std.build.gen\n"
            "import std.meta.text\n\n"
            "pub fn generate(comptime input: gen.GenInput) void {\n"
            "    comptime {\n"
            '        let raw = input.fetched("remote")\n'
            '        gen.write("out.charmi", text.concat("pub const VAL: []u8 = \\"", text.concat(raw, "\\"\\n")))\n'
            "    }\n"
            "}\n",
        )
        self.write(
            "app/src/main.charmi",
            "import out\n\n"
            "pub fn main(env: Env) !void {\n"
            "    errdefer env.finish()\n"
            "    var outw = env.stdout()\n"
            "    outw.print(out.VAL)?\n"
            '    outw.print("\\n")?\n'
            "    env.finish()\n"
            "    Ok()\n"
            "}\n",
        )
        app = os.path.join(self.work, "app")
        toml_tmpl = (
            '[package]\nname = "app"\n\n'
            '[[build.fetch]]\nname = "remote"\nurl = "{url}"\nsha256 = "{sha}"\n\n'
            '[[build.generate]]\nname = "gen"\nmodule = "tools.gen"\n'
        )
        self.write("app/charmi.toml", toml_tmpl.format(url=url1, sha=sha1))

        r1 = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(self.counters().get("gen_runs"), 1)
        exe = os.path.join(app, "target", "dev", "app")
        out1 = subprocess.run([exe], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(out1.stdout, "alpha\n")

        # Unchanged sha256 hits the generator cache (bypass build cache via CHARMI_CACHE_ONLY=gen).
        r2 = self.charmi("build", cwd=app, env_extra={"CHARMI_CACHE_ONLY": "gen"})
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.counters().get("gen_hits"), 1)
        self.assertIsNone(self.counters().get("gen_runs"))

        # Changed sha256 fetches the new input and re-runs the generator.
        self.write("app/charmi.toml", toml_tmpl.format(url=url2, sha=sha2))
        r3 = self.charmi("build", cwd=app, env_extra={"CHARMI_ALLOW_HOSTS": "127.0.0.1"})
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(self.counters().get("gen_runs"), 1)
        out2 = subprocess.run([exe], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(out2.stdout, "beta\n")

    def test_ssrf_blocks_local_by_default_and_checks_every_redirect(self) -> None:
        payload = b"redirect-target-ok\n"
        _, sha = self.serve("target.txt", payload)
        app = os.path.join(self.work, "app")
        self.write(
            "app/src/main.charmi",
            'const DATA: []u8 = @embed_file(fetch = "item")\n'
            "pub fn main(env: Env) !void {\n"
            "    errdefer env.finish()\n"
            "    var out = env.stdout()\n"
            "    out.print(DATA)?\n"
            "    env.finish()\n"
            "    Ok()\n"
            "}\n",
        )
        # 1. Initial loopback URL is denied when not opted in (0 server hits).
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "item"\n'
            f'url = "http://127.0.0.1:{self.port}/target.txt"\nsha256 = "{sha}"\n',
        )
        r_deny = self.charmi("build", cwd=app)
        self.assertNotEqual(r_deny.returncode, 0)
        self.assertIn("error[K0207]:", r_deny.stderr)
        self.assertIn("--allow-host", r_deny.stderr)
        self.assertEqual(self.hit_count(), 0)
        self.assertFalse(os.path.exists(self.cache_file(sha)))

        # 2. Redirect to unlisted private IPv4 (10.0.0.1) is denied even when 127.0.0.1 is opted in.
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "item"\n'
            f'url = "http://127.0.0.1:{self.port}/redir-private"\nsha256 = "{sha}"\n',
        )
        r_priv = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
        self.assertNotEqual(r_priv.returncode, 0)
        self.assertIn("error[K0207]:", r_priv.stderr)
        self.assertIn("network policy", r_priv.stderr)
        self.assertEqual(self.hit_count(), 1)
        self.assertFalse(os.path.exists(self.cache_file(sha)))

        # 3. Redirect to unlisted loopback ([::1]) is denied.
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "item"\n'
            f'url = "http://127.0.0.1:{self.port}/redir-loopback"\nsha256 = "{sha}"\n',
        )
        r_v6 = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
        self.assertNotEqual(r_v6.returncode, 0)
        self.assertIn("error[K0207]:", r_v6.stderr)
        self.assertIn("network policy", r_v6.stderr)
        self.assertFalse(os.path.exists(self.cache_file(sha)))

        # 4. Redirect to cloud metadata (169.254.169.254) is denied even if explicitly listed in --allow-host.
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "item"\n'
            f'url = "http://127.0.0.1:{self.port}/redir-meta"\nsha256 = "{sha}"\n',
        )
        r_meta = self.charmi("build", "--allow-host", "127.0.0.1", "--allow-host", "169.254.169.254", cwd=app)
        self.assertNotEqual(r_meta.returncode, 0)
        self.assertIn("error[K0207]:", r_meta.stderr)
        self.assertIn("network policy", r_meta.stderr)
        self.assertFalse(os.path.exists(self.cache_file(sha)))

        # 5. Redirect to the opted-in local mirror succeeds and caches the target body.
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "item"\n'
            f'url = "http://127.0.0.1:{self.port}/redir/target.txt"\nsha256 = "{sha}"\n',
        )
        r_ok = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertTrue(os.path.isfile(self.cache_file(sha)))
        self.assertEqual(self.tmp_files(), [])

    def test_size_limit_and_chunked_streaming(self) -> None:
        # 1 MiB + 32 bytes exceeds a 1 MiB limit, both via CHARMI_FETCH_MAX=1 and [build] fetch-limit = 1.
        big = b"A" * (1024 * 1024 + 32)
        _, sha = self.serve("big.bin", big)
        app = os.path.join(self.work, "app")
        self.write(
            "app/src/main.charmi",
            'const DATA: []u8 = @embed_file(fetch = "big")\n'
            "pub fn main(env: Env) !void {\n"
            "    let _ = DATA\n"
            "    env.finish()\n"
            "    Ok()\n"
            "}\n",
        )
        chunked_url = f"http://127.0.0.1:{self.port}/chunked/big.bin"
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[build]\nfetch-limit = 1\n\n'
            f'[[build.fetch]]\nname = "big"\nurl = "{chunked_url}"\nsha256 = "{sha}"\n',
        )
        r_manifest_lim = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
        self.assertNotEqual(r_manifest_lim.returncode, 0)
        self.assertIn("error[K0207]:", r_manifest_lim.stderr)
        self.assertIn("size limit", r_manifest_lim.stderr)
        self.assertFalse(os.path.exists(self.cache_file(sha)))
        self.assertEqual(self.tmp_files(), [])

        # Env var overrides manifest; CHARMI_FETCH_MAX=1 on Content-Length route also fails cleanly.
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "big"\n'
            f'url = "http://127.0.0.1:{self.port}/big.bin"\nsha256 = "{sha}"\n',
        )
        r_env_lim = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app, env_extra={"CHARMI_FETCH_MAX": "1"})
        self.assertNotEqual(r_env_lim.returncode, 0)
        self.assertIn("error[K0207]:", r_env_lim.stderr)
        self.assertIn("size limit", r_env_lim.stderr)
        self.assertFalse(os.path.exists(self.cache_file(sha)))
        self.assertEqual(self.tmp_files(), [])

        # Raising limit (or 0 = unlimited) streams the chunked body to cache without temp files left behind.
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "big"\n'
            f'url = "{chunked_url}"\nsha256 = "{sha}"\n',
        )
        r_ok = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app, env_extra={"CHARMI_FETCH_MAX": "0"})
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertTrue(os.path.isfile(self.cache_file(sha)))
        self.assertEqual(os.path.getsize(self.cache_file(sha)), len(big))
        self.assertEqual(self.tmp_files(), [])

    def test_interrupted_download_leaves_no_cache_entry_or_temp_file(self) -> None:
        sha = sha256_hex(b"partial-bytes-never-completed")
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "part"\n'
            f'url = "http://127.0.0.1:{self.port}/partial"\nsha256 = "{sha}"\n',
        )
        self.write(
            "app/src/main.charmi",
            'const DATA: []u8 = @embed_file(fetch = "part")\n'
            "pub fn main(env: Env) !void {\n    let _ = DATA\n    env.finish()\n    Ok()\n}\n",
        )
        app = os.path.join(self.work, "app")
        r = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[K0207]:", r.stderr)
        self.assertEqual(self.hit_count(), 1)
        self.assertFalse(os.path.exists(self.cache_file(sha)))
        self.assertEqual(self.tmp_files(), [])

    def test_corrupt_cache_entry_reported_offline_and_refetched_online(self) -> None:
        payload = b"clean-payload\n"
        url, sha = self.serve("clean.txt", payload)
        app = os.path.join(self.work, "app")
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "clean"\nurl = "{url}"\nsha256 = "{sha}"\n',
        )
        self.write(
            "app/src/main.charmi",
            'const DATA: []u8 = @embed_file(fetch = "clean")\n'
            "pub fn main(env: Env) !void {\n"
            "    errdefer env.finish()\n"
            "    var out = env.stdout()\n"
            "    out.print(DATA)?\n"
            "    env.finish()\n"
            "    Ok()\n"
            "}\n",
        )
        os.makedirs(self.fetch_cache_dir(), exist_ok=True)
        with open(self.cache_file(sha), "wb") as f:
            f.write(b"corrupt-bytes")

        # Offline refuses the corrupt cache entry without touching the server.
        r_off = self.charmi("build", "--offline", cwd=app)
        self.assertNotEqual(r_off.returncode, 0)
        self.assertIn("error[K0207]:", r_off.stderr)
        self.assertIn("sha256 mismatch", r_off.stderr)
        self.assertEqual(self.hit_count(), 0)

        # Online refetches, replaces the corrupt entry atomically, and builds cleanly.
        r_on = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
        self.assertEqual(r_on.returncode, 0, r_on.stderr)
        self.assertEqual(self.hit_count(), 1)
        self.assertEqual(self.tmp_files(), [])
        exe = os.path.join(app, "target", "dev", "app")
        run = subprocess.run([exe], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "clean-payload\n")

    def test_lsp_is_always_offline(self) -> None:
        from tests.lsp.lsp_client import LspClient
        from tests.lsp.test_packages import uri_of

        payload = b"lsp-ok\n"
        url, sha = self.serve("lsp.txt", payload)
        app = os.path.join(self.work, "app")
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "lsp"\nurl = "{url}"\nsha256 = "{sha}"\n',
        )
        main_src = (
            'const DATA: []u8 = @embed_file(fetch = "lsp")\n'
            "pub fn main(env: Env) !void {\n"
            "    let _ = DATA\n"
            "    env.finish()\n"
            "    Ok()\n"
            "}\n"
        )
        self.write("app/src/main.charmi", main_src)
        main_path = os.path.join(app, "src", "main.charmi")
        uri = uri_of(main_path)
        xdg = os.path.join(self.home, ".cache")

        # Missing cache entry: LSP reports K0207 and makes zero HTTP requests.
        c1 = LspClient(env={"XDG_CACHE_HOME": xdg}, cwd=app)
        try:
            c1.initialize()
            diags1 = c1.open(uri, main_src)
            self.assertIn("K0207", [d.get("code") for d in diags1])
            self.assertEqual(self.hit_count(), 0)
        finally:
            c1.shutdown_and_exit()

        # Corrupt cache entry: LSP reports K0207 sha256 mismatch and makes zero HTTP requests.
        os.makedirs(self.fetch_cache_dir(), exist_ok=True)
        with open(self.cache_file(sha), "wb") as f:
            f.write(b"tampered")
        c2 = LspClient(env={"XDG_CACHE_HOME": xdg}, cwd=app)
        try:
            c2.initialize()
            diags2 = c2.open(uri, main_src)
            self.assertIn("K0207", [d.get("code") for d in diags2])
            self.assertIn("sha256 mismatch", diags2[0].get("message", ""))
            self.assertEqual(self.hit_count(), 0)
        finally:
            c2.shutdown_and_exit()

        # Populate cache via build, then LSP succeeds offline with zero errors and zero new server hits.
        r_ok = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertEqual(self.hit_count(), 1)
        c3 = LspClient(env={"XDG_CACHE_HOME": xdg}, cwd=app)
        try:
            c3.initialize()
            diags3 = c3.open(uri, main_src)
            self.assertEqual(diags3, [])
            self.assertEqual(self.hit_count(), 1)
        finally:
            c3.shutdown_and_exit()

    def test_manifest_and_embed_diagnostics(self) -> None:
        self.write(
            "bad_sha/charmi.toml",
            '[package]\nname = "bad_sha"\n\n[[build.fetch]]\nname = "x"\nurl = "https://example.com/a"\nsha256 = "nothex"\n',
        )
        self.write("bad_sha/src/main.charmi", "pub fn main(env: Env) !void {\n    env.finish()\n    Ok()\n}\n")
        r_sha = self.charmi("check", cwd=os.path.join(self.work, "bad_sha"))
        self.assertNotEqual(r_sha.returncode, 0)
        self.assertIn("error[K0001]:", r_sha.stderr)

        self.write("unknown/charmi.toml", '[package]\nname = "unknown"\n')
        self.write(
            "unknown/src/main.charmi",
            'const D: []u8 = @embed_file(fetch = "missing_name")\n'
            "pub fn main(env: Env) !void {\n    let _ = D\n    env.finish()\n    Ok()\n}\n",
        )
        r_unk = self.charmi("check", cwd=os.path.join(self.work, "unknown"))
        self.assertNotEqual(r_unk.returncode, 0)
        self.assertIn("error[C0201]:", r_unk.stderr)
        self.assertIn("missing_name", r_unk.stderr)

        self.write(
            "both_args/charmi.toml",
            '[package]\nname = "both_args"\n',
        )
        self.write(
            "both_args/src/main.charmi",
            'const D: []u8 = @embed_file("a.txt", fetch = "x")\n'
            "pub fn main(env: Env) !void {\n    let _ = D\n    env.finish()\n    Ok()\n}\n",
        )
        r_both = self.charmi("check", cwd=os.path.join(self.work, "both_args"))
        self.assertNotEqual(r_both.returncode, 0)
        self.assertIn("error[T0101]:", r_both.stderr)

        self.write("outside_gen/charmi.toml", '[package]\nname = "outside_gen"\n')
        self.write(
            "outside_gen/src/main.charmi",
            "import std.build.gen\n"
            "fn bad() []u8 {\n"
            "    let g = gen.GenInput { files: &[] }\n"
            '    g.fetched("x")\n'
            "}\n"
            "const B: []u8 = bad()\n"
            "pub fn main(env: Env) !void {\n    let _ = B\n    env.finish()\n    Ok()\n}\n",
        )
        r_gen = self.charmi("check", cwd=os.path.join(self.work, "outside_gen"))
        self.assertNotEqual(r_gen.returncode, 0)
        self.assertIn("error[K0203]:", r_gen.stderr)

    def test_sweeps_stale_temp_files_by_flock_and_age(self) -> None:
        payload = b"sweep-flock-ok\n"
        url, sha = self.serve("sweep.txt", payload)
        app = os.path.join(self.work, "app")
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "sweep"\nurl = "{url}"\nsha256 = "{sha}"\n',
        )
        self.write(
            "app/src/main.charmi",
            'const DATA: []u8 = @embed_file(fetch = "sweep")\n'
            "pub fn main(env: Env) !void {\n    let _ = DATA\n    env.finish()\n    Ok()\n}\n",
        )
        fdir = self.fetch_cache_dir()
        os.makedirs(fdir, exist_ok=True)
        dead = subprocess.Popen([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL)
        dead_pid = dead.pid
        dead.wait()
        held_old_dead = os.path.join(fdir, f".{'b' * 64}.tmp.{dead_pid}")
        fresh_dead = os.path.join(fdir, f".{'c' * 64}.tmp.{dead_pid}")
        old_unlocked = os.path.join(fdir, f".{'d' * 64}.tmp.{os.getpid()}")
        unrelated = os.path.join(fdir, ".keep_unrelated")
        for p in (held_old_dead, fresh_dead, old_unlocked, unrelated):
            with open(p, "wb") as f:
                f.write(b"partial")
        old_time = time.time() - 1200
        os.utime(held_old_dead, (old_time, old_time))
        os.utime(old_unlocked, (old_time, old_time))
        os.utime(unrelated, (old_time, old_time))

        lock_f = open(held_old_dead, "rb")
        try:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            r = self.charmi("build", "--allow-host", "127.0.0.1", cwd=app)
            self.assertEqual(r.returncode, 0, r.stderr)
        finally:
            lock_f.close()

        # Held lock prevents deletion even with a dead pid and old mtime.
        self.assertTrue(os.path.exists(held_old_dead))
        # Dead pid with fresh mtime (< 10 min) is kept.
        self.assertTrue(os.path.exists(fresh_dead))
        # Old unlocked temp file is deleted even if its pid is alive.
        self.assertFalse(os.path.exists(old_unlocked))
        # Unrelated dotfile is never deleted.
        self.assertTrue(os.path.exists(unrelated))

    def test_hostname_resolving_to_private_and_allow_host_only_grants_resolved_ips(self) -> None:
        payload = b"named-mirror-ok\n"
        _, sha = self.serve("named.txt", payload)
        hosts_path = os.path.join(self.tmp, "test_hosts")
        with open(hosts_path, "w", encoding="utf-8") as f:
            f.write("10.0.0.1 private.test\n127.0.0.1 mirror.test\n")
        hook_env = {"CHARMI_TEST_HOOKS": f"fetch-hosts={hosts_path}"}
        app = os.path.join(self.work, "app")
        self.write(
            "app/src/main.charmi",
            'const DATA: []u8 = @embed_file(fetch = "item")\n'
            "pub fn main(env: Env) !void {\n"
            "    errdefer env.finish()\n"
            "    var out = env.stdout()\n"
            "    out.print(DATA)?\n"
            "    env.finish()\n"
            "    Ok()\n"
            "}\n",
        )
        # 1. Hostname resolving to a private address (10.0.0.1) is refused without real DNS.
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "item"\n'
            f'url = "http://private.test:{self.port}/named.txt"\nsha256 = "{sha}"\n',
        )
        r_priv = self.charmi("build", cwd=app, env_extra=hook_env)
        self.assertNotEqual(r_priv.returncode, 0)
        self.assertIn("error[K0207]:", r_priv.stderr)
        self.assertIn("network policy", r_priv.stderr)
        self.assertEqual(self.hit_count(), 0)

        # 2. --allow-host private.test (10.0.0.1) does NOT grant loopback (127.0.0.1).
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "item"\n'
            f'url = "http://mirror.test:{self.port}/named.txt"\nsha256 = "{sha}"\n',
        )
        r_other = self.charmi("build", "--allow-host", "private.test", cwd=app, env_extra=hook_env)
        self.assertNotEqual(r_other.returncode, 0)
        self.assertIn("error[K0207]:", r_other.stderr)
        self.assertIn("network policy", r_other.stderr)
        self.assertEqual(self.hit_count(), 0)

        # 3. --allow-host mirror.test (127.0.0.1) does NOT grant the whole LAN (redirect to 10.0.0.1 fails).
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "item"\n'
            f'url = "http://mirror.test:{self.port}/redir-private"\nsha256 = "{sha}"\n',
        )
        r_redir = self.charmi("build", "--allow-host", "mirror.test", cwd=app, env_extra=hook_env)
        self.assertNotEqual(r_redir.returncode, 0)
        self.assertIn("error[K0207]:", r_redir.stderr)
        self.assertIn("network policy", r_redir.stderr)
        self.assertEqual(self.hit_count(), 1)

        # 4. --allow-host mirror.test allows mirror.test (127.0.0.1) and builds cleanly.
        self.write(
            "app/charmi.toml",
            f'[package]\nname = "app"\n\n[[build.fetch]]\nname = "item"\n'
            f'url = "http://mirror.test:{self.port}/named.txt"\nsha256 = "{sha}"\n',
        )
        r_ok = self.charmi("build", "--allow-host", "mirror.test", cwd=app, env_extra=hook_env)
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        exe = os.path.join(app, "target", "dev", "app")
        run = subprocess.run([exe], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "named-mirror-ok\n")

if __name__ == "__main__":
    unittest.main()
