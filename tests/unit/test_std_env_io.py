"""The `Env` capability, std.io, std.fs, std.process and std.time


* RuntimeTests build one program and drive it as a binary (like the
  start-up tests): each failure mode surfaces as an `IoError` of the stated
  kind with the process still running, a closed stdout is an error value
  (never a SIGPIPE death), and descriptors and children are not leaked.
* LeakCheckTests: `--leak-check` and `[build] leak_check` (the flag wins).
* TargetTests: F0204 for an x86-64 macOS / Windows `--target` with std.fs
  (aarch64 macOS builds), and the 5f
  constants and `statx` offsets in the IR are the same for x86-64 and
  aarch64 Linux.
* CodeTests: X0002 is registered, `Env` is a soft built-in name.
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

from tests.unit.gaps import gap
from tests import compiler


REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def charmi(args: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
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
        ErrorKind.InvalidData => "InvalidData",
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
        ErrorKind.WriteZero => "WriteZero",
        ErrorKind.Interrupted => "Interrupted",
        ErrorKind.Cancelled => "Cancelled",
        ErrorKind.ConnectionRefused => "ConnectionRefused",
        ErrorKind.ConnectionReset => "ConnectionReset",
        ErrorKind.AddrInUse => "AddrInUse",
        ErrorKind.AddrNotAvailable => "AddrNotAvailable",
        ErrorKind.NotConnected => "NotConnected",
        ErrorKind.TimedOut => "TimedOut",
        ErrorKind.DeadlineExceeded => "DeadlineExceeded",
        ErrorKind.HostDown => "HostDown",
        ErrorKind.Unsupported => "Unsupported",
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
    var o = OpenOptions.init()
    o.write = true
    let f = File.open_with(fs, p, o)?
    f.close()
}

fn write_full(fs: &fs.Fs) IoError!void {
    var o = OpenOptions.init()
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
        let c = env.spawner().spawn(env.allocator(), &Command.init(&argv))?
        let st = c.wait()?
        if not st.success() { return Err(IoError.Short) }
        k += 1
    }
    say(env, "spawned", "")
    // The test lists our children now, then closes our stdin (a pipe): wait for that.
    var input = env.stdin()
    var buf: [16]u8 = [0u8] ** 16
    let _ = input.read(&mut buf)?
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
        // more than a pipe holds (64 KiB): once the reader has gone, a write fails with EPIPE
        while k < 20000 {
            out.print("a line for a reader that is gone\n")?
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
        r = charmi(["build", src, "-o", cls.exe])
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
        self.assertEqual(self.kind("open", "/dev/null/x"), "kind: NotDirectory")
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

    @gap("compiler/src/driver/build/TODO.md", "start-up: leak check flag, closed stdout and SIGPIPE")
    def test_stdout_a_closed_pipe_is_broken_pipe(self):
        # The reader exits at once; the writer gets EPIPE (SIGPIPE is
        # ignored by the start-up), returns `Err(BrokenPipe)` and `main`
        # exits 1 -- not 141 (128 + SIGPIPE).
        r = subprocess.run(["/bin/bash", "-c", f"'{self.exe}' stdout 2>err.txt | head -c 1 >/dev/null; "
                            "echo ${PIPESTATUS[0]}; cat err.txt"], capture_output=True, text=True, timeout=60,
                           cwd=self.tmp.name)
        lines = r.stdout.split("\n")
        self.assertEqual(lines[0], "1", r.stdout)
        self.assertIn("error: The other end is closed.", r.stdout)  # IoError.BrokenPipe's `{}`

    @gap("compiler/src/driver/build/TODO.md", "start-up: leak check flag, closed stdout and SIGPIPE")
    def test_stdout_closed(self):
        r = subprocess.run(["/bin/sh", "-c", f"'{self.exe}' closed >&-; echo status $?"], capture_output=True,
                           text=True, timeout=60)
        self.assertIn("status 1", r.stdout)
        self.assertIn("error: Any other operating-system error", r.stderr)  # IoError.Os's `{}`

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
                             stdin=subprocess.PIPE, text=True)
        try:
            assert p.stderr is not None
            line = p.stderr.readline()
            self.assertEqual(line.strip(), "spawned")
            ps = subprocess.run(["ps", "--ppid", str(p.pid), "-o", "pid=,stat="], capture_output=True, text=True,
                                timeout=30)
            self.assertEqual(ps.stdout.strip(), "", ps.stdout)
        finally:
            if p.stdin is not None:
                p.stdin.close()  # the program was waiting for this
            p.wait(timeout=60)
            if p.stderr is not None:
                p.stderr.close()
        self.assertEqual(p.returncode, 0)

    def test_stdin_from_dev_null_reads_zero(self):
        self.assertEqual(self.kind("stdin"), "stdin: 0\nok")


LEAKS = """import std.mem
import std.mem.Box

fn run(env: &Env) !void {
    let b = Box(u32).init(env.allocator(), 1)?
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
    @gap("compiler/src/driver/build/TODO.md", "start-up: leak check flag, closed stdout and SIGPIPE")
    def test_flag_and_manifest(self):
        with tempfile.TemporaryDirectory(prefix="charmi-5f-leak-") as tmp:
            src = os.path.join(tmp, "leaks.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(LEAKS)
            exe = os.path.join(tmp, "leaks")
            r = charmi(["build", src, "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            run = subprocess.run([exe], capture_output=True, text=True, timeout=60)
            self.assertEqual((run.returncode, run.stderr), (0, ""))   # unchecked by default
            r = charmi(["build", src, "--leak-check", "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            run = subprocess.run([exe], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 1)
            self.assertEqual(run.stderr, "error: 1 allocations (4 bytes) still live at exit\n")
            # `charmi run --leak-check` passes the flag to the build.
            r = charmi(["run", src, "--leak-check"])
            self.assertEqual(r.returncode, 1)
            self.assertIn("still live at exit", r.stderr)
            # A `main` cannot reach the process allocator: no change.
            plain = os.path.join(tmp, "plain.charmi")
            with open(plain, "w", encoding="utf-8") as f:
                f.write("pub fn main() i32 { 0 }\n")
            r = charmi(["run", plain, "--leak-check"])
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_manifest_value_must_be_a_bool(self):
        with tempfile.TemporaryDirectory(prefix="charmi-5f-toml-") as tmp:
            os.makedirs(os.path.join(tmp, "src"))
            with open(os.path.join(tmp, "charmi.toml"), "w") as f:
                f.write('[package]\nname = "t"\n\n[build]\nleak_check = "yes"\n')
            with open(os.path.join(tmp, "src", "main.charmi"), "w") as f:
                f.write("pub fn main() void {}\n")
            r = charmi(["check", "--error-format=short"], cwd=tmp)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("K0001", r.stderr)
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

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_f0204_for_darwin(self):
        # `aarch64-apple-darwin` builds std.fs; x86-64
        # macOS and Windows stay F0204.
        obj = os.path.join(self.tmp.name, "x.o")
        r = charmi(["build", self.src, "--target", "aarch64-apple-darwin", "--emit-obj", obj])
        self.assertEqual(r.returncode, 0, r.stderr)
        for triple in ("x86_64-apple-darwin", "x86_64-pc-windows-msvc"):
            r = charmi(["build", self.src, "--target", triple, "-o", os.path.join(self.tmp.name, "x")])
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("error[F0204]", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_same_constants_on_aarch64(self):
        # The open flags and the stat calls are the same in the IR for both
        # Linux targets; `struct stat`'s layout is each target's C headers'
        # (sys.c_layout,: glibc's st_mode at 24 on x86-64, 16 on aarch64).
        found = []
        for triple in ("x86_64-unknown-linux-llvm", "aarch64-unknown-linux-llvm"):
            out = os.path.join(self.tmp.name, triple + ".ll")
            r = charmi(["build", self.src, "--target", triple, "--emit-llvm=" + out, "-o",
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


class FixerMessageTests(unittest.TestCase):
    """Messages fixed in the 5f review."""

    def check(self, text: str) -> str:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.charmi")
            with open(path, "w") as f:
                f.write(text)
            r = charmi(["check", path])
        return r.stderr

    @gap("compiler/src/sema/consteval/TODO.md", "compile-time memory and values: C0003, T0011 where the program is valid")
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

    @gap("compiler/src/driver/build/TODO.md", "start-up: leak check flag, closed stdout and SIGPIPE")
    def test_user_env_note_said_once(self):
        out = self.check("const Env = struct { x: u32 }\npub fn main(env: Env) void { }\n")
        self.assertIn("not `Env` (a type of the program's own)", out)
        self.assertEqual(out.count("std.env's `Env`"), 1, out)


if __name__ == "__main__":
    unittest.main()
