"""Optimized code generation in partitions on several threads (D-2920): the
module after the passes is split into ``CHARMI_CODEGEN_SPLIT`` partitions whose
objects ``cc -r`` combines.  The executable must not depend on the number of
threads (``CHARMI_CODEGEN_THREADS``), and must behave as the one-module build."""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import unittest

from tests.unit.test_incremental import Lab, Run

# Exported functions (which stay definitions after the passes inline them) in
# three modules, so that four partitions each get a body, with calls, a private
# string constant and a constant array that cross partitions.
FILES = {
    "pkg/charmi.toml": '[package]\nname = "split"\nversion = "0.1.0"\n',
    "pkg/src/main.charmi": """\
import util
import more

extern "c" { fn printf(fmt: *u8, ...) i32 }

@export("split_tri")
pub fn tri(n: i32) i32 {
    var s: i32 = 0
    var i: i32 = 0
    while i <= n {
        s = s +% i *% more.bump()
        i = i +% 1
    }
    s
}

pub fn main() i32 {
    let a = util.fib(12)
    let b = tri(6)
    let c = more.paths(3, 3)
    unsafe { printf("%d %d %d %s\\n".ptr, a, b, c, util.greeting().ptr) }
    0
}
""",
    "pkg/src/util.charmi": """\
@export("split_fib")
pub fn fib(n: i32) i32 {
    var a: i32 = 0
    var b: i32 = 1
    var i: i32 = 0
    while i < n {
        let t = a +% b
        a = b
        b = t
        i = i +% 1
    }
    a
}

pub fn greeting() []u8 { "hello split\\x00" }
""",
    "pkg/src/more.charmi": """\
const STEPS: [4]i32 = [3, 1, 4, 1]

@export("split_bump")
pub fn bump() i32 { STEPS[2] }

/// (b + 1) * (b + 2) * .. * (b + a).
@export("split_paths")
pub fn paths(a: i32, b: i32) i32 {
    var r: i32 = 1
    var i: i32 = 0
    while i < a {
        r = r *% (b +% i +% 1)
        i = i +% 1
    }
    r
}
""",
}
EXPECT = "0\n144 84 120 hello split\n"


@unittest.skipUnless(platform.system() == "Linux", "the split is for the Linux host (D-2920)")
class SplitTests(unittest.TestCase):

    def build(self, lab: Lab, split: str, threads: str) -> tuple[Run, str]:
        """An -O2 build without the cache (every build runs LLVM); the run and the executable's hash."""
        env = {"CHARMI_CODEGEN_SPLIT": split, "CHARMI_CODEGEN_THREADS": threads}
        r = lab.build(["-O2"], cache=False, env=env)
        self.assertEqual(r.rc, 0, r.err)
        with open(lab.path("out/exe"), "rb") as f:
            return r, hashlib.sha256(f.read()).hexdigest()

    def test_the_executable_does_not_depend_on_the_threads(self) -> None:
        lab = Lab(self, FILES)
        one, h1 = self.build(lab, "4", "1")
        four, h4 = self.build(lab, "4", "4")
        self.assertEqual(one.program, EXPECT)
        self.assertEqual(one.count("codegen_parts"), 4)
        self.assertEqual(four.count("codegen_parts"), 4)
        self.assertEqual(h1, h4)
        two, h2 = self.build(lab, "4", "2")
        self.assertEqual(h2, h1)

    def test_a_split_build_runs_as_the_one_module_build(self) -> None:
        lab = Lab(self, FILES)
        whole, _ = self.build(lab, "0", "4")
        self.assertEqual(whole.count("codegen_parts"), 0)
        self.assertEqual(whole.program, EXPECT)
        split, _ = self.build(lab, "3", "3")
        self.assertEqual(split.count("codegen_parts"), 3)
        self.assertEqual(split.program, whole.program)

    def test_the_split_is_asked_for(self) -> None:
        # Off by default (slower on charmc, D-2920); `auto` does not split a module this small.
        lab = Lab(self, FILES)
        for split in ("", "auto"):
            r, _ = self.build(lab, split, "4")
            self.assertEqual(r.count("codegen_parts"), 0, split)
            self.assertEqual(r.program, EXPECT)


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def llvm_bindir() -> str | None:
    """The bin directory of the llvm-config std.llvm links against (tools/llvm_config.py), or None without LLVM."""
    try:
        config = subprocess.run(["uv", "run", "python", "tools/llvm_config.py", "--config"], cwd=ROOT,
                                capture_output=True, text=True, timeout=120, check=True).stdout.strip()
        return subprocess.run([config, "--bindir"], capture_output=True, text=True, timeout=60,
                              check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def pinned_version() -> str:
    """The LLVM major.minor `passes.pinned_llvm` accepts, e.g. "22.1"."""
    with open(os.path.join(ROOT, "std", "llvm", "passes.charmi"), encoding="utf-8") as f:
        m = re.search(r"major == (\d+) and minor == (\d+)", f.read())
    assert m, "passes.pinned_llvm's version test"
    return m.group(1) + "." + m.group(2)


def pinned_text(name: str) -> str:
    with open(os.path.join(ROOT, "std", "llvm", "passes.charmi"), encoding="utf-8") as f:
        m = re.search(r'^const ' + name + r': \[\]u8 =\s*"([^"]*)"$', f.read(), re.M)
    assert m, name
    return m.group(1)


class PipelineHalvesTests(unittest.TestCase):
    """`passes.split_pipeline`'s pinned texts (codegen-split-3): the two halves, in order, are
    `default<O2>` as the linked LLVM prints it for each target, with charmc's options."""

    def test_the_halves_are_default_o2(self) -> None:
        bindir = llvm_bindir()
        if bindir is None:
            self.skipTest("no LLVM")
        opt = os.path.join(bindir, "opt")
        # An LLVM without `opt`, or a pin bump, fails here: the per-partition split must not
        # silently fall back to whole-module passes (pinned_llvm() false) without a red test.
        self.assertIsNotNone(shutil.which(opt), "the pinned pipeline texts are checked with " + opt)
        version = subprocess.run([opt, "--version"], capture_output=True, text=True, timeout=60).stdout
        pinned = pinned_version()
        self.assertIn("version " + pinned + ".", version,
                      "std/llvm/passes.charmi's pipeline texts are LLVM " + pinned
                      + "'s: regenerate them with `opt -print-pipeline-passes` and bump pinned_llvm")
        rest = pinned_text("O2_PER_PARTITION")
        self.assertTrue(rest.startswith("recompute-globalsaa,"))
        for triple, serial in (("x86_64-unknown-linux-gnu", "O2_SERIAL_X86_64"),
                               ("aarch64-unknown-linux-gnu", "O2_SERIAL_AARCH64")):
            printed = subprocess.run(
                [opt, "-vectorize-slp=false", "-mtriple=" + triple, "-passes=default<O2>",
                 "-print-pipeline-passes", "-disable-output", "-"],
                input="", capture_output=True, text=True, timeout=120, check=True).stdout.strip()
            self.assertEqual(pinned_text(serial) + "," + rest, printed, triple)


if __name__ == "__main__":
    unittest.main()
