"""No verbatim port: no function of the new compiler is a near copy of a function of the previous one.

Adapting the previous compiler (charmc/src) is allowed; copying its code as it stands is not: what it does is kept, how
it is written is charmc2's.  A function counts when it has at least `MIN_TOKENS` tokens (below that it is a helper of a
few lines, which a port may keep).  Its tokens are normalized (comments and spacing are not tokens; every literal is one
placeholder per kind; names are kept, since a port keeps them) and cut into shingles of `SHINGLE` tokens, each hashed.
Two functions are near copies when at least `THRESHOLD` of the shingles of each are in the other.

Only the shingles whose hash is a multiple of `SAMPLE` are kept for the previous compiler, so that its fingerprints
fit in a small file (`FINGERPRINTS`: each function's place and sampled hashes, gzip, no source text) that keeps
this check working after charmc/ is deleted.  While charmc/src exists the file must match it.  Regenerate it:

    python3 charmc2/tests/ports.py --write

Calibration (2026-12-20, on the sampled estimate): over the 6,283 functions of charmc2/src the highest similarity
to any old function is 0.33 (a table of operator spellings, a string escaper); of 300 old functions turned into
synthetic adapted ports (two names renamed, a tenth of the tokens cut, `Abort` written `Stop`) 236 reach 0.4 and
the median is 0.59.  `THRESHOLD` sits between the two.  At 60 tokens instead of `MIN_TOKENS` the check also finds
two helpers of five lines copied as they were (a path join, a profile-name test).

Run: `python3 charmc2/tests/ports.py` (or `./x next lint`); `--list` prints the findings.
"""

from __future__ import annotations

import collections
import gzip
import hashlib
import os
import sys
import unittest
from typing import Iterator, NamedTuple

import srckit
from srckit import ct

OLD_SOURCES = os.path.join(srckit.ROOT, "charmc", "src")
FINGERPRINTS = os.path.join(srckit.HERE, "ports.fingerprints.gz")
MIN_TOKENS = 100
SHINGLE = 12
SAMPLE = 16
THRESHOLD = 0.4
HASH_BYTES = 4
LITERALS = {ct.NUMBER: "#", ct.INDEX: "#", ct.STRING: '"', ct.CHAR: '"'}


class Unit(NamedTuple):
    """A function: where it is (`path:line name`) and the hashes of its shingles."""

    place: str
    hashes: frozenset[int]


def functions(rel: str, text: str) -> Iterator[tuple[str, list[str]]]:
    """`(place, normalized tokens)` of each `fn NAME(..) .. { .. }` of a file, from its `(` to its `}`."""
    tokens = ct.tokenize(text)
    for i, tok in enumerate(tokens):
        if tok.text != "fn" or i + 2 >= len(tokens) or tokens[i + 1].kind != ct.IDENT or tokens[i + 2].text != "(":
            continue
        j = srckit.closing(tokens, i + 2) + 1
        while j < len(tokens) and tokens[j].text not in ("{", ";", "fn"):
            j += 1
        if j < len(tokens) and tokens[j].text == "{":
            end = srckit.closing(tokens, j)
            normal = [LITERALS.get(t.kind, t.text) for t in tokens[i + 2 : end + 1]]
            if len(normal) >= MIN_TOKENS:
                yield f"{rel}:{tok.line} {tokens[i + 1].text}", normal


def shingles(normal: list[str]) -> frozenset[int]:
    """The hashes of every run of `SHINGLE` tokens."""
    return frozenset(
        int.from_bytes(hashlib.blake2b(" ".join(normal[k : k + SHINGLE]).encode(), digest_size=HASH_BYTES).digest(), "little")
        for k in range(len(normal) - SHINGLE + 1)
    )


def sampled(hashes: frozenset[int], every: int = SAMPLE) -> frozenset[int]:
    """The hashes that are multiples of `every`: the same selection on both sides keeps the estimate unbiased."""
    return frozenset(h for h in hashes if h % every == 0)


def units(files: srckit.Files, every: int = 1) -> list[Unit]:
    """The functions of `files` with the hashes of their shingles that are multiples of `every`."""
    return [Unit(place, sampled(shingles(normal), every)) for rel, text in files.items()
            for place, normal in functions(rel, text)]


def write_fingerprints(old: list[Unit], path: str = FINGERPRINTS) -> None:
    """One line per function: its place, a tab, its sampled hashes in hex; gzip without a time stamp."""
    text = "".join(f"{u.place}\t{' '.join(f'{h:08x}' for h in sorted(u.hashes))}\n" for u in old)
    with open(path, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as z:
        z.write(text.encode())


def read_fingerprints(path: str = FINGERPRINTS) -> list[Unit]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [Unit(place, frozenset(int(h, 16) for h in hashes.split())) for place, _, hashes in
                (line.rstrip("\n").partition("\t") for line in f)]


def near_copies(new: list[Unit], old: list[Unit], every: int = SAMPLE) -> list[str]:
    """`NEW ~ OLD (SIMILARITY)` for each new function whose share of shingles with one old function reaches
    `THRESHOLD` both ways (estimated on the sampled shingles)."""
    index: dict[int, list[int]] = collections.defaultdict(list)
    for n, unit in enumerate(old):
        for h in unit.hashes:
            index[h].append(n)
    found = []
    for unit in new:
        mine = sampled(unit.hashes, every)
        if not mine:
            continue
        shared = collections.Counter(n for h in mine for n in index.get(h, ()))
        best = max(((min(hits / len(mine), hits / len(old[n].hashes)), n) for n, hits in shared.items()), default=None)
        if best and best[0] >= THRESHOLD:
            found.append(f"{unit.place} ~ charmc/src/{old[best[1]].place} ({best[0]:.2f})")
    return found


def old_units() -> list[Unit]:
    """The previous compiler's functions: from its sources while they exist, else from the fingerprint file."""
    if os.path.isdir(OLD_SOURCES):
        return units(srckit.load(OLD_SOURCES), SAMPLE)
    return read_fingerprints()


def findings() -> list[str]:
    return near_copies(units(srckit.load()), old_units())


class RealTree(unittest.TestCase):
    def test_no_function_is_a_near_copy(self) -> None:
        self.assertEqual(findings(), [])

    @unittest.skipUnless(os.path.isdir(OLD_SOURCES), "charmc/src is gone: the fingerprint file is the record")
    def test_the_fingerprint_file_matches_the_old_sources(self) -> None:
        live = units(srckit.load(OLD_SOURCES), SAMPLE)
        self.assertTrue(live == read_fingerprints(), "regenerate: python3 charmc2/tests/ports.py --write")


ORIGINAL = """fn spelled(op: Op, out: &mut List(u8)) Abort!void {
    let text = match op { .Add => "+", .Sub => "-", .Mul => "*", .Div => "/", .Rem => "%", .And => "and" }
    if out.len() > 0 and not ends_with_space(out.as_slice()) { out.push(b' ')? }
    out.extend_from_slice(text)?
    for c in text { if c == b'a' { count_word(out, c, 1)? } else { count_symbol(out, c, 2)? } }
    if text.len > 1 { out.push(b' ')? }
    Ok()
}
"""


class Detection(unittest.TestCase):
    """A copy is found through renamed types and literals; a rewrite is not; the file round-trips."""

    def setUp(self) -> None:
        global MIN_TOKENS
        self.saved, MIN_TOKENS = MIN_TOKENS, 40

    def tearDown(self) -> None:
        global MIN_TOKENS
        MIN_TOKENS = self.saved

    def check(self, new_text: str) -> list[str]:
        # Every shingle (`every=1`): a small case has few sampled ones.
        return near_copies(units({"new.charmi": new_text}), units({"old.charmi": ORIGINAL}), every=1)

    def test_a_copy_with_other_literals_and_error_type_is_found(self) -> None:
        copy = ORIGINAL.replace("Abort", "Stop").replace('"+"', '"plus"').replace("2)", "3)")
        self.assertEqual([line.split(" ~ ")[0] for line in self.check(copy)], ["new.charmi:1 spelled"])

    def test_a_rewrite_is_not(self) -> None:
        rewrite = """fn spelled(op: Op, out: &mut Words) Stop!void {
    out.separate()?
    out.word(op.symbol())?
    for c in op.symbol() { out.count(if ascii.is_alpha(c) { .Word } else { .Symbol }, c)? }
    if op.symbol().len > 1 { out.separate()? }
    Ok(out.finish())
}
"""
        self.assertEqual(self.check(rewrite), [])

    def test_fingerprints_round_trip_without_source_text(self) -> None:
        old = units({"old.charmi": ORIGINAL})
        path = os.path.join(srckit.ROOT, "build", "ports-roundtrip.gz")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_fingerprints(old, path)
        self.assertEqual(read_fingerprints(path), old)
        with gzip.open(path, "rt", encoding="utf-8") as f:
            self.assertNotIn("extend_from_slice", f.read())
        os.remove(path)


def main() -> int:
    if sys.argv[1:] == ["--write"]:
        write_fingerprints(units(srckit.load(OLD_SOURCES), SAMPLE))
        print(f"wrote {os.path.relpath(FINGERPRINTS, srckit.ROOT)}")
        return 0
    found = findings()
    print("\n".join(found) if found else "ports: ok")
    return 1 if found else 0


if __name__ == "__main__":
    if sys.argv[1:] in (["--write"], ["--list"]):
        sys.exit(main())
    unittest.main()
