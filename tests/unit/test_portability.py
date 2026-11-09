"""Unit tests for the macOS / cross-target portability fixes found by
tools/target_smoke.sh on a Mac (decisions D-514..D-519).

Each test reproduces its cause on Linux with a fake: a case-insensitive
file system (the ``inputs`` layer answering like APFS), a fake Homebrew
prefix, a fake libclang search, a host header that declares
``posix_spawn_file_actions_addchdir``.
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from tests.unit.test_packages import PackageTestCase


def ci_real(path: str) -> str | None:
    """``path`` with each component matched case-insensitively against the
    real directory (what APFS does), or None if some component is missing."""
    path = os.path.abspath(path)
    parts = [p for p in path.split(os.sep) if p != ""]
    cur = os.sep
    for p in parts:
        try:
            names = os.listdir(cur)
        except OSError:
            return None
        if p in names:
            cur = os.path.join(cur, p)
            continue
        hit = [n for n in names if n.casefold() == p.casefold()]
        if len(hit) == 0:
            return None
        cur = os.path.join(cur, hit[0])
    return cur


class CaseExactModuleTests(PackageTestCase):
    FILES = {
        # `import p.Thing` names item `Thing` of module `p`, while
        # `p/thing.charmi` is module `p.thing` (like std.str.Format and
        # std/str/format.charmi).
        "src/main.charmi": "import p.Thing\npub fn main() i32 { let t = Thing { x: 1 }\n t.x }\n",
        "src/p.charmi": "pub const Thing = struct { pub x: i32 }\n",
        "src/p/thing.charmi": "pub fn f() i32 { 2 }\n",
    }


# -- 2: Homebrew OpenSSL for a dynamic macOS link (D-515) ---------------------


# -- 3: libclang.dylib and the SDK's headers (D-516) --------------------------


class MacLibclangTests(unittest.TestCase):


    def test_sdk_header(self):
        from tests import run_tests
        sdk = "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk"
        files = {sdk + "/usr/include/zlib.h"}
        self.assertEqual(run_tests.system_header("/usr/include/zlib.h", lambda p: p in files, lambda: sdk),
                         sdk + "/usr/include/zlib.h")
        self.assertEqual(run_tests.system_header("/usr/include/zlib.h", lambda p: True, lambda: sdk),
                         "/usr/include/zlib.h")
        self.assertEqual(run_tests.system_header("/usr/include/zlib.h", lambda p: False, lambda: ""),
                         "/usr/include/zlib.h")


# -- 4: the addchdir file action of a cross target (D-517) --------------------

SPAWN_BOTH = ("extern int posix_spawn (void);\nextern int posix_spawn_file_actions_addchdir (void *, const char *);\n"
              "extern int posix_spawn_file_actions_addchdir_np (void *, const char *);\n")
SPAWN_STD_ONLY = "extern int posix_spawn (void);\nextern int posix_spawn_file_actions_addchdir (void *, const char *);\n"


# -- 5: `// run-hosts:` and per-OS example output (D-518) ---------------------


class HostDirectiveTests(unittest.TestCase):
    def test_run_hosts(self):
        from tests import run_tests as R
        exp = R.parse_expectations("// run-hosts: x86_64\n// expect-exit: 0\n")
        self.assertEqual(exp.problems, [])
        self.assertEqual(R.host_skip(exp, ("x86_64", "linux")), "")
        self.assertIn("skipped", R.host_skip(exp, ("aarch64", "macos")))
        exp = R.parse_expectations("// run-hosts: linux\n")
        self.assertIn("skipped", R.host_skip(exp, ("aarch64", "macos")))
        self.assertEqual(R.host_skip(exp, ("aarch64", "linux")), "")
        self.assertTrue(R.parse_expectations("// run-hosts: windows\n").problems)

    def test_corpus_marks(self):
        from tests import run_tests as R
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        for rel, want in (("tests/run/simd_abi.charmi", ["x86_64"]),
                          ("tests/run/ffi_link_arg/src/main.charmi", ["linux"])):
            with open(os.path.join(root, rel)) as f:
                self.assertEqual(R.parse_expectations(f.read()).hosts, want)

    def test_example_per_os_output(self):
        import importlib.util
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        spec = importlib.util.spec_from_file_location("examples_check", os.path.join(root, "examples", "check.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with open(os.path.join(root, "examples", "42_targets.charmi")) as f:
            text = f.read()
        with mock.patch.object(mod, "host_os", lambda: "macos"):
            self.assertTrue(mod.expected_output_here(text).startswith("built for macOS AArch64"))
        with mock.patch.object(mod, "host_os", lambda: "linux"):
            self.assertTrue(mod.expected_output_here(text).startswith("built for Linux"))


if __name__ == "__main__":
    unittest.main()
