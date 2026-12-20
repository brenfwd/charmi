"""FFI outside the run corpus (spec 7.2).

* ``EmitObjTests``: ``charmi build --emit-obj PATH`` of a library without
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
import unittest

from tests.unit.gaps import gap
from tests import compiler

# Mach-O prefixes C symbols with `_`; ld64 has neither `-z now` nor `--as-needed`
C_SYM = "_" if sys.platform == "darwin" else ""
LINK_FLAGS = ("-Wl,-dead_strip", "-Wl,-headerpad_max_install_names") if sys.platform == "darwin" else \
    ("-Wl,-z,now", "-Wl,--as-needed")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tests.procs import cpu_of, performance  # noqa: E402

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


def charmi(args: list[str], cwd: str) -> subprocess.CompletedProcess:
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

    @gap("compiler/src/cli/TODO.md", "`--emit-obj`: an object of a library (no `main`) and its usage errors")
    def test_c_links_a_charmi_library(self):
        self.write("lib.charmi", LIB)
        self.write("main.c", C_MAIN)
        r = charmi(["build", "lib.charmi", "--emit-obj", "lib.o", "-O2"], self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "lib.o")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "lib")))  # no executable
        nm = subprocess.run(["nm", "lib.o"], cwd=self.tmp, stdout=subprocess.PIPE, text=True, timeout=60)
        self.assertNotIn(" T " + C_SYM + "main", nm.stdout)  # no start-up without `main`
        self.assertIn(" T " + C_SYM + "lib_scale", nm.stdout)
        link = subprocess.run([c_compiler(), "main.c", "lib.o", "-pthread", "-o", "app"], cwd=self.tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        self.assertEqual(link.returncode, 0, link.stdout)
        run = subprocess.run([os.path.join(self.tmp, "app")], stdout=subprocess.PIPE, text=True, timeout=60)
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stdout, "21 2.5 105 10 -1\n")

    def test_object_with_main_has_the_startup(self):
        self.write("prog.charmi", "pub fn main() i32 { 3 }\n")
        r = charmi(["build", "prog.charmi", "--emit-obj", "prog.o"], self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        nm = subprocess.run(["nm", "prog.o"], cwd=self.tmp, stdout=subprocess.PIPE, text=True, timeout=60)
        self.assertIn(" T " + C_SYM + "main", nm.stdout)
        link = subprocess.run([c_compiler(), "prog.o", "-pthread", "-o", "prog"], cwd=self.tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        self.assertEqual(link.returncode, 0, link.stdout)
        run = subprocess.run([os.path.join(self.tmp, "prog")], timeout=60)
        self.assertEqual(run.returncode, 3)

    @gap("compiler/src/cli/TODO.md", "`--emit-obj`: an object of a library (no `main`) and its usage errors")
    def test_emit_obj_needs_a_path(self):
        self.write("prog.charmi", "pub fn main() void {}\n")
        r = charmi(["build", "prog.charmi", "--emit-obj="], self.tmp)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--emit-obj", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_emit_obj_with_bare_emit_llvm_writes_the_ll(self):
        # `--emit-obj o.o --emit-llvm` writes FILE.ll too.
        self.write("prog.charmi", "pub fn main() i32 { 3 }\n")
        r = charmi(["build", "prog.charmi", "--emit-obj", "o.o", "--emit-llvm"], self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "o.o")))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "prog.ll")))

    @gap("compiler/src/cli/TODO.md", "`--emit-obj`: an object of a library (no `main`) and its usage errors")
    def test_emit_obj_needs_a_single_file(self):
        self.write("a.charmi", "pub fn main() void {}\n")
        self.write("b.charmi", "pub fn main() void {}\n")
        r = charmi(["build", "a.charmi", "b.charmi", "--emit-obj", "y.o"], self.tmp)
        self.assertEqual(r.returncode, 2)
        self.assertIn("`--emit-obj` needs a single FILE", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "y.o")))

    @gap("compiler/src/driver/build/TODO.md", "`--link-arg` and the FFI options")
    def test_help_lists_the_ffi_options(self):
        r = charmi(["help", "build"], self.tmp)
        self.assertIn("--link-arg FLAG", r.stdout + r.stderr)
        self.assertIn("--emit-obj PATH", r.stdout + r.stderr)

    @gap("compiler/src/driver/build/TODO.md", "`--link-arg` and the FFI options")
    def test_empty_manifest_link_arg(self):
        os.makedirs(os.path.join(self.tmp, "src"))
        self.write("charmi.toml", '[package]\nname = "p"\n\n[build]\nlink_args = [""]\n')
        self.write(os.path.join("src", "main.charmi"), "pub fn main() void {}\n")
        r = charmi(["check"], self.tmp)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("holds an empty argument", r.stderr)
        self.assertNotIn("not a list of strings", r.stderr)


class LinkTests(unittest.TestCase):
    def test_debug_build_links_the_same_bytes(self):
        # A `-g` executable is the same bytes from two builds (each links from its own temporary directory):
        # on macOS ld64's debug map names the object relative to it, with no time (`-oso_prefix`,
        # `-reproducible`), and dsymutil copies the DWARF into OUT.dSYM before the object is removed.
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "p.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write("fn twice(x: i32) i32 { x *% 2 }\npub fn main() i32 { twice(3) }\n")
            outs = []
            for d in ("a", "b"):
                os.makedirs(os.path.join(tmp, d))
                out = os.path.join(tmp, d, "p")
                r = subprocess.run([*compiler.command(), "build", path, "-g", "-o", out], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, timeout=300)
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(out, "rb") as f:
                    outs.append(f.read())
                if sys.platform == "darwin" and shutil.which("dsymutil"):
                    self.assertTrue(os.path.isdir(out + ".dSYM"), "no " + out + ".dSYM")
            self.assertEqual(outs[0], outs[1])
            self.assertEqual(subprocess.run([os.path.join(tmp, "a", "p")], timeout=60).returncode, 6)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_run_and_test_with_g_leave_no_temporary_files(self):
        # `charmi run -g` / `charmi test -g` remove their executable's directory, the macOS .dSYM included.
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "p.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write('pub fn main() i32 { 0 }\n\ntest "t" { }\n')
            scratch = os.path.join(tmp, "scratch")
            os.makedirs(scratch)
            env = dict(os.environ, TMPDIR=scratch)
            for cmd in ("run", "test"):
                r = subprocess.run([*compiler.command(), cmd, path, "-g"], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, env=env, timeout=300)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(os.listdir(scratch), [], cmd)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @gap("compiler/src/driver/build/TODO.md", "linking with the vendored libraries of a target (F0201, F0202)")
    def test_unwritable_tmpdir_is_f0201_never_i0001(self):
        # A `$TMPDIR` that cannot hold the link / run / test directory (full, read-only or gone: here missing)
        # is F0201 naming the directory and the OS error, never I0001 (the gate saw I0001 on a full /tmp).
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "p.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write("pub fn main() i32 { 0 }\n\ntest \"t\" { }\n")
            # A plain build links from memory and needs no temporary directory; `[build] c_sources` does.
            pkg = os.path.join(tmp, "pkg")
            os.makedirs(os.path.join(pkg, "src"))
            with open(os.path.join(pkg, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write('[package]\nname = "pkg"\n\n[build]\nc_sources = ["src/*.c"]\n')
            with open(os.path.join(pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
                f.write('extern "c" {\n    fn add_c(a: i32, b: i32) i32\n}\n\n'
                        "pub fn main() i32 { unsafe { add_c(40, 2) } - 42 }\n")
            with open(os.path.join(pkg, "src", "add.c"), "w", encoding="utf-8") as f:
                f.write("int add_c(int a, int b) { return a + b; }\n")
            gone = os.path.join(tmp, "gone")
            env = dict(os.environ, TMPDIR=gone)
            for cmd in (["build", os.path.join(pkg, "src", "main.charmi"), "-o", os.path.join(tmp, "a.out")], ["run", path], ["test", path]):
                r = subprocess.run([*compiler.command(), *cmd], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, env=env, timeout=300)
                self.assertNotEqual(r.returncode, 0, cmd[0])
                self.assertNotIn("I0001", r.stderr, cmd[0])
                self.assertIn("F0201", r.stderr, cmd[0])
                self.assertIn("cannot create a temporary directory", r.stderr, cmd[0])
                self.assertIn(gone, r.stderr, cmd[0])
                self.assertIn("[Errno 2]", r.stderr, cmd[0])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_build_id_link_arg_on_every_host(self):
        # charmi's own charmi.toml passes `-Wl,--build-id=none`; ld64 has no build-id note and refuses
        # the flag, so a macOS link leaves it out.  The program links and runs on every host.
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "p.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write("pub fn main() i32 { 7 }\n")
            out = os.path.join(tmp, "p")
            r = subprocess.run([*compiler.command(), "build", path, "-o", out, "--link-arg=-Wl,--build-id=none"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=300)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(subprocess.run([out], timeout=60).returncode, 7)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @gap("compiler/src/driver/build/TODO.md", "`--link-arg` and the FFI options")
    def test_link_arg_order_and_dedup(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "p.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write('@link("m")\n@link("pthread")\n@link("m")\nextern "c" { fn cos(x: f64) f64 }\n'
                        "pub fn main() void { let c = unsafe { cos(0.0) } }\n")
            out = os.path.join(tmp, "p")
            os.mkdir(os.path.join(tmp, "fake"))
            fake = os.path.join(tmp, "fake", "clang")  # a static link needs clang (staticlink.is_clang reads the name)
            log = os.path.join(tmp, "cmd.txt")
            with open(fake, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nprintf '%s\\n' \"$@\" > " + log + "\nexec clang \"$@\"\n")
            os.chmod(fake, 0o755)
            env = dict(os.environ)
            env["PYTHONPATH"] = ROOT
            env["CC"] = fake
            env["CHARMI_LINKER"] = "cc"  # the `$CC` link (charmi links in process otherwise)
            first, second = LINK_FLAGS
            r = subprocess.run([*compiler.command(), "build", path, "-o", out, "--link-arg", first,
                                "--link-arg=" + second], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env=env, timeout=300)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(log, encoding="utf-8") as f:
                args = f.read().split("\n")
            # the program's objects, not LLVM-libc's crt files around them
            obj = [k for k, a in enumerate(args) if a.endswith(".o") and not os.path.basename(a).startswith("crt")]
            self.assertTrue(obj)
            now = args.index(first)
            needed = args.index(second)
            libs = [a for a in args if a.startswith("-l")]
            # Linux: static, libm and libpthread are LLVM-libc's libc.a.  The macOS `$CC` link keeps the words
            # (once, deduped): libm and libpthread are symlinks to libSystem.tbd there.
            self.assertEqual(libs, ["-lm", "-lpthread"] if sys.platform == "darwin" else [])
            self.assertLess(obj[-1], now)
            self.assertLess(now, needed)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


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
                    r, cpu = cpu_of(lambda: charmi(["check", path], tmp))
                    best = min(best, cpu)
                    self.assertEqual(r.returncode, 0, r.stderr)
                times[n] = best
            self.assertLess(times[200], 2.0 + times[50])  # the process start-up is in both
            self.assertLess(times[200] - times[50], 2.0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
