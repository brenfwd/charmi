"""Defect patterns that reviews found in the new compiler's sources, each a rule with no exceptions.

These are the compiler's own conventions (`ctx.bug`, diagnostics, layouts, its tests); the rules that apply to any
program (vacuous-test, get-fallback, checked-fallback, typed-variant-names, byte-helper-copy, forwarding-wrapper,
restating-doc, duplicate-import, bool-parameters, tuple-slot) are `charmc lint`'s (`charmc2/src/lint/`), which
`./x next lint` runs over charmc2/src and std.

- size-truncate: a size or an alignment narrowed by `.truncate(u8|u16|u32)` (`layout.size.truncate(u32)`,
  `align.truncate(u8)`): a value past the narrow type is cut silently, a 4096-byte alignment becomes 0.  The
  checked forms say what happens instead: `u32.try_from(size) ?? return Err(ctx.bug(...))`, or a wider field.
  The size of a primitive type (`u64.size`) is a constant and is not a finding.

- eager-ok-or: `.ok_or(ctx.bug(..))` or `.ok_or(ctx.unimplemented(..))`: the argument is evaluated even when the
  value is present, and the call records its reason in the job, which then ends as failed.  Write
  `value ?? return Err(ctx.bug(..))`.

- message-of-fmt: `message_of(alloc, fmt(..).to_string(alloc))`, which names the allocator twice and wraps every
  diagnostic text.  Write `formatted_message(alloc, fmt(..))` (`diag.diagnostic`).
- unimplemented-stub: a `ctx.unimplemented("what")` outside a test whose `what` text appears in no `TODO.md` of its
  directory or an ancestor below the scanned root.  A deliberate stub is legal, but it is named in the contract
  that owns it (what is missing and the slice that fills it); the check is that the row exists.  A stub whose
  message is not a string literal cannot be matched: give it one.
- enum-wildcard: a `_ =>` arm in a `match` over a declared enum that stands for at most four variants: a variant
  added later falls into the wildcard with no compile error.  List the remaining variants.  A wildcard over five
  or more is a deliberate "any other kind" (see `enum_wildcards`) and is not flagged.
- api-test-name: a `test` block of `driver/build/build_test.charmi` or `compile_test.charmi` whose name does not begin
  `FN: ` with `FN` a top-level function of `build.charmi` (`compile.charmi`).  Those two files test the API of their
  module; an end-to-end test of a feature goes to a per-feature `driver/build/*_test.charmi` file or `tests/run`
  (ROADMAP.md, lane rules), so that lanes stop appending to one file.
- history-comment: a comment of charmc2/src that tells where the code came from or what it was ("the old compiler",
  "ported from", "formerly", "used to be", "the Python version").  A comment says what the code is and why; its
  history is in version control, and after the cut-over "the old compiler" names nothing.
- session-local-hash: `.hash()` on a query `CallKey` or session-local ID (`key`, `call_key`, `decl`, `instance`,
  `value`, `ty`, `*_id`, `macro`, `item`) inside `sema/macro/` or `driver/cache/`: use a stable fingerprint
  instead so persisted marks and cache keys survive across sessions.

Each rule is precise enough that every hit is a real fix: there is no baseline and no allowlist.
`charmc2/src/lint/TODO.md` has the matching `charmi lint` rules.

Run: `python3 charmc2/tests/patterns.py` (or `./x next lint`).
"""

from __future__ import annotations

import functools
import os
import re
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = os.path.join(os.path.dirname(HERE), "src")
STD = os.path.join(os.path.dirname(os.path.dirname(HERE)), "std")

TEST_START = re.compile(r'^test\s+"')
SIZE_TRUNCATE = re.compile(r"(?<![\w.])([a-z_]\w*(?:\.[a-z_]\w*)*)\.truncate\(u(?:8|16|32)\)")
SIZE_NAME = re.compile(r"^(?:size|align|\w+_size|\w+_align)$")
EAGER_OK_OR = re.compile(r"\.ok_or\([^;]*\.(?:bug|unimplemented|exhausted)\(")
UNIMPLEMENTED = re.compile(r'(?<!fn )\bunimplemented\(\s*(?!what\))(?:"([^"]*)")?')
MESSAGE_OF_FMT = re.compile(r"\bmessage_of\(\s*[^,()]+(?:\(\))?,\s*fmt\(")
ENUM_ARM = re.compile(r"^\s*\.[A-Z]\w*")
ARM_VARIANT = re.compile(r"(?:^|\|)\s*\.([A-Z]\w*)")
ENUM_DECL = re.compile(r"\bconst\s+\w+\s*=\s*(?:linear\s+)?enum\b[^{;]*\{")
WILDCARD_MAX = 4
MIN_ARMS = 2
WILDCARD_ARM = re.compile(r"^(\s*)_\s*=>")
SESSION_LOCAL_HASH = re.compile(
    r"\b(?:[a-z_]\w*\.)*(?:key|call_key|decl|decl_id|instance|instance_id|value|value_id|ty|type_id|macro|item)\.hash\("
)
API_TESTS = {"driver/build/build_test.charmi": "build.charmi", "driver/build/compile_test.charmi": "compile.charmi"}
TEST_NAME = re.compile(r'^test\s+"((?:[^"\\]|\\.)*)"')
TOP_FN = re.compile(r"^(?:pub(?:\([a-z]+\))?\s+)?fn\s+(\w+)")
HISTORY = re.compile(
    r"//.*(?:\b(?:old|previous) compiler\b|\bported (?:from|over|as)\b|\bformerly\b|\bused to be\b"
    r"|\bPython (?:compiler|original|version)\b)",
    re.IGNORECASE,
)
PRIMITIVES = {"u8", "u16", "u32", "u64", "u128", "usize", "i8", "i16", "i32", "i64", "i128", "isize", "f32", "f64"}






def size_truncates(lines: list[str]) -> list[int]:
    """The line numbers that narrow a size or an alignment of a value with `.truncate`."""
    found: list[int] = []
    for number, line in enumerate(lines, 1):
        code = line.split("//", 1)[0]
        for match in SIZE_TRUNCATE.finditer(code):
            path = match.group(1).split(".")
            if SIZE_NAME.match(path[-1]) and path[0] not in PRIMITIVES:
                found.append(number)
                break
    return found


def eager_ok_or(lines: list[str]) -> list[int]:
    """The line numbers of an `ok_or` whose argument records a reason as it is evaluated."""
    return [number for number, line in enumerate(lines, 1) if EAGER_OK_OR.search(line.split("//", 1)[0])]


def message_of_fmts(lines: list[str]) -> list[int]:
    """The line numbers of a `message_of(alloc, fmt(` call, however it is wrapped."""
    code = "\n".join(line.split("//", 1)[0] for line in lines)
    return [code.count("\n", 0, hit.start()) + 1 for hit in MESSAGE_OF_FMT.finditer(code)]


def squash(text: str) -> str:
    """`text` lower-cased with every run of whitespace as one space, so a wrapped TODO row still matches."""
    return " ".join(text.lower().split())


def stub_message(lines: list[str], index: int) -> str | None:
    """The string literal of the `unimplemented(` call on `lines[index]` (on that line or the next), if any."""
    code = lines[index].split("//", 1)[0]
    found = UNIMPLEMENTED.search(code)
    if found is None:
        return None
    if found.group(1) is not None or code[found.end() :].strip() or index + 1 >= len(lines):
        return found.group(1)
    follow = re.match(r'\s*"([^"]*)"', lines[index + 1])
    return follow.group(1) if follow else None


def unimplemented_stubs(lines: list[str], todo: str) -> list[int]:
    """The line numbers of an `unimplemented("what")` call outside a `test` block whose `what` is not in `todo`."""
    rows = squash(todo)
    found: list[int] = []
    inside = False
    for number, line in enumerate(lines, 1):
        if TEST_START.match(line):
            inside = True
        elif inside and line == "}":
            inside = False
        elif not inside and UNIMPLEMENTED.search(line.split("//", 1)[0]):
            message = stub_message(lines, number - 1)
            if message is None or squash(message) not in rows:
                found.append(number)
    return found


def todo_rows(folder: str, root: str) -> str:
    """The text of the `TODO.md` of `folder` and of every ancestor up to `root`."""
    text: list[str] = []
    while True:
        path = os.path.join(folder, "TODO.md")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                text.append(f.read())
        if folder == root or len(folder) <= len(root):
            return "\n".join(text)
        folder = os.path.dirname(folder)









@functools.cache
def enum_variants() -> list[frozenset[str]]:
    """The variant-name set of every `enum` declared under the scanned roots (names are not unique, so a list)."""
    sets: list[frozenset[str]] = []
    for root in (SOURCES, STD):
        for folder, _, files in os.walk(root):
            for name in sorted(files):
                if name.endswith(".charmi"):
                    with open(os.path.join(folder, name), encoding="utf-8") as f:
                        sets += declared_enums(f.read())
    return sets


def declared_enums(text: str) -> list[frozenset[str]]:
    """The variant names of each `enum { .. }` declaration in `text` (comments ignored)."""
    text = re.sub(r"//[^\n]*", "", text)
    out: list[frozenset[str]] = []
    for head in ENUM_DECL.finditer(text):
        depth, item, names, at = 1, "", set(), head.end()
        while depth and at < len(text):
            char = text[at]
            depth += char in "{([" and 1 or -(char in "})]")
            if depth == 1 and char == "," or depth == 0:
                first = re.match(r"\s*([A-Z]\w*)", item)
                if first:
                    names.add(first.group(1))
                item = ""
            else:
                item += char
            at += 1
        out.append(frozenset(names))
    return out


def arm_variants(lines: list[str], number: int, indent: int) -> set[str]:
    """The variants named by the arms at `indent` above line `number` (1-based) in the same `match`."""
    names: set[str] = set()
    for before in reversed(lines[: number - 1]):
        width = len(before) - len(before.lstrip())
        if not before.strip() or width > indent:
            continue
        if width < indent:
            break
        if ENUM_ARM.match(before):
            names.update(ARM_VARIANT.findall(before.split("=>")[0]))
    return names


def enum_wildcards(lines: list[str], enums: list[frozenset[str]] | None = None) -> list[int]:
    """The line numbers of a `_ =>` arm that stands for at most `WILDCARD_MAX` variants of the enum matched.

    The enum is the declared one(s) holding every variant the other arms name; when several declare them all, each
    must pass.  A wildcard over more variants is a deliberate "any other kind" (a token kind, an operation, a type
    key): listing dozens of variants hides the arms that matter.  A match with one variant arm and a wildcard
    (`.Task(t) => Some(t), _ => None`) tests that one variant, as `is` and `let .. else` do: not flagged.  `Option`, `Result` and match over tuples or numbers name no declared enum."""
    sets = enum_variants() if enums is None else enums
    found: list[int] = []
    for number, line in enumerate(lines, 1):
        wild = WILDCARD_ARM.match(line)
        if not wild:
            continue
        names = arm_variants(lines, number, len(wild.group(1)))
        owners = [declared for declared in sets if len(names) >= MIN_ARMS and names <= declared]
        if owners and all(len(declared - names) <= WILDCARD_MAX for declared in owners):
            found.append(number)
    return found




def session_local_hashes(lines: list[str]) -> list[int]:
    """The line numbers of `.hash()` on a query `CallKey` or session-local ID."""
    return [number for number, line in enumerate(lines, 1) if SESSION_LOCAL_HASH.search(line.split("//", 1)[0])]


def history_comments(lines: list[str]) -> list[int]:
    """The line numbers of a comment that tells the code's history instead of what it is."""
    return [number for number, line in enumerate(lines, 1) if HISTORY.search(line)]


def api_test_names(lines: list[str], functions: frozenset[str]) -> list[int]:
    """The line numbers of each `test "NAME"` whose NAME does not begin `FN: ` for a function in `functions`."""
    hits: list[int] = []
    for number, line in enumerate(lines, 1):
        found = TEST_NAME.match(line)
        if found and found.group(1).split(": ", 1)[0] not in functions:
            hits.append(number)
    return hits


def top_level_functions(path: str) -> frozenset[str]:
    """The names of the functions declared at the top level of the file at `path`."""
    with open(path, encoding="utf-8") as f:
        return frozenset(m.group(1) for line in f if (m := TOP_FN.match(line)))


RULES = {
    "size-truncate": size_truncates,
    "eager-ok-or": eager_ok_or,
    "unimplemented-stub": unimplemented_stubs,
    "message-of-fmt": message_of_fmts,
    "enum-wildcard": enum_wildcards,
    "session-local-hash": session_local_hashes,
    "api-test-name": api_test_names,
    "history-comment": history_comments,
}


def findings(root: str) -> list[str]:
    """`FILE:LINE: RULE` for every hit below `root`, in path order."""
    out: list[str] = []
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            if not name.endswith(".charmi"):
                continue
            path = os.path.join(folder, name)
            with open(path, encoding="utf-8") as f:
                lines = f.read().split("\n")
            rel = os.path.relpath(path, root)
            for rule, check in RULES.items():
                if rule == "unimplemented-stub":
                    if name.endswith("_test.charmi"):
                        continue
                    check = functools.partial(check, todo=todo_rows(folder, root))
                if rule == "api-test-name":
                    owner = API_TESTS.get(rel.replace(os.sep, "/"))
                    if owner is None:
                        continue
                    check = functools.partial(check, functions=top_level_functions(os.path.join(folder, owner)))
                if rule == "history-comment" and root != SOURCES:
                    continue
                if rule == "session-local-hash" and not rel.replace(os.sep, "/").startswith(
                    ("sema/macro/", "driver/cache/")
                ):
                    continue
                out += [f"{rel}:{number}: {rule}" for number in check(lines)]
    return out


class RealTree(unittest.TestCase):
    def test_no_source_has_a_pattern(self) -> None:
        self.assertEqual(findings(SOURCES) + findings(STD), [])


class Detection(unittest.TestCase):
    """Each rule finds its pattern and spares the forms it asks for."""



    def test_size_truncate(self) -> None:
        text = [
            "    slot_align: align.truncate(u8),",
            "    let size = aggregate.size.truncate(u32)",
            "    let word = u64.size.truncate(u32)",
            "    let low = value.truncate(u32)",
            "    let size = u32.try_from(aggregate.size) ?? return Err(ctx.bug(\"too large\"))",
            "    // `layout.size.truncate(u32)` in a comment",
        ]
        self.assertEqual(size_truncates(text), [1, 2])

    def test_eager_ok_or(self) -> None:
        text = [
            '    let a = x.ok_or(ctx.bug("a"))?',
            '    let b = x ?? return Err(ctx.bug("b"))',
            '    let c = x.ok_or(Stop.Bug)?',
            '    // x.ok_or(ctx.bug("d"))',
            '    y.ok_or(db.ctx().unimplemented("e"))',
        ]
        self.assertEqual(eager_ok_or(text), [1, 5])

    def test_unimplemented_stub(self) -> None:
        text = [
            "    return Err(cx.unimplemented(\"alpha\"))",
            "// cx.unimplemented(\"beta\")",
            "test \"t\" {",
            "    let x = cx.unimplemented(\"gamma\")",
            "}",
            "    fn g() { ctx.unimplemented(\"delta\") }",
        ]
        todo = "| ranges |\n| the wrapped\nmessage | x |"
        self.assertEqual(unimplemented_stubs(text, todo), [1, 6])
        self.assertEqual(unimplemented_stubs(text, todo + " alpha delta"), [])

    def test_unimplemented_stub_forms(self) -> None:
        text = [
            "    Err(cx.unimplemented(\"A Wrapped  Message\"))",
            "    Err(cx.unimplemented(",
            "        \"ranges\"))",
            "    Err(cx.unimplemented(each.name))",
            "    Deep.Stop(self.ctx.unimplemented(what))",
        ]
        self.assertEqual(unimplemented_stubs(text, "ranges; a wrapped message"), [4])
        self.assertEqual(unimplemented_stubs(text, ""), [1, 2, 4])

    def test_todo_rows_reach_ancestors(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            inner = os.path.join(root, "a", "b")
            os.makedirs(inner)
            for folder, row in ((root, "top"), (os.path.join(root, "a"), "mid")):
                with open(os.path.join(folder, "TODO.md"), "w", encoding="utf-8") as f:
                    f.write(row)
            self.assertEqual(todo_rows(inner, root), "mid\ntop")
            self.assertEqual(todo_rows(os.path.join(root, "a"), root), "mid\ntop")



    def test_message_of_fmt(self) -> None:
        text = [
            "    let a = message_of(alloc, fmt(\"x {}\", n).to_string(alloc))",
            "    let b = message_of(",
            "        self.alloc(),",
            "        fmt(\"y\").to_string(self.alloc()),",
            "    )",
            "    let c = formatted_message(alloc, fmt(\"z\"))",
            "    let d = message_of(alloc, text.to_string(alloc))",
            "    // message_of(alloc, fmt(\"w\").to_string(alloc))",
        ]
        self.assertEqual(message_of_fmts(text), [1, 2])



    def test_enum_wildcard(self) -> None:
        text = [
            "    match k {",
            "        .A => 1,",
            "        _ => 2,",
            "    }",
            "    match n {",
            "        0 => 1,",
            "        _ => 2,",
            "    }",
            "    match o {",
            "        .B => {",
            "            match n {",
            "                _ => 1,",
            "            }",
            "        }",
            "    }",
            "    match big {",
            "        .A | .B => 1,",
            "        _ => 2,",
            "    }",
            "    match one {",
            "        .A => 1,",
            "        _ => 2,",
            "    }",
            "    match opt {",
            "        .Some(x) => x,",
            "        _ => 0,",
            "    }",
        ]
        small = frozenset({"A", "B", "C"})
        large = frozenset({"A", "B", "C", "D", "E", "F", "G"})
        self.assertEqual(enum_wildcards(text, [small]), [18])
        self.assertEqual(enum_wildcards(text, [small, large]), [])
        self.assertEqual(enum_wildcards(text, [large]), [])
        self.assertEqual(declared_enums("const K = enum(u8) {\n    A, // (x\n    B(u8),\n    C { n: u8 },\n}"), [small])


    def test_session_local_hash(self) -> None:
        text = [
            "    let h = key.hash()",
            "    let m = call_key.macro.hash()",
            "    let d = decl_id.hash()",
            "    let f = hasher.finish().hash()",
            "    // key.hash() in a comment",
        ]
        self.assertEqual(session_local_hashes(text), [1, 2, 3])

    def test_history_comment(self) -> None:
        text = [
            "    /// Adopted after the old compiler is gone.",
            "// Ported from the checker of the previous compiler.",
            "    x = 1 // formerly `y`",
            "// The port of an address; ports are numbers.",
            "// Python's `str.split` is the precedent.",
            "let s = \"the old compiler\"",
        ]
        self.assertEqual(history_comments(text), [1, 2, 3])

    def test_api_test_name(self) -> None:
        text = [
            'test "execute: check reports an error" (env: &Env) {',
            'test "check reports an error" (env: &Env) {',
            'test "other: x" {',
            '    test "inner" {',
        ]
        self.assertEqual(api_test_names(text, frozenset({"execute", "execute_observed"})), [2, 3])


if __name__ == "__main__":
    unittest.main()
