"""`Ast(.Expr).to_text()` keeps the tree shape: an operand built with
`std.meta.ast.binary` is parenthesized in the text exactly when its operator
binds looser than the neighbouring one, so the text reparses to the same tree.

Generated over every pair of the binary operators (the spec 2 table in
`macros.BINARY_OPS`) and both operand sides, in two compiler runs: the first
builds each tree and prints its text and shape, the second reparses each text
with `quote { TEXT }.parse(.Expr)` and prints the shape of the result."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PRELUDE = """import std.meta
import std.meta.ast

extern "c" { fn printf(fmt: *u8, ...) i32 }

/// `e` without its explicit parentheses (the reparsed text has them).
fn bare(e: Ast(.Expr)) Ast(.Expr) {
    if e.kind_of == .Paren {
        for c in e.children {
            match c {
                .Expr(x) => return bare(x),
                _ => {},
            }
        }
    }
    e
}

fn leaf(e: Ast(.Expr)) Tokens {
    match bare(e).as_binary() {
        Some(b) => quote { $b.op },
        None => quote { x },
    }
}

/// `op ( lhs-op , rhs-op )`: the top two levels of the tree.
fn shape(e: Ast(.Expr)) Tokens {
    match bare(e).as_binary() {
        Some(b) => {
            let l = leaf(b.lhs)
            let r = leaf(b.rhs)
            quote { $b.op ( $l , $r ) }
        },
        None => quote { x },
    }
}

fn line(s: []u8) void {
    unsafe { printf("%.*s\\n".ptr, s.len.truncate(i32), s.ptr) }
}
"""


def binary_ops() -> list[str]:
    with open(os.path.join(ROOT, "charmc/src/sema/macros.charmi"), encoding="utf-8") as f:
        src = f.read()
    body = re.search(r"pub const BINARY_OPS: \[_\]\[\]u8 = \[(.*?)\]", src, re.S).group(1)
    return re.findall(r'"([^"]+)"', body)


def cases() -> list[tuple[str, str, bool]]:
    ops = binary_ops()
    return [(o, i, left) for o in ops for i in ops for left in (True, False)]


def tree_fn(n: int, case: tuple[str, str, bool]) -> str:
    outer, inner, left = case
    sub = f'ast.binary("{inner}", ast.lit(1), ast.lit(2))'
    args = f"{sub}, ast.lit(3)" if left else f"ast.lit(3), {sub}"
    return f'fn t{n}() Ast(.Expr) {{ ast.binary("{outer}", {args}) }}\n'


def run(test: unittest.TestCase, source: str) -> list[str]:
    tmp = tempfile.mkdtemp(prefix="charmc-astparens-")
    test.addCleanup(shutil.rmtree, tmp, True)
    path = os.path.join(tmp, "t.charmi")
    with open(path, "w", encoding="utf-8") as f:
        f.write(source)
    r = subprocess.run([*compiler.command(), "run", path], cwd=ROOT, capture_output=True, text=True,
                       timeout=900)
    test.assertEqual(r.returncode, 0, r.stderr[-3000:])
    return r.stdout.splitlines()


class AstParensTests(unittest.TestCase):

    def test_to_text_reparses_to_the_same_tree(self):
        cs = cases()
        built = PRELUDE
        main = "pub fn main() i32 {\n"
        for n, c in enumerate(cs):
            built += tree_fn(n, c)
            built += f"const T{n}: []u8 = t{n}().to_text()\nconst S{n}: []u8 = shape(t{n}()).to_text()\n"
            main += f"    line(S{n})\n    line(T{n})\n"
        out = run(self, built + main + "    0\n}\n")
        self.assertEqual(len(out), 2 * len(cs))
        shapes, texts = out[0::2], out[1::2]

        reparsed = PRELUDE
        main = "pub fn main() i32 {\n"
        for n, text in enumerate(texts):
            reparsed += (f"fn r{n}() Ast(.Expr) {{ match quote {{ {text} }}.parse(.Expr) "
                         f"{{ Ok(a) => a, Err(_) => ast.lit(0) }} }}\n")
            reparsed += f"const R{n}: []u8 = shape(r{n}()).to_text()\n"
            main += f"    line(R{n})\n"
        again = run(self, reparsed + main + "    0\n}\n")
        for c, text, want, got in zip(cs, texts, shapes, again):
            self.assertEqual(want, got, f"{c}: `{text}` reparses to a different tree")

    def test_minimal_parens(self):
        # No parens where the tighter operator already groups the operand.
        out = run(self, PRELUDE + """fn t() Ast(.Expr) {
    ast.binary("+", ast.binary("*", ast.lit(1), ast.lit(2)), ast.lit(3))
}
const T: []u8 = t().to_text()
fn u() Ast(.Expr) {
    ast.binary("*%", ast.binary("+", ast.lit(1), ast.lit(1)), ast.binary("+", ast.lit(1), ast.lit(1)))
}
const U: []u8 = u().to_text()
pub fn main() i32 {
    line(T)
    line(U)
    0
}
""")
        self.assertEqual(out, ["1 * 2 + 3", "( 1 + 1 ) *% ( 1 + 1 )"])


if __name__ == "__main__":
    unittest.main()
