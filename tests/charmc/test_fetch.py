"""Remote fetched build inputs, ``[[build.fetch]]``: downloaded once into
``$XDG_CACHE_HOME/charmi/fetch/<sha256>``, verified by SHA-256, read via ``@embed_file(fetch = "name")``
and ``input.fetched("name")``, and served offline with ``--offline``.  Uses a local ``std.http`` test
server (no network access).

    uv run python -m unittest tests.charmc.test_fetch   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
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

fn serve_file(st: &State, req: &http.Request, res: &mut http.Response) !void {
    let raw = req.path
    let rel = if mem.starts_with(u8, raw, "/") { raw.slice(1, raw.len) ?? "" } else { raw }
    if rel.len == 0 or mem.index_of(u8, rel, '/').is_some() or rel == ".." {
        let _ = res.status(400)
        res.text("bad path")?
        return Ok()
    }
    let id = st.seq.fetch_add(1, Ordering.SeqCst)
    defer var hit_path = List(u8).init(req.allocator())
    hit_path.extend_from_slice(st.hits_dir)?
    hit_path.push(47)?
    push_dec(&mut hit_path, id)?
    let _ = st.env.fs().write_file(hit_path.as_slice(), rel)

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

const ROUTES = (http.get("/{*path}", serve_file),)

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

    def cache_file(self, sha: str) -> str:
        return os.path.join(self.home, ".cache", "charmi", "fetch", sha)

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
        r1 = self.charmi("build", cwd=app)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertTrue(os.path.isfile(self.cache_file(sha)))
        self.assertEqual(self.hit_count(), 1)

        exe = os.path.join(app, "target", "dev", "app")
        run = subprocess.run([exe], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "hello-from-local-http\n")

        # Second build (even with --no-cache) uses the fetch cache without hitting the server.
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
        r = self.charmi("build", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[K0207]:", r.stderr)
        self.assertIn(wrong, r.stderr)
        self.assertIn(actual, r.stderr)
        self.assertFalse(os.path.exists(self.cache_file(wrong)))
        self.assertFalse(os.path.exists(self.cache_file(actual)))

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
        r_ok = self.charmi("build", cwd=app)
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

        r1 = self.charmi("build", cwd=app)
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
        r3 = self.charmi("build", cwd=app)
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(self.counters().get("gen_runs"), 1)
        out2 = subprocess.run([exe], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(out2.stdout, "beta\n")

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


if __name__ == "__main__":
    unittest.main()
