"""Phase 7h: the platform's malloc as the default process allocator, std's
Gpa as the correctness allocator behind `--leak-check` (decisions
D-519..D-523; docs/checklists/phase7h-platform-malloc.md).

* MallocFactTests: charmi0/cheaders.py's "malloc" fact (`free_sized` when
  <stdlib.h> declares it, `_Alignof(max_align_t)`) from probe text, and the
  host's.
* ProcessAllocatorTests: tests/heap7h/stress.charmi (8 threads churning
  16 B .. 1 MiB blocks) built by default and with `--leak-check`; the
  default executable calls the C library's `malloc`, the checked one does
  not; a leak is exact under `--leak-check` and unreported without it.
* StaticTests (ci.sh's `static` stage): the stress program static on
  x86-64 and AArch64 (qemu), with Scudo and with `--c-malloc=charmi
  --leak-check=all`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from charmi0 import cheaders, driver
from tests.unit.test_cross import can_run_aarch64, charmi0
from tests.unit.test_static import CI_MODE, QUICK, real_libc, run_with_timeout

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STRESS = os.path.join(REPO, "tests", "heap7h", "stress.charmi")
STRESS_OUT = "bad 0 live 0 counted true\n"

LEAKS = """pub fn main(env: Env) !void {
    errdefer env.finish()
    let a = env.allocator()
    let _ = a.alloc(u8, 40)?
    let s = env.alloc_stats()
    if s.live_allocations != 1 or s.live_bytes != 40 { return Err(error.BadStats) }
    env.finish()
    Ok({})
}
"""


def asm(name: str, vals: list[int]) -> str:
    return name + ":\n" + "".join(f"\t.quad\t{v}\n" for v in vals)


class MallocFactTests(unittest.TestCase):
    def test_free_sized_declared(self):
        text = "void *malloc(unsigned long);\nvoid free(void *);\nvoid free_sized(void *, unsigned long);\n"
        v, why = cheaders.malloc_of(text, asm(cheaders.MALLOC_NAME, [16, 1]))
        self.assertEqual((v, why), ({"free": "free_sized", "max_align": 16}, ""))

    def test_plain_free(self):
        text = "# 1 \"/usr/include/stdlib.h\"\nvoid *malloc(unsigned long);\nvoid free(void *);\n"
        v, why = cheaders.malloc_of(text, asm("_" + cheaders.MALLOC_NAME, [8, 1]))
        self.assertEqual((v, why), ({"free": "free", "max_align": 8}, ""))

    def test_refusals(self):
        self.assertIn("does not declare `malloc`", cheaders.malloc_of("void free(void *);", "")[1])
        bad = cheaders.malloc_of("void *malloc(unsigned long);", asm(cheaders.MALLOC_NAME, [12, 1]))
        self.assertIn("not a power of two", bad[1])

    def test_host(self):
        triple = "x86_64-unknown-linux-gnu" if os.uname().machine == "x86_64" else "aarch64-unknown-linux-gnu"
        v, why = cheaders.malloc_facts(triple, driver.linker_command())
        self.assertEqual(why, "")
        self.assertEqual(v["max_align"], 16)
        with open("/usr/include/stdlib.h", encoding="utf-8", errors="replace") as f:
            declared = "free_sized" in f.read()
        self.assertEqual(v["free"], "free_sized" if declared else "free")


class ProcessAllocatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-7h-")
        self.addCleanup(self.tmp.cleanup)

    def build(self, src: str, flags: list[str]) -> str:
        exe = os.path.join(self.tmp.name, "x" + str(len(os.listdir(self.tmp.name))))
        r = charmi0(["build", src, "-o", exe] + flags)
        self.assertEqual(r.returncode, 0, r.stderr)
        return exe

    def imports(self, exe: str) -> set[str]:
        out = subprocess.run(["nm", "-D", "--undefined-only", exe], capture_output=True, text=True).stdout
        return {ln.split()[-1].split("@")[0] for ln in out.splitlines() if ln.strip()}

    @unittest.skipUnless(shutil.which("nm"), "no nm")
    def test_stress_both_modes(self):
        for flags in ([], ["--leak-check"]):
            with self.subTest(flags=flags):
                exe = self.build(STRESS, flags)
                p = run_with_timeout([exe], 120)
                self.assertEqual((p.returncode, p.stdout, p.stderr), (0, STRESS_OUT, ""))
                self.assertEqual("malloc" in self.imports(exe), flags == [])

    def test_leak_exact_when_checked_silent_otherwise(self):
        src = os.path.join(self.tmp.name, "leaks.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(LEAKS)
        p = run_with_timeout([self.build(src, [])], 60)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        p = run_with_timeout([self.build(src, ["--leak-check"])], 60)
        self.assertEqual((p.returncode, p.stderr), (1, "error: 1 allocations (40 bytes) still live at exit\n"))


class StaticTests(unittest.TestCase):
    def setUp(self):
        if os.environ.get("CHARMI_STATIC", "") == "skip":
            self.skipTest("CHARMI_STATIC=skip: ./ci.sh runs these in its own `static` stage")
        if QUICK:
            self.skipTest("the quick tier does not run the programs statically")
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-7h-static-")
        self.addCleanup(self.tmp.cleanup)

    def test_stress_static_both_arches(self):
        for arch in ("x86_64", "aarch64"):
            if real_libc(arch) is None:
                if CI_MODE:
                    self.fail("no LLVM-libc for " + arch)
                continue
            zig = shutil.which("zig")
            if arch == "aarch64" and (zig is None or not can_run_aarch64()):
                continue
            env = {"CC": zig + " cc -target aarch64-linux-none"} if arch == "aarch64" and zig else {}
            for flags in ([], ["--c-malloc=charmi", "--leak-check=all"]):
                with self.subTest(arch=arch, flags=flags):
                    exe = os.path.join(self.tmp.name, arch + str(len(flags)))
                    r = charmi0(["build", STRESS, "--target", arch + "-unknown-linux-llvm", "-o", exe] + flags,
                                env_extra=env)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    argv = [exe] if arch == "x86_64" else [shutil.which("qemu-aarch64") or "qemu-aarch64", exe]
                    p = run_with_timeout(argv, 300)
                    self.assertEqual((p.returncode, p.stdout, p.stderr), (0, STRESS_OUT, ""))


if __name__ == "__main__":
    unittest.main()
