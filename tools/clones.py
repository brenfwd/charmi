"""Duplicated code in the new compiler's sources: `./x next lint` fails on any finding (no baseline, no allowlist).

Run: `python3 tools/clones.py [DIR]` (default charmc2/src).  Output, one finding a line, grouped by file pair:

    FILE:A-B ~ FILE:C-D (KIND, TOKENS)

Three kinds:

- **exact**: a run of at least `MIN_TOKENS` tokens that occurs twice, within a file or across files.
- **renamed**: the same after normalizing names and literals: every identifier becomes a placeholder except a called
  one (a name right before `(`, plain or after a `.`, but not a declared function's), every literal one placeholder
  per kind; keywords, operators,
  `@builtins`, and the `.`/`:` shape of paths and fields stay.  Two runs that differ only in their local names, types
  and constants match; two that call different functions do not.
- **near**: two functions or `test` blocks of at least `MIN_UNIT_LINES` lines whose fingerprints overlap at least
  `NEAR_OVERLAP` both ways.  A fingerprint is the normalized text of `GRAM_LINES` consecutive code lines (k-grams over
  lines: the formatter puts equal code on equal line breaks, so the selection does not depend on position).  A pair
  already reported as exact or renamed is not repeated.

What does not count, by syntax alone:

- A **row line** adds nothing to a clone's size: an `import` line; the head of a `const` whose value is on the
  next line (`const TEXT: []u8 =`); a match arm whose body is one expression on the
  arm's line (`=>` on a line that does not end in `{`); and a line of data, which has no keyword but `true`,
  `false` and `null`, no assignment, and no call unless it ends in `,` (a struct literal's head and fields, a table
  row, an enum variant or field, an argument on its own line, a line of closing brackets); a field declaration
  (`pub name: T,`, after its attributes) and an attribute on its own line are data too.  Dispatch matches, data
  tables, declaration lists and import blocks are repetitive by nature; the statements around them still count.
- A function whose body is one line (on its own line or on the signature's) does not count: an accessor or a
  forwarder is the surface of its type, and two types may offer the same surface.
- A line whose normalized form equals the line before it (`a.deinit()` after `b.deinit()`) is a list too: it adds
  nothing to a clone's size.
- A run that overlaps its own copy (a run of identical statements, matched against itself shifted) is cut at the
  shift.
"""

from __future__ import annotations

import os
import sys
from collections import defaultdict
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import charmi_tokens as ct  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DIR = os.path.join(ROOT, "charmc2", "src")

MIN_TOKENS = 60  # counted tokens of an exact or renamed clone (row lines do not count)
SEED_TOKENS = 12  # tokens hashed at each line start to find candidate pairs
MAX_SEED_GROUP = 64  # a seed or line shared by more places than this is boilerplate, not a clone
MIN_UNIT_LINES = 10  # lines of a function or test block compared as a whole
GRAM_LINES = 1
FORWARDER_LINES = 2  # a function whose body is one line: from its `{` to its `}`
CHUNK = 16  # tokens compared at once while a run is extended
NEAR_OVERLAP = 0.8
LITERAL_WORDS = frozenset(("true", "false", "null"))
ASSIGNMENTS = frozenset("= += -= *= /= %= |= &= ^= <<= >>=".split())


@dataclass(frozen=True)
class Region:
    path: str
    first: int
    last: int

    def __str__(self) -> str:
        return f"{self.path}:{self.first}-{self.last}"


@dataclass(frozen=True)
class Finding:
    a: Region
    b: Region
    kind: str
    tokens: int

    def __str__(self) -> str:
        return f"{self.a} ~ {self.b} ({self.kind}, {self.tokens})"


def normalized(tokens: list[ct.Token]) -> list[str]:
    """The renamed-clone form of each token."""
    out = []
    n = len(tokens)
    for i, tok in enumerate(tokens):
        kind = tok.kind
        if kind == ct.IDENT:
            called = i + 1 < n and tokens[i + 1].text == "(" and (i == 0 or tokens[i - 1].text != "fn")
            out.append(tok.text if called else "$name")
        elif kind in (ct.NUMBER, ct.STRING, ct.CHAR):
            out.append("$" + kind)
        else:
            out.append(tok.text)
    return out


def line_spans(tokens: list[ct.Token]) -> list[tuple[int, int]]:
    """(first token, end token) of each source line that has tokens, in order."""
    spans = []
    start = 0
    for i in range(1, len(tokens) + 1):
        if i == len(tokens) or tokens[i].line != tokens[start].line:
            spans.append((start, i))
            start = i
    return spans


def past_attributes(words: list[str], kinds: list[str]) -> tuple[list[str], list[str]]:
    """The words of a line after its leading attributes (`@name`, `@a.b(..)`)."""
    i = 0
    while i < len(words) and words[i].startswith("@"):
        i += 1
        while i + 1 < len(words) and words[i] == "." and kinds[i + 1] == ct.IDENT:
            i += 2
        if i < len(words) and words[i] == "(":
            depth = 0
            while i < len(words):
                depth += {"(": 1, ")": -1}.get(words[i], 0)
                i += 1
                if depth == 0:
                    break
    return words[i:], kinds[i:]


def is_row(words: list[str], kinds: list[str]) -> bool:
    """A line that does not count toward a clone: see the module doc."""
    if "fn" in words[:5] and words[-1] == "}" and words[0] in ("fn", "pub"):
        return True  # a function on one line
    if words[0] == "import" or words[:2] == ["pub", "import"]:
        return True
    if "const" in words[:5] and words[-1] == "=" and words[0] in ("const", "pub"):
        return True  # a constant whose value is on the next line: a table or a program text
    if "=>" in words:
        return words[-1] != "{"
    rest, rest_kinds = past_attributes(words, kinds)
    if not rest:
        return True  # an attribute on its own line: `@cli.arg("..")`
    if rest[0] == "pub" and len(rest) > 2 and rest_kinds[1] == ct.IDENT and rest[2] == ":" and rest[-1] == ",":
        return True  # a field declaration: `@cli.arg(..) pub name: T,`
    keyword = any(k == ct.KEYWORD and w not in LITERAL_WORDS for w, k in zip(words, kinds))
    assigns = any(w in ASSIGNMENTS for w in words)
    calls = any(words[i] == "(" and kinds[i - 1] == ct.IDENT for i in range(1, len(words)))
    return not keyword and not assigns and (not calls or words[-1] == ",")


@dataclass
class Source:
    """One file's tokens in the two forms, with per-token line numbers and counted flags."""

    path: str
    raw: list[str]
    norm: list[str]
    lines: list[int]
    counted: list[bool]
    starts: list[int]  # first token of each code line
    units: list[tuple[int, int]]  # token ranges of functions and test blocks


def load(path: str, rel: str) -> Source:
    with open(path, encoding="utf-8") as f:
        tokens = ct.tokenize(f.read())
    raw = [t.text for t in tokens]
    norm = normalized(tokens)
    lines = [t.line for t in tokens]
    counted = [True] * len(tokens)
    spans = line_spans(tokens)
    previous: list[str] = []
    for start, end in spans:
        shape = norm[start:end]
        if shape == previous or is_row(raw[start:end], [t.kind for t in tokens[start:end]]):
            counted[start:end] = [False] * (end - start)
        previous = shape
    found_units = units(tokens)
    for start, end in found_units:
        if raw[start] == "fn" and lines[end - 1] - lines[body_start(tokens, start + 1) or start] <= FORWARDER_LINES:
            counted[start:end] = [False] * (end - start)
    starts = [start for start, _ in spans if counted[start]]
    return Source(rel, raw, norm, lines, counted, starts, found_units)


def units(tokens: list[ct.Token]) -> list[tuple[int, int]]:
    """Token ranges (keyword to closing brace) of named functions and of test, bench and fuzz blocks."""
    found = []
    n = len(tokens)
    for i, tok in enumerate(tokens):
        named_fn = tok.text == "fn" and i + 1 < n and tokens[i + 1].kind == ct.IDENT
        block = tok.text in ("test", "bench", "fuzz") and i + 1 < n and tokens[i + 1].kind == ct.STRING
        if not (named_fn or block):
            continue
        body = body_start(tokens, i + 1)
        if body is not None:
            end = matching_brace(tokens, body)
            if end is not None:
                found.append((i, end + 1))
    return found


def body_start(tokens: list[ct.Token], i: int) -> int | None:
    """The `{` that opens the body of the declaration whose head starts at `i`: the first one outside brackets that
    ends its line, before another declaration starts."""
    depth = 0
    n = len(tokens)
    while i < n:
        t = tokens[i].text
        if t in ("(", "["):
            depth += 1
        elif t in (")", "]"):
            depth -= 1
        elif depth == 0:
            if t == "{" and (i + 1 == n or tokens[i + 1].line != tokens[i].line):
                return i
            if t in ("fn", "const", "}", "test") and tokens[i].kind == ct.KEYWORD:
                return None
        i += 1
    return None


def matching_brace(tokens: list[ct.Token], i: int) -> int | None:
    depth = 0
    for j in range(i, len(tokens)):
        t = tokens[j].text
        if t == "{" or t == ".{":
            depth += 1
        elif t == "}":
            depth -= 1
            if depth == 0:
                return j
    return None


def sources(root: str) -> list[Source]:
    found = []
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".charmi"):
                path = os.path.join(folder, name)
                found.append(load(path, os.path.relpath(path, root).replace(os.sep, "/")))
    return found


class Corpus:
    """All files' tokens end to end, with a separator between files so that no match crosses one."""

    def __init__(self, files: list[Source]) -> None:
        self.files = files
        self.norm: list[object] = []
        self.raw: list[object] = []
        self.file_of: list[int] = []
        self.offset: list[int] = []
        self.weight = [0]  # prefix sums of counted tokens
        self.starts: list[int] = []
        for index, src in enumerate(files):
            base = len(self.norm)
            self.offset.append(base)
            self.norm += src.norm
            self.raw += src.raw
            self.file_of += [index] * len(src.norm)
            self.starts += [base + s for s in src.starts]
            separator = ("end of file", index)
            self.norm.append(separator)
            self.raw.append(separator)
            self.file_of.append(index)
            src_counted = src.counted + [False]
            total = self.weight[-1]
            for c in src_counted:
                total += c
                self.weight.append(total)

    def region(self, start: int, end: int) -> Region:
        src = self.files[self.file_of[start]]
        base = self.offset[self.file_of[start]]
        return Region(src.path, src.lines[start - base], src.lines[end - 1 - base])

    def counted(self, start: int, end: int) -> int:
        return self.weight[end] - self.weight[start]


def token_clones(corpus: Corpus, min_tokens: int = MIN_TOKENS) -> list[tuple[int, int, int]]:
    """(start a, start b, length) of each maximal matching run of normalized tokens with enough counted tokens."""
    norm = corpus.norm
    groups: dict[tuple, list[int]] = defaultdict(list)
    for p in corpus.starts:
        groups[tuple(norm[p:p + SEED_TOKENS])].append(p)
    seen: set[tuple[int, int]] = set()
    is_start = set(corpus.starts)
    found = []
    for positions in groups.values():
        if len(positions) < 2 or len(positions) > MAX_SEED_GROUP:
            continue
        for i, p in enumerate(positions):
            for q in positions[i + 1:]:
                if (p, q - p) in seen:
                    continue
                a, b, length = extend(norm, p, q)
                for k in range(length):
                    if a + k in is_start:
                        seen.add((a + k, b - a))
                if corpus.file_of[a] == corpus.file_of[b] and b < a + length:
                    length = b - a  # a run that overlaps its own copy is cut at the shift
                if min(corpus.counted(a, a + length), corpus.counted(b, b + length)) >= min_tokens:
                    found.append((a, b, length))
    return found


def extend(norm: list[object], p: int, q: int) -> tuple[int, int, int]:
    """The maximal matching run through positions `p` and `q`.  File separators differ from every token and from each
    other, so a run never crosses one."""
    while p > 0 and norm[p - 1] == norm[q - 1]:
        p -= 1
        q -= 1
    length = 0
    while norm[p + length:p + length + CHUNK] == norm[q + length:q + length + CHUNK]:
        length += CHUNK
    n = len(norm)
    while q + length < n and norm[p + length] == norm[q + length]:
        length += 1
    return p, q, length


def near_clones(corpus: Corpus, reported: set[tuple[int, int]]) -> list[Finding]:
    """Pairs of functions or test blocks whose line k-grams overlap `NEAR_OVERLAP` both ways."""
    prints: list[tuple[int, int, frozenset]] = []  # (start, end, fingerprints) in corpus positions
    for index, src in enumerate(corpus.files):
        base = corpus.offset[index]
        line_texts = code_lines(src)
        for start, end in src.units:
            texts = [text for first, text in line_texts if start <= first < end]
            if len(texts) < MIN_UNIT_LINES:
                continue
            grams = frozenset(tuple(texts[i:i + GRAM_LINES]) for i in range(len(texts) - GRAM_LINES + 1))
            if grams:
                prints.append((base + start, base + end, grams))
    by_gram: dict[tuple, list[int]] = defaultdict(list)
    for index, (_, _, grams) in enumerate(prints):
        for g in grams:
            by_gram[g].append(index)
    shared: dict[tuple[int, int], int] = defaultdict(int)
    for owners in by_gram.values():
        if len(owners) > MAX_SEED_GROUP:
            continue
        for i, u in enumerate(owners):
            for v in owners[i + 1:]:
                shared[(u, v)] += 1
    found = []
    for (u, v), count in sorted(shared.items()):
        (a0, a1, ga), (b0, b1, gb) = prints[u], prints[v]
        if count < NEAR_OVERLAP * max(len(ga), len(gb)):
            continue
        if b0 < a1 and a0 < b1:
            continue  # one unit nests in the other
        if overlaps_reported(reported, a0, a1, b0, b1):
            continue
        tokens = min(corpus.counted(a0, a1), corpus.counted(b0, b1))
        found.append(Finding(corpus.region(a0, a1), corpus.region(b0, b1), "near", tokens))
    return found


def code_lines(src: Source) -> list[tuple[int, str]]:
    """(first token, normalized text) of each counted line."""
    out = []
    starts = src.starts
    for s in starts:
        line = src.lines[s]
        e = s
        while e < len(src.norm) and src.lines[e] == line:
            e += 1
        out.append((s, " ".join(src.norm[s:e])))
    return out


def overlaps_reported(reported: set[tuple[int, int]], a0: int, a1: int, b0: int, b1: int) -> bool:
    return any(a0 <= a < a1 and b0 <= b < b1 or b0 <= a < b1 and a0 <= b < a1 for a, b in reported)


def find(root: str, min_tokens: int = MIN_TOKENS) -> list[Finding]:
    """Every finding under `root`, sorted by place."""
    corpus = Corpus(sources(root))
    found = []
    reported: set[tuple[int, int]] = set()
    for a, b, length in token_clones(corpus, min_tokens):
        exact = corpus.raw[a:a + length] == corpus.raw[b:b + length]
        tokens = min(corpus.counted(a, a + length), corpus.counted(b, b + length))
        found.append(Finding(corpus.region(a, a + length), corpus.region(b, b + length),
                             "exact" if exact else "renamed", tokens))
        reported.add((a, b))
    found += near_clones(corpus, reported)
    return merged(found)


def merged(findings: list[Finding]) -> list[Finding]:
    """The findings with those of one file pair whose regions overlap on both sides joined into one, sorted."""
    out: list[Finding] = []
    for f in sorted(findings, key=lambda f: (f.a.path, f.b.path, f.a.first, f.b.first)):
        for i, g in enumerate(out):
            if g.a.path == f.a.path and g.b.path == f.b.path and overlap(g.a, f.a) and overlap(g.b, f.b):
                kind = g.kind if g.kind == f.kind else "renamed"
                out[i] = Finding(union(g.a, f.a), union(g.b, f.b), kind, max(g.tokens, f.tokens))
                break
        else:
            out.append(f)
    return out


def overlap(r: Region, s: Region) -> bool:
    return r.first <= s.last and s.first <= r.last


def union(r: Region, s: Region) -> Region:
    return Region(r.path, min(r.first, s.first), max(r.last, s.last))


def report(findings: list[Finding]) -> str:
    out = []
    group = None
    for f in findings:
        if (f.a.path, f.b.path) != group:
            group = (f.a.path, f.b.path)
            out.append(f"{f.a.path} ~ {f.b.path}")
        out.append(f"  {f}")
    return "\n".join(out)


def main(argv: list[str]) -> int:
    """`[DIR] [--in PREFIX]...`: check DIR (default charmc2/src); with `--in`, print only the findings that touch a
    path under one of the prefixes (relative to DIR), and fail only on those."""
    root, prefixes = parse_args(argv, DEFAULT_DIR)
    findings = [f for f in find(root) if touches(f, prefixes)]
    if findings:
        print(report(findings))
    print(f"clones: {len(findings)} finding(s)" if findings else "clones: ok")
    return 1 if findings else 0


def parse_args(argv: list[str], default_dir: str) -> tuple[str, tuple[str, ...]]:
    """(directory, path prefixes) from `[DIR] [--in PREFIX]...`."""
    root = default_dir
    prefixes: list[str] = []
    rest = list(argv)
    while rest:
        word = rest.pop(0)
        if word == "--in" and rest:
            prefixes.append(rest.pop(0))
        else:
            root = word
    return root, tuple(prefixes)


def touches(f: Finding, prefixes: tuple[str, ...]) -> bool:
    return not prefixes or f.a.path.startswith(prefixes) or f.b.path.startswith(prefixes)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
