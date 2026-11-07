"""charmi0's dumps (phase 8b item 1, decisions D-482): `check --emit-tokens`,
`--emit-ast`, `--dump-modules` and `test --dump-modules` against the goldens
in tests/charmc/goldens/ (CHARMI_UPDATE_GOLDENS=1 rewrites them), their
usage errors, the stable scalar spellings, iterative dumping of the deepest
nesting the parser accepts, and the rule that every ast.py field is dumped
or excluded with a reason (tests/charmc/ast_exclude.txt)."""

from __future__ import annotations

import ast as pyast
import dataclasses
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from charmi0 import ast as A  # noqa: E402
from charmi0 import lexer, parser  # noqa: E402
from charmi0.diagnostics import Diagnostics, SourceFile  # noqa: E402

GOLDENS = os.path.join(ROOT, "tests", "charmc", "goldens")
EXCLUDE = os.path.join(ROOT, "tests", "charmc", "ast_exclude.txt")
EXCLUDE_REASONS = ("hygiene", "expansion", "name_span", "span", "derived", "path", "tokens")


def run_charmi0(argv: list[str], cwd: str = ROOT) -> tuple[int, str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    env["CHARMI0_NO_CACHE"] = "1"
    p = subprocess.run([sys.executable, "-m", "charmi0"] + argv, cwd=cwd, env=env, capture_output=True,
                       timeout=300, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def golden_cases() -> list[tuple[str, list[str], str]]:
    """(name, argv, cwd) per golden: a file's first line `// args: ...`, or a
    package directory's ARGS file."""
    out: list[tuple[str, list[str], str]] = []
    for fn in sorted(os.listdir(GOLDENS)):
        p = os.path.join(GOLDENS, fn)
        if fn.endswith(".charmi"):
            with open(p, encoding="utf-8") as f:
                first = f.readline()
            words = first[len("// args:"):].split()
            out.append((fn[:-len(".charmi")], words + [os.path.relpath(p, ROOT)], ROOT))
        elif os.path.isdir(p) and os.path.isfile(os.path.join(p, "ARGS")):
            with open(os.path.join(p, "ARGS"), encoding="utf-8") as f:
                words = f.read()[len("// args:"):].split()
            out.append((fn, words, p))
    return out


def render(status: int, out: str, err: str) -> str:
    return f"status {status}\n--stdout\n{out}--stderr\n{err}"


class Goldens(unittest.TestCase):
    def test_goldens(self):
        cases = golden_cases()
        self.assertGreaterEqual(len(cases), 10)
        update = os.environ.get("CHARMI_UPDATE_GOLDENS", "") == "1"
        for name, argv, cwd in cases:
            with self.subTest(name=name):
                got = render(*run_charmi0(argv, cwd))
                path = os.path.join(GOLDENS, name + ".golden")
                if update or not os.path.exists(path):
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(got)
                with open(path, encoding="utf-8") as f:
                    self.assertEqual(got, f.read())
                self.assertNotIn("Token(", got)  # no repr spellings
                self.assertNotIn(" b'", got)
                self.assertNotIn(ROOT, got)  # paths are $ROOT/ and $STD/


class Formats(unittest.TestCase):
    def test_scalars(self):
        for t in ["", "a\"b\\c\n\t\x01\x7f é😀"]:
            self.assertEqual(lexer.dump_str(t), json.dumps(t, ensure_ascii=False))
        self.assertEqual(lexer.dump_bytes(b"ok"), '"ok"')
        self.assertEqual(lexer.dump_bytes(b"\xff\"\\a\n\x00"), 'b"\\xff\\"\\\\a\\n\\x00"')
        self.assertEqual(lexer.dump_value(0.1), "0.1")
        self.assertEqual(lexer.dump_value(float("inf")), "inf")
        self.assertEqual(lexer.dump_value(10 ** 30), "1" + "0" * 30)

    def test_several_files_are_headed(self):
        a = os.path.join("tests", "charmc", "goldens", "ast_quote.charmi")
        b = os.path.join("tests", "charmc", "goldens", "ast_strings.charmi")
        st, out, err = run_charmi0(["check", "--emit-ast", a, b])
        self.assertEqual(st, 0, err)
        self.assertTrue(out.startswith("== " + a + "\n"))
        self.assertIn("\n== " + b + "\n", out)
        _, one, _ = run_charmi0(["check", "--emit-ast", b])
        self.assertTrue(out.endswith("== " + b + "\n" + one))

    def test_usage_errors(self):
        f = os.path.join("tests", "charmc", "goldens", "ast_quote.charmi")
        cases = [
            (["build", "--emit-ast", f], "error: `--emit-ast` is not valid with `build` (use `check --emit-ast`)"),
            (["check", "--emit-tokens", "--emit-ast", f],
             "error: only one of `--emit-tokens`, `--emit-ast`, `--dump-modules` and `--dump-hir` can be given"),
            (["check", "--dump-modules", "--dump-cir", f], "error: `--dump-modules` cannot be combined with `--dump-cir`"),
            (["test", "--emit-tokens", f], "error: `--emit-tokens` is not valid with `test` (use `check --emit-tokens`)"),
        ]
        for argv, first in cases:
            with self.subTest(argv=argv):
                st, out, err = run_charmi0(argv)
                self.assertEqual(st, 2)
                self.assertEqual(err.split("\n")[0], first)
                self.assertIn("\nusage: python -m charmi0 <command>", err)

    def test_dump_cir_unchanged(self):
        f = os.path.join("tests", "charmc", "goldens", "modules_std.charmi")
        st, out, err = run_charmi0(["check", "--dump-cir", f])
        self.assertEqual(st, 0, err)
        self.assertFalse(out.startswith("=="))


class Deep(unittest.TestCase):
    def test_deepest_nesting_dumps_iteratively(self):
        """The dump walks a work list: nesting far past Python's recursion
        limit (here 20,000 parentheses, which the parser accepts at the
        driver's RECURSION_LIMIT) dumps without recursion."""
        old = sys.getrecursionlimit()
        sys.setrecursionlimit(100000)
        try:
            for depth in (1, 32, 1000, 20000):
                src = SourceFile("deep.charmi", "const X: u32 = " + "(" * depth + "1" + ")" * depth + "\n")
                diags = Diagnostics()
                m = parser.parse(src, diags)
                self.assertEqual(diags.items, [])
                sys.setrecursionlimit(1000)  # the dump itself needs no recursion
                try:
                    flat = parser.sexp(m)
                    pretty = parser.dump(m, True)
                finally:
                    sys.setrecursionlimit(100000)
                self.assertEqual(flat.count("(paren"), depth)
                self.assertEqual(pretty.count("(paren"), depth)
        finally:
            sys.setrecursionlimit(old)

    def test_deep_token_groups(self):
        # A group's braces nest inside it to any depth; groups follow one another.
        for depth in (1, 32, 1000):
            text = "fn f() {\n" + ("    html() { " + "{ " * depth + "}" * depth + " }\n") * 3 + "}\n"
            toks = lexer.lex(SourceFile("g.charmi", text), Diagnostics())
            lines = lexer.format_tokens(toks)
            self.assertEqual(sum(1 for x in lines if x.endswith("end-group")), 3)
            self.assertEqual(sum(1 for x in lines if x.startswith("  ") and x.endswith('punct "{"')), 3 * depth)


def read_exclude() -> dict[str, str]:
    out: dict[str, str] = {}
    with open(EXCLUDE, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s == "" or s.startswith("#"):
                continue
            key, _, reason = s.partition(" ")
            out[key] = reason.strip()
    return out


def node_tree_fields() -> dict[str, set[str]]:
    """Per ast class with its own `isinstance` branch in parser.node_tree:
    the attribute names the branch reads; key "*" collects every attribute
    read anywhere (for classes dumped inline by their parent's branch)."""
    with open(os.path.join(ROOT, "charmi0", "parser.py"), encoding="utf-8") as f:
        tree = pyast.parse(f.read())
    fn = None
    helpers: set[str] = set()
    for node in tree.body:
        if isinstance(node, pyast.FunctionDef) and node.name == "node_tree":
            fn = node
        if isinstance(node, pyast.FunctionDef) and node.name in ("item_flags", "head", "attrs_tree"):
            for sub in pyast.walk(node):
                if isinstance(sub, pyast.Attribute):
                    helpers.add(sub.attr)
    assert fn is not None
    out: dict[str, set[str]] = {"*": set(helpers)}
    for stmt in fn.body:
        if not isinstance(stmt, pyast.If):
            continue
        t = stmt.test
        if not (isinstance(t, pyast.Call) and isinstance(t.func, pyast.Name) and t.func.id == "isinstance"):
            continue
        cls = t.args[1]
        if not isinstance(cls, pyast.Attribute):
            continue
        attrs: set[str] = set()
        for sub in stmt.body:
            for n in pyast.walk(sub):
                if isinstance(n, pyast.Attribute):
                    attrs.add(n.attr)
                    out["*"].add(n.attr)
                if isinstance(n, pyast.Call) and isinstance(n.func, pyast.Name) and n.func.id == "item_flags":
                    attrs |= helpers
                if isinstance(n, pyast.Call) and isinstance(n.func, pyast.Name) and n.func.id == "head":
                    attrs.add("span")
        out[cls.attr] = attrs
    return out


class AstFields(unittest.TestCase):
    def test_every_field_dumped_or_excluded(self):
        """8e item 6's rule, now: each dataclass field of ast.py is read by
        the dump (its class's branch of node_tree, or anywhere for a class
        dumped inline) or listed in tests/charmc/ast_exclude.txt with a reason."""
        branches = node_tree_fields()
        exclude = read_exclude()
        for key, reason in exclude.items():
            self.assertIn(reason.split()[0], EXCLUDE_REASONS, key)
        missing: list[str] = []
        known: set[str] = set()
        for name in dir(A):
            cls = getattr(A, name)
            if not isinstance(cls, type) or not dataclasses.is_dataclass(cls) or cls.__module__ != A.__name__:
                continue
            for f in dataclasses.fields(cls):
                key = f"{name}.{f.name}"
                known.add(key)
                if key in exclude or f"*.{f.name}" in exclude:
                    continue
                own = branches.get(name)
                if own is not None and f.name in own:
                    continue
                if own is None and f.name in branches["*"]:
                    continue
                missing.append(key)
        self.assertEqual(missing, [], "dump these fields or list them in tests/charmc/ast_exclude.txt")
        stale = [k for k in exclude if not k.startswith("*.") and k not in known]
        self.assertEqual(stale, [], "ast_exclude.txt names fields ast.py does not have")


if __name__ == "__main__":
    unittest.main()


class HirGenerated(unittest.TestCase):
    def test_gen_hir_is_current(self):
        """tests/charmc/gen_hir.py's outputs (charmc/src/hir.charmi's field
        printers, the HIR golden and its Charmi test; phase 8g, D-681) are
        up to date with charmi0/hir.py."""
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "charmc", "gen_hir.py"), "--check"],
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stderr)
