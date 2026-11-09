"""Phase 5.2 item 8(a): the formatter's round trip over the repository
(decisions D-297, D-311), in memory -- nothing is written.

The inputs: the tracked and untracked ``.charmi`` files of std, examples,
tests/run, tests/reject, tests/test and tests/fmt (exactly those trees, so
scratch directories such as tests/review/ and tests/out/ are never read),
plus editors/vscode/test/grammar/*.charmi and test/grammar/spec/*.charmi
(those that parse).  For each file that parses: the output parses with
no error, is ``equiv.equivalent`` to the input and holds the same
comments; formatting it again changes nothing; every raw group and
``quote`` body is in the output unchanged; and a line over 100 columns
holds an atom that cannot be broken (a string, a comment, a verbatim
region).  A file that does not parse is reported as such, untouched.
"""

from __future__ import annotations

import os
import unittest

from charmi0 import ast, fmt, lexer, parser
from charmi0.diagnostics import Diagnostics, SourceFile
from charmi0.fmt import equiv
from tests.procs import corpus_wide, each_result

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TREES = ("std", "examples", "tests/run", "tests/reject", "tests/test", "tests/fmt")
EXTRA = ("editors/vscode/test/grammar", "editors/vscode/test/grammar/spec")


def charmc_only(path: str) -> bool:
    """A `// expect-compiler: charmc` case (D-1366): charmi0's formatter skips it, as ci.sh's fmt --check
    does (tests/reject/s009_nesting_limit.charmi nests past charmi0's recursion limit)."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        return "\n// expect-compiler: charmc" in "\n" + fh.read()


def corpus() -> list[str]:
    out: list[str] = []
    for t in TREES:
        for dirpath, dirnames, filenames in os.walk(os.path.join(ROOT, t)):
            dirnames.sort()
            for f in sorted(filenames):
                if f.endswith(".charmi") and not charmc_only(os.path.join(dirpath, f)):
                    out.append(os.path.join(dirpath, f))
    for t in EXTRA:
        d = os.path.join(ROOT, t)
        if os.path.isdir(d):
            for f in sorted(os.listdir(d)):
                if f.endswith(".charmi"):
                    out.append(os.path.join(d, f))
    return out


def verbatim_slices(text: str, module: ast.Module) -> list[str]:
    """The source text of every raw group and quote body (iterative walk)."""
    out: list[str] = []
    seen: set[int] = set()
    stack: list[object] = [module]
    while len(stack) > 0:
        n = stack.pop()
        if isinstance(n, list):
            for x in n:
                stack.append(x)
            continue
        if not isinstance(n, ast.Node) or id(n) in seen:
            continue
        seen.add(id(n))
        if isinstance(n, ast.RawGroup):
            out.append(text[n.span.start:n.span.end])
            continue
        if isinstance(n, ast.Quote):
            out.append(text[n.open_span.start:n.close_span.end])
            continue
        if isinstance(n, ast.StructLit):
            stack.append(n.ty)
            stack.append(n.fields)
            continue
        for name in equiv.compared_fields(n):
            v = getattr(n, name)
            if isinstance(v, ast.Node) or isinstance(v, list):
                stack.append(v)
            elif isinstance(v, tuple):
                for x in v:
                    stack.append(x)
    return out


def check_one(path: str) -> tuple[str, list[str]]:
    """("syntax" | "skipped" | "ok", problems)."""
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    r = fmt.format_source(text, path)
    if r.status == fmt.SYNTAX:
        return "syntax", []
    if r.status == fmt.SKIPPED:
        return "skipped", []
    if r.status != fmt.OK:
        return r.status, [f"{r.status}: {r.message}"]
    problems: list[str] = []
    norm, _cr = fmt.normalize(text)
    d1 = Diagnostics()
    m1 = parser.parse(SourceFile(path, norm), d1)
    d2 = Diagnostics()
    m2 = parser.parse(SourceFile(path, r.text), d2)
    if d2.error_count() > 0:
        problems.append("the output does not parse: " + d2.items[0].message)
        return "ok", problems
    ok, where = equiv.equivalent(m1, m2)
    if not ok:
        problems.append("not equivalent: " + where)
    s1 = lexer.TriviaSink()
    lexer.lex(SourceFile(path, norm), Diagnostics(), s1)
    s2 = lexer.TriviaSink()
    lexer.lex(SourceFile(path, r.text), Diagnostics(), s2)
    c1 = sorted([c.text.rstrip(" \t") for c in s1.comments])
    c2 = sorted([c.text for c in s2.comments])
    if c1 != c2:
        problems.append("the comments differ")
    again = fmt.format_source(r.text, path)
    if again.text != r.text:
        problems.append("not idempotent")
    for sl in verbatim_slices(norm, m1):
        if r.text.find(sl) < 0:
            problems.append("a verbatim region changed: " + sl[:40])
    for k, ln in enumerate(r.text.split("\n")):
        if len(ln) > 100 and not unbreakable(ln):
            problems.append(f"line {k + 1} is {len(ln)} columns: {ln.strip()[:60]}")
    return "ok", problems


def unbreakable(ln: str) -> bool:
    """An over-width line holds an atom no break can shorten: a string or
    char literal, a comment, a raw string or the inside of a verbatim
    region (which keeps its own layout), or a long name."""
    s = ln.strip()
    if len(ln) - len(ln.lstrip(" ")) >= 60:
        return True  # deep nesting: the indentation alone fills the line
    if '"' in s or "//" in s or "\\\\" in s or "'" in s:
        return True
    if "{" in s or "}" in s or "$" in s:
        return True  # a raw group / quote line, kept byte for byte
    k = 0
    longest = 0
    cur = 0
    while k < len(s):
        if s[k].isalnum() or s[k] == "_" or s[k] == ".":
            cur += 1
            if cur > longest:
                longest = cur
        else:
            cur = 0
        k += 1
    return longest > 40


def n_code_cases() -> list[str]:
    """The reject tests that expect an N-code (files; a package test's files
    with such an expectation)."""
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(os.path.join(ROOT, "tests", "reject")):
        dirnames.sort()
        for f in sorted(filenames):
            if not f.endswith(".charmi"):
                continue
            p = os.path.join(dirpath, f)
            with open(p, encoding="utf-8") as fh:
                text = fh.read()
            if "expect-error: N0" in text or "expect-warning: N0" in text:
                out.append(p)
    return out


def package_files(path: str) -> list[str]:
    """``path`` and, inside a package test (a ``charmi.toml`` above it in
    tests/reject), every other module of that package."""
    d = os.path.dirname(path)
    top = os.path.join(ROOT, "tests", "reject")
    while d != top and len(d) > len(top):
        if os.path.exists(os.path.join(d, "charmi.toml")):
            out: list[str] = []
            for dirpath, _dirnames, filenames in os.walk(d):
                for f in filenames:
                    if f.endswith(".charmi"):
                        out.append(os.path.join(dirpath, f))
            return out
        d = os.path.dirname(d)
    return [path]


def codes_before_after(path: str) -> tuple[list[str], list[str]]:
    """The diagnostic codes of ``path`` as it is, and with it and its
    package's other modules formatted (in memory, through the language
    server's analysis with an overlay)."""
    from charmi0.lsp import analysis as AN

    overlay: dict[str, str] = {}
    own = ""
    with open(path, encoding="utf-8") as fh:
        original = fh.read()
    for p in package_files(path):
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        r = fmt.format_source(text, p)
        new = text
        if r.status == fmt.OK:
            new = r.text
        if p == path:
            own = new
        else:
            overlay[os.path.realpath(p)] = new
    with AN.deep_recursion():
        a = AN.analyze(path, original, 1, {}, AN.new_file_cache())
        b = AN.analyze(path, own, 1, overlay, AN.new_file_cache())
    before = sorted([d.code for d in a.diagnostics])
    after = sorted([d.code for d in b.diagnostics])
    return before, after


class RoundTripTests(unittest.TestCase):
    @corpus_wide
    def test_sorted_imports_keep_the_n_codes(self) -> None:
        """Sorting imports changes no diagnostic (D-305): every reject test
        with an N-code reports the same codes once formatted."""
        cases = n_code_cases()
        self.assertGreater(len(cases), 40)
        for path, get in each_result(codes_before_after, cases):
            before, after = get()
            with self.subTest(path=os.path.relpath(path, ROOT)):
                self.assertEqual(after, before)

    @corpus_wide
    def test_round_trip_over_the_repository(self) -> None:
        paths = corpus()
        self.assertGreater(len(paths), 700)
        counts: dict[str, int] = {}
        for path, get in each_result(check_one, paths):
            status, problems = get()
            counts[status] = counts.get(status, 0) + 1
            with self.subTest(path=os.path.relpath(path, ROOT)):
                self.assertEqual(problems, [])
        self.assertGreater(counts.get("ok", 0), 650, counts)

    def test_a_file_that_does_not_parse_is_reported(self) -> None:
        r = fmt.format_source("fn f( {\n", "<t>")
        self.assertEqual((r.status, r.changed, r.text), (fmt.SYNTAX, False, "fn f( {\n"))


if __name__ == "__main__":
    unittest.main()
