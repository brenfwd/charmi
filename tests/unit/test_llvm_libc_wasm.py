"""tools/llvm_libc_wasm_build.py: full LLVM-libc + compiler-rt builtins + WASI shim sysroot for wasm32-wasi,
linked in process by charmc's lld.WASM with no external WASI SDK."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import deps  # noqa: E402
import llvm_libc_wasm_build as wasm_libc  # noqa: E402
from tests import compiler  # noqa: E402

TIMEOUT = 120


def find_nm() -> str | None:
    return shutil.which("llvm-nm") or shutil.which("llvm-nm", path="/opt/homebrew/opt/llvm/bin:/usr/local/opt/llvm/bin")


class WasmLibcRecipeTests(unittest.TestCase):
    def test_deps_toml_has_llvm_libc_wasm(self) -> None:
        pin = deps.manifest()["llvm-libc-wasm"]
        self.assertEqual(pin["source"], "llvm")
        self.assertEqual(pin["hook"], "tools/llvm_libc_wasm_build.py")

    def test_recipe_hash_stable(self) -> None:
        a = wasm_libc.recipe_hash("clang 21")
        b = wasm_libc.recipe_hash("clang 21")
        c = wasm_libc.recipe_hash("clang 22")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertIn("-wasm32-", wasm_libc.entry_name(a))

    def test_cmake_args_full_build_wasm(self) -> None:
        args = wasm_libc.cmake_args("/src", "/inst", "/bin/clang", "/bin/ninja", "/bin/llvm-ar", "/bin/llvm-ranlib")
        d = dict(a[2:].split("=", 1) for a in args if a.startswith("-D"))
        self.assertEqual(d["LLVM_ENABLE_RUNTIMES"], "libc")
        self.assertEqual(d["LLVM_LIBC_FULL_BUILD"], "ON")
        self.assertEqual(d["LIBC_TARGET_TRIPLE"], "wasm32-unknown-wasip1")
        self.assertEqual(d["CMAKE_SYSTEM_NAME"], "Generic")
        self.assertIn("-nostdlibinc", d["CMAKE_C_FLAGS"])

    def test_check_entry(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.assertIn("lib/libc.a", wasm_libc.check_entry(d))
            os.makedirs(os.path.join(d, "lib"))
            for rel in wasm_libc.REQUIRED_FILES:
                open(os.path.join(d, rel), "w").close()
            self.assertIn("include/", wasm_libc.check_entry(d))
            os.makedirs(os.path.join(d, "include"))
            self.assertEqual(wasm_libc.check_entry(d), "")


@unittest.skipUnless(wasm_libc.find_wasm_libc(), "requires built llvm-libc-wasm")
class WasmLibcEntryTests(unittest.TestCase):
    def test_sysroot_defines_libc_and_libm_without_foreign_deps(self) -> None:
        nm = find_nm()
        if nm is None:
            self.skipTest("no llvm-nm on PATH")
        entry = wasm_libc.find_wasm_libc()
        defined, undef = set(), set()
        for rel in wasm_libc.REQUIRED_FILES:
            out = subprocess.run([nm, "-g", os.path.join(entry, rel)],
                                 capture_output=True, text=True, check=True, timeout=TIMEOUT).stdout
            for line in out.splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[0] == "U":
                    undef.add(parts[1])
                elif len(parts) == 3 and parts[1] != "U":
                    defined.add(parts[2])
        for sym in ("_start", "malloc", "free", "aligned_alloc", "open", "read", "write", "close",
                    "stat", "fstat", "opendir", "readdir", "closedir", "clock_gettime", "getentropy",
                    "__errno_location", "__llvm_libc_errno", "memcpy", "memset", "strlen", "strtod",
                    "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sinh", "cosh", "tanh",
                    "exp", "exp2", "expm1", "log", "log1p", "log2", "log10", "cbrt", "pow", "hypot",
                    "fmod", "remainder", "ldexp", "erf", "erff", "asinhf", "acoshf", "atanhf"):
            self.assertIn(sym, defined, f"missing {sym} in {entry}")
        # Only WASI host imports, compiler-rt/EH hooks, and wasm linker globals may remain external.
        ext = {s for s in (undef - defined)
               if not s.startswith(("__", "wasi_", "_Unwind_"))}
        self.assertEqual(ext, set(), f"unexpected external symbols in {entry}: {sorted(ext)}")

    def test_ct_libm_all_runs_on_wasm32(self) -> None:
        wt = shutil.which("wasmtime")
        if wt is None:
            self.skipTest("no wasmtime on PATH")
        src = os.path.join(ROOT, "tests", "run", "ct_libm_all.charmi")
        with tempfile.TemporaryDirectory() as d:
            out_wasm = os.path.join(d, "ct_libm_all.wasm")
            r = subprocess.run(compiler.command() + ["build", src, "--target", "wasm32-wasi", "-o", out_wasm],
                               capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            run = subprocess.run([wt, "run", out_wasm], capture_output=True, text=True, check=True, timeout=TIMEOUT)
            self.assertIn("mismatches: 0\n", run.stdout)
            self.assertIn("tuff_pow: 8\n", run.stdout)
            self.assertIn("indirect_pow: 8\n", run.stdout)


if __name__ == "__main__":
    unittest.main()
