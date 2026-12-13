"""Silent fallbacks: a lookup that cannot miss must not invent a value when it does.

A table indexed by an id it issued, or an id made from a number that is in range, cannot miss; when it does, the
compiler is broken, and a made-up answer (id 0, a zero, an empty slice) hides it and computes something else.
The policy (charmc2/TODO.md, "Conventions"): such a lookup ends in `?? fatal_bug("...")` when a table was handed
an id it did not issue, `?? return Err(ctx.bug("..."))` where a context is at hand, or is restructured so that it
cannot miss.  Outside test code this check flags the two shapes that are always that defect:

- a typed id's minimum as the fallback: `?? Id.MIN`, `?? &BlockId.MIN` (a fabricated id that aliases id 0; the
  primitive integers' `MIN` is a value, not an id, and is not flagged);
- a list indexed by an id's number with a value as the fallback: `xs.get(id.raw() as usize) ?? &0`,
  `?? &None`, `?? &Kind.Default` (the table issued the id, so the lookup cannot miss).  A map keyed by
  an id's number (`.get(&id.raw())`) is not flagged: it may hold only some ids by design.  A fallback that leaves (`return`,
  `break`, `continue`, `fatal_bug`, `Err(..)`, a block) is not flagged.

Test code is exempt: files named `*_test.charmi`, `test` and `bench` blocks, and `pub(test)` items, which end at
the first `}` in column 0.  Comments and string literals are ignored.

Run: `python3 charmc2/tests/fallbacks.py` (or `./x next lint`).
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")

PRIMITIVES = {f"{s}{b}" for s in "ui" for b in (8, 16, 32, 64, 128)} | {"usize", "isize", "f32", "f64"}
# `?? Id.MIN` / `?? &Id.MIN`
ID_MIN = re.compile(r"\?\?\s*&?([A-Za-z_][A-Za-z0-9_]*)\.MIN\b")
# `.get(... .raw() as usize ...) ?? FALLBACK`: a list indexed by an id's number.  A map keyed by an
# id's number (`.get(&id.raw())`) may miss by design (a renaming that leaves most ids alone).
BY_ID = re.compile(r"\.get\(([^()]*(?:\([^()]*\))?[^()]*)\.raw\(\)\s+as\s+usize[^?]*\?\?\s*(.*)$")
LEAVES = re.compile(r"(return\b|break\b|continue\b|fatal_bug\(|Err\(|\{|[a-z_.]*\.bug\()")
NOT_CODE = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)\'|//[^\n]*')
TEST_START = re.compile(r'^(?:test\s+"|bench\s+"|pub\(test\)\s)')


def code_of(line: str) -> str:
    """The line without comments, and with string and character literals emptied."""
    return NOT_CODE.sub(lambda m: "" if m.group(0).startswith("//") else '""', line)


def offence(code: str) -> str | None:
    """Why `code` (one line, comments removed) is a silent fallback, or `None`."""
    for m in ID_MIN.finditer(code):
        if m.group(1) not in PRIMITIVES:
            return f"`{m.group(1)}.MIN` invented for a lookup that cannot miss"
    m = BY_ID.search(code)
    if m and not LEAVES.match(m.group(2).strip()):
        return "a lookup by an id's number falls back to a value"
    return None


def file_offences(root: str, path: str) -> list[str]:
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    if rel.endswith("_test.charmi"):
        return []
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    found: list[str] = []
    in_test = False
    for n, line in enumerate(lines, 1):
        if in_test:
            in_test = not line.startswith("}")
            continue
        if TEST_START.match(line):
            in_test = not line.rstrip().endswith("}")
            continue
        why = offence(code_of(line))
        if why:
            found.append(f"{rel}:{n}: {why}: {line.strip()}")
    return found


def offences(root: str) -> list[str]:
    """`FILE:LINE: why: text` for every silent fallback under `root`, in path order."""
    found: list[str] = []
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        dirs[:] = [d for d in dirs if d != "fixtures"]
        for name in sorted(files):
            if name.endswith(".charmi"):
                found += file_offences(root, os.path.join(folder, name))
    return found


class RealTree(unittest.TestCase):
    def test_no_silent_fallback(self) -> None:
        self.assertEqual(offences(SRC), [])


class Detection(unittest.TestCase):
    """The check flags the planted fallbacks and passes the rest."""

    def check(self, text: str, name: str = "a/b.charmi") -> list[int]:
        with tempfile.TemporaryDirectory(prefix="fallbacks-") as root:
            path = os.path.join(root, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            return [int(o.split(":")[1]) for o in offences(root)]

    def test_an_invented_id_is_flagged(self) -> None:
        text = (
            "fn a(n: u32) VReg { VReg.try_from(n) ?? VReg.MIN }\n"
            "fn b(xs: &List(BlockId)) BlockId { *(xs.get(0) ?? &BlockId.MIN) }\n"
            "fn c(n: u64) u32 { u32.try_from(n) ?? u32.MIN }\n"
        )
        self.assertEqual(self.check(text), [1, 2])

    def test_a_lookup_by_id_falling_back_to_a_value_is_flagged(self) -> None:
        text = (
            "fn a(self: &T, id: FnId) u64 { *(self.depth.get(id.raw() as usize) ?? &0) }\n"
            "fn b(self: &T, id: FnId) ?u32 { *(self.at.get(id.raw() as usize) ?? &None) }\n"
            "fn c(self: &T, id: FnId) &R { self.rows.get(id.raw() as usize) ?? fatal_bug(\"x\") }\n"
            "fn d(self: &T, id: FnId) ?&R { let r = self.rows.get(id.raw() as usize) ?? return None }\n"
            "fn e(bytes: []u8, i: usize) u8 { *(bytes.get(i + 1) ?? &0) }\n"
            "fn f(self: &T, old: LocalId) LocalId { *(self.renamed.get(&old.raw()) ?? &old) }\n"
        )
        self.assertEqual(self.check(text), [1, 2])

    def test_test_code_comments_and_strings_are_exempt(self) -> None:
        text = (
            "// VReg.MIN is what `?? VReg.MIN` would invent\n"
            "let s = \"?? Id.MIN\"\n"
            "test \"a\" {\n"
            "    let v = VReg.try_from(1) ?? VReg.MIN\n"
            "}\n"
            "pub(test) fn v(n: u32) VReg { VReg.try_from(n) ?? VReg.MIN }\n"
            "pub(test) fn w(n: u32) VReg {\n"
            "    VReg.try_from(n) ?? VReg.MIN\n"
            "}\n"
            "fn after() VReg { VReg.try_from(2) ?? VReg.MIN }\n"
        )
        self.assertEqual(self.check(text), [10])
        self.assertEqual(self.check("fn a() X { X.try_from(1) ?? X.MIN }\n", "a/b_test.charmi"), [])


if __name__ == "__main__":
    unittest.main()
