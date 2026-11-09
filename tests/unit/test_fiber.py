"""Phase 6i: std.fiber (decisions D-391..D-400).

* SwitchTests: each target's switch saves every callee-saved register of
  its ABI (and never x18 on AArch64) -- checked on the assembly listing
  codegen documents -- and the machine code codegen emits is exactly what
  the host's clang assembles from that listing; the IR of a program that
  switches holds the switch as a constant in the text section, keeps
  `charmi:stack_limit` and every `charmi:depth:<sym>` across each switch,
  and its fresh-stack entry zeroes the counts; programs are linked with
  every symbol bound at load (`-z now`).
* StackTests: the switch's fixed frame cost is on P007's path (a note),
  and std's I/O calls carry the small measured `@stack_hint`s.
* StressTests (performance): 1,000 fibers x 100 yields and 200 loopback
  connections at -O2 in under 5 s each, with no descriptor or mapping
  left behind (/proc/self/fd, /proc/self/maps) and `--leak-check` clean.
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

from charmi0 import codegen
from tests.procs import performance  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def charmi0(args: list[str], cwd: str = REPO, timeout: int = 600) -> subprocess.CompletedProcess:
    env = dict(os.environ)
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


class SwitchTests(unittest.TestCase):
    def test_every_callee_saved_register(self):
        for asm, regs in ((codegen.FIBER_SWITCH_X86_64, codegen.FIBER_SAVED_X86_64),
                          (codegen.FIBER_SWITCH_AARCH64, codegen.FIBER_SAVED_AARCH64)):
            for reg in regs:
                with self.subTest(reg=reg):
                    self.assertEqual(saves(asm, reg), (True, True))
        self.assertEqual(set(codegen.FIBER_SAVED_X86_64),
                         {"rbx", "rbp", "r12", "r13", "r14", "r15", "mxcsr", "x87 cw"})
        want = {f"x{i}" for i in range(19, 31)} | {f"d{i}" for i in range(8, 16)}
        self.assertEqual(set(codegen.FIBER_SAVED_AARCH64), want)
        for line in codegen.FIBER_SWITCH_AARCH64:
            self.assertNotIn("x18", line)  # the macOS platform register

    def test_code_is_the_listing(self):
        clang = shutil.which("clang")
        if clang is None:
            self.skipTest("no clang to assemble the listing")
        objcopy = shutil.which("llvm-objcopy") or shutil.which("objcopy")
        if objcopy is None:
            self.skipTest("no objcopy")
        with tempfile.TemporaryDirectory() as d:
            for name, asm, code, target in (
                    ("x86", codegen.FIBER_SWITCH_X86_64, codegen.FIBER_SWITCH_X86_64_CODE, "x86_64-linux-gnu"),
                    ("a64", codegen.FIBER_SWITCH_AARCH64, codegen.FIBER_SWITCH_AARCH64_CODE, "aarch64-linux-gnu")):
                src = os.path.join(d, name + ".s")
                with open(src, "w") as f:
                    f.write(".text\n")
                    for line in asm:
                        f.write(line.replace("$$", "$") + "\n")
                obj = os.path.join(d, name + ".o")
                r = subprocess.run([clang, "--target=" + target, "-c", src, "-o", obj], capture_output=True, text=True)
                if r.returncode != 0:
                    self.skipTest("clang cannot assemble for " + target + ": " + r.stderr)
                binf = os.path.join(d, name + ".bin")
                subprocess.run([objcopy, "-O", "binary", "--only-section=.text", obj, binf], check=True)
                with open(binf, "rb") as f:
                    self.assertEqual(f.read(), code, name)

    def test_ir_keeps_the_stack_state(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "sw.charmi")
            with open(src, "w") as f:
                f.write(SWITCHING)
            ll = os.path.join(d, "sw.ll")
            r = charmi0(["build", src, "-o", os.path.join(d, "sw"), "--emit-llvm=" + ll])
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll) as f:
                ir = f.read()
            self.assertRegex(ir, r'@"charmi:fiber_switch" = internal constant \[70 x i8\] .*section "\.text"')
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

    def test_per_target_code(self):
        # Without a linker: the object of each other target, with its switch.
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "sw.charmi")
            with open(src, "w") as f:
                f.write(SWITCHING)
            for triple, size, section in (("aarch64-unknown-linux-gnu", 140, '".text"'),
                                          ("aarch64-apple-darwin", 140, '"__TEXT,__text,regular,pure_instructions"')):
                with self.subTest(triple=triple):
                    ll = os.path.join(d, triple + ".ll")
                    r = charmi0(["build", src, "--target", triple, "--emit-obj", os.path.join(d, triple + ".o"),
                                 "--emit-llvm=" + ll])
                    self.assertEqual(r.returncode, 0, r.stderr)
                    with open(ll) as f:
                        ir = f.read()
                    self.assertRegex(ir, r'@"charmi:fiber_switch" = internal constant \[' + str(size)
                                     + r' x i8\] .*section ' + re.escape(section))

    def test_bound_at_load(self):
        readelf = shutil.which("readelf") or shutil.which("llvm-readelf")
        if readelf is None:
            self.skipTest("no readelf")
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "h.charmi")
            with open(src, "w") as f:
                f.write("pub fn main() i32 { 0 }\n")
            exe = os.path.join(d, "h")
            r = charmi0(["build", src, "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            dyn = subprocess.run([readelf, "-d", exe], capture_output=True, text=True).stdout
            self.assertTrue("BIND_NOW" in dyn or re.search(r"FLAGS_1.*NOW", dyn), dyn)


class StackTests(unittest.TestCase):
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
            r = charmi0(["build", src, "-o", os.path.join(d, "p")])
            self.assertEqual(r.returncode, 1)
            self.assertIn("error[P007]: the stack of this fiber", r.stderr)
            self.assertIn("switches fibers: 256 bytes of saved registers", r.stderr)

    def test_io_stack_hints(self):
        want = {"read", "write", "recv", "send", "poll", "close", "fcntl", "connect", "setsockopt", "getsockopt",
                "clock_gettime", "shutdown", "getsockname", "getpeername"}
        found: dict[str, str] = {}
        for rel in ("std/sys.charmi", "std/sys/linux.charmi", "std/sys/macos.charmi"):
            with open(os.path.join(REPO, rel)) as f:
                lines = f.read().split("\n")
            for i, line in enumerate(lines):
                m = re.match(r"\s+fn (\w+)\(", line)
                if m and i > 0:
                    h = re.match(r"\s+@stack_hint\((\d+)\)", lines[i - 1])
                    if h:
                        found[m.group(1)] = h.group(1)
        for name in sorted(want | {"accept4", "accept", "epoll_ctl", "epoll_wait", "kevent",
                                   "socket", "getpagesize", "sched_yield", "clock_nanosleep",
                                   "nanosleep", "__ulock_wait2", "__ulock_wake", "mmap", "munmap",
                                   "mprotect", "pthread_mutex_lock", "pthread_mutex_unlock",
                                   "pthread_cond_wait", "pthread_cond_timedwait", "pthread_cond_broadcast"}):
            self.assertEqual(found.get(name), "2048", name)
        # the C library's errno function (std.sys.errno_slot's intrinsic, D-457)
        from charmi0 import callgraph
        self.assertEqual(callgraph.ERRNO_STACK, 2048)

    def test_closure_parameters_named_for_fibers(self):
        # Phase 6i review #7: the C011 for a fiber closure with parameters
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
            r = charmi0(["check", src])
            self.assertEqual(r.returncode, 1)
            self.assertIn("error[C011]: a fiber's closure takes no parameters, but this one takes 1", r.stderr)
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
    match fs.Dir.open(env.fs(), "/proc/self/fd") {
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
    match env.fs().read_file("/proc/self/maps", heap.page()) {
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
    match fs.Dir.open(env.fs(), "/proc/self/fd") {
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
    var cs = List(JoinHandle(usize)).init(heap.page())
    let net_cap = env.net()
    var i: u32 = 0
    while i < N {
        match s.spawn(32768, fn |net_cap, addr| () usize { client(net_cap, addr) }) {
            Ok(h) => match cs.try_push(h) {
                Ok(_) => {},
                Err((_, back)) => { let _ = back.join() },
            },
            Err((_, f)) => { let _ = f() },
        }
        i += 1
    }
    let got = join_all(cs)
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
    def build_and_run(self, text: str, name: str) -> tuple[str, float]:
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, name + ".charmi")
            with open(src, "w") as f:
                f.write(text)
            exe = os.path.join(d, name)
            r = charmi0(["build", src, "-O2", "--leak-check", "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            t0 = time.monotonic()
            out = subprocess.run([exe], capture_output=True, text=True, timeout=60)
            dt = time.monotonic() - t0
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
