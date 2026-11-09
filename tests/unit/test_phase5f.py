"""Phase 5f: the `Env` capability, std.io, std.fs, std.process and std.time
(decisions D-255..D-264).

* RuntimeTests build one program and drive it as a binary (like D-132's
  start-up tests): each failure mode surfaces as an `IoError` of the stated
  kind with the process still running, a closed stdout is an error value
  (never a SIGPIPE death), and descriptors and children are not leaked.
* LeakCheckTests: `--leak-check` and `[build] leak_check` (the flag wins).
* TargetTests: D005 for an x86-64 macOS / Windows `--target` with std.fs
  (aarch64 macOS builds, phase 6h), and the 5f
  constants and `statx` offsets in the IR are the same for x86-64 and
  aarch64 Linux.
* CodeTests: T037 is registered, `Env` is a soft built-in name.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from tests import compiler

from charmi0 import diagnostics

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def charmi0(args: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = REPO if old == "" else REPO + os.pathsep + old
    return subprocess.run(compiler.command() + args, cwd=cwd or REPO, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)


# One program, one scenario per run: `prog SCENARIO [PATH]` prints what
# happened (`kind: NotFound`, ...) and exits 0 while it still runs.
PROGRAM = r"""
import std.io
import std.io.IoError
import std.io.ErrorKind
import std.fs
import std.fs.File
import std.fs.OpenOptions
import std.process
import std.process.Command
import std.time.Duration
import std.collections.List
import std.mem
import std.str.fmt

fn kind_name(k: ErrorKind) []u8 {
    match k {
        ErrorKind.NotFound => "NotFound",
        ErrorKind.PermissionDenied => "PermissionDenied",
        ErrorKind.AlreadyExists => "AlreadyExists",
        ErrorKind.IsDirectory => "IsDirectory",
        ErrorKind.NotDirectory => "NotDirectory",
        ErrorKind.DirectoryNotEmpty => "DirectoryNotEmpty",
        ErrorKind.NameTooLong => "NameTooLong",
        ErrorKind.InvalidInput => "InvalidInput",
        ErrorKind.NoSpace => "NoSpace",
        ErrorKind.TooManyOpenFiles => "TooManyOpenFiles",
        ErrorKind.ReadOnlyFilesystem => "ReadOnlyFilesystem",
        ErrorKind.Busy => "Busy",
        ErrorKind.CrossDevice => "CrossDevice",
        ErrorKind.OutOfMemory => "OutOfMemory",
        ErrorKind.BrokenPipe => "BrokenPipe",
        ErrorKind.WouldBlock => "WouldBlock",
        ErrorKind.EndOfStream => "EndOfStream",
        ErrorKind.Short => "Short",
        ErrorKind.Interrupted => "Interrupted",
        ErrorKind.ConnectionRefused => "ConnectionRefused",
        ErrorKind.ConnectionReset => "ConnectionReset",
        ErrorKind.AddrInUse => "AddrInUse",
        ErrorKind.AddrNotAvailable => "AddrNotAvailable",
        ErrorKind.NotConnected => "NotConnected",
        ErrorKind.TimedOut => "TimedOut",
        ErrorKind.Other => "Other",
    }
}

fn say(env: &Env, a: []u8, b: []u8) void {
    let e = env.stderr()
    let _ = e.print(a)
    let _ = e.print(b)
    let _ = e.print("\n")
}

fn report(env: &Env, r: IoError!void) void {
    match r {
        Ok(_) => say(env, "ok", ""),
        Err(e) => say(env, "kind: ", kind_name(e.kind())),
    }
}

fn open_read(fs: &fs.Fs, p: []u8) IoError!void {
    let f = File.open(fs, p)?
    f.close()
}

fn open_write(fs: &fs.Fs, p: []u8) IoError!void {
    var o = OpenOptions.new()
    o.write = true
    let f = File.open_with(fs, p, o)?
    f.close()
}

fn write_full(fs: &fs.Fs) IoError!void {
    var o = OpenOptions.new()
    o.write = true
    var f = File.open_with(fs, "/dev/full", o)?
    let r = f.write_all("x")
    let c = f.close()
    r?
    c
}

// Opens files until it fails (keeping them open), then closes them all.
fn exhaust(env: &Env) !void {
    var files = List(File).init(env.allocator())
    var err: IoError!void = Ok({})
    while files.len() < 64 {
        match File.open(env.fs(), "/dev/null") {
            Ok(f) => match files.try_push(f) {
                Ok(_) => {},
                Err((_, g)) => {
                    let _ = g.close()
                    break
                },
            },
            Err(e) => {
                err = Err(e)
                break
            },
        }
    }
    let empty = for f in files.drain() {
        let _ = f.close()
    }
    empty.free_empty()
    report(env, err)
    Ok({})
}

fn cycles(env: &Env, n: u32) IoError!void {
    var k: u32 = 0
    while k < n {
        open_read(env.fs(), "/dev/null")?
        k += 1
    }
    Ok({})
}

fn spawns(env: &Env, n: u32) !void {
    let argv: [1][]u8 = ["true"]
    var k: u32 = 0
    while k < n {
        let c = env.spawner().spawn(env.allocator(), &Command.new(&argv))?
        let st = c.wait()?
        if not st.success() { return Err(IoError.Short) }
        k += 1
    }
    say(env, "spawned", "")
    env.clock().sleep(Duration.from_millis(1500))      // the test lists our children now
    Ok({})
}

fn read_stdin(env: &Env) IoError!void {
    var input = env.stdin()
    var buf: [16]u8 = [0u8] ** 16
    let n = input.read(&mut buf)?
    if n == 0 { say(env, "stdin: 0", "") } else { say(env, "stdin: more", "") }
    Ok({})
}

fn long_path(fs: &fs.Fs) IoError!void {
    let p: [4096]u8 = [b'a'] ** 4096
    open_read(fs, &p)
}

fn run(env: &Env) !void {
    let a = env.args()
    let what = a.get(1) ?? ""
    let p = a.get(2) ?? ""
    let q = a.get(3) ?? ""
    let fs = env.fs()
    if mem.eql(u8, what, "open") { report(env, open_read(fs, p)) }
    if mem.eql(u8, what, "write") { report(env, open_write(fs, p)) }
    if mem.eql(u8, what, "long") { report(env, long_path(fs)) }
    if mem.eql(u8, what, "nul") { report(env, open_read(fs, "/tmp\x00x")) }
    if mem.eql(u8, what, "rmdir") { report(env, fs.remove_dir(p)) }
    if mem.eql(u8, what, "rename") { report(env, fs.rename(p, q)) }
    if mem.eql(u8, what, "full") { report(env, write_full(fs)) }
    if mem.eql(u8, what, "exhaust") { exhaust(env)? }
    if mem.eql(u8, what, "cycles") { report(env, cycles(env, 10000)) }
    if mem.eql(u8, what, "spawns") { spawns(env, 200)? }
    if mem.eql(u8, what, "stdin") { report(env, read_stdin(env)) }
    if mem.eql(u8, what, "stdout") {
        let out = env.stdout()
        var k: u32 = 0
        while k < 100 {
            out.print("a line for a reader that is gone\n")?
            env.clock().sleep(Duration.from_millis(5))
            k += 1
        }
    }
    if mem.eql(u8, what, "closed") {
        env.stdout().print("to a closed stdout\n")?
    }
    Ok({})
}

pub fn main(env: Env) !void {
    let r = run(&env)
    env.finish()
    r
}
"""


class RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="charmi-5f-")
        src = os.path.join(cls.tmp.name, "modes.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(PROGRAM)
        cls.exe = os.path.join(cls.tmp.name, "modes")
        r = charmi0(["build", src, "-o", cls.exe])
        if r.returncode != 0:
            raise AssertionError("build failed:\n" + r.stderr)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def run_mode(self, *args: str, shell: str | None = None, stdin: object = subprocess.DEVNULL):
        if shell is not None:
            return subprocess.run(["/bin/sh", "-c", shell], capture_output=True, text=True, timeout=60,
                                  stdin=stdin)
        return subprocess.run([self.exe] + list(args), capture_output=True, text=True, timeout=60, stdin=stdin)

    def kind(self, *args: str) -> str:
        r = self.run_mode(*args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stderr.strip()

    def test_open_errors(self):
        self.assertEqual(self.kind("open", "/nonexistent/charmi-5f"), "kind: NotFound")
        self.assertEqual(self.kind("write", "/tmp"), "kind: IsDirectory")
        self.assertEqual(self.kind("open", "/etc/hostname/x"), "kind: NotDirectory")
        self.assertEqual(self.kind("long"), "kind: NameTooLong")
        self.assertEqual(self.kind("nul"), "kind: InvalidInput")
        self.assertEqual(self.kind("open", "/dev/null"), "ok")

    def test_permission_denied(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root reads mode-000 files")
        p = os.path.join(self.tmp.name, "locked")
        with open(p, "w") as f:
            f.write("x")
        os.chmod(p, 0)
        try:
            self.assertEqual(self.kind("open", p), "kind: PermissionDenied")
        finally:
            os.chmod(p, 0o600)

    def test_directory_not_empty(self):
        d = os.path.join(self.tmp.name, "full_dir")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "f"), "w") as f:
            f.write("x")
        self.assertEqual(self.kind("rmdir", d), "kind: DirectoryNotEmpty")

    def test_cross_device(self):
        src = os.path.join(self.tmp.name, "moving")
        with open(src, "w") as f:
            f.write("x")
        if not os.path.isdir("/dev/shm") or os.stat("/dev/shm").st_dev == os.stat(self.tmp.name).st_dev:
            self.skipTest("/dev/shm is not another filesystem here")
        dst = "/dev/shm/charmi-5f-" + str(os.getpid())
        try:
            self.assertEqual(self.kind("rename", src, dst), "kind: CrossDevice")
        finally:
            if os.path.exists(dst):
                os.unlink(dst)

    def test_no_space(self):
        if not os.path.exists("/dev/full"):
            self.skipTest("no /dev/full")
        self.assertEqual(self.kind("full"), "kind: NoSpace")

    def test_stdout_a_closed_pipe_is_broken_pipe(self):
        # The reader exits at once; the writer gets EPIPE (SIGPIPE is
        # ignored by the start-up), returns `Err(BrokenPipe)` and `main`
        # exits 1 -- not 141 (128 + SIGPIPE).
        r = subprocess.run(["/bin/bash", "-c", f"'{self.exe}' stdout 2>err.txt | head -c 1 >/dev/null; "
                            "echo ${PIPESTATUS[0]}; cat err.txt"], capture_output=True, text=True, timeout=60,
                           cwd=self.tmp.name)
        lines = r.stdout.split("\n")
        self.assertEqual(lines[0], "1", r.stdout)
        self.assertIn("error: BrokenPipe", r.stdout)

    def test_stdout_closed(self):
        r = subprocess.run(["/bin/sh", "-c", f"'{self.exe}' closed >&-; echo status $?"], capture_output=True,
                           text=True, timeout=60)
        self.assertIn("status 1", r.stdout)
        self.assertIn("error: Os", r.stderr)

    def test_too_many_open_files_then_no_leak(self):
        r = subprocess.run(["/bin/sh", "-c", f"ulimit -n 16 && '{self.exe}' exhaust"], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.strip(), "kind: TooManyOpenFiles")
        r = subprocess.run(["/bin/sh", "-c", f"ulimit -n 16 && '{self.exe}' cycles"], capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.strip(), "ok")

    def test_spawn_cycles_leave_no_zombie(self):
        if shutil.which("ps") is None:
            self.skipTest("no ps")
        p = subprocess.Popen([self.exe, "spawns"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             stdin=subprocess.DEVNULL, text=True)
        try:
            assert p.stderr is not None
            line = p.stderr.readline()
            self.assertEqual(line.strip(), "spawned")
            ps = subprocess.run(["ps", "--ppid", str(p.pid), "-o", "pid=,stat="], capture_output=True, text=True,
                                timeout=30)
            self.assertEqual(ps.stdout.strip(), "", ps.stdout)
        finally:
            p.wait(timeout=60)
            if p.stderr is not None:
                p.stderr.close()
        self.assertEqual(p.returncode, 0)

    def test_stdin_from_dev_null_reads_zero(self):
        self.assertEqual(self.kind("stdin"), "stdin: 0\nok")


LEAKS = """import std.mem
import std.mem.Box

fn run(env: &Env) !void {
    let b = Box(u32).new(env.allocator(), 1)?
    // SAFETY: a deliberate leak for the check.
    unsafe { mem.leak(Box(u32), b) }
    Ok({})
}

pub fn main(env: Env) !void {
    let r = run(&env)
    env.finish()
    r
}
"""


class LeakCheckTests(unittest.TestCase):
    def test_flag_and_manifest(self):
        with tempfile.TemporaryDirectory(prefix="charmi-5f-leak-") as tmp:
            src = os.path.join(tmp, "leaks.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(LEAKS)
            exe = os.path.join(tmp, "leaks")
            r = charmi0(["build", src, "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            run = subprocess.run([exe], capture_output=True, text=True, timeout=60)
            self.assertEqual((run.returncode, run.stderr), (0, ""))   # unchecked by default
            r = charmi0(["build", src, "--leak-check", "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            run = subprocess.run([exe], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 1)
            self.assertEqual(run.stderr, "error: 1 allocations (4 bytes) still live at exit\n")
            # `charmi0 run --leak-check` passes the flag to the build.
            r = charmi0(["run", src, "--leak-check"])
            self.assertEqual(r.returncode, 1)
            self.assertIn("still live at exit", r.stderr)
            # A D-016 `main` cannot reach the process allocator: no change.
            plain = os.path.join(tmp, "plain.charmi")
            with open(plain, "w", encoding="utf-8") as f:
                f.write("pub fn main() i32 { 0 }\n")
            r = charmi0(["run", plain, "--leak-check"])
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_manifest_value_must_be_a_bool(self):
        with tempfile.TemporaryDirectory(prefix="charmi-5f-toml-") as tmp:
            os.makedirs(os.path.join(tmp, "src"))
            with open(os.path.join(tmp, "charmi.toml"), "w") as f:
                f.write('[package]\nname = "t"\n\n[build]\nleak_check = "yes"\n')
            with open(os.path.join(tmp, "src", "main.charmi"), "w") as f:
                f.write("pub fn main() void {}\n")
            r = charmi0(["check", "--error-format=short"], cwd=tmp)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("D004", r.stderr)
            self.assertIn("build.leak_check", r.stderr)


FS_PROGRAM = """import std.fs
import std.fs.File
import std.io.IoError

fn size(fs: &fs.Fs) IoError!u64 {
    let f = File.open(fs, "/etc/hostname")?
    let m = f.stat()
    f.close()?
    Ok(m?.size())
}

pub fn main(env: Env) !void {
    let r = size(env.fs())
    env.finish()
    let _ = r?
    Ok({})
}
"""


class TargetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-5f-target-")
        self.src = os.path.join(self.tmp.name, "fsprog.charmi")
        with open(self.src, "w", encoding="utf-8") as f:
            f.write(FS_PROGRAM)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_d005_for_darwin(self):
        # Phase 6h (D-383): `aarch64-apple-darwin` builds std.fs; x86-64
        # macOS and Windows stay D005.
        obj = os.path.join(self.tmp.name, "x.o")
        r = charmi0(["build", self.src, "--target", "aarch64-apple-darwin", "--emit-obj", obj])
        self.assertEqual(r.returncode, 0, r.stderr)
        for triple in ("x86_64-apple-darwin", "x86_64-pc-windows-msvc"):
            r = charmi0(["build", self.src, "--target", triple, "-o", os.path.join(self.tmp.name, "x")])
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("error[D005]", r.stderr)

    def test_same_constants_on_aarch64(self):
        # The open flags and the stat calls are the same in the IR for both
        # Linux targets; `struct stat`'s layout is each target's C headers'
        # (sys.c_layout, D-458: glibc's st_mode at 24 on x86-64, 16 on aarch64).
        found = []
        for triple in ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu"):
            out = os.path.join(self.tmp.name, triple + ".ll")
            r = charmi0(["build", self.src, "--target", triple, "--emit-llvm=" + out, "-o",
                         os.path.join(self.tmp.name, triple)])
            self.assertTrue(os.path.exists(out), r.stderr)
            with open(out, encoding="utf-8") as f:
                text = f.read()
            calls = re.findall(r"call [^\n]*@(?:open|stat|fstat|fsync|close)\([^\n]*", text)
            self.assertTrue(len(calls) >= 2, calls)
            consts = re.findall(r"\b(?:524288)\b", text)
            found.append((sorted(re.sub(r"%[\w.\"]+", "%v", c) for c in calls), sorted(consts)))
            layout = re.search(r'@"\.charmi\.c_layout" = private unnamed_addr constant \[6 x i64\] \[i64 (\d+)', text)
            if layout is not None:
                self.assertEqual(layout.group(1), "24" if triple.startswith("x86_64") else "16", triple)
        self.assertEqual(found[0], found[1])


class CodeTests(unittest.TestCase):
    def test_t037_registered(self):
        self.assertIn("T037", diagnostics.ERROR_CODES)

    def test_env_is_a_soft_builtin(self):
        from charmi0 import sema
        self.assertTrue(sema.untaken_builtin_name("Env"))



class ViewMayStoreTests(unittest.TestCase):
    """``borrow.view_may_store`` (decisions D-265) on hand-made types."""

    def make(self, params: list, ret_exposes: bool = False):
        from charmi0 import types as T
        it = T.InterfaceType("I")
        lay = T.ViewLayout()
        lay.ref_params = params
        lay.accepts_refs = len(params) > 0 or ret_exposes
        lay.ref_returns = ret_exposes
        it.view_layout = lay
        return T.DynType(it, True)

    def holder(self, fty):
        from charmi0 import types as T
        st = T.StructType("H")
        st.fields = [T.StructField("r", T.RefType(fty, False))]
        return st

    def test_writer_like_view_cannot_store_into_a_token(self):
        from charmi0 import borrow
        from charmi0 import types as T
        tok = T.StructType("Tok")
        tok.fields = [T.StructField("fd", T.I32)]
        view = self.make([T.SliceType(T.U8)])
        self.assertFalse(borrow.view_may_store(view, self.holder(tok)))

    def test_matching_parameter_stores(self):
        from charmi0 import borrow
        from charmi0 import types as T
        view = self.make([T.RefType(T.U32, False)])
        self.assertTrue(borrow.view_may_store(view, self.holder(T.U32)))

    def test_conservative_cases(self):
        from charmi0 import borrow
        from charmi0 import types as T
        tok = T.StructType("Tok")
        tok.fields = [T.StructField("fd", T.I32)]
        raw = self.make([T.RawPtrType(T.U8, False)])
        self.assertTrue(borrow.view_may_store(raw, self.holder(tok)))
        ret = self.make([], True)
        self.assertTrue(borrow.view_may_store(ret, self.holder(tok)))
        unknown = self.make([])
        unknown.iface.view_layout = None
        self.assertTrue(borrow.view_may_store(unknown, self.holder(tok)))

    def test_holder_without_references(self):
        from charmi0 import borrow
        from charmi0 import types as T
        plain = T.StructType("P")
        plain.fields = [T.StructField("n", T.U32)]
        view = self.make([T.RefType(T.U32, False)])
        self.assertFalse(borrow.view_may_store(view, plain))


class ViewMayReceiveTests(ViewMayStoreTests):
    """``borrow.view_may_receive`` (phase 5f fixer, decisions D-266)."""

    def test_slice_parameter_cannot_point_into_a_u32(self):
        from charmi0 import borrow
        from charmi0 import types as T
        view = self.make([T.SliceType(T.U8)])
        self.assertFalse(borrow.view_may_receive(view, T.U32))
        self.assertTrue(borrow.view_may_receive(view, T.ArrayType(T.U8, 8)))

    def test_receive_conservative_cases(self):
        from charmi0 import borrow
        from charmi0 import types as T
        raw = self.make([T.RawPtrType(T.U8, False)])
        self.assertTrue(borrow.view_may_receive(raw, T.U32))
        ret = self.make([], True)
        self.assertTrue(borrow.view_may_receive(ret, T.U32))
        unknown = self.make([])
        unknown.iface.view_layout = None
        self.assertTrue(borrow.view_may_receive(unknown, T.U32))


class FixerMessageTests(unittest.TestCase):
    """Messages fixed in the 5f review (decisions D-266)."""

    def check(self, text: str) -> str:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.charmi")
            with open(path, "w") as f:
                f.write(text)
            r = charmi0(["check", path])
        return r.stderr

    def test_comptime_env_names_linearity(self):
        out = self.check("fn f(comptime e: Env) u32 { 1 }\n"
                         "pub fn main(env: Env) !void { let _ = f(env)\n Ok({}) }\n")
        self.assertIn("it holds a linear value", out)
        self.assertNotIn("raw pointer", out)

    def test_move_out_of_call_result_names_it(self):
        out = self.check("pub fn main(env: Env) !void {\n    let f = *env.fs()\n"
                         "    env.finish()\n    Ok({})\n}\n")
        self.assertIn("`*env.fs()`", out)
        self.assertNotIn("<value>", out)

    def test_user_env_note_said_once(self):
        out = self.check("const Env = struct { x: u32 }\npub fn main(env: Env) void { }\n")
        self.assertIn("not `Env` (a type of the program's own)", out)
        self.assertEqual(out.count("std.env's `Env`"), 1, out)


if __name__ == "__main__":
    unittest.main()
