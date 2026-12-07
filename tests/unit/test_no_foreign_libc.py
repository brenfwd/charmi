"""No musl, glibc, libstdc++ or libgcc anywhere in what Charmi builds or links (user ground rule, 2026-11-30).

libc and libm come only from LLVM-libc; a C++ runtime only from LLVM (libc++, libc++abi, libunwind, statically over
LLVM-libc); compiler support only from compiler-rt.  This test fails when the vendored-dependency table, the licence
allowlist, the vendored libraries charmc links, std's `@link` names or the files that write link lines name one of
them.  Docs may say they are not supported; vendored upstream patches keep their upstream context lines.
"""
import glob
import os
import re
import subprocess
import sys
import tomllib
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

FORBIDDEN = re.compile(r"musl|glibc|libstdc\+\+|-lstdc\+\+|libgcc_s|libgcc|-lgcc|wasi-libc|wasi-sdk", re.IGNORECASE)

# The files that produce link lines or build the vendored archives: none may name a forbidden library at all.
LINK_FILES = [
    "ci.sh",
    "charmc/src/backend/staticlink.charmi",
    "charmc/src/build/driver/ld.charmi",
    "charmc/src/build/driver/link.charmi",
    "tools/staticlink.py",
    "tools/llvm_config.py",
    "tools/cdep_build.py",
    "tools/llvm_libc_build.py",
    "tools/llvm_libc_overlay_build.py",
    "tools/llvm_libc_wasm_build.py",
    "tools/libcxx_build.py",
    "tools/awslc_build.py",
    "tools/llvm_static_build.py",
    "tools/third_party_licenses.py",
    "tools/vendored.py",
] + sorted(os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, "bootstrap", "*.sh")))


# Files that may say "musl": the rule itself, the diagnostics and their tests that reject a `-musl` triple, this test,
# decision and checklist history, vendored upstream patches and lock files.
MUSL_EXEMPT_PREFIXES = ("docs/", "third_party/patches/", "tests/charmc/goldens/")
MUSL_EXEMPT_FILES = {
    "CLAUDE.md", "AGENTS.md", "uv.lock", "examples/README.md", "charmc/src/usage.charmi", "tests/unit/test_no_foreign_libc.py",
    "charmc/src/build/driver/settle.charmi", "charmc/src/build/driver/static_checks.charmi",
    "charmc/src/build/targets.charmi", "tools/targets.py", "tests/unit/test_static.py", "tests/unit/test_cross.py",
}


def read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def hits(text: str) -> list[str]:
    return [f"{n}: {line.strip()}" for n, line in enumerate(text.splitlines(), 1) if FORBIDDEN.search(line)]


class NoForeignLibcTests(unittest.TestCase):
    def test_deps_table_names_none(self) -> None:
        text = read("third_party/deps.toml")
        self.assertEqual(hits(text), [], "third_party/deps.toml")
        for name, entry in tomllib.loads(text).items():
            self.assertIsNone(FORBIDDEN.search(name), name)
            if isinstance(entry, dict):
                self.assertIsNone(FORBIDDEN.search(str(entry.get("lib", ""))), name)

    def test_link_files_name_none(self) -> None:
        for rel in LINK_FILES:
            if os.path.exists(os.path.join(ROOT, rel)):
                self.assertEqual(hits(read(rel)), [], rel)

    def test_no_vendored_tree_or_licence_of_one(self) -> None:
        for d in ("third_party", "third_party/licenses", "tools"):
            for name in os.listdir(os.path.join(ROOT, d)):
                self.assertIsNone(FORBIDDEN.search(name), os.path.join(d, name))

    def test_std_links_none(self) -> None:
        link = re.compile(r'@link\("([^"]*)"\)')
        for path in glob.glob(os.path.join(ROOT, "std", "**", "*.charmi"), recursive=True):
            with open(path, encoding="utf-8") as f:
                for lib in link.findall(f.read()):
                    self.assertIsNone(FORBIDDEN.search(lib), f"{os.path.relpath(path, ROOT)}: @link(\"{lib}\")")
                    self.assertNotIn(lib, ("gcc", "gcc_s", "stdc++", "muslm"), os.path.relpath(path, ROOT))

    def test_no_tracked_file_names_musl_outside_the_allowlist(self) -> None:
        tracked = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True)
        found = []
        for rel in tracked.stdout.split("\0"):
            if not rel or rel.startswith(MUSL_EXEMPT_PREFIXES) or rel in MUSL_EXEMPT_FILES:
                continue
            try:
                text = read(rel)
            except (UnicodeDecodeError, OSError):
                continue
            found += [f"{rel}:{h}" for h in hits(text) if re.search("musl", h, re.IGNORECASE)]
        self.assertEqual(found, [], "musl is not a dependency, a target or a reference anywhere (CLAUDE.md); "
                         "reword it, or allowlist a file that must state the rule or reject a `-musl` triple")

    def test_the_pattern_catches_each_name(self) -> None:
        for word in ("musl", "libmuslm.a", "glibc", "-lstdc++", "libgcc_s.so", "-lgcc", "wasi-libc", "wasi-sdk"):
            self.assertIsNotNone(FORBIDDEN.search(word), word)


if __name__ == "__main__":
    unittest.main()
