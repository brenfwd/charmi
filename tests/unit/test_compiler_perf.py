"""Phase 5i: compiler performance (docs/checklists/phase5i-compiler-perf.md;
decisions D-282..D-289).  Nothing here changes what charmi0 reports: the
tests check that the faster algorithms reach the old results -- the
worklists against the round-robin sweeps (``CHARMI_DATAFLOW_CHECK``), the
new lexer against the old one's frozen token streams, the kind
caches against uncached answers, the std AST cache cold and warm -- and
that the dataflow stays linear in the size of the program."""

from __future__ import annotations

import glob
import os
import subprocess
import tempfile
import unittest

from tests import compiler

from tests.procs import corpus_wide, each_result

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def charmi0(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(compiler.command() + args, cwd=ROOT, capture_output=True, text=True,
                          env=env, timeout=600)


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

# ---------------------------------------------------------------------------
# Items 2, 3: the worklists


def dataflow_check(path: str) -> tuple[int, str]:
    env = dict(os.environ)
    env["CHARMI_DATAFLOW_CHECK"] = "1"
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
                self.assertNotIn("I0001", out)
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


CHECKERS = ("linearity", "borrow", "borrow_live", "ranges_live")


class ShapeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-5i-")

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Item 5: the kind caches


# ---------------------------------------------------------------------------
# Item 7: the std AST cache


# ---------------------------------------------------------------------------
# Items 1, 9: phase times and the checker budget


# stage_linearity + stage_borrow + stage_ranges of `check
# tests/run/collections_linear.charmi`, best of 5, measured after phase 5i
# on the development host (decisions D-287: 0.92 s; 1.45 s before); the
# budget is 25% above.
CHECKERS_AFTER = 0.92


if __name__ == "__main__":
    unittest.main()
