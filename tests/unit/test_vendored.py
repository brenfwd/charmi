"""`make vendored` / tools/vendored.py: `make install` builds the vendored libraries first, the target list is
charmc's, each target's entries come in build order, and the release workflow builds the same targets."""

import os
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import targets  # noqa: E402
import vendored  # noqa: E402

TIMEOUT = 60
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "release.yml")


def dry_run(*args: str) -> str:
    r = subprocess.run(["make", "--no-print-directory", "-n", "-C", ROOT, *args], capture_output=True, text=True,
                       timeout=TIMEOUT, check=True)
    return r.stdout


@unittest.skipUnless(shutil.which("make"), "make is not installed")
class MakeGraphTests(unittest.TestCase):
    def test_install_builds_the_vendored_libraries_before_linking(self) -> None:
        out = dry_run("install")
        vend = out.find('tools/vendored.py --targets "host"')
        self.assertGreaterEqual(vend, 0, out)
        self.assertLess(vend, out.find("link-compiler"), out)

    def test_vendored_all_and_a_target_list(self) -> None:
        self.assertIn('tools/vendored.py --targets "all"', dry_run("vendored-all"))
        out = dry_run("vendored", "TARGETS=x86_64-linux wasm32-wasi")
        self.assertIn('tools/vendored.py --targets "x86_64-linux wasm32-wasi"', out)

    def test_help_lists_vendored(self) -> None:
        r = subprocess.run(["make", "--no-print-directory", "-C", ROOT, "help"], capture_output=True, text=True,
                           timeout=TIMEOUT, check=True)
        self.assertIn("vendored-all", r.stdout)


class TargetTests(unittest.TestCase):
    def test_targets_are_charmcs(self) -> None:
        self.assertEqual(vendored.TARGETS, tuple(a + "-" + o for a, o in targets.SUPPORTED))
        self.assertIn("wasm32-wasi", vendored.TARGETS)

    def test_all_is_what_the_host_can_build(self) -> None:
        self.assertEqual(vendored.resolve("all", "x86_64-linux"), ["x86_64-linux", "aarch64-linux", "wasm32-wasi"])
        self.assertEqual(vendored.resolve("all", "aarch64-macos"), ["aarch64-macos", "wasm32-wasi"])
        self.assertEqual(vendored.resolve("host", "aarch64-linux"), ["aarch64-linux"])
        self.assertEqual(vendored.resolve("aarch64-linux,wasm32-wasi", "x86_64-linux"), ["aarch64-linux", "wasm32-wasi"])

    def test_unknown_and_unbuildable_targets_stop(self) -> None:
        with self.assertRaisesRegex(SystemExit, "unknown target `riscv64-linux`"):
            vendored.resolve("riscv64-linux", "x86_64-linux")
        with self.assertRaisesRegex(SystemExit, "cannot be built on x86_64-linux"):
            vendored.resolve("aarch64-macos", "x86_64-linux")

    def labels(self, target: str, host: str) -> list[str]:
        return [s.label for s in vendored.steps_for(target, host)]

    def test_entries_in_build_order(self) -> None:
        c_libs = ["sqlite", "zlib", "zstd", "blake2", "wamr", "libjpeg-turbo", "lz4"]  # third_party/deps.toml's `c-sources` entries, in order
        self.assertEqual(self.labels("x86_64-linux", "x86_64-linux"),
                         ["llvm-libc x86_64", "aws-lc x86_64", "libc++ x86_64"] + [n + " x86_64" for n in c_libs]
                         + ["libc++ (llvm) x86_64", "llvm+clang+lld x86_64", "wasm seed"])
        self.assertEqual(self.labels("aarch64-linux", "x86_64-linux"),  # cross: no host entries
                         ["llvm-libc aarch64", "aws-lc aarch64", "libc++ aarch64"] + [n + " aarch64" for n in c_libs])
        self.assertEqual(self.labels("aarch64-macos", "aarch64-macos"),
                         ["llvm+clang+lld aarch64", "llvm-libc overlay aarch64-macos",
                          "aws-lc host", "sqlite host", "blake2 host", "lz4 host", "wasm seed"])
        self.assertEqual(self.labels("wasm32-wasi", "x86_64-linux"), ["llvm-libc wasm32", "aws-lc wasm32", "blake2 wasm32", "lz4 wasm32"])


class WorkflowTests(unittest.TestCase):
    def test_release_workflow_is_manual_and_builds_every_target(self) -> None:
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed (uv run --group libcbuild)")
        with open(WORKFLOW, encoding="utf-8") as f:
            text = f.read()
        doc = yaml.safe_load(text)
        self.assertEqual(list(doc[True]), ["workflow_dispatch"])  # YAML 1.1 reads the key `on` as True
        for t in vendored.TARGETS:
            self.assertIn('"' + t + '":', text)


if __name__ == "__main__":
    unittest.main()


class PinnedLibcTests(unittest.TestCase):
    """The Linux entries are built and found against the pinned LLVM-libc (vendored.libc_entry), not the cache's
    most vendored one: a restored CI cache holds the previous recipe's LLVM-libc with its libraries, and libc++ for
    aarch64 then built against a libc without the 0009 patch's dladdr."""

    def setUp(self) -> None:
        self.saved = vendored.libc_entry, vendored.staticlink.find_libc
        vendored.libc_entry = lambda arch: ("/cache/pinned-" + arch, "")
        vendored.staticlink.find_libc = lambda arch, explicit: ("/cache/stale-" + arch, "")

    def tearDown(self) -> None:
        vendored.libc_entry, vendored.staticlink.find_libc = self.saved

    def test_the_builders_get_the_pinned_libc(self) -> None:
        step = vendored.libcxx_step("aarch64-linux", "aarch64")
        self.assertEqual(vendored.builder_env(step)[vendored.staticlink.LIBC_ENV], "/cache/pinned-aarch64")
        wasm = vendored.awslc_step("wasm32-wasi", "wasm32")
        self.assertEqual(vendored.builder_env(wasm).get(vendored.staticlink.LIBC_ENV),
                         os.environ.get(vendored.staticlink.LIBC_ENV))

    def test_an_entry_is_looked_up_against_the_pinned_libc(self) -> None:
        seen: list[str] = []
        vendored.built_against_libc(lambda arch, cache, libc_dir: seen.append(libc_dir) or "/nowhere", "x86_64", "/c")
        self.assertEqual(seen, ["/cache/pinned-x86_64"])
