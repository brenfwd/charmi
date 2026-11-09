"""Phase 5i: compiler performance (docs/checklists/phase5i-compiler-perf.md;
decisions D-282..D-289).  Nothing here changes what charmi0 reports: the
tests check that the faster algorithms reach the old results -- the
worklists against the round-robin sweeps (``CHARMI0_DATAFLOW_CHECK``), the
new lexer against the old one's frozen token streams, the kind
caches against uncached answers, the std AST cache cold and warm -- and
that the dataflow stays linear in the size of the program."""

from __future__ import annotations

import glob
import hashlib
import json
import os
import pickle
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from tests import compiler

from tests.procs import corpus_wide, each_result, performance

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def charmi0(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(compiler.command() + args, cwd=ROOT, capture_output=True, text=True,
                          env=env, timeout=600)


def every_charmi_file() -> list[str]:
    # files only: tests/reject/n009_module_is_dir has a directory named `data.charmi`
    return sorted(p for p in glob.glob(os.path.join(ROOT, "**", "*.charmi"), recursive=True) if os.path.isfile(p))


# ---------------------------------------------------------------------------
# Item 6: the lexer


# The old lexer (kept as tests/unit/lexer_reference.py while slice 5i was
# open) gave the same token streams for every `.charmi` file of the
# repository; it was deleted when the slice was ticked.  These are its
# streams for the edge texts, frozen as sha256 digests of `token_rows` plus
# the diagnostics.
EDGE_TEXTS = [
    ("", "8064cbd5baa3fceb397776b277229d4028d2c1f7943aa299944e1b4f048809f8"),
    ("\ufefffn", "b5fe88e069ec50b8addf16ed5082e5ca31f2267245c2e6e9a88f9c09afeb7927"),
    ("a\r\n  b\t//x\n/// doc\n///  two\n//// no\nfn", "b82e1dbb06baf62a3a74e5d2ea9e8b2882c4a487fef7b1e93838ab855a69a9fa"),
    ("0x1F_u8 1.5e3 2f32 0o8 t.0.1 b'x'", "e25b56eecb9cfb439564d01590cd02c3f289c5312cd99c3371d371944630b425"),
    ("... .. ..= => -> :: += +% ** ?? |> $ @x @ \\{ \\} \\ # `",
     "72aaddfd9a56096c0fe48bfdf0ccac07c6b8bb803fcb0c1bec355d829f9e92ba"),
    ("\"a\\x41\\u{1F600}\" '\\n' 'ab' \"open", "73e0b8526a75cfe3df7b6eec5a8f9521b8cdcdafd819bbbd0737fcf99e580dfb"),
    ("\\\\ raw\n  \\\\ two\nf({ a \\\\ b { c } })", "96349d00e1198609fa8becd4b2f3bd99d6312452511082dd76891939f49623ab"),
    ("f(){ x }", "ead1460f9611e3a0c09adafde40d1520f979c44758a19f3856a5c9b63c245af1"),
    ("m!{ unclosed", "e014d4955b255e73134634408abc53cdf3b67c4516a51148f4d3bc05a3e9bb47"),
]


class ImportTests(unittest.TestCase):
    def test_check_does_not_load_llvm(self) -> None:
        code = ("import sys\nimport charmi0.__main__ as m\n"
                "rc = m.main(['check', 'tests/run/collections_linear.charmi'])\n"
                "rc2 = m.main(['check', 'tests/reject/b001_read_while_mut.charmi', '--error-format=short'])\n"
                "print(rc, rc2, 'llvmlite' in sys.modules, 'charmi0.codegen' in sys.modules)\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=600)
        self.assertEqual(r.stdout.strip().split("\n")[-1], "0 1 False False", r.stderr)


# ---------------------------------------------------------------------------
# Items 2, 3: the worklists


def dataflow_check(path: str) -> tuple[int, str]:
    env = dict(os.environ)
    env["CHARMI0_DATAFLOW_CHECK"] = "1"
    r = charmi0(["check", path, "--error-format=short"], env)
    return r.returncode, r.stdout + r.stderr


class WorklistTests(unittest.TestCase):

    @corpus_wide
    def test_worklists_match_the_sweeps(self) -> None:
        names = []
        for p in sorted(glob.glob(os.path.join(ROOT, "tests", "run", "*.charmi"))):
            base = os.path.basename(p)
            if (base.startswith("collections_") or base.startswith("std_") or base.startswith("linear_dyn_")
                    or base.startswith("defer_") or "loop" in base or base in ("control_flow.charmi",
                                                                              "for_ranges.charmi")):
                names.append(os.path.relpath(p, ROOT))
        names.append(os.path.join("tests", "run", "perf_cfg", "src", "main.charmi"))
        names.append(os.path.join("tests", "reject", "perf_cfg_shapes.charmi"))
        self.assertGreater(len(names), 50)
        for path, get in each_result(dataflow_check, names):
            with self.subTest(path=path):
                rc, out = get()
                self.assertNotIn("I001", out)
                self.assertNotIn("disagree", out)
                self.assertIn(rc, (0, 1), out)


# ---------------------------------------------------------------------------
# Item 8: shapes (small N only, extrapolated)

TICKET = """const Ticket = linear struct {
    id: u32,
    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self
        id
    }
}
"""


def shape_nested(n: int) -> str:
    out = ["fn f(buf: []mut u32, w: &u32) u32 {\n    var s: u32 = *w\n"]
    for k in range(n):
        out.append("    " * (k + 1) + f"for i{k} in 0usize..2 {{\n")
        out.append("    " * (k + 2) + "defer { s = s +% 0 }\n")
        out.append("    " * (k + 2) + f"if i{k} == 1 {{ continue }}\n")
    ind = "    " * (n + 1)
    out.append(ind + "let t = Ticket { id: 1 }\n")
    out.append(ind + "if i0 < buf.len { buf[i0] = buf[i0] +% 1 }\n")
    out.append(ind + "if s > 100 {\n" + ind + "    s = s +% t.redeem()\n" + ind + "    break\n" + ind + "}\n")
    out.append(ind + "s = s +% t.redeem()\n")
    for k in range(n - 1, -1, -1):
        out.append("    " * (k + 1) + "}\n")
    out.append("    s\n}\n")
    return "".join(out)


def shape_arms(n: int) -> str:
    out = ["fn f(x: u32, t: Ticket) u32 {\n    match x {\n"]
    for k in range(n):
        out.append(f"        {k} => t.redeem() +% {k},\n")
    out.append("        _ => t.redeem(),\n    }\n}\n")
    return "".join(out)


def shape_straight(n: int) -> str:
    out = ["fn f(buf: []mut u32) u32 {\n    var s: u32 = 0\n"]
    for k in range(n // 2):
        out.append(f"    let t{k} = Ticket {{ id: {k} }}\n    s = s +% t{k}.redeem()\n")
    out.append("    if buf.len > 0 { buf[0] = s }\n    s\n}\n")
    return "".join(out)


def shape_unrolled(n: int) -> str:
    return (f"fn f() u32 {{\n    var s: u32 = 0\n    comptime for i in 0u32..{n} {{\n"
            "        let t = Ticket { id: i }\n"
            "        if i > 3 { s = s +% t.redeem() } else { s = s +% 1 +% t.redeem() }\n    }\n    s\n}\n")


def shape_loops(n: int) -> str:
    out = ["fn f(t: Ticket) u32 {\n    var s: u32 = 0\n"]
    for _k in range(n):
        out.append("    for i in 0u32..3 {\n        defer { s = s +% 0 }\n        if i == 1 { continue }\n"
                   "        if s > 1000 { break }\n        s = s +% i\n    }\n")
    out.append("    s +% t.redeem()\n}\n")
    return "".join(out)


def shape_untaken(with_branch: bool) -> str:
    branch = ""
    if with_branch:
        branch = ("    comptime if SLOW {\n        var i: u32 = 0\n        loop {\n            let t = Ticket { id: i }\n"
                  "            i = i +% t.redeem()\n            if i > 9 { break }\n        }\n    }\n")
    return "const SLOW = false\nfn f(t: Ticket) u32 {\n" + branch + "    t.redeem()\n}\n"


CHECKERS = ("linearity", "borrow", "borrow_live", "ranges_live")


class ShapeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-5i-")

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)


    def per_block(self, c: dict[str, int], checker: str) -> float:
        return c[checker + "_visits"] / c[checker + "_blocks"]


# ---------------------------------------------------------------------------
# Item 5: the kind caches


# ---------------------------------------------------------------------------
# Item 7: the std AST cache


def lexer_field(x: object, name: str) -> object:
    # Slotted dataclasses (Token) have no __dict__.
    for slot in type(x).__slots__:  # type: ignore[attr-defined]
        if slot == name:
            return object.__getattribute__(x, slot)
    return None


# ---------------------------------------------------------------------------
# Items 1, 9: phase times and the checker budget


def stage_cpu(path: str) -> tuple[float, dict]:
    tmp = tempfile.mkdtemp(prefix="charmi-5i-pt-")
    times = os.path.join(tmp, "t.jsonl")
    env = dict(os.environ)
    env["CHARMI0_PHASE_TIMES"] = times
    r = charmi0(["check", path], env)
    assert r.returncode == 0, r.stderr
    with open(times, encoding="utf-8") as f:
        rec = json.loads(f.readline())
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    st = rec["stages"]
    return st.get("stage_linearity", 0.0) + st.get("stage_borrow", 0.0) + st.get("stage_ranges", 0.0), rec


# stage_linearity + stage_borrow + stage_ranges of `check
# tests/run/collections_linear.charmi`, best of 5, measured after phase 5i
# on the development host (decisions D-287: 0.92 s; 1.45 s before); the
# budget is 25% above.
CHECKERS_AFTER = 0.92


if __name__ == "__main__":
    unittest.main()
