"""The frozen bootstrap's tool logic (tools/xcli/stage0.py, tools/xcli/bootstrap.py): the chain cache, the order in
which `./x build` picks stage 0, the stage-0 pin round trip through deps.toml and the deps cache, and the stage 2 ==
stage 3 verdict.  No compiler is built: fake scripts and copies stand in for them."""

from __future__ import annotations

import contextlib
import gzip
import io
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import bootstrap, compiler_gate, stage0  # noqa: E402

deps = stage0.deps_module()

# A stand-in for bootstrap/wasm_bootstrap.sh: `--print-stage1` names a stage 1; a `--head-src` build writes OUT/head/
# charmc and counts itself in COUNT.
FAKE_WASM_BOOTSTRAP = """#!/bin/sh
out=""
while [ $# -gt 0 ]; do
    case "$1" in
    --print-stage1) echo /fake/stage1/charmc; exit 0 ;;
    --out) shift; out=$1 ;;
    esac
    shift
done
echo built >> "@COUNT@"
mkdir -p "$out/head" && printf 'old compiler\\n' > "$out/head/charmc"
"""


class TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        cache = mock.patch.object(stage0, "CACHE", os.path.join(self.tmp, "chain"))
        cache.start()
        self.addCleanup(cache.stop)

    def write(self, name: str, data: bytes, mode: int = 0o644) -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data)
        os.chmod(path, mode)
        return path


class CacheTest(TmpCase):
    def test_a_stored_binary_is_found_again(self) -> None:
        built = self.write("charmc", b"compiler bytes")
        entry = os.path.join(self.tmp, "entry")
        path = stage0.store_binary(built, entry, "charmc")
        self.assertEqual(stage0.cached_binary(entry, "charmc"), path)
        self.assertTrue(os.stat(path).st_mode & stat.S_IXUSR)

    def test_a_changed_binary_is_not_used(self) -> None:
        entry = os.path.join(self.tmp, "entry")
        path = stage0.store_binary(self.write("charmc", b"compiler bytes"), entry, "charmc")
        with open(path, "ab") as f:
            f.write(b"planted")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(stage0.cached_binary(entry, "charmc"))

    def test_an_entry_anyone_may_write_is_not_used(self) -> None:
        entry = os.path.join(self.tmp, "entry")
        stage0.store_binary(self.write("charmc", b"compiler bytes"), entry, "charmc")
        os.chmod(entry, 0o777)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(stage0.cached_binary(entry, "charmc"))

    def test_a_missing_entry_is_none(self) -> None:
        self.assertIsNone(stage0.cached_binary(os.path.join(self.tmp, "none"), "charmc"))


class EmbedStdTest(TmpCase):
    def test_std_is_copied_then_left_alone_until_it_changes(self) -> None:
        std, package = os.path.join(self.tmp, "std"), os.path.join(self.tmp, "pkg")
        os.makedirs(std)
        self.write("std/io.charmi", b"one")
        copy = os.path.join(package, "target", "embedded-std", "io.charmi")
        stage0.embed_std(package, std)
        with open(copy, "rb") as f:
            self.assertEqual(f.read(), b"one")
        os.unlink(copy)  # a current stamp: no copy again
        stage0.embed_std(package, std)
        self.assertFalse(os.path.exists(copy))
        self.write("std/io.charmi", b"two")  # std changed: copied again
        stage0.embed_std(package, std)
        with open(copy, "rb") as f:
            self.assertEqual(f.read(), b"two")


class OldCompilerTest(TmpCase):
    def test_the_old_compiler_is_built_once_then_cached(self) -> None:
        count = os.path.join(self.tmp, "count")
        script = self.write("wasm_bootstrap.sh", FAKE_WASM_BOOTSTRAP.replace("@COUNT@", count).encode(), 0o755)
        with mock.patch.object(stage0, "WASM_BOOTSTRAP", script), \
                mock.patch.object(stage0, "bootstrap_commit", return_value="c" * 40), \
                mock.patch.object(stage0, "pinned_sources", return_value=self.tmp), \
                contextlib.redirect_stderr(io.StringIO()):
            first = stage0.old_compiler()
            second = stage0.old_compiler()
        self.assertEqual(first, second)
        with open(first, "rb") as f:
            self.assertEqual(f.read(), b"old compiler\n")
        with open(count, encoding="utf-8") as f:
            self.assertEqual(f.read().count("built"), 1, "the second call is the cache's")

    def test_the_key_names_the_commit_and_the_stage1(self) -> None:
        with mock.patch.object(stage0, "stage1_path", return_value="/a/charmc"):
            a = stage0.chain_entry("c" * 40)
            other_commit = stage0.chain_entry("d" * 40)
        with mock.patch.object(stage0, "stage1_path", return_value="/b/charmc"):
            other_stage1 = stage0.chain_entry("c" * 40)
        self.assertEqual(len({a, other_commit, other_stage1}), 3)


# A stand-in for a `charmi`: `build ENTRY -o OUT` writes the std it was given and its own path to OUT, and counts itself.
FAKE_CHARMI = """#!/bin/sh
echo built >> "@COUNT@"
{ echo "std $CHARMI_STDLIB"; echo "built by $0"; } > "$4"
"""


class StepTest(TmpCase):
    def setUp(self) -> None:
        super().setUp()
        self.count = os.path.join(self.tmp, "count")
        self.source = os.path.join(self.tmp, "src")
        for part in stage0.STEP_PATHS:
            os.makedirs(os.path.join(self.source, part))

        def argv(compiler: stage0.Stage0, out: str) -> list[str]:
            return [compiler.path, "build", "src/main.charmi", "-o", out]

        for patch in (mock.patch.object(stage0, "pinned_sources", return_value=self.source),
                      mock.patch.object(stage0, "std_stamp", return_value="stamp"),
                      mock.patch.object(stage0, "embed_std"),
                      mock.patch.object(stage0, "build_argv", side_effect=argv)):
            patch.start()
            self.addCleanup(patch.stop)

    def fake_charmi(self, name: str, body: str) -> str:
        return self.write(name, body.replace("@COUNT@", self.count).encode(), 0o755)

    def test_a_step_is_built_once_by_the_compiler_before_it_with_its_own_std(self) -> None:
        boot = self.fake_charmi("boot", FAKE_CHARMI)
        with contextlib.redirect_stderr(io.StringIO()):
            first = stage0.step_compiler("c" * 40, boot)
            second = stage0.step_compiler("c" * 40, boot)
        self.assertEqual(first, second)
        with open(first, encoding="utf-8") as f:
            self.assertEqual(f.read(), f"std {self.source}/std\nbuilt by {boot}\n")
        with open(self.count, encoding="utf-8") as f:
            self.assertEqual(f.read().count("built"), 1, "the second call is the cache's")

    def test_another_builder_builds_the_step_again(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            one = stage0.step_compiler("c" * 40, self.fake_charmi("one", FAKE_CHARMI))
            two = stage0.step_compiler("c" * 40, self.fake_charmi("two", FAKE_CHARMI + "# another\n"))
        self.assertNotEqual(one, two)

    def test_a_step_that_does_not_build_stops_the_chain(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
            stage0.step_compiler("c" * 40, self.fake_charmi("bad", "#!/bin/sh\nexit 3\n"))
        self.assertIn("exit 3", str(stop.exception))

    def test_the_steps_run_in_number_order_each_on_the_one_before(self) -> None:
        pins = {"bootstrap": {"commit": "a"}, "bootstrap-step-10": {"commit": "d"},
                "bootstrap-step-2": {"commit": "c"}, "bootstrap-step-1": {"commit": "b"}}
        with mock.patch.object(stage0, "manifest", return_value=pins), \
                mock.patch.object(stage0, "step_compiler", side_effect=lambda commit, builder: f"{builder}>{commit}"):
            self.assertEqual(stage0.chain_compiler("boot"), "boot>b>c>d")


class FindTest(TmpCase):
    def pick(self, pinned: str | None) -> stage0.Stage0:
        with mock.patch.object(stage0, "pinned_stage0", return_value=pinned), \
                mock.patch.object(stage0, "old_compiler", return_value="/chain/charmc"), \
                mock.patch.object(stage0, "boot_compiler", return_value="/chain/boot") as boot, \
                mock.patch.object(stage0, "chain_compiler", return_value="/chain/charmi"):
            got = stage0.find()
            self.assertEqual(boot.called, pinned is None)
            return got

    def test_the_pin_comes_first(self) -> None:
        got = self.pick("/pin/charmi")
        self.assertEqual((got.path, got.kind), ("/pin/charmi", stage0.CHARMI))

    def test_else_the_bootstrap_chains_charmi(self) -> None:
        got = self.pick(None)
        self.assertEqual((got.path, got.kind), ("/chain/charmi", stage0.CHARMI))

    def test_each_kind_has_its_own_command(self) -> None:
        with mock.patch("xcli.build.llvm_link_words", return_value=["--link-arg=-lLLVM"]), \
                mock.patch("xcli.build.llvm_lld_words", return_value=["--link-arg=LLVM.a"]):
            old = stage0.build_argv(stage0.Stage0("/old", stage0.OLD, ""), "out")
            new = stage0.build_argv(stage0.Stage0("/new", stage0.CHARMI, ""), "out")
        self.assertEqual(old, ["/old", "build", "--bin", "charmc", "-o", "out", "--link-arg=-lLLVM"])
        self.assertEqual(new[:7], ["/new", "build", "src/main.charmi", "-o", "out", "--backend", "native"])
        self.assertIn("--link-arg=LLVM.a", new)


class PinTest(TmpCase):
    def setUp(self) -> None:
        super().setUp()
        self.manifest = self.write("deps.toml", b'[seed]\nversion = "v"\nurl = "https://h/s.gz"\nsha256 = "' + b"0" * 64
                                   + b'"\nunpack = false\n')
        for patch in (mock.patch.object(deps, "MANIFEST", self.manifest),
                      mock.patch.dict(os.environ, {deps.CACHE_ENV: os.path.join(self.tmp, "deps")}),
                      mock.patch.object(bootstrap, "head_version", return_value="abcdef123456")):
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_pin_is_written_adopted_and_unpacked(self) -> None:
        stage2 = self.write("stage2-native", b"\x7fELF charmi stage 2", 0o755)
        command = bootstrap.pin(stage2, self.manifest)
        entry = deps.manifest(self.manifest)[stage0.pin_entry()]
        self.assertEqual(entry["version"], "abcdef123456")
        self.assertTrue(entry["url"].endswith(f"/stage0-abcdef123456/charmi-{stage0.host()}.gz"))
        self.assertIn("gh release create stage0-abcdef123456", command)
        with gzip.open(os.path.join(self.tmp, f"charmi-{stage0.host()}.gz")) as f:
            self.assertEqual(f.read(), b"\x7fELF charmi stage 2")
        # Adopted: the pin resolves from the deps cache, with no download.
        with mock.patch.object(deps, "download", side_effect=AssertionError("no download")):
            pinned = stage0.pinned_stage0()
        with open(pinned, "rb") as f:
            self.assertEqual(f.read(), b"\x7fELF charmi stage 2")
        self.assertTrue(os.access(pinned, os.X_OK))

    def test_a_second_pin_replaces_the_first(self) -> None:
        bootstrap.pin(self.write("stage2-native", b"one", 0o755), self.manifest)
        bootstrap.pin(self.write("stage2-native", b"two", 0o755), self.manifest)
        with open(self.manifest, encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(text.count(f"[{stage0.pin_entry()}]"), 1)
        with mock.patch.object(deps, "download", side_effect=AssertionError("no download")):
            with open(stage0.pinned_stage0(), "rb") as f:
                self.assertEqual(f.read(), b"two")

    def optimized(self, check: bytes) -> str | None:
        """bootstrap.optimized with fake builds: stage 2 writes the -O2 charmi, which writes `check`."""
        stage2 = self.write("stage2-native", b"stage 2", 0o755)
        fast = os.path.join(self.tmp, "stage2-optimized")
        built: list[tuple[str, str, str, tuple[str, ...]]] = []

        def build(compiler: str, out: str, backend: str, log: str, flags: tuple[str, ...]) -> tuple[int, float]:
            built.append((compiler, out, backend, flags))
            with open(out, "wb") as f:
                f.write(b"fast" if out == fast else check)
            return 0, 0.0

        with mock.patch.object(bootstrap, "OPTIMIZED", fast), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(compiler_gate, "build_stage", side_effect=build):
            got = bootstrap.optimized(stage2)
        self.assertEqual(built, [(stage2, fast, "llvm", ("-O2",)), (fast, fast + "-check", "native", ())])
        return got

    def test_the_pin_is_optimized_and_builds_stage_2(self) -> None:
        self.assertEqual(self.optimized(b"stage 2"), os.path.join(self.tmp, "stage2-optimized"))

    def test_an_optimized_charmi_that_builds_other_bytes_is_not_pinned(self) -> None:
        self.assertIsNone(self.optimized(b"other"))

    def test_no_pin_is_none(self) -> None:
        self.assertIsNone(stage0.pinned_stage0())

    def test_an_unreachable_pin_falls_back(self) -> None:
        bootstrap.write_pin(self.manifest, stage0.pin_entry(), "v", "https://unreachable.invalid/charmi.gz", "1" * 64)
        with mock.patch.object(deps, "download_url", side_effect=OSError("unreachable")), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(stage0.pinned_stage0())
        self.assertIn("using the bootstrap chain's charmi", err.getvalue())


class SelfhostTest(TmpCase):
    """compiler_gate.selfhost with each stage's build replaced by a copy of its compiler (plus `drift` bytes)."""

    def run_selfhost(self, drift: bytes) -> tuple[int, str]:
        def build(compiler: str, out: str, backend: str, log: str) -> tuple[int, float]:
            with open(compiler, "rb") as f, open(out, "wb") as g:
                g.write(f.read() + (drift if compiler.endswith("stage2-native") else b""))
            return 0, 0.0

        first = self.write("boot", b"boot")
        out = io.StringIO()
        with mock.patch.object(compiler_gate, "build_stage", side_effect=build), contextlib.redirect_stdout(out):
            status = compiler_gate.selfhost(first, os.path.join(self.tmp, "stages"), "native")
        return status, out.getvalue()

    def test_a_stage_build_never_reads_the_build_cache(self) -> None:
        # The cache key is the compiler's bytes: with the cache on, stage 3 (built by a stage 2 equal to stage 1)
        # would be stage 2's entry replayed, and stage 2 == stage 3 would hold without a compile.
        with mock.patch.object(compiler_gate, "stage0") as fake_stage0, \
                mock.patch.object(compiler_gate.subprocess, "run", return_value=mock.Mock(returncode=0)) as run, \
                mock.patch.dict(os.environ, {"CHARMI_NO_CACHE": ""}):
            fake_stage0.build_argv.return_value = ["charmi", "build"]
            compiler_gate.build_stage("stage2", os.path.join(self.tmp, "stage3"), "native", os.path.join(self.tmp, "log"))
        self.assertEqual(run.call_args.kwargs["env"]["CHARMI_NO_CACHE"], "1")

    def test_identical_stages_pass(self) -> None:
        status, out = self.run_selfhost(b"")
        self.assertEqual(status, 0)
        self.assertIn("stage2 == stage3", out)

    def test_differing_stages_fail_and_name_the_offset(self) -> None:
        status, out = self.run_selfhost(b"!")
        self.assertEqual(status, 1)
        self.assertIn("first difference at byte 4", out)


if __name__ == "__main__":
    unittest.main()
