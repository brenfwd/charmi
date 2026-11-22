"""charmc links no dynamic libcrypto: Charmi has no native crypto and links aws-lc statically (std.crypto
wraps the vendored aws-lc), so the compiler's own hashing (std.crypto.hash) must not pull the system's
libcrypto.so into the compiler.  Static checks only: the ELF dynamic section of each built compiler is read
(no compiler is run), and charmc/ is scanned for the deleted native hashes."""

from __future__ import annotations

import glob
import os
import re
import subprocess
import sys
import unittest

REQUIRES_CHARMC = True  # tests/run_tests.py: a skip here fails the gate
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))

# A shared-library name of a system crypto library (OpenSSL, LibreSSL, BoringSSL, a dynamic aws-lc).
DYNAMIC_CRYPTO = re.compile(r"^lib(crypto|ssl)\.so")


def built_compilers() -> list[str]:
    """The charmc binaries this checkout or the gate built: $CHARMC, build/dev, build/charmc/*, stage 1."""
    found = [os.environ.get("CHARMC", ""), os.path.join(ROOT, "build", "dev", "charmc"),
             os.path.join(ROOT, "build", "wasm-bootstrap", "stage1", "charmc")]
    found += glob.glob(os.path.join(ROOT, "build", "charmc", "*", "charmc"))
    return sorted({p for p in found if p and os.path.isfile(p) and os.access(p, os.X_OK)})


def needed_libraries(exe: str) -> list[str]:
    """The shared libraries `exe` loads: its DT_NEEDED entries (empty for a static executable), or on
    macOS its Mach-O load commands (`otool -L`: one indented path per line after the file's own)."""
    if sys.platform == "darwin":
        out = subprocess.run(["otool", "-L", exe], capture_output=True, text=True, timeout=60).stdout
        return [os.path.basename(line.split()[0]) for line in out.splitlines()[1:] if line.strip()]
    out = subprocess.run(["readelf", "-d", "-W", exe], capture_output=True, text=True, timeout=60).stdout
    return re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", out)


class NoDynamicCryptoTests(unittest.TestCase):
    def test_built_compilers_need_no_libcrypto(self) -> None:
        exes = built_compilers()
        if not exes:
            self.skipTest("no charmc built")
        for exe in exes:
            crypto = [lib for lib in needed_libraries(exe) if DYNAMIC_CRYPTO.match(lib)]
            self.assertEqual(crypto, [], f"{exe} links a dynamic crypto library; aws-lc must be static")

    def test_charmc_uses_no_native_hash(self) -> None:
        native = re.compile(r"^\s*(pub\s+)?import\s+std\.hash\.(sha1|sha256|md5)\b", re.M)
        hits = []
        for path in glob.glob(os.path.join(ROOT, "charmc", "src", "**", "*.charmi"), recursive=True):
            with open(path, encoding="utf-8") as f:
                if native.search(f.read()):
                    hits.append(os.path.relpath(path, ROOT))
        self.assertEqual(hits, [], "charmc hashes with std.crypto.hash (aws-lc), not a native std.hash hash")
        self.assertEqual(glob.glob(os.path.join(ROOT, "std", "hash", "sha*.charmi")), [])

    def test_detects_a_dynamic_libcrypto(self) -> None:
        self.assertTrue(DYNAMIC_CRYPTO.match("libcrypto.so.3"))
        self.assertFalse(DYNAMIC_CRYPTO.match("libc.so.6"))


if __name__ == "__main__":
    unittest.main()
