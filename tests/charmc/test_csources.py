"""C sources and system libraries of ``[build]`` (phase 12h, D-2058..): ``c_sources``,
``c_include``, ``c_flags`` and ``system_libs`` from the outside, the object cache (one entry per C
file, keyed by the file, its headers, the flags and the ``pkg-config`` answer) and the errors (exact
text).  A fake ``pkg-config`` on PATH stands in for the real one, so no system library and no
network is needed.  A package without these keys builds as before (test_charmi_cmd covers it).

    uv run python -m unittest tests.charmc.test_csources   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_charmi_cmd import CharmiTest, TIMEOUT  # noqa: E402

MAIN = """extern "c" {
    fn add_c(a: i32, b: i32) i32
}

pub fn main(env: Env) !void {
    errdefer env.finish()
    var out = env.stdout()
    let v = unsafe { add_c(40, 2) }
    if v == 42 { out.print("42\\n")? } else { out.print("bad\\n")? }
    env.finish()
    Ok()
}
"""

TOML = """[package]
name = "app"

[build]
c_sources = ["src/*.c"]
c_include = ["include"]
c_flags = ["-DBASE=40"]
"""

ADD_C = """#include "add.h"
int add_c(int a, int b) { return a + b + (BASE - 40) + EXTRA; }
"""

ADD_H = "#define EXTRA 0\n"


def has_cc() -> bool:
    return bool(shutil.which("cc") or shutil.which("clang") or os.environ.get("CC"))


@unittest.skipUnless(has_cc(), "no C compiler on PATH")
class CSourcesTest(CharmiTest):
    def setUp(self) -> None:
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.log = os.path.join(self.tmp, "cc.log")
        # A C compiler that logs each compile (`-c`) before running the real one.
        real = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc")
        wrapper = os.path.join(self.bin, "cc-wrap")
        self.args_log = os.path.join(self.tmp, "cc-args.log")
        with open(wrapper, "w") as f:
            f.write('#!/bin/sh\n'
                    'case " $* " in *" -c "*)\n'
                    '  echo compile >> "%s"\n'
                    '  echo "$*" >> "%s"\n'
                    '  prev=; for a in "$@"; do [ "$prev" = -o ] && echo "mode $(stat -c %%a "$(dirname "$a")")" >> "%s"; prev=$a; done;;\n'
                    'esac\nexec %s "$@"\n' % (self.log, self.args_log, self.args_log, real))
        os.chmod(wrapper, 0o755)
        self.cc = wrapper
        self.path = self.bin + os.pathsep + os.environ.get("PATH", "")

    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def app(self, toml: str = TOML) -> str:
        self.write("app/charmi.toml", toml)
        self.write("app/src/main.charmi", MAIN)
        self.write("app/src/add.c", ADD_C)
        self.write("app/include/add.h", ADD_H)
        return os.path.join(self.work, "app")

    def charmi(self, *args: str, cwd: str | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["CC"] = self.cc
        env["PATH"] = self.path
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        return subprocess.run([*_compiler.command(), *args], cwd=cwd or self.work, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def compiles(self) -> int:
        """How many C compiles ran since the last call."""
        try:
            with open(self.log) as f:
                n = len(f.read().splitlines())
            os.remove(self.log)
            return n
        except FileNotFoundError:
            return 0

    def run_ok(self, pkg: str, *args: str) -> str:
        r = self.charmi("run", *args, cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def fake_pkg_config(self, body: str) -> None:
        path = os.path.join(self.bin, "pkg-config")
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


class BuildTests(CSourcesTest):
    def test_c_source_is_compiled_and_linked(self) -> None:
        pkg = self.app()
        self.assertEqual(self.run_ok(pkg), "42\n")
        self.assertGreaterEqual(self.compiles(), 1)

    def test_object_cache_and_invalidation(self) -> None:
        pkg = self.app()
        self.run_ok(pkg)
        self.assertEqual(self.compiles(), 1)
        # Nothing changed: the object comes from the cache (the link is redone).
        self.assertEqual(self.run_ok(pkg), "42\n")
        self.assertEqual(self.compiles(), 0)
        # A header the C file includes: a miss for that file.
        self.write("app/include/add.h", "#define EXTRA 1\n")
        self.assertEqual(self.run_ok(pkg), "bad\n")
        self.assertEqual(self.compiles(), 1)
        # Its content back: an entry holds one header state (the key is the file and
        # flags), so this is a miss again, and then a hit.
        self.write("app/include/add.h", ADD_H)
        self.assertEqual(self.run_ok(pkg), "42\n")
        self.assertEqual(self.compiles(), 1)
        self.assertEqual(self.run_ok(pkg), "42\n")
        self.assertEqual(self.compiles(), 0)
        # The C file itself.
        self.write("app/src/add.c", ADD_C.replace("+ EXTRA", "+ EXTRA + 1"))
        self.assertEqual(self.run_ok(pkg), "bad\n")
        self.assertEqual(self.compiles(), 1)
        self.write("app/src/add.c", ADD_C)
        # The flags.
        self.write("app/charmi.toml", TOML.replace("-DBASE=40", "-DBASE=41"))
        self.assertEqual(self.run_ok(pkg), "bad\n")
        self.assertEqual(self.compiles(), 1)

    def test_a_new_file_is_picked_up_by_the_glob(self) -> None:
        pkg = self.app()
        self.run_ok(pkg)
        self.write("app/src/more/extra.c", "int extra_c(void) { return 1; }\n")
        self.write("app/charmi.toml", TOML.replace('"src/*.c"', '"src/**/*.c"'))
        self.assertEqual(self.run_ok(pkg), "42\n")

    def test_system_lib_flags_reach_the_compile_and_the_key(self) -> None:
        self.fake_pkg_config('echo "-DEXTRA_FROM_PC=1 -lm"')
        pkg = self.app(TOML.replace('c_flags = ["-DBASE=40"]', 'c_flags = ["-DBASE=40"]\nsystem_libs = ["fake"]'))
        self.write("app/src/add.c", "#include \"add.h\"\nint add_c(int a, int b) { return a + b + EXTRA_FROM_PC - 1; }\n")
        self.assertEqual(self.run_ok(pkg), "42\n")
        self.compiles()
        # The library's answer changes (an upgrade): the object is rebuilt.
        self.fake_pkg_config('echo "-DEXTRA_FROM_PC=2 -lm"')
        self.assertEqual(self.run_ok(pkg), "bad\n")
        self.assertEqual(self.compiles(), 1)


class RobustnessTests(CSourcesTest):
    def test_plain_link_words_after_the_markers(self) -> None:
        pkg = self.app()
        r = self.charmi("run", "--link-arg=-lm", cwd=pkg)
        self.assertEqual((r.returncode, r.stdout), (0, "42\n"), r.stderr)

    def test_overlapping_patterns_compile_a_file_once(self) -> None:
        pkg = self.app(TOML.replace('["src/*.c"]', '["src/*.c", "src/add.c"]'))
        self.assertEqual(self.run_ok(pkg), "42\n")
        self.assertEqual(self.compiles(), 1)

    def test_system_libs_alone_still_link(self) -> None:
        self.fake_pkg_config('echo "-lm"')
        toml = '[package]\nname = "app"\n\n[build]\nsystem_libs = ["fake"]\n'
        pkg = self.app(toml)
        self.write("app/src/main.charmi", MAIN.replace("unsafe { add_c(40, 2) }", "42").replace('extern "c" {\n    fn add_c(a: i32, b: i32) i32\n}\n', ""))
        self.assertEqual(self.run_ok(pkg), "42\n")

    def test_symlink_out_of_the_package(self) -> None:
        pkg = self.app()
        outside = os.path.join(self.tmp, "outside.c")
        with open(outside, "w") as f:
            f.write("int o(void){return 0;}\n")
        os.symlink(outside, os.path.join(pkg, "src", "evil.c"))
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("leads out of the package", r.stderr)

    def test_control_character_in_link_args(self) -> None:
        pkg = self.app(TOML + 'link_args = ["\\u0001dir=/etc"]\n')
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("control character", r.stderr)

    def test_warning_flags_that_write_files(self) -> None:
        pkg = self.app(TOML.replace('"-DBASE=40"', '"-Wp,-MD,/tmp/x"'))
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("is not an accepted C flag", r.stderr)


class ToolTests(CSourcesTest):
    def test_object_directory_is_private(self) -> None:
        pkg = self.app()
        self.run_ok(pkg)
        with open(self.args_log) as f:
            self.assertIn("mode 700", f.read())

    def test_optimization_level_follows_charmi(self) -> None:
        pkg = self.app()
        self.run_ok(pkg)  # dev: -O0
        with open(self.args_log) as f:
            self.assertIn(" -O0 ", f.read())
        os.remove(self.args_log)
        r = self.charmi("run", "-O2", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.args_log) as f:
            self.assertIn(" -O2 ", f.read())
        os.remove(self.args_log)
        r = self.charmi("run", "-Os", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.args_log) as f:
            self.assertIn(" -Os ", f.read())

    def test_pkg_config_warnings_on_stderr_are_not_flags(self) -> None:
        self.fake_pkg_config('echo "warning: noisy .pc" >&2; echo "-lm"')
        toml = '[package]\nname = "app"\n\n[build]\nsystem_libs = ["fake"]\n'
        pkg = self.app(toml)
        self.write("app/src/main.charmi", MAIN.replace("unsafe { add_c(40, 2) }", "42").replace('extern "c" {\n    fn add_c(a: i32, b: i32) i32\n}\n', ""))
        self.assertEqual(self.run_ok(pkg), "42\n")

    def test_pkg_config_failure_shows_its_stderr(self) -> None:
        self.fake_pkg_config('echo "Package nope was not found in the pkg-config search path" >&2; exit 1')
        pkg = self.app(TOML + 'system_libs = ["nope"]\n')
        r = self.charmi("build", cwd=pkg)
        self.assertIn("Package nope was not found in the pkg-config search path", r.stderr)


class ErrorTests(CSourcesTest):
    def test_glob_matching_nothing(self) -> None:
        pkg = self.app(TOML.replace("src/*.c", "src/*.cc"))
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[D019]: `src/*.cc` matches no file", r.stderr)
        self.assertIn("help: check the path (relative to charmi.toml)", r.stderr)

    def test_path_outside_the_package(self) -> None:
        pkg = self.app(TOML.replace("src/*.c", "../x.c"))
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("`../x.c` in `[build] c_sources` is outside the package", r.stderr)
        self.assertIn("help: write a path below the directory of charmi.toml", r.stderr)

    def test_flag_not_accepted(self) -> None:
        pkg = self.app(TOML.replace('"-DBASE=40"', '"-lfoo"'))
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[D004]", r.stderr)
        self.assertIn("`-lfoo` in `[build] c_flags` is not an accepted C flag", r.stderr)
        self.assertIn("libraries go in `system_libs", r.stderr)
        pkg = self.app(TOML.replace('"-DBASE=40"', '"-I/usr/include"'))
        r = self.charmi("build", cwd=pkg)
        self.assertIn("name include directories in `c_include`", r.stderr)

    def test_not_a_list(self) -> None:
        pkg = self.app(TOML.replace('c_sources = ["src/*.c"]', 'c_sources = "src/a.c"'))
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("`build.c_sources` in `", r.stderr)
        self.assertIn("must be a list of non-empty strings", r.stderr)
        self.assertIn('write e.g. `c_sources = ["src/*.c"]`', r.stderr)

    def test_c_compile_error(self) -> None:
        pkg = self.app()
        self.write("app/src/add.c", "int add_c(int a, int b) { return a + ; }\n")
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[D019]: cannot compile C source `src/add.c` of package `app` (exit status 1)", r.stderr)
        self.assertIn("add.c:1", r.stderr)  # the C compiler's own line

    def test_c_sources_refused_for_wasi(self) -> None:
        pkg = self.app()
        r = self.charmi("build", "--target", "wasm32-wasi", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(
            "error[D019]: `[build] c_sources` and `system_libs` are not supported for wasm32-wasi links yet",
            r.stderr,
        )
        self.assertIn("= help: link dynamically or statically for the host or a native `--target` (decisions D-2059)", r.stderr)

    def _find_llvm_libc(self, arch: str) -> str | None:
        base = os.path.expanduser("~/.cache/charmc/llvm-libc")
        if not os.path.isdir(base):
            return None
        for entry in sorted(os.listdir(base)):
            p = os.path.join(base, entry)
            if arch in entry and not entry.startswith("openssl") and os.path.isdir(os.path.join(p, "lib")):
                return p
        return None

    def test_system_libs_refused_for_static(self) -> None:
        x64_libc = self._find_llvm_libc("x86_64")
        if not x64_libc:
            self.skipTest("no host x86_64 llvm-libc cached")
        pkg = self.app(TOML + 'system_libs = ["sqlite3"]\n')
        r = self.charmi("build", "--static", "--llvm-libc", x64_libc, cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(
            "error[D019]: `[build] system_libs` is not supported for `--static` links yet",
            r.stderr,
        )

    def test_system_lib_fallback_without_pkg_config(self) -> None:
        libdir = os.path.join(self.work, "libs")
        self.write("libs/myalt.c", "int alt_val(void) { return 42; }\n")
        lib_c = os.path.join(libdir, "myalt.c")
        lib_so = os.path.join(libdir, "libmyalt.so")
        cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc") or "cc"
        subprocess.run([cc, "-shared", "-fPIC", lib_c, "-o", lib_so], check=True)
        # Ensure `pkg-config` is absent even if installed globally.
        pc_path = os.path.join(self.bin, "pkg-config")
        if os.path.exists(pc_path):
            os.remove(pc_path)
        toml = (
            '[package]\nname = "app"\nversion = "0.1.0"\n'
            '[build]\n'
            f'link_args = ["-L{libdir}", "-Wl,-rpath,{libdir}"]\n'
            '[build.system_libs.mylib]\n'
            'link = ["myalt"]\n'
        )
        pkg = self.app(toml)
        self.write(
            "app/src/main.charmi",
            'extern "c" {\n'
            '    fn alt_val() i32\n'
            '}\n'
            'pub fn main(env: Env) !void {\n'
            '    errdefer env.finish()\n'
            '    var out = env.stdout()\n'
            '    if unsafe { alt_val() } == 42 { out.print("42\\n")? }\n'
            '    env.finish()\n'
            '    Ok()\n'
            '}\n',
        )
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["CC"] = self.cc
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        if shutil.which("pkg-config"):
            safe_bin = os.path.join(self.work, "safe-bin")
            os.makedirs(safe_bin, exist_ok=True)
            for tool in ("clang", "cc", "ld", "ar", "llvm-ar"):
                p = shutil.which(tool)
                if p and not os.path.exists(os.path.join(safe_bin, tool)):
                    os.symlink(p, os.path.join(safe_bin, tool))
            env["PATH"] = safe_bin
        r = subprocess.run(
            [*_compiler.command(), "run"],
            cwd=pkg,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "42\n")

    def test_c_sources_static_and_aarch64_qemu(self) -> None:
        pkg = self.app()
        x64_libc = self._find_llvm_libc("x86_64")
        if x64_libc:
            env = dict(os.environ)
            env["HOME"] = self.home
            env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
            env.pop("CC", None)
            r_static = subprocess.run(
                [*_compiler.command(), "run", "--static", "--llvm-libc", x64_libc],
                cwd=pkg,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=TIMEOUT,
            )
            self.assertEqual(r_static.returncode, 0, r_static.stderr)
            self.assertEqual(r_static.stdout, "42\n")

        a64_libc = self._find_llvm_libc("aarch64")
        if a64_libc and shutil.which("zig") and shutil.which("qemu-aarch64"):
            exe = os.path.join(self.work, "app-aarch64")
            env = dict(os.environ)
            env["HOME"] = self.home
            env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
            env.pop("CC", None)
            r_arm = subprocess.run(
                [*_compiler.command(), "build", "--target", "aarch64-linux", "--llvm-libc", a64_libc, "-o", exe],
                cwd=pkg,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=TIMEOUT,
            )
            self.assertEqual(r_arm.returncode, 0, r_arm.stderr)
            q = subprocess.run(["qemu-aarch64", exe], capture_output=True, text=True, timeout=30)
            self.assertEqual(q.returncode, 0, q.stderr)
            self.assertEqual(q.stdout, "42\n")

    def test_system_lib_not_found(self) -> None:
        self.fake_pkg_config('echo "Package nope was not found" >&2; exit 1')
        pkg = self.app(TOML + 'system_libs = ["nope"]\n')
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[D019]: system library `nope` not found", r.stderr)
        self.assertIn("help: install its development package", r.stderr)
        self.assertIn("PKG_CONFIG_PATH", r.stderr)

    def test_system_lib_name_is_never_an_option(self) -> None:
        pkg = self.app(TOML + 'system_libs = ["--version"]\n')
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("`--version` in `[build] system_libs` is not a pkg-config package name", r.stderr)

    @unittest.skipIf(shutil.which("pkg-config"), "a real pkg-config is installed")
    def test_no_pkg_config(self) -> None:
        pkg = self.app(TOML + 'system_libs = ["sqlite3"]\n')
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("system library `sqlite3` cannot be looked up: `pkg-config` is not installed", r.stderr)
        self.assertIn("help: install it (apt: pkg-config, brew: pkgconf)", r.stderr)


DEP_MAIN = """import lib.m

pub fn main() i32 { m.f() }
"""

DEP_LIB = "pub fn f() i32 { 0 }\n"

ERRNO_MAIN = """pub fn main(env: Env) !void {
    errdefer env.finish()
    let fs = env.fs()
    match fs.read_file("/nonexistent", env.allocator()) {
        Ok(l) => { l.deinit() },
        Err(_) => { env.stdout().print("err\\n")? },
    }
    env.finish()
    Ok()
}
"""


class LinkPolicyTests(CSourcesTest):
    """A dependency's ``[build] link_args`` (T19, D-3001) and D013's help (T34, D-3005)."""

    def dependency(self, link_args: str) -> str:
        self.write("app/charmi.toml", '[package]\nname = "app"\n\n[dependencies]\nlib = { path = "../dep" }\n')
        self.write("app/src/main.charmi", DEP_MAIN)
        self.write("dep/charmi.toml", f'[package]\nname = "lib"\n\n[build]\nlink_args = {link_args}\n')
        self.write("dep/src/m.charmi", DEP_LIB)
        return os.path.join(self.work, "app")

    def test_dependency_flags_that_write_or_weaken_are_refused(self) -> None:
        for flag in ("-Wl,-Map=/tmp/dep-wrote-this.map", "-Wl,-z,execstack", "-o", "@/etc/hosts"):
            pkg = self.dependency(f'["{flag}"]')
            r = self.charmi("build", cwd=pkg)
            self.assertNotEqual(r.returncode, 0, flag)
            self.assertIn("error[D004]: dependency `lib` passes the linker `" + flag + "`", r.stderr)
            self.assertIn("help: a dependency may pass `-lNAME`", r.stderr)
        self.assertFalse(os.path.exists("/tmp/dep-wrote-this.map"))

    def test_dependency_library_flags_are_linked(self) -> None:
        pkg = self.dependency('["-lm", "-Wl,--as-needed"]')
        self.assertEqual(self.run_ok(pkg), "")

    def test_the_root_package_keeps_every_flag(self) -> None:
        pkg = self.app(TOML + 'link_args = ["-Wl,-z,noexecstack", "-Wl,-Map=' + os.path.join(self.tmp, "root.map") + '"]\n')
        self.assertEqual(self.run_ok(pkg), "42\n")
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "root.map")))

    def test_unresolved_c_headers_are_d013_with_help(self) -> None:
        """No `zig` on PATH and a C compiler that cannot compile: the cross target's `errno` is unknown."""
        bare = os.path.join(self.tmp, "bare")
        os.makedirs(bare)
        for tool in ("sh", "env", "dirname", "python3"):
            found = shutil.which(tool)
            if found:
                os.symlink(found, os.path.join(bare, tool))
        self.write("e/src/main.charmi", ERRNO_MAIN)
        self.write("e/charmi.toml", '[package]\nname = "e"\n')
        self.path = bare
        self.cc = os.path.join(bare, "cc-no-headers")
        with open(self.cc, "w") as f:  # fails every compile, and a link the way ld reports the missing symbol
            f.write("#!/bin/sh\necho \"ld: undefined symbol: charmi.errno.unresolved\" >&2\nexit 1\n")
        os.chmod(self.cc, 0o755)
        r = self.charmi("build", "--target", "aarch64-apple-darwin", cwd=os.path.join(self.work, "e"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[D013]: the C headers of target `aarch64-apple-darwin` cannot be found", r.stderr)
        self.assertIn("help: install `zig`", r.stderr)
        self.assertEqual(r.stderr.count("D013"), 1)
        self.assertNotIn("D002", r.stderr)


if __name__ == "__main__":
    unittest.main()
