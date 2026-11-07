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

from charmi0 import inputs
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


def case_insensitive_fs():
    """Patch the ``inputs`` existence questions to answer like a
    case-insensitive file system; ``listdir`` keeps the real names."""
    def isfile(p: str) -> bool:
        r = ci_real(p)
        return r is not None and os.path.isfile(r)

    def isdir(p: str) -> bool:
        r = ci_real(p)
        return r is not None and os.path.isdir(r)

    def exists(p: str) -> bool:
        return ci_real(p) is not None

    return mock.patch.multiple(inputs, isfile=isfile, isdir=isdir, exists=exists)


class CaseExactModuleTests(PackageTestCase):
    FILES = {
        # `import p.Thing` names item `Thing` of module `p`, while
        # `p/thing.charmi` is module `p.thing` (like std.str.Format and
        # std/str/format.charmi).
        "src/main.charmi": "import p.Thing\npub fn main() i32 { let t = Thing { x: 1 }\n t.x }\n",
        "src/p.charmi": "pub const Thing = struct { pub x: i32 }\n",
        "src/p/thing.charmi": "pub fn f() i32 { 2 }\n",
    }

    def test_fake_is_case_insensitive(self):
        self.program(dict(self.FILES))
        with case_insensitive_fs():
            self.assertTrue(inputs.isfile(os.path.join(self.root, "src", "p", "Thing.charmi")))
        self.assertFalse(inputs.exact_case(os.path.join(self.root, "src"), ["p", "Thing.charmi"]))
        self.assertTrue(inputs.exact_case(os.path.join(self.root, "src"), ["p", "thing.charmi"]))

    def test_item_import_is_not_a_case_folded_module(self):
        with case_insensitive_fs():
            self.ok(dict(self.FILES))

    def test_case_folded_package_dir_is_not_found(self):
        with case_insensitive_fs():
            diags = self.expect({
                "src/main.charmi": "import P.thing  // <- N009\npub fn main() i32 { 0 }\n",
                "src/p/thing.charmi": "pub fn f() i32 { 2 }\n",
            })
        self.assertIn("cannot find module `P.thing`", diags.render("short"))

    def test_case_folded_module_is_not_found(self):
        with case_insensitive_fs():
            self.expect({
                "src/main.charmi": "import p.Thing  // <- N009\npub fn main() i32 { 0 }\n",
                "src/p/thing.charmi": "pub fn f() i32 { 2 }\n",
            })

    def test_std_format_items_on_case_insensitive_fs(self):
        # The real failure: std.net's `import std.str.Format`.
        with case_insensitive_fs():
            self.ok({
                "src/main.charmi": "import std.str.Format\nimport std.crypto.Random\n"
                                   "pub fn main() i32 { 0 }\n",
            })

    def test_case_only_clash_is_n016(self):
        diags = self.expect({
            "src/main.charmi": "import p.thing  // <- N016\npub fn main() i32 { thing.f() }\n",
            "src/p/thing.charmi": "pub fn f() i32 { 2 }\n",
            "src/p/Thing.charmi": "pub fn f() i32 { 3 }\n",
        })
        self.assertIn("differ only in case", diags.render("short"))

    def test_module_beside_its_package_is_no_clash(self):
        self.ok({
            "src/main.charmi": "import p\nimport p.thing\npub fn main() i32 { thing.f() }\n",
            "src/p.charmi": "",
            "src/p/thing.charmi": "pub fn f() i32 { 2 }\n",
        })

    def test_manifest_main_is_case_exact(self):
        from charmi0 import project
        self.program({"charmi.toml": "", "src/main.charmi": "pub fn main() i32 { 0 }\n"})
        self.assertTrue(project.exact_module_path(os.path.join(self.root, "src"), ["main"]))
        self.assertFalse(project.exact_module_path(os.path.join(self.root, "src"), ["Main"]))


# -- 2: Homebrew OpenSSL for a dynamic macOS link (D-515) ---------------------


class MacOpensslTests(unittest.TestCase):
    def find(self, files, link_args=(), env=None, pc=""):
        from charmi0 import driver
        return driver.macos_openssl_libdir(list(link_args), isfile=lambda p: p in files, env=env or {},
                                           pkg_config=lambda name: pc)

    def test_homebrew_arm_then_intel(self):
        self.assertEqual(self.find({"/opt/homebrew/opt/openssl@3/lib/libcrypto.dylib",
                                    "/usr/local/opt/openssl@3/lib/libcrypto.dylib"}), "/opt/homebrew/opt/openssl@3/lib")
        self.assertEqual(self.find({"/usr/local/opt/openssl@3/lib/libcrypto.dylib"}), "/usr/local/opt/openssl@3/lib")
        self.assertEqual(self.find({"/opt/local/lib/libcrypto.a"}), "/opt/local/lib")
        self.assertEqual(self.find(set()), "")

    def test_overrides(self):
        files = {"/opt/homebrew/opt/openssl@3/lib/libcrypto.dylib", "/x/lib/libcrypto.dylib", "/pc/libcrypto.dylib",
                 "/brew/opt/openssl@3/lib/libcrypto.dylib"}
        self.assertEqual(self.find(files, ["-L/x/lib"]), "")  # the link's own -L has it
        self.assertEqual(self.find(files, env={"CHARMI0_OPENSSL_LIBDIR": "/y"}), "/y")
        self.assertEqual(self.find(files, pc="/pc"), "/pc")
        self.assertEqual(self.find(files, env={"HOMEBREW_PREFIX": "/brew"}), "/brew/opt/openssl@3/lib")


# -- 3: libclang.dylib and the SDK's headers (D-516) --------------------------


class MacLibclangTests(unittest.TestCase):
    def test_bundled_name(self):
        from charmi0.bindgen import clang_env
        self.assertTrue(clang_env.bundled_library("/w/clang/cindex.py", "Darwin").endswith("native/libclang.dylib"))
        self.assertTrue(clang_env.bundled_library("/w/clang/cindex.py", "Linux").endswith("native/libclang.so"))

    def test_macos_candidates(self):
        from charmi0.bindgen import clang_env
        have = ["/Library/Developer/CommandLineTools/usr/lib/libclang.dylib",
                "/opt/homebrew/opt/llvm/lib/libclang.dylib", "/usr/lib/llvm-18/lib/libclang-18.so.1"]
        import fnmatch
        got = clang_env.system_candidates("Darwin", lambda pat: [h for h in have if fnmatch.fnmatch(h, pat)])
        self.assertEqual(got, have[1::-1])
        got = clang_env.system_candidates("Linux", lambda pat: [h for h in have if fnmatch.fnmatch(h, pat)])
        self.assertEqual(got, [have[2]])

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


class CrossSpawnProbeTests(unittest.TestCase):
    def test_glibc_target_takes_np(self):
        from charmi0 import cheaders as C
        self.assertEqual(C.spawn_chdir_of_text(SPAWN_BOTH, "aarch64-unknown-linux-gnu"), (C.SPAWN_CHDIR_NP, ""))
        self.assertEqual(C.spawn_chdir_of_text(SPAWN_STD_ONLY, "aarch64-unknown-linux-gnu")[0], "")
        # macOS 26's SDK declares both: the standard name.
        self.assertEqual(C.spawn_chdir_of_text(SPAWN_BOTH, "aarch64-apple-darwin"), (C.SPAWN_CHDIR, ""))

    def test_macos_headers_for_linux_are_refused(self):
        from charmi0 import cheaders as C
        text = '# 1 "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk/usr/include/spawn.h"\n' + SPAWN_STD_ONLY
        self.assertIn("macOS header", C.foreign_headers(text, "aarch64-unknown-linux-gnu"))
        self.assertEqual(C.foreign_headers(text, "aarch64-apple-darwin"), "")

    def test_host_headers_with_addchdir_fall_through_to_zig(self):
        # A "host compiler" whose <spawn.h> is macOS's (declares the standard
        # name), then zig: the glibc 2.35 cross target gets the _np name.
        import shutil
        import stat
        import tempfile
        from charmi0 import cheaders as C
        if shutil.which("zig") is None:
            self.skipTest("needs zig")
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "fakecc")
            with open(fake, "w") as f:
                f.write("#!/bin/sh\ncat >/dev/null\nprintf '# 1 \"/Library/Developer/CommandLineTools/SDKs/"
                        "MacOSX.sdk/usr/include/spawn.h\"\\n%s' '" + SPAWN_STD_ONLY + "'\n")
            os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
            C.clear_memo()
            name, why = C.spawn_chdir_function("aarch64-unknown-linux-gnu", [fake])
            C.clear_memo()
            self.assertEqual((name, why), (C.SPAWN_CHDIR_NP, ""))
            zig = shutil.which("zig")
            name, why = C.spawn_chdir_function("aarch64-unknown-linux-gnu", [zig, "cc", "-target",
                                                                              "aarch64-linux-gnu.2.35"])
            C.clear_memo()
            self.assertEqual((name, why), (C.SPAWN_CHDIR_NP, ""))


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
