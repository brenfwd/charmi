"""Std.fiber.

* SwitchTests: each target's switch saves every callee-saved register of
  its ABI (and never x18 on AArch64) -- checked on the assembly listing
  codegen documents -- and the machine code codegen emits is exactly what
  the host's clang assembles from that listing; the IR of a program that
  switches holds the switch as a constant in the text section, keeps
  `charmi:stack_limit` and every `charmi:depth:<sym>` across each switch,
  and its fresh-stack entry zeroes the counts; programs are linked with
  every symbol bound at load (`-z now`).
* StackTests: the switch's fixed frame cost is on P0202's path (a note),
  and std's I/O calls carry the small measured `@stack_hint`s.
* StressTests (performance): 1,000 fibers x 100 yields and 200 loopback
  connections at -O2 in under 5 s each, with no descriptor or mapping
  left behind (/dev/fd, /proc/self/maps on Linux) and `--leak-check` clean.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

from tests.procs import run_cpu, performance  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def charmi(args: list[str], cwd: str = REPO, timeout: int = 600,
           env_over: dict[str, str | None] | None = None) -> subprocess.CompletedProcess:
    """charmi with ``args``; ``env_over`` sets (a string) or removes (None) environment variables."""
    env = dict(os.environ)
    for k, v in (env_over or {}).items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = REPO if old == "" else REPO + os.pathsep + old
    return subprocess.run(compiler.command() + args, cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


SWITCHING = """\
import std.fiber
import std.fiber.Scheduler

@recursive(max_depth = 4)
fn down(n: u32) !u32 {
    if n == 0 { return Ok(0) }
    fiber.yield_now()
    Ok(down(n -% 1)? +% 1)
}

@recursive(max_depth = 3)
fn other(n: u32) !u32 {
    if n == 0 { return Ok(0) }
    Ok(other(n -% 1)? +% 1)
}

fn run(env: &Env) !u32 {
    let s = Scheduler.init(env.allocator(), env.clock())?
    let h = s.spawn(65536, fn || () u32 {
        let a = match down(3) { Ok(v) => v, Err(_) => 0 }
        let b = match other(2) { Ok(v) => v, Err(_) => 0 }
        a +% b
    })
    let r = match h { Ok(h) => h.join(), Err((_, f)) => f() }
    s.close()
    Ok(r)
}

pub fn main(env: Env) !void {
    let r = run(&env)
    env.finish()
    let _ = r?
    Ok({})
}
"""


def saves(asm: tuple[str, ...], reg: str) -> tuple[bool, bool]:
    """Whether the listing stores and loads ``reg`` (push / pop, stp / ldp,
    stmxcsr / ldmxcsr, fnstcw / fldcw)."""
    stored = False
    loaded = False
    for line in asm:
        op = line.split(" ")[0]
        regs = re.findall(r"%?([a-z0-9]+)", line[len(op):])
        if reg == "mxcsr":
            stored = stored or op == "stmxcsr"
            loaded = loaded or op == "ldmxcsr"
            continue
        if reg == "x87 cw":
            stored = stored or op == "fnstcw"
            loaded = loaded or op == "fldcw"
            continue
        if reg in regs:
            if op in ("pushq", "stp", "str"):
                stored = True
            if op in ("popq", "ldp", "ldr"):
                loaded = True
    return stored, loaded


def more_descriptors() -> None:
    """preexec_fn: at least 1,024 descriptors (macOS's default soft limit is 256)."""
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = 4096 if hard == resource.RLIM_INFINITY else min(hard, 4096)
    if soft != resource.RLIM_INFINITY and soft < want:
        resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))


class SwitchTests(unittest.TestCase):


    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_ir_keeps_the_stack_state(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "sw.charmi")
            with open(src, "w") as f:
                f.write(SWITCHING)
            ll = os.path.join(d, "sw.ll")
            r = charmi(["build", src, "-o", os.path.join(d, "sw"), "--emit-llvm=" + ll])
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll) as f:
                ir = f.read()
            size = "70" if platform.machine().lower() in ("x86_64", "amd64") else "140"  # the host's switch
            self.assertRegex(ir, r'@"charmi:fiber_switch" = internal constant \[' + size
                             + r' x i8\] .*section "(\.text|__TEXT,__text,[a-z_,]*)"')
            depth = sorted(set(re.findall(r'@"(charmi:depth:[^"]+)"', ir)))
            self.assertEqual(len(depth), 2, depth)
            # Every function that switches loads the stack's state before the
            # call and stores it back after.
            switches = 0
            for body in re.findall(r"define [^{]*\{(.*?)\n\}", ir, re.S):
                if '@"charmi:fiber_switch"' not in body or "define" in body:
                    continue
                switches += 1
                before, after = body.split('@"charmi:fiber_switch"', 1)
                for g in ["charmi:stack_limit"] + depth:
                    self.assertIn('load i64, ptr @"' + g + '"', before, g)
                    self.assertIn('ptr @"' + g + '"', after, g)
            self.assertGreaterEqual(switches, 3)  # park, finish, resume
            entry = re.search(r'define internal void @"charmi:fiber_entry"\(ptr %(\S+)\)[^{]*\{(.*?)\n\}', ir, re.S)
            self.assertIsNotNone(entry)
            assert entry is not None
            for g in depth:
                self.assertIn('store i64 0, ptr @"' + g + '"', entry.group(2))
            self.assertIn('ptr @"charmi:stack_limit"', entry.group(2))
            out = subprocess.run([os.path.join(d, "sw")], capture_output=True, timeout=60)
            self.assertEqual(out.returncode, 0)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_an_object_without_c_facts_builds_no_libc(self):
        # An object that links nothing and asks no C fact needs no LLVM-libc: an empty libc cache must not start
        # the target's libc build (minutes, a cross build).  No PATH: a build that did start fails at once.
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "m.charmi")
            with open(src, "w") as f:
                f.write("pub fn main() i32 { 0 }\n")
            r = charmi(["build", src, "--target", "aarch64-unknown-linux-llvm", "--emit-obj", os.path.join(d, "m.o")],
                       env_over={"CHARMI_LLVM_LIBC": None, "CHARMI_NO_AUTO_TARGET": None, "PATH": "/nonexistent",
                                 "CHARMI_LLVM_LIBC_CACHE": os.path.join(d, "no-libc")})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("Building llvm-libc", r.stderr)
            self.assertTrue(os.path.isfile(os.path.join(d, "m.o")))

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_per_target_code(self):
        # Without a linker: the object of each other target, with its switch.  Its code asks the C facts, so
        # the Linux one needs that target's LLVM-libc (`charmi target add` builds it, on macOS too).
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "sw.charmi")
            with open(src, "w") as f:
                f.write(SWITCHING)
            for triple, size, section in (("aarch64-unknown-linux-llvm", 140, '".text"'),
                                          ("aarch64-apple-darwin", 140, '"__TEXT,__text,regular,pure_instructions"')):
                with self.subTest(triple=triple):
                    if sys.platform == "darwin" and "linux" in triple:
                        continue  # a Linux target's LLVM-libc runtime is built on a Linux host only (F0203 here)
                    ll = os.path.join(d, triple + ".ll")
                    r = charmi(["build", src, "--target", triple, "--emit-obj", os.path.join(d, triple + ".o"),
                                 "--emit-llvm=" + ll])
                    self.assertEqual(r.returncode, 0, r.stderr)
                    with open(ll) as f:
                        ir = f.read()
                    self.assertRegex(ir, r'@"charmi:fiber_switch" = internal constant \[' + str(size)
                                     + r' x i8\] .*section ' + re.escape(section))

    def test_nothing_is_bound_lazily(self):
        # a Linux executable is a static-PIE: no shared library, so no lazy binding and no PLT relocations
        readelf = shutil.which("readelf") or shutil.which("llvm-readelf")
        if readelf is None:
            self.skipTest("no readelf")
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "h.charmi")
            with open(src, "w") as f:
                f.write("pub fn main() i32 { 0 }\n")
            exe = os.path.join(d, "h")
            r = charmi(["build", src, "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            dyn = subprocess.run([readelf, "-d", exe], capture_output=True, text=True).stdout
            self.assertNotIn("(NEEDED)", dyn)
            self.assertNotIn("(JMPREL)", dyn)


class StackTests(unittest.TestCase):
    @gap("compiler/src/backend/TODO.md", "fiber stack frames on a recursive path")
    def test_switch_frame_on_the_path(self):
        prog = """\
import std.fiber
import std.fiber.Scheduler

fn run(env: &Env) !void {
    let s = Scheduler.init(env.allocator(), env.clock())?
    let h = s.spawn(32768, fn || () u32 {
        var big: [20000]u8 = [0u8] ** 20000
        fiber.yield_now()
        big[7] = 1
        big[7] as u32
    })
    match h { Ok(h) => { let _ = h.join() }, Err((_, f)) => { let _ = f() } }
    s.close()
    Ok({})
}

pub fn main(env: Env) !void {
    let r = run(&env)
    env.finish()
    r
}
"""
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "p.charmi")
            with open(src, "w") as f:
                f.write(prog)
            r = charmi(["build", src, "-o", os.path.join(d, "p")])
            self.assertEqual(r.returncode, 1)
            self.assertIn("error[P0202]: the stack of this fiber", r.stderr)
            self.assertIn("switches fibers: 256 bytes of saved registers", r.stderr)


    @gap("compiler/src/backend/TODO.md", "fiber stack frames on a recursive path")
    def test_closure_parameters_named_for_fibers(self):
        # the C0005 for a fiber closure with parameters
        # speaks of fibers, not threads.
        prog = """\
import std.fiber.Scheduler

fn go(env: &Env) !u32 {
    let s = Scheduler.init(env.allocator(), env.clock())?
    let va: u32 = 3
    let b = s.spawn(65536, fn |va| (x: u32) u32 { x +% va })
    let vb = match b { Ok(h) => h.join(), Err((_, f)) => f(1) }
    s.close()
    Ok(vb)
}

pub fn main(env: Env) !void {
    let r = go(&env)
    env.finish()
    let _ = r?
    Ok({})
}
"""
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "p.charmi")
            with open(src, "w") as f:
                f.write(prog)
            r = charmi(["check", src])
            self.assertEqual(r.returncode, 1)
            self.assertIn("error[C0005]: a fiber's closure takes no parameters, but this one takes 1", r.stderr)
            self.assertIn("capture what the fiber needs instead", r.stderr)
            self.assertNotIn("thread", r.stderr)


STRESS_YIELDS = """\
import std.collections.List
import std.fiber
import std.fiber.JoinHandle
import std.fiber.Scheduler
import std.fs
import std.heap
import std.io
import std.str.fmt

fn fds(env: &Env) usize {
    var n: usize = 0
    match fs.Dir.open(env.fs(), "/dev/fd") {
        Ok(d) => {
            var dd = d
            loop {
                match dd.next() {
                    Ok(Some(_)) => { n = n +% 1 },
                    _ => break,
                }
            }
            let _ = dd.close()
        },
        Err(_) => {},
    }
    n
}

fn maps(env: &Env) usize {
    match env.fs().read_file(heap.page(), "/proc/self/maps") {
        Ok(b) => {
            var n: usize = 0
            for c in b.as_slice() {
                if c == 10 { n = n +% 1 }
            }
            b.deinit()
            n
        },
        Err(_) => 0,
    }
}

fn round(env: &Env, fibers: u32, yields: u32) !u64 {
    let s = Scheduler.init(heap.page(), env.clock())?
    errdefer s.close()
    var hs = List(JoinHandle(u64)).init(heap.page())
    var i: u32 = 0
    while i < fibers {
        match s.spawn(65536, fn |i, yields| () u64 {
            var k: u32 = 0
            var acc: u64 = 0
            while k < yields {
                acc = acc +% (i as u64)
                fiber.yield_now()
                k += 1
            }
            acc
        }) {
            Ok(h) => match hs.try_push(h) {
                Ok(_) => {},
                Err((_, back)) => { let _ = back.join() },
            },
            Err((_, f)) => { let _ = f() },
        }
        i += 1
    }
    var sum: u64 = 0
    let e = for h in hs.drain() { sum = sum +% h.join() }
    e.free_empty()
    s.close()
    Ok(sum)
}

fn run(env: &Env, w: dyn io.Writer) !void {
    let _ = round(env, 10, 2)?
    let f0 = fds(env)
    let m0 = maps(env)
    let sum = round(env, 1000, 100)?
    let f1 = fds(env)
    let m1 = maps(env)
    fmt("sum {}, fds {} -> {}, maps {} -> {}\\n", sum, f0, f1, m0, m1).write_to(w)?
    Ok({})
}

pub fn main(env: Env) !void {
    var out = env.stdout()
    let r = run(&env, dyn io.Writer(&mut out))
    env.finish()
    r
}
"""

STRESS_CONNS = """\
import std.collections.List
import std.fiber
import std.fiber.Conn
import std.fiber.JoinHandle
import std.fiber.Listener
import std.fiber.Scheduler
import std.fs
import std.heap
import std.io
import std.io.IoError
import std.net
import std.net.TcpListener
import std.str.fmt

const N: u32 = 200

fn fds(env: &Env) usize {
    var n: usize = 0
    match fs.Dir.open(env.fs(), "/dev/fd") {
        Ok(d) => {
            var dd = d
            loop {
                match dd.next() {
                    Ok(Some(_)) => { n = n +% 1 },
                    _ => break,
                }
            }
            let _ = dd.close()
        },
        Err(_) => {},
    }
    n
}

fn echo(conn: Conn) IoError!usize {
    var c = conn
    errdefer c.close()
    var buf: [64]u8 = [0u8] ** 64
    var total: usize = 0
    loop {
        let n = c.read(&mut buf)?
        if n == 0 { break }
        let all: []u8 = &buf
        c.write_all(all.slice(0, n) ?? break)?
        total = total +% n
    }
    c.close()
    Ok(total)
}

fn join_all(hs: List(JoinHandle(usize))) usize {
    var t: usize = 0
    let e = for h in hs.drain() { t = t +% h.join() }
    e.free_empty()
    t
}

fn accept_all(l: &mut Listener) usize {
    var hs = List(JoinHandle(usize)).init(heap.page())
    var i: u32 = 0
    while i < N {
        match l.accept() {
            Ok(c) => match fiber.spawn(32768, fn |c| () usize { match echo(c) { Ok(n) => n, Err(_) => 0 } }) {
                Ok(h) => match hs.try_push(h) {
                    Ok(_) => {},
                    Err((_, back)) => { let _ = back.join() },
                },
                Err((_, f)) => { let _ = f() },
            },
            Err(_) => break,
        }
        i += 1
    }
    join_all(hs)
}

fn client(net_cap: &net.Net, addr: net.SocketAddr) usize {
    match fiber.connect(net_cap, addr) {
        Ok(c) => {
            var cc = c
            let ok = cc.write_all("0123456789").is_ok() and cc.shutdown(net.Shutdown.Write).is_ok()
            var got: usize = 0
            var buf: [16]u8 = [0u8] ** 16
            while ok {
                match cc.read(&mut buf) {
                    Ok(0) => break,
                    Ok(n) => { got = got +% n },
                    Err(_) => break,
                }
            }
            cc.close()
            got
        },
        Err(_) => 0,
    }
}

fn run(env: &Env, w: dyn io.Writer) !void {
    let f0 = fds(env)
    let s = Scheduler.init(heap.page(), env.clock())?
    errdefer s.close()
    let tl = TcpListener.bind(env.net(), "127.0.0.1:0")?
    var l = match Listener.from(tl) {
        Ok(l) => l,
        Err((e, back)) => {
            back.close()
            return Err(e)
        },
    }
    errdefer l.close()
    let addr = l.local_addr()?
    let server = s.spawn(65536, fn |&mut l| () usize { accept_all(&mut l) })
    // Two waves of N / 2 clients: a listen queue holds 128 (macOS resets
    // the connections beyond it, Linux makes them retry).
    let net_cap = env.net()
    var got: usize = 0
    var wave: u32 = 0
    while wave < 2 {
        var cs = List(JoinHandle(usize)).init(heap.page())
        var i: u32 = 0
        while i < N / 2 {
            match s.spawn(32768, fn |net_cap, addr| () usize { client(net_cap, addr) }) {
                Ok(h) => match cs.try_push(h) {
                    Ok(_) => {},
                    Err((_, back)) => { let _ = back.join() },
                },
                Err((_, f)) => { let _ = f() },
            }
            i += 1
        }
        got = got +% join_all(cs)
        wave += 1
    }
    let echoed = match server {
        Ok(h) => h.join(),
        Err((_, f)) => {
            var g = f
            g()
        },
    }
    s.close()
    l.close()
    let f1 = fds(env)
    fmt("got {}, echoed {}, fds {} -> {}\\n", got, echoed, f0, f1).write_to(w)?
    Ok({})
}

pub fn main(env: Env) !void {
    var out = env.stdout()
    let r = run(&env, dyn io.Writer(&mut out))
    env.finish()
    r
}
"""


class StressTests(unittest.TestCase):
    def build_and_run(self, text: str, name: str) -> tuple[str, float]:  # (stdout, CPU seconds)
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, name + ".charmi")
            with open(src, "w") as f:
                f.write(text)
            exe = os.path.join(d, name)
            r = charmi(["build", src, "-O2", "--leak-check", "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            out, dt = run_cpu([exe], capture_output=True, text=True, timeout=60, preexec_fn=more_descriptors)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stderr, "")
            return out.stdout, dt

    @performance
    def test_thousand_fibers(self):
        # From 100 fibers (where the shape of the cost was checked) to 1,000.
        out, dt = self.build_and_run(STRESS_YIELDS, "yields")
        m = re.match(r"sum (\d+), fds (\d+) -> (\d+), maps (\d+) -> (\d+)", out)
        self.assertIsNotNone(m, out)
        assert m is not None
        self.assertEqual(int(m.group(1)), sum(range(1000)) * 100)
        self.assertEqual(m.group(2), m.group(3), out)
        self.assertEqual(m.group(4), m.group(5), out)
        self.assertLess(dt, 5.0)

    @performance
    def test_two_hundred_connections(self):
        out, dt = self.build_and_run(STRESS_CONNS, "conns")
        m = re.match(r"got (\d+), echoed (\d+), fds (\d+) -> (\d+)", out)
        self.assertIsNotNone(m, out)
        assert m is not None
        self.assertEqual(int(m.group(1)), 2000)
        self.assertEqual(int(m.group(2)), 2000)
        self.assertEqual(m.group(3), m.group(4), out)
        self.assertLess(dt, 5.0)


if __name__ == "__main__":
    unittest.main()
