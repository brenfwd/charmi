"""Test-only modules are named so: a module that exists for tests has a `_test` name.

The language marks test code by name (docs/spec/07, 7.6 "Visibility"): `test`, `bench` and `fuzz` blocks,
`pub(test)` declarations, `*_test.charmi` files and modules under a package's `tests/` directory are test
contexts, and the exported items of a `*_test.charmi` module are `pub(test)`: production code that uses one is
N0103.  A test helper module without the suffix hides what it is from the reader and lets production code start
to depend on it.

A module of charmc2/src (not the binary's root, not under `fixtures/`, not already named so) is test-only when
- one of its `pub` functions uses `std.testing`, `std.bench` or `std.fuzz` outside a test context: it exports
  test machinery (assertions, benchmark or fuzz drivers), which production code never calls; or
- nothing imports it, it exports nothing, and it has a `test`, `bench` or `fuzz` block: its code runs only there.
Each finding is a module to rename to `NAME_test.charmi` (or, when its other items must stay usable outside
tests, whose machinery becomes `pub(test)`); the compiler's N0103 then names every production use of it, which
moves into a test context too: a helper that only tests call is a `pub(test) fn`.

"Imported only by test code" is not the rule: while the driver does not yet reach every part of the compiler,
finished production modules (the package resolver, the back ends) are reached only from tests, and the rule must
not flag them.  Both conditions above hold of test code whatever the driver reaches.

Run: `python3 charmc2/tests/testonly.py` (or `./x next lint`).
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from dataclasses import dataclass, field

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
# The binary's root module (charmc2/charmi.toml `[[bin]] main`): nothing imports it.
ROOTS = ("main",)
# Directories that hold compiler inputs, not modules of the package.
NOT_MODULES = ("fixtures",)
# The std modules only test code uses.
TEST_LIBRARIES = ("std.testing", "std.bench", "std.fuzz")

# A string (plain, hex or one multiline raw line), a character or byte literal, or a line comment.
NOT_CODE = re.compile(r'x?"(?:[^"\\\n]|\\.)*"|\\\\[^\n]*|b?\'(?:[^\'\\\n]|\\[^\'\n]*)\'|//[^\n]*')
IMPORT = re.compile(r"^[ \t]*import[ \t]+([\w.]+(?:\.\*)?)(?:[ \t]+as[ \t]+(\w+))?[ \t]*$", re.MULTILINE)
# A test, bench or fuzz block's head, found in the text before literals are blanked (its name is a string).
TEST_BLOCK = re.compile(r'^[ \t]*(?:test|bench|fuzz)[ \t]+"', re.MULTILINE)
PUB_TEST = re.compile(r"\bpub\(test\)[ \t]+(?:mut[ \t]+)?(\w+)")
# The declarations whose body runs to a matching `}` (any other `pub(test)` item ends with its line).
BRACED = ("fn", "struct", "enum", "union", "interface")
PUB_FN = re.compile(r"\bpub[ \t]+fn\b")
IDENT = re.compile(r"(?<![\w.])[A-Za-z_]\w*")
EXPORTED = re.compile(r"\bpub[ \t]+(?:fn|const|struct|enum|union|interface|type|var|linear[ \t]+struct)[ \t]+(\w+)")


def blank(match: re.Match[str]) -> str:
    """The text of a literal or comment with everything but its newlines replaced, so offsets stay put."""
    return re.sub(r"[^\n]", " ", match.group(0))


def code_of(text: str) -> str:
    return NOT_CODE.sub(blank, text)


def closing_brace(code: str, open_at: int) -> int:
    """The offset just after the `}` that matches the `{` at `open_at` (the end of the text when it is missing)."""
    depth = 0
    for i in range(open_at, len(code)):
        if code[i] == "{":
            depth += 1
        elif code[i] == "}":
            depth -= 1
            if depth == 0:
                return i + 1
    return len(code)


def body_open(code: str, after: int) -> int:
    """The offset of the `{` that opens the body of the function whose head starts at `after`: the first one
    outside its parameter list's parentheses."""
    depth = 0
    for i in range(after, len(code)):
        if code[i] in "([":
            depth += 1
        elif code[i] in ")]":
            depth -= 1
        elif code[i] == "{" and depth == 0:
            return i
    return len(code)


def test_spans(text: str, code: str) -> list[tuple[int, int]]:
    """The (start, end) offsets of the test contexts inside a module: its test blocks and `pub(test)` items.

    `code` is `text` with its literals and comments blanked; a block's body is the first `{` after its name
    (a block may take parameters first, over several lines)."""
    spans = [(m.start(), closing_brace(code, code.find("{", m.end()))) for m in TEST_BLOCK.finditer(text)]
    for m in PUB_TEST.finditer(code):
        brace = code.find("{", m.end())
        line_end = code.find("\n", m.end())
        line_end = len(code) if line_end < 0 else line_end
        if m.group(1) in BRACED and 0 <= brace:
            spans.append((m.start(), closing_brace(code, brace)))
        else:
            spans.append((m.start(), line_end))
    return spans


@dataclass
class Module:
    name: str  # dotted, relative to the source root
    rel: str  # path relative to the source root
    code: str  # the text with literals and comments blanked
    imports: list[tuple[str, str | None]] = field(default_factory=list)  # (path, alias)
    spans: list[tuple[int, int]] = field(default_factory=list)

    @property
    def named_test(self) -> bool:
        return self.name.rsplit(".", 1)[-1].endswith("_test") or "tests" in self.name.split(".")[:-1]

    def exported(self) -> set[str]:
        return {m.group(1) for m in EXPORTED.finditer(self.code) if not self.in_test(m.start())}

    def in_test(self, offset: int) -> bool:
        return any(start <= offset < end for start, end in self.spans)

    def test_library_names(self) -> set[str]:
        """The names this module's imports of the test libraries bind."""
        names = set()
        for path, alias in self.imports:
            if any(path == lib or path.startswith(lib + ".") for lib in TEST_LIBRARIES):
                names.add(alias or path.rsplit(".", 1)[-1])
        return names

    def exports_test_machinery(self) -> bool:
        """Does a `pub fn` outside the test contexts use a test library in its signature or body?"""
        names = self.test_library_names()
        if not names:
            return False
        for m in PUB_FN.finditer(self.code):
            if self.in_test(m.start()):
                continue
            body = body_open(self.code, m.end())
            end = closing_brace(self.code, body)
            if any(i.group(0) in names for i in IDENT.finditer(self.code, m.end(), end)):
                return True
        return False


def load(root: str) -> dict[str, Module]:
    modules: dict[str, Module] = {}
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in NOT_MODULES)
        for name in sorted(files):
            if not name.endswith(".charmi"):
                continue
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            with open(path, encoding="utf-8") as f:
                text = f.read()
            code = code_of(text)
            module = Module(rel[: -len(".charmi")].replace("/", "."), rel, code)
            module.imports = [(m.group(1), m.group(2)) for m in IMPORT.finditer(code)]
            module.spans = test_spans(text, code)
            modules[module.name] = module
    return modules


def imported_modules(modules: dict[str, Module]) -> set[str]:
    """The modules some import names: the module itself, one of its items, or (with `*`) its package."""
    found: set[str] = set()
    for importer in modules.values():
        for path, _ in importer.imports:
            target = path[:-2] if path.endswith(".*") else path
            if target in modules:
                found.add(target)
            elif target.rpartition(".")[0] in modules:
                found.add(target.rpartition(".")[0])
            else:
                found |= {n for n in modules if n.rpartition(".")[0] == target}
    return found


def findings(root: str, roots: tuple[str, ...] = ROOTS) -> list[str]:
    """`PATH: why` for every module that exists for tests but is not named so, in path order."""
    modules = load(root)
    imported = imported_modules(modules)
    found = []
    for m in modules.values():
        if m.named_test or m.name in roots:
            continue
        if m.exports_test_machinery():
            found.append(f"{m.rel}: a `pub fn` uses a test library: rename it to NAME_test.charmi")
        elif m.name not in imported and m.spans and not m.exported():
            found.append(f"{m.rel}: holds only tests: rename it to NAME_test.charmi")
    return sorted(found)


class RealTree(unittest.TestCase):
    def test_every_test_only_module_is_named_so(self) -> None:
        self.assertEqual(findings(SRC), [])


class Detection(unittest.TestCase):
    """The rule finds planted test-only modules and passes production ones."""

    def check(self, files: dict[str, str]) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="testonly-") as root:
            for rel, text in files.items():
                path = os.path.join(root, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            return [f.split(":")[0] for f in findings(root)]

    MAIN = {"main.charmi": "fn main() void {}\n"}

    def test_a_kit_exporting_assertions_is_found(self) -> None:
        kit = "import std.testing\npub fn expect_two(n: i32) !void {\n    testing.expect_eq(2, n)?\n}\n"
        self.assertEqual(self.check({**self.MAIN, "a/kit.charmi": kit}), ["a/kit.charmi"])

    def test_an_item_import_of_a_test_library_counts(self) -> None:
        kit = "import std.bench.Bencher\npub fn drive(b: &mut Bencher) void {\n    b.run()\n}\n"
        self.assertEqual(self.check({**self.MAIN, "a/kit.charmi": kit}), ["a/kit.charmi"])

    def test_private_helpers_and_test_blocks_may_use_test_libraries(self) -> None:
        prod = (
            "import std.testing\n"
            "pub fn run() void {}\n"
            "fn expect_run() !void {\n    testing.expect_eq(1, 1)?\n}\n"
            'test "t" (\n    alloc: Allocator,\n) {\n    testing.expect_eq(1, 1)?\n}\n'
        )
        self.assertEqual(self.check({**self.MAIN, "a/prod.charmi": prod}), [])

    def test_the_name_in_a_comment_or_string_is_not_a_use(self) -> None:
        prod = 'import std.testing\npub fn run() void {\n    // testing.fail\n    let s = "testing"\n}\n'
        self.assertEqual(self.check({**self.MAIN, "a/prod.charmi": prod}), [])

    def test_an_unimported_module_of_only_tests_is_found(self) -> None:
        files = {**self.MAIN, "a/suite.charmi": 'fn f() void {}\nbench "b" {\n    f()\n}\n'}
        self.assertEqual(self.check(files), ["a/suite.charmi"])

    def test_an_unimported_module_with_exports_is_production(self) -> None:
        files = {**self.MAIN, "a/top.charmi": 'pub fn run() void {}\ntest "t" {\n    run()\n}\n'}
        self.assertEqual(self.check(files), [])

    def test_an_imported_module_of_only_tests_is_imported(self) -> None:
        files = {
            "main.charmi": "import a.part.*\nfn main() void {}\n",
            "a/part.charmi": 'test "t" {}\n',
        }
        self.assertEqual(self.check(files), [])

    def test_named_modules_roots_and_fixtures_pass(self) -> None:
        kit = "import std.testing\npub fn expect_two(n: i32) !void {\n    testing.expect_eq(2, n)?\n}\n"
        files = {
            "main.charmi": 'test "t" {}\n',
            "a/kit_test.charmi": kit,
            "a/fixtures/x.charmi": 'test "t" {}\n',
        }
        self.assertEqual(self.check(files), [])


if __name__ == "__main__":
    unittest.main()
