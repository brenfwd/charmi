"""Phase 5.2 item 8(b, c, e): the formatter under perturbation (decisions
D-311).  Seeded, so a failure reproduces.

* Whitespace fuzz (200 cases): repository files with lines re-indented,
  spaces added or removed between tokens that cannot merge, blank lines
  doubled and lines joined or split inside ``( )`` / ``[ ]``.  A
  whitespace change is not always insignificant (D-002, D-038, D-039), so a
  case is kept only when it parses ``equivalent`` to the original (the
  count dropped is reported); a kept case formats exactly as the original.
* Comment fuzz: ``// cN`` inserted at token boundaries that had a newline;
  each comment appears exactly once, in order, and the parse is unchanged.
* Depth: 100 nested parentheses, blocks and ``if`` s format without a
  ``RecursionError``.
"""

from __future__ import annotations

import os
import random
import sys
import unittest

from charmi0 import ast, fmt, lexer, parser
from charmi0.diagnostics import Diagnostics, SourceFile
from charmi0.fmt import doc as D
from charmi0.fmt import equiv
from tests.procs import corpus_wide

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SEED = 5_2_2026
CASES = 200


def sample_files() -> list[str]:
    out: list[str] = []
    for t in ("examples", "tests/run", "tests/fmt", "std"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(ROOT, t)):
            dirnames.sort()
            for f in sorted(filenames):
                if f.endswith(".charmi"):
                    p = os.path.join(dirpath, f)
                    if os.path.getsize(p) < 6000:
                        out.append(p)
    return out


def parse(text: str) -> tuple[ast.Module | None, bool]:
    d = Diagnostics()
    try:
        m = parser.parse(SourceFile("<fuzz>", text), d)
    except RecursionError:
        return None, False
    return m, d.error_count() == 0


def protected_ranges(text: str, m: ast.Module) -> list[tuple[int, int]]:
    """Raw groups, quote bodies and raw strings: never perturbed."""
    out: list[tuple[int, int]] = []
    stack: list[object] = [m]
    seen: set[int] = set()
    while len(stack) > 0:
        n = stack.pop()
        if isinstance(n, list) or isinstance(n, tuple):
            for x in n:
                stack.append(x)
            continue
        if not isinstance(n, ast.Node) or id(n) in seen:
            continue
        seen.add(id(n))
        if isinstance(n, ast.RawGroup):
            out.append((n.span.start, n.span.end))
            continue
        if isinstance(n, ast.Quote):
            out.append((n.open_span.start, n.close_span.end))
            continue
        if isinstance(n, ast.StrLit) and n.is_raw:
            out.append((n.span.start, n.span.end))
            continue
        for name in equiv.compared_fields(n):
            stack.append(getattr(n, name))
    return out


def inside(off: int, ranges: list[tuple[int, int]]) -> bool:
    for a, b in ranges:
        if a <= off < b:
            return True
    return False


def flat_tokens(text: str) -> tuple[list, lexer.TriviaSink]:
    sink = lexer.TriviaSink()
    toks = lexer.lex(SourceFile("<fuzz>", text), Diagnostics(), sink)
    flat, _a, _b, _c, _d = parser.flatten_groups(toks)
    out = []
    for t in flat:
        if t.kind != "eof":
            out.append(t)
    return out, sink


def comment_lines(text: str, sink: lexer.TriviaSink) -> set[int]:
    lines: set[int] = set()
    for c in sink.comments:
        lines.add(c.span.line)
    return lines


def perturb(text: str, rng: random.Random) -> str:
    m, ok = parse(text)
    if m is None or not ok:
        return text
    prot = protected_ranges(text, m)
    toks, sink = flat_tokens(text)
    commented = comment_lines(text, sink)
    src = SourceFile("<fuzz>", text)
    edits: list[tuple[int, int, str]] = []  # (start, end, replacement)
    kind = rng.randrange(4)
    if kind == 0:
        # Re-indent some lines (not inside protected regions, not with comments).
        k = 0
        while k < len(src.line_starts):
            ls = src.line_starts[k]
            j = ls
            while j < len(text) and (text[j] == " " or text[j] == "\t"):
                j += 1
            if rng.random() < 0.3 and (k + 1) not in commented and not inside(ls, prot) and j < len(text) \
                    and text[j] != "\n":
                edits.append((ls, j, " " * rng.randrange(0, 13)))
            k += 1
    elif kind == 1:
        # Add or remove spaces at same-line token boundaries.
        k = 0
        while k + 1 < len(toks):
            a = toks[k]
            b = toks[k + 1]
            gap = text[a.span.end:b.span.start]
            if "\n" not in gap and gap.strip(" \t") == "" and a.span.line not in commented \
                    and not inside(a.span.start, prot) and not inside(b.span.start, prot) and rng.random() < 0.2:
                if gap == "":
                    edits.append((a.span.end, b.span.start, " "))
                elif not D.would_merge(a.text, b.text):
                    edits.append((a.span.end, b.span.start, ""))
                else:
                    edits.append((a.span.end, b.span.start, gap + " "))
            k += 1
    elif kind == 2:
        # Double existing blank lines.
        k = text.find("\n\n")
        while k >= 0:
            if rng.random() < 0.5 and not inside(k, prot):
                edits.append((k, k, "\n"))
            k = text.find("\n\n", k + 2)
    else:
        # Join or split lines directly inside ( ) / [ ] without braces in them.
        stack: list[int] = []
        k = 0
        pairs: list[tuple[int, int]] = []
        while k < len(toks):
            t = toks[k]
            if t.kind == "punct" and (t.text == "(" or t.text == "["):
                stack.append(k)
            elif t.kind == "punct" and (t.text == ")" or t.text == "]") and len(stack) > 0:
                pairs.append((stack.pop(), k))
            k += 1
        for lo, hi in pairs:
            if rng.random() > 0.3:
                continue
            braces = False
            j = lo
            while j <= hi:
                if toks[j].text == "{" or toks[j].text == "}" or toks[j].span.line in commented or \
                        inside(toks[j].span.start, prot) or (toks[j].kind == "str" and toks[j].is_raw):
                    braces = True
                    break
                j += 1
            if braces:
                continue
            j = lo
            while j < hi:
                a = toks[j]
                b = toks[j + 1]
                gap = text[a.span.end:b.span.start]
                if "\n" in gap and gap.strip(" \t\n") == "":
                    edits.append((a.span.end, b.span.start, " "))
                elif a.text == "," and rng.random() < 0.5 and gap.strip(" \t") == "":
                    edits.append((a.span.end, b.span.start, "\n" + " " * rng.randrange(0, 9)))
                j += 1
            break
    edits.sort()
    out: list[str] = []
    pos = 0
    for a, b, rep in edits:
        if a < pos:
            continue
        out.append(text[pos:a])
        out.append(rep)
        pos = b
    out.append(text[pos:])
    return "".join(out)


class FuzzTests(unittest.TestCase):
    @corpus_wide
    def test_whitespace_perturbations_format_alike(self) -> None:
        files = sample_files()
        rng = random.Random(SEED)
        originals: dict[str, tuple[str, str, ast.Module]] = {}
        kept = 0
        dropped = 0
        same = 0
        failures: list[str] = []
        case = 0
        while case < CASES:
            p = files[rng.randrange(len(files))]
            case += 1
            if p not in originals:
                with open(p, encoding="utf-8") as f:
                    text = f.read()
                r = fmt.format_source(text, p)
                m, ok = parse(text)
                if r.status != fmt.OK or m is None or not ok:
                    dropped += 1
                    continue
                originals[p] = (text, r.text, m)
            text, want, m = originals[p]
            pert = perturb(text, rng)
            if pert == text:
                same += 1
                continue
            m2, ok2 = parse(pert)
            if m2 is None or not ok2 or not equiv.equivalent(m, m2)[0]:
                dropped += 1
                continue
            kept += 1
            got = fmt.format_source(pert, p)
            if got.status != fmt.OK or got.text != want:
                failures.append(os.path.relpath(p, ROOT))
        sys.stderr.write(f"\nwhitespace fuzz: {kept} kept, {dropped} dropped, {same} unchanged\n")
        self.assertGreater(kept, CASES // 3)
        self.assertEqual(failures, [])

    @corpus_wide
    def test_inserted_comments_appear_once_in_order(self) -> None:
        files = sample_files()
        rng = random.Random(SEED + 1)
        checked = 0
        failures: list[str] = []
        case = 0
        while case < 60:
            p = files[rng.randrange(len(files))]
            case += 1
            with open(p, encoding="utf-8") as f:
                text = f.read()
            m, ok = parse(text)
            if m is None or not ok or fmt.has_ignore_directive(text):
                continue
            prot = protected_ranges(text, m)
            # Imports move when sorted (with their comments): not here.
            for it in m.items:
                if isinstance(it, ast.ImportDecl):
                    prot.append((it.span.start, it.span.end + 1))
            toks, _sink = flat_tokens(text)
            # Boundaries between two tokens that had a newline between them.
            spots: list[int] = []
            k = 0
            while k + 1 < len(toks):
                a = toks[k]
                b = toks[k + 1]
                gap = text[a.span.end:b.span.start]
                nl = gap.find("\n")
                if nl >= 0 and gap[:nl].strip(" \t") == "" and not inside(a.span.start, prot) \
                        and not inside(b.span.start, prot):
                    spots.append(a.span.end)
                k += 1
            if len(spots) == 0:
                continue
            chosen = sorted(set(rng.sample(spots, min(6, len(spots)))))
            out: list[str] = []
            pos = 0
            n = 0
            for off in chosen:
                out.append(text[pos:off])
                if rng.random() < 0.5:
                    out.append(f" // c{n}")
                else:
                    out.append(f"\n// c{n}")
                n += 1
                pos = off
            out.append(text[pos:])
            pert = "".join(out)
            m2, ok2 = parse(pert)
            if m2 is None or not ok2 or not equiv.equivalent(m, m2)[0]:
                continue
            r = fmt.format_source(pert, p)
            if r.status != fmt.OK:
                failures.append(f"{p}: {r.status} {r.message}")
                continue
            m3, ok3 = parse(r.text)
            if m3 is None or not ok3 or not equiv.equivalent(m, m3)[0]:
                failures.append(f"{p}: the parse changed")
            positions = []
            j = 0
            while j < n:
                c = f"// c{j}"
                cnt = 0
                idx = r.text.find(c + "\n")
                start = 0
                while True:
                    q = r.text.find(c + "\n", start)
                    if q < 0:
                        break
                    cnt += 1
                    start = q + 1
                if cnt != 1:
                    failures.append(f"{p}: `{c}` appears {cnt} times")
                positions.append(idx)
                j += 1
            if positions != sorted(positions):
                failures.append(f"{p}: comments out of order")
            checked += 1
        self.assertGreater(checked, 20)
        self.assertEqual(failures, [])


class DepthTests(unittest.TestCase):
    def check(self, src: str) -> None:
        r = fmt.format_source(src, "<deep>")
        self.assertIn(r.status, (fmt.OK, fmt.SYNTAX))
        if r.status == fmt.OK:
            self.assertEqual(fmt.format_source(r.text, "<deep>").text, r.text)

    def test_nesting_depths(self) -> None:
        for n in (1, 2, 4, 8, 16, 32, 100):
            with self.subTest(depth=n):
                self.check("fn f() u8 { " + "(" * n + "1" + ")" * n + " }\n")
                self.check("fn f() u8 { " + "{ " * n + "1" + " }" * n + " }\n")
                self.check("fn f() u8 { " + "if c { " * n + "1" + " } else { 2 }" * n + " }\n")
                self.check("fn f() void { g(" + "h(" * n + "1" + ")" * n + ") }\n")


if __name__ == "__main__":
    unittest.main()
