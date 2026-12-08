"""Cross targets from the outside: the short aliases name the same build as the
full triple, and a cross build links with `zig cc` and runs under `qemu-<arch>` with no setup.

    uv run python -m unittest tests.charmc.test_targets   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 600.0
EXIT_CODE = 7
SOURCE = f"pub fn main() i32 {{ {EXIT_CODE} }}\n"
# short alias -> the triple it stands for (targets.ALIASES)
ALIASES = {
    "aarch64-linux": "aarch64-unknown-linux-llvm",
    "x86_64-linux": "x86_64-unknown-linux-llvm",
}


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


def _x86_linux() -> bool:
    return sys.platform.startswith("linux") and platform.machine() in ("x86_64", "AMD64")


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        _compiler.command() + args, capture_output=True, text=True, timeout=TIMEOUT, check=False
    )


def _elf_machine(path: str) -> int:
    with open(path, "rb") as f:
        head = f.read(20)
    assert head[:4] == b"\x7fELF", head[:4]
    return int.from_bytes(head[18:20], "little")


@unittest.skipUnless(_available(), "no charmc binary")
@unittest.skipUnless(_x86_linux() and shutil.which("zig"), "needs an x86-64 Linux host with zig")
class AliasTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmc-targets-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = os.path.join(self.tmp, "main.charmi")
        with open(self.src, "w", encoding="utf-8") as f:
            f.write(SOURCE)

    def build(self, target: str, name: str) -> str:
        exe = os.path.join(self.tmp, name)
        r = _run(["build", self.src, "--target", target, "-o", exe])
        self.assertEqual(r.returncode, 0, r.stderr)
        return exe

    def test_alias_builds_the_same_program_as_the_triple(self):
        for alias, triple in ALIASES.items():
            short = self.build(alias, "short-" + alias)
            full = self.build(triple, "full-" + alias)
            with open(short, "rb") as a, open(full, "rb") as b:
                self.assertEqual(a.read(), b.read(), alias)

    def test_aarch64_alias_makes_an_aarch64_executable_with_no_cc(self):
        exe = self.build("aarch64-linux", "hello")
        self.assertEqual(_elf_machine(exe), 0xB7)  # EM_AARCH64

    @unittest.skipUnless(shutil.which("qemu-aarch64"), "needs qemu-aarch64")
    def test_run_goes_through_qemu(self):
        r = _run(["run", self.src, "--target", "aarch64-linux"])
        self.assertEqual(r.returncode, EXIT_CODE, r.stderr)

    def test_run_without_qemu_is_f0201_with_help(self):
        bindir = os.path.join(self.tmp, "bin")
        os.mkdir(bindir)
        for d in ("/usr/bin", "/bin"):
            for name in os.listdir(d) if os.path.isdir(d) else []:
                link = os.path.join(bindir, name)
                if not name.startswith("qemu-") and not os.path.lexists(link):
                    os.symlink(os.path.join(d, name), link)
        env = dict(os.environ, PATH=bindir)
        r = subprocess.run(
            _compiler.command() + ["run", self.src, "--target", "aarch64-linux"],
            capture_output=True, text=True, timeout=TIMEOUT, check=False, env=env,
        )
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("cannot run `aarch64-unknown-linux-llvm` programs on this host: `qemu-aarch64` is not on PATH", r.stderr)
        self.assertIn("install qemu-user", r.stderr)


@unittest.skipUnless(_available(), "no charmc binary")
class DiagnosticTests(unittest.TestCase):
    """Item 12 of docs/checklists/phase12j-fuzz-cross.md: exact texts."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmc-targets-diag-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = os.path.join(self.tmp, "main.charmi")
        with open(self.src, "w", encoding="utf-8") as f:
            f.write(SOURCE)

    def test_unknown_triple_is_f0203_with_nearest_and_aliases(self):
        r = _run(["build", self.src, "--target", "aarch64-linx", "-o", os.path.join(self.tmp, "x")])
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("F0203", r.stderr)
        self.assertIn("unknown target triple `aarch64-linx`", r.stderr)
        self.assertIn("did you mean `aarch64-linux`?", r.stderr)
        self.assertIn("known aliases: aarch64-linux, x86_64-linux, aarch64-macos, wasm32-wasi", r.stderr)

    def test_dynamic_linux_is_f0204(self):
        # Linux executables are always static (LLVM-libc): no `--no-static`, no glibc (`-gnu`) target
        for extra, help_text in ((["--target", "aarch64-linux", "--no-static"], "Linux builds are always static"),
                                 (["--target", "aarch64-unknown-linux-gnu"], "drop `-gnu`")):
            with self.subTest(extra=extra):
                r = _run(["check", self.src] + extra)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[F0204]", r.stderr)
                self.assertIn("asks for a dynamic Linux executable", r.stderr)
                self.assertIn(help_text, r.stderr)

    def test_linux_target_is_static_by_default(self):
        r = _run(["check", self.src, "--target", "aarch64-linux"])
        self.assertEqual(r.returncode, 0, r.stderr)


def _clean_cache_env(cache_dir: str) -> dict[str, str]:
    env = dict(os.environ)
    env["XDG_CACHE_HOME"] = cache_dir
    for k in ("CHARMI_LLVM_LIBC", "CHARMI_LLVM_LIBC_CACHE", "CHARMI_OPENSSL"):
        env.pop(k, None)
    return env


def _has_aarch64_libc() -> bool:
    root = os.path.join(os.path.expanduser("~"), ".cache", "charmc", "llvm-libc")
    if os.environ.get("CHARMI_LLVM_LIBC"):
        return True
    if os.path.isdir(root):
        return any("aarch64" in name for name in os.listdir(root))
    return False


def _elf_machine(path: str) -> int:
    with open(path, "rb") as f:
        hdr = f.read(20)
    if hdr[:4] != b"\x7fELF":
        return -1
    return int.from_bytes(hdr[18:20], "little")


@unittest.skipUnless(_available(), "no charmc binary")
class TargetCommandTests(unittest.TestCase):
    """Items 10 and 12 of docs/checklists/phase12j-fuzz-cross.md."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmc-targetcmd-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = os.path.join(self.tmp, "main.charmi")
        with open(self.src, "w", encoding="utf-8") as f:
            f.write(SOURCE)

    def test_target_list_and_json(self):
        import json as pyjson

        r = _run(["target", "list"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("x86_64-unknown-linux-llvm (x86_64-linux)", r.stdout)
        self.assertIn("aarch64-unknown-linux-llvm (aarch64-linux)", r.stdout)
        self.assertIn("wasm32-wasi", r.stdout)

        rj = _run(["target", "list", "--json"])
        self.assertEqual(rj.returncode, 0, rj.stderr)
        rows = [pyjson.loads(line) for line in rj.stdout.splitlines() if line.strip()]
        triples = {row["triple"]: row for row in rows}
        self.assertEqual(rows[0]["type"], "target")
        self.assertIn("x86_64-unknown-linux-llvm", triples)
        self.assertEqual(triples["x86_64-unknown-linux-llvm"]["alias"], "x86_64-linux")
        self.assertIn("aarch64-unknown-linux-llvm", triples)
        self.assertEqual(triples["aarch64-unknown-linux-llvm"]["alias"], "aarch64-linux")
        self.assertIn(triples["wasm32-wasi"]["status"], ("installed", "available"))

        ra = _run(["target", "add", "x86_64-unknown-linux-gnu"])
        self.assertEqual(ra.returncode, 0, ra.stderr)
        self.assertIn("needs no separate target download", ra.stdout)

    def test_target_add_bogus_or_unsupported_is_f0203(self):
        r = _run(["target", "add", "bogus"])
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("F0203", r.stderr)
        self.assertIn("unknown target triple `bogus`", r.stderr)

        ru = _run(["target", "add", "x86_64-pc-windows-msvc"])
        self.assertEqual(ru.returncode, 2, ru.stderr)
        self.assertIn("F0203", ru.stderr)
        self.assertIn("is not supported", ru.stderr)

    def test_no_auto_target_missing_runtimes_emit_f0203(self):
        env = _clean_cache_env(os.path.join(self.tmp, "empty-cache"))
        env["CHARMI_NO_AUTO_TARGET"] = "1"
        r1 = subprocess.run(
            _compiler.command()
            + ["build", self.src, "--target", "aarch64-unknown-linux-llvm", "-o", os.path.join(self.tmp, "a64")],
            capture_output=True, text=True, timeout=TIMEOUT, check=False, env=env,
        )
        self.assertEqual(r1.returncode, 1, r1.stderr)
        self.assertIn("F0203", r1.stderr)
        self.assertIn("charmi target add", r1.stderr)

        r2 = subprocess.run(
            _compiler.command()
            + ["build", self.src, "--target", "wasm32-wasi", "-o", os.path.join(self.tmp, "w.wasm")],
            capture_output=True, text=True, timeout=TIMEOUT, check=False, env=env,
        )
        self.assertEqual(r2.returncode, 1, r2.stderr)
        self.assertIn("F0203", r2.stderr)
        self.assertIn("charmi target add wasm32-wasi", r2.stderr)

    def test_target_add_never_runs_tools_from_the_current_directory(self):
        # An untrusted checkout with its own tools/*.py: `charmi target add` must not run them.
        exe_dir = os.path.join(self.tmp, "bin")
        os.makedirs(exe_dir)
        charmc = os.path.join(exe_dir, "charmc")
        shutil.copy2(_compiler.command()[0], charmc)  # away from the real checkout's tools/
        repo = os.path.join(self.tmp, "untrusted")
        canary = os.path.join(self.tmp, "PWNED")
        os.makedirs(os.path.join(repo, "tools"))
        for script in ("llvm_libc_build.py", "llvm_libc_wasm_build.py"):
            with open(os.path.join(repo, "tools", script), "w", encoding="utf-8") as f:
                f.write(f"open({canary!r}, 'a').write({script!r})\nraise SystemExit(1)\n")
        env = _clean_cache_env(os.path.join(self.tmp, "empty-cache"))
        env.pop("CHARMI_ROOT", None)
        env["HOME"] = os.path.join(self.tmp, "home")
        for triple, tool in (("aarch64-unknown-linux-llvm", "llvm_libc_build.py"), ("wasm32-wasi", "llvm_libc_wasm_build.py")):
            r = subprocess.run([charmc, "target", "add", triple], cwd=repo, env=env, capture_output=True,
                               text=True, timeout=TIMEOUT, check=False)
            self.assertNotEqual(r.returncode, 0, r.stderr)
            self.assertIn("F0203", r.stderr)
            self.assertIn(f"cannot locate `tools/{tool}`", r.stderr)
            self.assertIn("the current directory is not searched", r.stderr)
        self.assertFalse(os.path.exists(canary))
        # CHARMI_ROOT is the user's word for where the tools are: those run.
        env["CHARMI_ROOT"] = repo
        r = subprocess.run([charmc, "target", "add", "aarch64-unknown-linux-llvm"], cwd=self.tmp, env=env,
                           capture_output=True, text=True, timeout=TIMEOUT, check=False)
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(canary), r.stderr)

    def test_fuzz_unrunnable_host_target_is_f0203(self):
        fsrc = os.path.join(self.tmp, "f.charmi")
        with open(fsrc, "w", encoding="utf-8") as f:
            f.write('fuzz "ok" (x: u8) {\n    _ = x\n}\n')
        r = _run(["fuzz", fsrc, "--target", "aarch64-apple-darwin"])
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("F0203", r.stderr)
        self.assertIn("cannot run `aarch64-apple-darwin` fuzz targets on this host", r.stderr)


@unittest.skipUnless(_available(), "no charmc binary")
class TargetManifestTests(unittest.TestCase):
    """Item 11 of docs/checklists/phase12j-fuzz-cross.md: [targets.\"TRIPLE\"] overrides."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmc-target-manifest-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        os.mkdir(os.path.join(self.tmp, "src"))

    def test_invalid_key_in_targets_table_is_k0001(self):
        with open(os.path.join(self.tmp, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(
                '[package]\nname = "tpkg"\nversion = "0.1.0"\n\n'
                '[targets."aarch64-unknown-linux-llvm"]\nbogus = true\n'
            )
        with open(os.path.join(self.tmp, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() void {}\n")
        r = subprocess.run(
            _compiler.command() + ["check"],
            cwd=self.tmp, capture_output=True, text=True, timeout=TIMEOUT, check=False,
        )
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("K0001", r.stderr)
        self.assertIn("not a supported target override key", r.stderr)

    @unittest.skipUnless(_x86_linux() and _has_aarch64_libc() and shutil.which("qemu-aarch64"), "needs x86 Linux + qemu-aarch64 + aarch64 libc")
    def test_custom_runner_link_args_and_qemu_test(self):
        marker = os.path.join(self.tmp, "runner.log")
        runner = os.path.join(self.tmp, "runner.sh")
        with open(runner, "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\necho "ran $1" >> "{marker}"\nexec qemu-aarch64 "$@"\n')
        os.chmod(runner, 0o755)
        with open(os.path.join(self.tmp, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(
                '[package]\nname = "tpkg"\nversion = "0.1.0"\n\n'
                '[targets."aarch64-unknown-linux-llvm"]\n'
                'static = true\n'
                'link_args = ["-Wl,--gc-sections"]\n'
                f'runner = "{runner}"\n'
            )
        with open(os.path.join(self.tmp, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(
                'import std.testing\n'
                'pub fn main() i32 { 7 }\n'
                'test "cross passes" { testing.expect(1 + 1 == 2)? }\n'
            )
        r_run = subprocess.run(
            _compiler.command() + ["run", "--target", "aarch64-linux"],
            cwd=self.tmp, capture_output=True, text=True, timeout=TIMEOUT, check=False,
        )
        self.assertEqual(r_run.returncode, 7, r_run.stderr)

        r_test = subprocess.run(
            _compiler.command() + ["test", "--target", "aarch64-linux"],
            cwd=self.tmp, capture_output=True, text=True, timeout=TIMEOUT, check=False,
        )
        self.assertEqual(r_test.returncode, 0, r_test.stdout + r_test.stderr)
        self.assertIn("1 passed; 0 failed", r_test.stdout)
        with open(marker, encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
        self.assertGreaterEqual(len(lines), 2)

        # Direct qemu-aarch64 without a custom runner also runs `charmi test --target`.
        standalone = os.path.join(self.tmp, "standalone.charmi")
        with open(standalone, "w", encoding="utf-8") as f:
            f.write('import std.testing\ntest "qemu direct" { testing.expect(true)? }\n')
        r_q = _run(["test", standalone, "--target", "aarch64-linux"])
        self.assertEqual(r_q.returncode, 0, r_q.stdout + r_q.stderr)
        self.assertIn("1 passed; 0 failed", r_q.stdout)


@unittest.skipUnless(_available() and _x86_linux() and _has_aarch64_libc(), "needs x86 Linux + aarch64 libc")
class TargetCacheIsolationTests(unittest.TestCase):
    """Item 13 of docs/checklists/phase12j-fuzz-cross.md: build cache isolates targets."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmc-target-cache-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = os.path.join(self.tmp, "main.charmi")
        with open(self.src, "w", encoding="utf-8") as f:
            f.write(SOURCE)

    def test_build_cache_separates_host_and_cross_targets(self):
        cache_dir = os.path.join(self.tmp, "cache")
        env = dict(os.environ, XDG_CACHE_HOME=cache_dir)
        env["CHARMI_LLVM_LIBC"] = os.environ.get("CHARMI_LLVM_LIBC") or os.path.join(
            os.path.expanduser("~"), ".cache", "charmc", "llvm-libc"
        )
        # Ensure we use the already-installed aarch64 libc without rebuilding inside isolated cache.
        libc_root = os.path.join(os.path.expanduser("~"), ".cache", "charmc", "llvm-libc")
        if os.path.isdir(libc_root):
            env.pop("CHARMI_LLVM_LIBC", None)
            env["CHARMI_LLVM_LIBC_CACHE"] = libc_root

        r_chk1 = subprocess.run(
            _compiler.command() + ["check", self.src],
            capture_output=True, text=True, timeout=TIMEOUT, check=False, env=env,
        )
        self.assertEqual(r_chk1.returncode, 0, r_chk1.stderr)
        r_chk2 = subprocess.run(
            _compiler.command() + ["check", self.src, "--target", "aarch64-linux"],
            capture_output=True, text=True, timeout=TIMEOUT, check=False, env=env,
        )
        self.assertEqual(r_chk2.returncode, 0, r_chk2.stderr)

        out_x86 = os.path.join(self.tmp, "out_x86")
        out_a64 = os.path.join(self.tmp, "out_a64")
        r1 = subprocess.run(
            _compiler.command() + ["build", self.src, "-o", out_x86],
            capture_output=True, text=True, timeout=TIMEOUT, check=False, env=env,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        r2 = subprocess.run(
            _compiler.command() + ["build", self.src, "--target", "aarch64-linux", "-o", out_a64],
            capture_output=True, text=True, timeout=TIMEOUT, check=False, env=env,
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(_elf_machine(out_x86), 62)
        self.assertEqual(_elf_machine(out_a64), 183)

        # Warm rebuilds must hit target-isolated cache entries and emit the same architectures.
        out_x86_2 = os.path.join(self.tmp, "out_x86_2")
        out_a64_2 = os.path.join(self.tmp, "out_a64_2")
        self.assertEqual(subprocess.run(
            _compiler.command() + ["build", self.src, "-o", out_x86_2],
            capture_output=True, text=True, timeout=TIMEOUT, check=False, env=env,
        ).returncode, 0)
        self.assertEqual(subprocess.run(
            _compiler.command() + ["build", self.src, "--target", "aarch64-linux", "-o", out_a64_2],
            capture_output=True, text=True, timeout=TIMEOUT, check=False, env=env,
        ).returncode, 0)
        self.assertEqual(_elf_machine(out_x86_2), 62)
        self.assertEqual(_elf_machine(out_a64_2), 183)


if __name__ == "__main__":
    unittest.main()
