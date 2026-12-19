"""Optimized code generation in partitions on several threads:
the module after the passes is split into ``CHARMI_CODEGEN_SPLIT`` partitions
(by default at -O0, with or without -g, and -O2: as many as its size gives) whose objects ``cc -r`` combines.  The executable must not depend on the number of
threads (``--threads``), and must behave as the one-module build.  The function bodies are made
on worker threads too: the IR text must not depend on the threads either."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import platform
import subprocess
import types
import unittest

from tests.unit.gaps import gap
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


@unittest.skipUnless(platform.system() == "Linux", "the split is for the Linux host")
class SplitTests(unittest.TestCase):

    def build(self, lab: Lab, split: str, threads: str, flags: tuple[str, ...] = ("-O2",)) -> tuple[Run, str]:
        """A build without the cache (every build runs LLVM); the run and the executable's hash."""
        env = {"CHARMI_CODEGEN_SPLIT": split}
        r = lab.build(list(flags) + ["--threads", threads], cache=False, env=env)
        self.assertEqual(r.rc, 0, r.err)
        with open(lab.path("out/exe"), "rb") as f:
            return r, hashlib.sha256(f.read()).hexdigest()

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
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

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_a_split_build_runs_as_the_one_module_build(self) -> None:
        lab = Lab(self, FILES)
        whole, _ = self.build(lab, "0", "4")
        self.assertEqual(whole.count("codegen_parts"), 0)
        self.assertEqual(whole.program, EXPECT)
        split, _ = self.build(lab, "3", "3")
        self.assertEqual(split.count("codegen_parts"), 3)
        self.assertEqual(split.program, whole.program)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_a_small_module_is_one_module_by_default(self) -> None:
        # The split is -O2's default, as `auto`: a module this small is not split, and
        # its pipeline halves on the one module give the bytes of the whole pipeline.
        lab = Lab(self, FILES)
        whole, h0 = self.build(lab, "0", "4")
        for split in ("", "auto"):
            r, h = self.build(lab, split, "4")
            self.assertEqual(r.count("codegen_parts"), 0, split)
            self.assertEqual(r.program, EXPECT)
            self.assertEqual(h, h0, split)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_a_large_module_splits_by_default_at_o0_and_o2_only(self) -> None:
        lab = Lab(self, large_program(LARGE_FNS))
        for level in ("-O0", "-O2"):
            default, h = self.build(lab, "", "2", (level,))
            self.assertGreaterEqual(default.count("codegen_parts"), 2, level)
            self.assertEqual(default.program, large_expect(LARGE_FNS))
            auto, ha = self.build(lab, "auto", "3", (level,))
            self.assertEqual(ha, h, level)
            whole, _ = self.build(lab, "0", "2", (level,))
            self.assertEqual(whole.count("codegen_parts"), 0)
            self.assertEqual(whole.program, default.program)
        r = lab.build(["-O3", "--threads", "2"], cache=False)
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(r.count("codegen_parts"), 0)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_o0_split_does_not_depend_on_the_threads_with_or_without_debug_info(self) -> None:
        # -O0 splits by default, -g too: the executable is the same bytes whether one
        # thread or four emit the partitions, and runs as the one-module build.
        lab = Lab(self, FILES)
        for flags in (("-O0",), ("-O0", "-g")):
            whole, _ = self.build(lab, "0", "4", flags)
            self.assertEqual(whole.count("codegen_parts"), 0, flags)
            one, h1 = self.build(lab, "4", "1", flags)
            four, h4 = self.build(lab, "4", "4", flags)
            self.assertEqual(one.count("codegen_parts"), 4, flags)
            self.assertEqual(four.count("codegen_parts"), 4, flags)
            self.assertEqual(h1, h4, flags)
            self.assertEqual(one.program, whole.program)
            self.assertEqual(one.program, EXPECT)


    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_function_bodies_do_not_depend_on_the_threads(self) -> None:
        # Enough functions for worker threads to make the bodies (codegen.parallel.MIN_FUNCTIONS),
        # each using strings, statics, a large copy and a recursion counter that the main thread
        # makes again in its order: the IR is the same bytes with 1 thread (serial) and 4.
        lab = Lab(self, bodies_program(BODY_FNS))
        texts = {}
        for threads in ("1", "4"):
            r = lab.build(["-O0", "--threads", threads], cache=False, env={"CHARMI_CODEGEN_SPLIT": "0"})
            self.assertEqual(r.rc, 0, r.err)
            self.assertEqual(r.program, bodies_expect(BODY_FNS))
            texts[threads] = r.ll
            if threads == "1":
                self.assertEqual(r.count("bodies_threaded") + r.count("bodies_redone"), 0)
            else:
                self.assertGreater(r.count("bodies_threaded"), BODY_FNS)
        self.assertEqual(texts["1"], texts["4"])


# Functions of every kind of global a body makes on the way (codegen.parallel.make_like).
BODY_FNS = 700


def bodies_program(fns: int) -> dict[str, str]:
    lines = ['extern "c" { fn printf(fmt: *u8, ...) i32 }', "",
             "const Big = struct { a: u64, b: u64, c: u64, d: u64, e: u64, f: u64, g: u64, h: u64, i: u64 }",
             "const Deep = enum { StackExhausted }", ""]
    for i in range(fns):
        lines.append("const TABLE%d: [3]u64 = [%d, %d, %d]" % (i, i, i + 1, i + 2))
        lines.append("@recursive(max_depth = 4)")
        lines.append("fn body%d(x: u64, n: u32) Deep!u64 {" % i)
        lines.append('    let s = "text %d"' % (i % 50))
        lines.append("    var big = Big { a: x, b: 1, c: 2, d: 3, e: 4, f: 5, g: 6, h: 7, i: TABLE%d[(x %% 3) as usize] }" % i)
        lines.append("    let copy = big")
        lines.append("    big.a = copy.i +% (s.len as u64)")
        lines.append("    if n == 0 { Ok(big.a) } else { body%d(big.a, n -%% 1) }" % i)
        lines.append("}")
        lines.append("")
    lines.append("pub fn main() i32 {")
    lines.append("    var t: u64 = 0")
    for i in range(fns):
        lines.append("    t = t +%% (body%d(t %% 7, 2).ok() ?? 0)" % i)
    lines.append('    unsafe { printf("%llu\\n".ptr, t) }')
    lines.append("    0")
    lines.append("}")
    return {"pkg/charmi.toml": '[package]\nname = "bodies"\nversion = "0.1.0"\n',
            "pkg/src/main.charmi": "\n".join(lines) + "\n"}


def bodies_expect(fns: int) -> str:
    t = 0
    for i in range(fns):
        x = t % 7
        for _ in range(3):
            table = [i, i + 1, i + 2]
            x = table[x % 3] + len("text %d" % (i % 50))
        t = (t + x) & 0xFFFFFFFFFFFFFFFF
    return "0\n%d\n" % t


# Enough exported straight-line functions for `auto` to plan two partitions or more (one per
# 50,000 instructions after the passes, backend.PART_INSTRUCTIONS).
LARGE_FNS = 600
LARGE_STEPS = 40


def large_program(fns: int) -> dict[str, str]:
    lines = ['extern "c" { fn printf(fmt: *u8, ...) i32 }', ""]
    for i in range(fns):
        lines.append('@export("split_big_%d")' % i)
        lines.append("pub fn big%d(x: u32) u32 {" % i)
        lines.append("    var s: u32 = x")
        for k in range(LARGE_STEPS):
            lines.append("    s = (s *%% %d +%% %d) ^ (s >> %d)" % (2 * k + 3, i + k, k % 7 + 1))
        lines.append("    s")
        lines.append("}")
        lines.append("")
    lines.append("pub fn main() i32 {")
    lines.append("    var t: u32 = 0")
    for i in range(fns):
        lines.append("    t = t ^ big%d(t +%% %d)" % (i, i))
    lines.append('    unsafe { printf("%u\\n".ptr, t) }')
    lines.append("    0")
    lines.append("}")
    return {"pkg/charmi.toml": '[package]\nname = "big"\nversion = "0.1.0"\n',
            "pkg/src/main.charmi": "\n".join(lines) + "\n"}


def large_expect(fns: int) -> str:
    mask = 0xFFFFFFFF
    t = 0
    for i in range(fns):
        s = (t + i) & mask
        for k in range(LARGE_STEPS):
            s = ((s * (2 * k + 3) + i + k) & mask) ^ (s >> (k % 7 + 1))
        t ^= s
    return "0\n%d\n" % t


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load_tool(name: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "tools", name + ".py"))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gen = load_tool("gen_split_pipeline")


def passes_text() -> str:
    with open(gen.PASSES, encoding="utf-8") as f:
        return f.read()


class PipelineHalvesTests(unittest.TestCase):
    """`passes.split_pipeline`'s pinned texts (codegen-split-3): the two halves, in order, are
    `default<O2>` as the linked LLVM prints it for each target, with charmi's options.  A pin
    bump regenerates them with tools/gen_split_pipeline.py."""

    def test_the_pinned_version_is_the_llvm_pin(self) -> None:
        # A bump of the LLVM charmi links (tools/llvm_libc_build.py's LLVM main pin: the static entry over
        # LLVM-libc) fails here, with or without LLVM installed, until tools/gen_split_pipeline.py has run: -O2
        # would otherwise fall back to whole-module passes.
        major, minor = load_tool("llvm_libc_build").LLVM_VERSION.split(".")[:2]
        self.assertEqual(gen.pinned_version(passes_text()), (int(major), int(minor)),
                         "run `uv run tools/gen_split_pipeline.py` after an LLVM pin bump")

    def test_the_halves_are_default_o2(self) -> None:
        try:
            opt = gen.opt_path()
        except (OSError, subprocess.SubprocessError, SystemExit):
            self.skipTest("no LLVM `opt` (the static entry builds none; CHARMI_OPT names one)")
        version = gen.opt_version(opt)
        text = passes_text()
        self.assertEqual(gen.pinned_version(text), version,
                         "run `uv run tools/gen_split_pipeline.py` after an LLVM pin bump")
        self.assertEqual(gen.rewrite(text, version, gen.halves(gen.printed_pipelines(opt))), text,
                         "run `uv run tools/gen_split_pipeline.py`")
        self.assertTrue(gen.pinned_text(text, gen.PER_PARTITION).startswith(gen.CUT))


class PinBumpTests(unittest.TestCase):
    """A pin bump is one command (tools/gen_split_pipeline.py): it rewrites the version and the
    texts from what `opt` prints, and refuses a pipeline it cannot cut."""

    def printed(self, extra: str) -> dict[str, str]:
        rest = gen.CUT + "function(new-pass),globaldce"
        return {triple: "a,b" + extra + "," + rest for triple, _ in gen.SERIAL}

    def test_a_bump_rewrites_the_version_and_the_texts(self) -> None:
        text = passes_text()
        bumped = gen.rewrite(text, (23, 0), gen.halves(self.printed(",loop-new")))
        self.assertEqual(gen.pinned_version(bumped), (23, 0))
        for _, name in gen.SERIAL:
            self.assertEqual(gen.pinned_text(bumped, name), "a,b,loop-new")
        self.assertEqual(gen.pinned_text(bumped, gen.PER_PARTITION), gen.CUT + "function(new-pass),globaldce")
        self.assertEqual(len(bumped.splitlines()), len(text.splitlines()))
        # Back to the pinned texts: the rewrite is exact.
        old = {name: gen.pinned_text(text, name) for name in [n for _, n in gen.SERIAL] + [gen.PER_PARTITION]}
        self.assertEqual(gen.rewrite(bumped, gen.pinned_version(text), old), text)

    def test_a_pipeline_without_the_cut_is_refused(self) -> None:
        printed = {triple: "a,b,globaldce" for triple, _ in gen.SERIAL}
        with self.assertRaisesRegex(ValueError, "recompute-globalsaa"):
            gen.halves(printed)

    def test_halves_that_differ_per_target_are_refused(self) -> None:
        printed = self.printed("")
        printed["aarch64-unknown-linux-gnu"] += ",extra"
        with self.assertRaisesRegex(ValueError, "per-partition half differs"):
            gen.halves(printed)


if __name__ == "__main__":
    unittest.main()
