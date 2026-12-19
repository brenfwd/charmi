"""Defect patterns that reviews found in the new compiler's sources, each a rule with no exceptions.

- vacuous-test: a `return Ok()` inside a `test` block ends the test as passed before it checked anything.  A
  test that cannot run returns `testing.skip(why)`; a value it needs and does not get is a failure,
  `Err(testing.fail(why))`.
- typed-variant-names: a `match` whose every arm maps a variant to a string of its own name
  (`.Abs64 => "Abs64"`).  The names are the enum's own: read them from `E.variants` (`v.name`), so that a
  renamed or added variant cannot leave the table behind.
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
- get-fallback: `.get(i) ?? &VALUE`: an index past the end reads as a made-up value (`&NONE`, `&U8`, `&None`) and
  the bug that produced the index is lost.  Return the error (`.get(i) ?? return Err(ctx.bug(..))`), or index
  with a checked accessor.
- byte-helper-copy: a private `fn is_digit|is_alpha|is_alnum|is_space|is_hex|is_upper|is_lower|lower|upper|
  hex_digit|hex_val(c: u8)`: `std.ascii` has them (`ascii.is_digit`, `ascii.to_lower`, `ascii.hex_value`).
  Applies to `std/` too; `std/ascii.charmi` is where they live.
- checked-fallback: `checked_*(..) ?? 0`, `T.try_from(..) ?? 0`: an overflow, a divide by zero or an out-of-range value
  becomes a made-up number.  Return the error (`?? return Err(ctx.bug(..))`) or let the language trap.  Only a
  numeric literal after `??` is flagged: a named bound (`?? u64.MAX`, `?? NEVER`) is a saturating conversion that
  says what it does, a block or `return` handles the miss, and flagging those would rewrite sound code.
- enum-wildcard: a `_ =>` arm in a `match` over a declared enum that stands for at most four variants: a variant
  added later falls into the wildcard with no compile error.  List the remaining variants.  A wildcard over five
  or more is a deliberate "any other kind" (see `enum_wildcards`) and is not flagged.
- forwarding-wrapper: a private top-level `fn a(x, y) T { b(x, y) }` whose whole body calls one other free function
  with its own parameters, in order.  Call `b` (or give `b` the name `a`); a wrapper that only renames adds a
  name to read and a hop to follow.  Public wrappers are not flagged (an API name may differ from its
  implementation's), nor methods (they implement an interface) or functions with a `comptime` parameter.
- restating-doc: a one-line `///` above a `fn` whose words (minus `the`, `a`, `of`, ...) are all words of the
  function's name: `/// The body.` on `fn body`, `/// The type of `place`.` on `fn place_type`.  Say what the name does
  not: the form it returns, when it is `None`, what a caller may rely on.  A doc that begins with a backtick
  (a syntax form, ``jump to``) is not prose and is not flagged.
- api-test-name: a `test` block of `driver/build/build_test.charmi` or `compile_test.charmi` whose name does not begin
  `FN: ` with `FN` a top-level function of `build.charmi` (`compile.charmi`).  Those two files test the API of their
  module; an end-to-end test of a feature goes to a per-feature `driver/build/*_test.charmi` file or `tests/run`
  (ROADMAP.md, lane rules), so that lanes stop appending to one file.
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
VACUOUS = re.compile(r"\breturn\s+Ok\(\)")
FUNCTION_LITERAL = re.compile(r"\bfn\b")
MATCH_START = re.compile(r"\bmatch\b.*\{\s*$")
NAME_ARM = re.compile(r'^\s*\.(\w+)\s*=>\s*"(\w+)",?\s*$')
ARM = re.compile(r"^\s*[.\w|( ]+=>")
SIZE_TRUNCATE = re.compile(r"(?<![\w.])([a-z_]\w*(?:\.[a-z_]\w*)*)\.truncate\(u(?:8|16|32)\)")
SIZE_NAME = re.compile(r"^(?:size|align|\w+_size|\w+_align)$")
EAGER_OK_OR = re.compile(r"\.ok_or\([^;]*\.(?:bug|unimplemented|exhausted)\(")
UNIMPLEMENTED = re.compile(r'(?<!fn )\bunimplemented\(\s*(?!what\))(?:"([^"]*)")?')
GET_FALLBACK = re.compile(r"\.get\([^;]*\)\s*\?\?\s*&[A-Za-z_]")
BYTE_HELPER = re.compile(
    r"^\s*(?:pub\s+)?fn\s+(?:is_digit|is_alpha|is_alnum|is_space|is_hex|is_upper|is_lower|lower|upper|"
    r"hex_digit|hex_val)\(\w+:\s*u8\)"
)
ASCII_HOME = "ascii.charmi"
MESSAGE_OF_FMT = re.compile(r"\bmessage_of\(\s*[^,()]+(?:\(\))?,\s*fmt\(")
CHECKED_FALLBACK = re.compile(r"(?:\bchecked_\w+|\btry_from)\([^;]*\)\s*\?\?\s*-?\d")
ENUM_ARM = re.compile(r"^\s*\.[A-Z]\w*")
ARM_VARIANT = re.compile(r"(?:^|\|)\s*\.([A-Z]\w*)")
ENUM_DECL = re.compile(r"\bconst\s+\w+\s*=\s*(?:linear\s+)?enum\b[^{;]*\{")
WILDCARD_MAX = 4
MIN_ARMS = 2
WILDCARD_ARM = re.compile(r"^(\s*)_\s*=>")
WRAPPER = re.compile(r"^fn\s+(\w+)\s*\(([^)]*)\)[^{=]*\{\s*(?:return\s+)?(\w+)\(([^()]*)\)\s*\}\s*$")
FN_NAME = re.compile(r"^\s*(?:pub(?:\([a-z]+\))?\s+)?fn\s+(\w+)")
DOC_STOP = frozenset("the a an of for to in is on and or with by from its this that it as at".split())
SESSION_LOCAL_HASH = re.compile(
    r"\b(?:[a-z_]\w*\.)*(?:key|call_key|decl|decl_id|instance|instance_id|value|value_id|ty|type_id|macro|item)\.hash\("
)
API_TESTS = {"driver/build/build_test.charmi": "build.charmi", "driver/build/compile_test.charmi": "compile.charmi"}
TEST_NAME = re.compile(r'^test\s+"((?:[^"\\]|\\.)*)"')
TOP_FN = re.compile(r"^(?:pub(?:\([a-z]+\))?\s+)?fn\s+(\w+)")
PRIMITIVES = {"u8", "u16", "u32", "u64", "u128", "usize", "i8", "i16", "i32", "i64", "i128", "isize", "f32", "f64"}


def vacuous_tests(lines: list[str]) -> list[int]:
    """The line numbers of each `return Ok()` of a top-level `test` block itself: one inside a
    function literal the test passes along returns from that function, not from the test."""
    found: list[int] = []
    inside = False
    depth = 0
    closure: int | None = None
    entered = False
    for number, line in enumerate(lines, 1):
        if TEST_START.match(line):
            inside, depth, closure = True, 0, None
        elif inside and line == "}":
            inside = False
            continue
        if not inside:
            continue
        code = line.split("//", 1)[0]
        if closure is not None and depth > closure:
            entered = True
        elif closure is not None and entered:
            closure = None
        in_closure = closure is not None and entered
        if not in_closure and VACUOUS.search(code) and not FUNCTION_LITERAL.search(code):
            found.append(number)
        if closure is None and FUNCTION_LITERAL.search(code) and not TEST_START.match(line):
            closure, entered = depth, False
        depth += code.count("{") - code.count("}")
        if closure is not None and not entered and depth == closure and "{" in code:
            closure = None  # a function literal on one line
    return found


def typed_variant_names(lines: list[str]) -> list[int]:
    """The line number of each `match` of two or more arms, every one `.Name => "Name"`."""
    found: list[int] = []
    for start, line in enumerate(lines):
        if not MATCH_START.search(line):
            continue
        indent = len(line) - len(line.lstrip())
        arms = 0
        own_names = True
        for body in lines[start + 1 :]:
            if body.strip() == "}" and len(body) - len(body.lstrip()) == indent:
                break
            if not ARM.match(body):
                continue
            arms += 1
            named = NAME_ARM.match(body)
            if named is None or named.group(1) != named.group(2):
                own_names = False
                break
        if own_names and arms >= 2:
            found.append(start + 1)
    return found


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

def get_fallbacks(lines: list[str]) -> list[int]:
    """The line numbers of a `.get(..) ?? &VALUE` that turns a bad index into a made-up value."""
    return [number for number, line in enumerate(lines, 1) if GET_FALLBACK.search(line.split("//", 1)[0])]


def byte_helper_copies(lines: list[str]) -> list[int]:
    """The line numbers of a private one-byte ASCII helper that `std.ascii` already has."""
    return [number for number, line in enumerate(lines, 1) if BYTE_HELPER.match(line)]

def checked_fallbacks(lines: list[str]) -> list[int]:
    """The line numbers of a checked or fallible conversion whose failure is replaced by a value."""
    return [number for number, line in enumerate(lines, 1) if CHECKED_FALLBACK.search(line.split("//", 1)[0])]

def forwarding_wrappers(lines: list[str]) -> list[int]:
    """The line numbers of a private top-level one-line function that only calls another with its parameters."""
    found: list[int] = []
    for number, line in enumerate(lines, 1):
        hit = WRAPPER.match(line)
        if not hit or "comptime" in hit.group(2) or hit.group(1) == hit.group(3):
            continue
        params = [p.split(":")[0].strip() for p in hit.group(2).split(",") if p.strip()]
        args = [a.strip() for a in hit.group(4).split(",") if a.strip()]
        if params and params == args:
            found.append(number)
    return found


def restating_docs(lines: list[str]) -> list[int]:
    """The line numbers of a `fn` whose one-line `///` only repeats the words of its name."""
    found: list[int] = []
    for number, line in enumerate(lines, 1):
        hit = FN_NAME.match(line)
        if not hit or number < 2 or not lines[number - 2].strip().startswith("///"):
            continue
        if number > 2 and lines[number - 3].strip().startswith("///"):
            continue
        doc = lines[number - 2].strip()[3:].strip()
        if doc.startswith("`"):
            continue
        words = [w for w in re.findall(r"[a-z0-9]+", doc.replace("`", "").lower()) if w not in DOC_STOP]
        if words and set(words) <= set(hit.group(1).lower().split("_")):
            found.append(number)
    return found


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


def duplicate_imports(lines: list[str]) -> list[int]:
    """An `import` statement repeated verbatim in the same file."""
    seen: set[str] = set()
    hits: list[int] = []
    for i, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if not stripped.startswith("import "):
            continue
        if stripped in seen:
            hits.append(i)
        else:
            seen.add(stripped)
    return hits


def session_local_hashes(lines: list[str]) -> list[int]:
    """The line numbers of `.hash()` on a query `CallKey` or session-local ID."""
    return [number for number, line in enumerate(lines, 1) if SESSION_LOCAL_HASH.search(line.split("//", 1)[0])]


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
    "vacuous-test": vacuous_tests,
    "typed-variant-names": typed_variant_names,
    "size-truncate": size_truncates,
    "eager-ok-or": eager_ok_or,
    "unimplemented-stub": unimplemented_stubs,
    "get-fallback": get_fallbacks,
    "byte-helper-copy": byte_helper_copies,
    "checked-fallback": checked_fallbacks,
    "message-of-fmt": message_of_fmts,
    "enum-wildcard": enum_wildcards,
    "forwarding-wrapper": forwarding_wrappers,
    "restating-doc": restating_docs,
    "duplicate-import": duplicate_imports,
    "session-local-hash": session_local_hashes,
    "api-test-name": api_test_names,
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
                if name == ASCII_HOME and rule == "byte-helper-copy":
                    continue
                if rule == "api-test-name":
                    owner = API_TESTS.get(rel.replace(os.sep, "/"))
                    if owner is None:
                        continue
                    check = functools.partial(check, functions=top_level_functions(os.path.join(folder, owner)))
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

    def test_vacuous_test(self) -> None:
        text = [
            'test "a" {',
            "    let x = f() ?? return Ok()",
            "}",
            'test "b" {',
            '    let y = g() ?? return Err(testing.fail("no g"))',
            '    let z = h() ?? return testing.skip("no tool")',
            "}",
            'test "c" {',
            "    let same = each(fn |name| Stop!void {",
            "        if name == \"\" { return Ok() }",
            "        Ok()",
            "    })?",
            "    defer list.drain_into(fn (f) { f.deinit() })",
            "    let z = h() ?? return Ok()",
            "}",
            "fn k() !void {",
            "    return Ok()",
            "}",
        ]
        self.assertEqual(vacuous_tests(text), [2, 14])

    def test_typed_variant_names(self) -> None:
        text = [
            "    pub fn text(self: &K) []u8 {",
            "        match *self {",
            '            .Abs64 => "Abs64",',
            '            .Pc32 => "Pc32",',
            "        }",
            "    }",
            "    pub fn other(self: &K) []u8 {",
            "        match *self {",
            '            .Abs64 => "Abs64",',
            '            .Pc32 => "pc32",',
            "        }",
            "    }",
        ]
        self.assertEqual(typed_variant_names(text), [2])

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

    def test_get_fallback(self) -> None:
        text = [
            "    *(self.lhs.get(i) ?? &NONE)",
            "    let ty = *(inferred.get(seen) ?? &None)",
            "    let v = list.get(i) ?? return Err(ctx.bug(\"i\"))",
            "    let n = map.get(k) ?? 0",
            "    // x.get(i) ?? &NONE",
        ]
        self.assertEqual(get_fallbacks(text), [1, 2])

    def test_byte_helper_copy(self) -> None:
        text = [
            "fn is_digit(c: u8) bool { c >= b'0' and c <= b'9' }",
            "pub fn lower(b: u8) u8 {",
            "pub fn lower(comptime s: []u8) []u8 {",
            "fn is_hex(s: []u8) bool {",
            "fn lowercase(c: u8) u8 {",
        ]
        self.assertEqual(byte_helper_copies(text), [1, 2])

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

    def test_checked_fallback(self) -> None:
        text = [
            "    let q = a.checked_div(b) ?? 0",
            "    let n = i128.try_from(x) ?? 0",
            "    let m = u32.try_from(x) ?? return Err(ctx.bug(\"m\"))",
            "    let k = map.get(i) ?? 0",
            "    // a.checked_add(b) ?? 0",
        ]
        self.assertEqual(checked_fallbacks(text), [1, 2])
    def test_forwarding_wrapper(self) -> None:
        text = [
            "fn text(alloc: Allocator, built: Built) []u8 { message_of(alloc, built) }",
            "pub fn text(alloc: Allocator, built: Built) []u8 { message_of(alloc, built) }",
            "    fn check(self: &Self, p: Packet) bool { check_packet(self, p) }",
            "fn swapped(a: u8, b: u8) u8 { f(b, a) }",
            "fn same(a: u8) u8 { same(a) }",
            "fn cmt(comptime T: type, a: T) T { g(T, a) }",
            "fn pick(a: u8) u8 { Thing.make(a) }",
        ]
        self.assertEqual(forwarding_wrappers(text), [1])

    def test_restating_doc(self) -> None:
        text = [
            "/// The body.",
            "pub fn body(self: &View) ?Node {",
            "/// The type of `place`.",
            "fn place_type(p: PlaceId) TypeId {",
            "/// The body block after the signature.",
            "pub fn body(self: &View) ?Node {",
            "/// `jump to`.",
            "fn jump(to: Label) void {",
            "/// The type of `place`.",
            "/// None when the place is untyped.",
            "fn place_type(p: PlaceId) TypeId {",
        ]
        self.assertEqual(restating_docs(text), [2, 4])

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

    def test_duplicate_import(self) -> None:
        text = [
            "import std.mem",
            "import std.str",
            "import std.mem",
            "import std.mem as m",
        ]
        self.assertEqual(duplicate_imports(text), [3])

    def test_session_local_hash(self) -> None:
        text = [
            "    let h = key.hash()",
            "    let m = call_key.macro.hash()",
            "    let d = decl_id.hash()",
            "    let f = hasher.finish().hash()",
            "    // key.hash() in a comment",
        ]
        self.assertEqual(session_local_hashes(text), [1, 2, 3])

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
