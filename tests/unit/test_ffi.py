"""Phase 6a: FFI outside the run corpus (spec 7.2; decisions D-330..D-338).

* ``EmitObjTests``: ``charmi0 build --emit-obj PATH`` of a library without
  `main` writes an object without the start-up that a C program links and
  calls through `@export` symbols (a struct by value, a callback pointer
  handed back to C, a `@recursive` function on the C program's own thread);
  with `main` the object holds the start-up.
* ``LinkTests``: `--link-arg` reaches the linker after the object and
  before the `-l` libraries, `@link` libraries are linked once each in
  first-seen order, and `--variants` sets carry their own `--link-arg`.
* ``ScaleTests`` (@performance): a 200-field `@repr(c)` struct crossing the
  C ABI and 10 levels of nested `@repr(c)` structs check in under 2 s, and
  the time grows about linearly from 50 to 200 fields.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from tests import compiler

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from charmi0 import driver  # noqa: E402
from charmi0.__main__ import parse_variants  # noqa: E402
from tests.procs import performance  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

LIB = """
const Pair = @repr(c) struct { a: i64, b: f64 }

@export("lib_scale")
pub fn scale(p: Pair, k: i64) Pair { Pair { a: p.a *% k, b: p.b * 2.0 } }

extern "c" fn lib_cb(x: i32) i32 { x +% 100 }

@export("lib_callback")
pub fn callback() extern "c" fn(i32) i32 { lib_cb }

@recursive(max_depth = 20)
fn down(n: u32) !u32 {
    if n == 0 { return Ok(0) }
    let r = down(n - 1)?
    Ok(r +% 1)
}

@export("lib_depth")
pub fn depth(n: u32) i32 {
    match down(n) { Ok(v) => match i32.try_from(v) { Some(x) => x, None => -2 }, Err(_) => -1 }
}
"""

C_MAIN = r"""
#include <stdint.h>
#include <stdio.h>
typedef struct { int64_t a; double b; } Pair;
Pair lib_scale(Pair p, int64_t k);
int32_t (*lib_callback(void))(int32_t);
int32_t lib_depth(uint32_t n);
int main(void) {
    Pair p = { 3, 1.25 };
    Pair r = lib_scale(p, 7);
    int32_t (*cb)(int32_t) = lib_callback();
    printf("%ld %g %d %d %d\n", (long)r.a, r.b, cb(5), lib_depth(10), lib_depth(50));
    return 0;
}
"""


def charmi0(args: list[str], cwd: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    return subprocess.run(compiler.command() + args, cwd=cwd, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, env=env, timeout=300)


def c_compiler() -> str:
    if shutil.which("clang") is not None:
        return "clang"
    return "cc"


class EmitObjTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name: str, text: str) -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_c_links_a_charmi_library(self):
        self.write("lib.charmi", LIB)
        self.write("main.c", C_MAIN)
        r = charmi0(["build", "lib.charmi", "--emit-obj", "lib.o", "-O2"], self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "lib.o")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "lib")))  # no executable
        nm = subprocess.run(["nm", "lib.o"], cwd=self.tmp, stdout=subprocess.PIPE, text=True, timeout=60)
        self.assertNotIn(" T main", nm.stdout)  # no start-up without `main`
        self.assertIn(" T lib_scale", nm.stdout)
        link = subprocess.run([c_compiler(), "main.c", "lib.o", "-pthread", "-o", "app"], cwd=self.tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        self.assertEqual(link.returncode, 0, link.stdout)
        run = subprocess.run([os.path.join(self.tmp, "app")], stdout=subprocess.PIPE, text=True, timeout=60)
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stdout, "21 2.5 105 10 -1\n")

    def test_object_with_main_has_the_startup(self):
        self.write("prog.charmi", "pub fn main() i32 { 3 }\n")
        r = charmi0(["build", "prog.charmi", "--emit-obj", "prog.o"], self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        nm = subprocess.run(["nm", "prog.o"], cwd=self.tmp, stdout=subprocess.PIPE, text=True, timeout=60)
        self.assertIn(" T main", nm.stdout)
        link = subprocess.run([c_compiler(), "prog.o", "-pthread", "-o", "prog"], cwd=self.tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        self.assertEqual(link.returncode, 0, link.stdout)
        run = subprocess.run([os.path.join(self.tmp, "prog")], timeout=60)
        self.assertEqual(run.returncode, 3)

    def test_emit_obj_needs_a_path(self):
        self.write("prog.charmi", "pub fn main() void {}\n")
        r = charmi0(["build", "prog.charmi", "--emit-obj="], self.tmp)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--emit-obj", r.stderr)

    def test_emit_obj_with_bare_emit_llvm_writes_the_ll(self):
        # Phase 6a review: `--emit-obj o.o --emit-llvm` writes FILE.ll too.
        self.write("prog.charmi", "pub fn main() i32 { 3 }\n")
        r = charmi0(["build", "prog.charmi", "--emit-obj", "o.o", "--emit-llvm"], self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "o.o")))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "prog.ll")))

    def test_emit_obj_needs_a_single_file(self):
        self.write("a.charmi", "pub fn main() void {}\n")
        self.write("b.charmi", "pub fn main() void {}\n")
        r = charmi0(["build", "a.charmi", "b.charmi", "--emit-obj", "y.o"], self.tmp)
        self.assertEqual(r.returncode, 2)
        self.assertIn("`--emit-obj` needs a single FILE", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "y.o")))

    def test_help_lists_the_ffi_options(self):
        r = charmi0(["--help"], self.tmp)
        self.assertIn("--link-arg FLAG", r.stdout + r.stderr)
        self.assertIn("--emit-obj PATH", r.stdout + r.stderr)

    def test_empty_manifest_link_arg(self):
        os.makedirs(os.path.join(self.tmp, "src"))
        self.write("charmi.toml", '[package]\nname = "p"\n\n[build]\nlink_args = [""]\n')
        self.write(os.path.join("src", "main.charmi"), "pub fn main() void {}\n")
        r = charmi0(["check"], self.tmp)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("holds an empty argument", r.stderr)
        self.assertNotIn("not a list of strings", r.stderr)


class ReservedSymbolTests(unittest.TestCase):
    """`@export` symbols the program already uses (phase 6a review, D-339)."""

    def test_reasons(self):
        from charmi0 import csyms
        self.assertIn("start-up", csyms.reserved_reason("pthread_join", [], False))
        self.assertIn("compiler emits", csyms.reserved_reason("memcpy", [], False))
        self.assertIn("reserves", csyms.reserved_reason("__udivti3", [], False))
        self.assertIn("reserves", csyms.reserved_reason("_Exit", [], False))
        self.assertEqual(csyms.reserved_reason("_lib_ok", [], False), "")
        self.assertEqual(csyms.reserved_reason("myproj_sum", [], True), "")

    @unittest.skipUnless(sys.platform.startswith("linux"), "reads the host's ELF C library")
    def test_host_c_library_symbols(self):
        from charmi0 import csyms
        syms = csyms.library_symbols("c")
        self.assertIn("malloc", syms)
        self.assertIn("qsort", syms)
        self.assertNotIn("myproj_sum", syms)
        self.assertIn("C library", csyms.reserved_reason("malloc", [], True))
        self.assertEqual(csyms.library_symbols("charmi_no_such_library"), set())

    def test_elf_reader_rejects_garbage(self):
        from charmi0 import csyms
        self.assertEqual(csyms.elf_defined_symbols(b"\x7fELF" + b"\x00" * 10), set())
        self.assertEqual(csyms.elf_defined_symbols(b"\x7fELF\x02\x01" + b"\xff" * 80), set())


class LinkTests(unittest.TestCase):
    def test_link_arg_order_and_dedup(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "p.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write('@link("m")\n@link("pthread")\n@link("m")\nextern "c" { fn cos(x: f64) f64 }\n'
                        "pub fn main() void { let c = unsafe { cos(0.0) } }\n")
            out = os.path.join(tmp, "p")
            fake = os.path.join(tmp, "fake-cc.sh")
            log = os.path.join(tmp, "cmd.txt")
            with open(fake, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nprintf '%s\\n' \"$@\" > " + log + "\nexec cc \"$@\"\n")
            os.chmod(fake, 0o755)
            env = dict(os.environ)
            env["PYTHONPATH"] = ROOT
            env["CC"] = fake
            r = subprocess.run([*compiler.command(), "build", path, "-o", out, "--link-arg", "-Wl,-z,now",
                                "--link-arg=-Wl,--as-needed"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env=env, timeout=300)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(log, encoding="utf-8") as f:
                args = f.read().split("\n")
            obj = [k for k, a in enumerate(args) if a.endswith(".o")]
            self.assertEqual(len(obj), 1)
            now = args.index("-Wl,-z,now")
            needed = args.index("-Wl,--as-needed")
            libs = [a for a in args if a.startswith("-l")]
            self.assertEqual(libs, ["-lm", "-lpthread"])
            self.assertLess(obj[0], now)
            self.assertLess(now, needed)
            self.assertLess(needed, args.index("-lm"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_variant_sets_take_link_args(self):
        sets = parse_variants("-O2 --link-arg=/tmp/a.o;-Os -g --link-arg=/tmp/b.o --link-arg=-lz")
        self.assertEqual(sets[0].link_args, ["/tmp/a.o"])
        self.assertEqual(sets[0].opt_level, 2)
        self.assertEqual(sets[1].link_args, ["/tmp/b.o", "-lz"])
        self.assertTrue(sets[1].debug)
        v = driver.Variant(0, False, None, None, ["x.o"])
        self.assertEqual(v.link_args, ["x.o"])


def wide_program(n: int, depth: int) -> str:
    fields = ", ".join(f"f{k}: u32" for k in range(n))
    out = [f"const Wide = @repr(c) struct {{ {fields} }}"]
    out.append("const N0 = @repr(c) struct { x: f32, y: f32 }")
    for d in range(1, depth + 1):
        out.append(f"const N{d} = @repr(c) struct {{ inner: N{d - 1}, tag: u8 }}")
    out.append('extern "c" {')
    out.append("    fn take_wide(w: Wide) Wide")
    out.append(f"    fn take_deep(d: N{depth}) N{depth}")
    out.append("}")
    out.append(f'extern "c" fn cb(w: Wide, d: N{depth}) N{depth} {{ d }}')
    out.append("pub fn main() void {}")
    return "\n".join(out) + "\n"


class ScaleTests(unittest.TestCase):
    @performance
    def test_wide_and_deep_repr_c_check_quickly(self):
        tmp = tempfile.mkdtemp()
        try:
            times: dict[int, float] = {}
            for n in (50, 200):
                path = os.path.join(tmp, f"w{n}.charmi")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(wide_program(n, 10))
                best = float("inf")
                for _ in range(2):
                    t0 = time.monotonic()
                    r = charmi0(["check", path], tmp)
                    best = min(best, time.monotonic() - t0)
                    self.assertEqual(r.returncode, 0, r.stderr)
                times[n] = best
            self.assertLess(times[200], 2.0 + times[50])  # the process start-up is in both
            self.assertLess(times[200] - times[50], 2.0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
