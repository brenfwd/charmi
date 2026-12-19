"""Diagnostic codes are total, in every direction.

Table and enum (always held): the codes of `charmc2/data/codes.tsv`, the `Code` variants and the `Row`s of
`diag/codes.charmi` are the same list in the same order (the variant is the code's kebab name in Pascal case).

Explanations (always held): each `charmc2/explain/CODE.md` (README aside) is embedded by `diag/explain.charmi`, each
embedded file exists, each `match` arm maps a code to the file of that code, and the file's first line is
`# CODE: name` for it.

Coverage (`COVERAGE_CLEAN`): every code has a test that expects it (a `tests/reject` program whose name starts with
the code or whose `expect-error:` line names it, or a test module under charmc2/src that spells the variant) and an
emit site (the variant spelled in non-test code outside `diag/codes.charmi` and `diag/explain.charmi`).  The codes
that miss either are listed in `charmc2/src/lint/TODO.md` under "Waiting for the sema owner" (the emitters are the
checkers); `--list` prints them.

Run: `python3 charmc2/tests/diag_codes.py` (or `./x next lint`).
"""

from __future__ import annotations

import os
import re
import sys
import unittest

import srckit
from srckit import Files

# True once every code has a test and an emit site: the real-tree test then holds the coverage rules too.
COVERAGE_CLEAN = False

TABLE = os.path.join(srckit.PACKAGE, "data", "codes.tsv")
EXPLAIN_DIR = os.path.join(srckit.PACKAGE, "explain")
REJECT_DIR = os.path.join(srckit.ROOT, "tests", "reject")
CODES = "diag/codes.charmi"
EXPLAIN = "diag/explain.charmi"
CODE_TEXT = re.compile(r"^[A-Z]\d{4}$")
EMBED = re.compile(r'const (\w+): \[\]u8 = @embed_file\("\.\./\.\./explain/(\w+)\.md"\)')
ARM = re.compile(r"^\s*\.(\w+) => (\w+),", re.MULTILINE)
ROW_TEXT = re.compile(r'^\s*text: "([A-Z]\d{4})",', re.MULTILINE)
EXPECT_ERROR = re.compile(r"expect-error:\s*([A-Z]\d{4})")


def pascal(kebab: str) -> str:
    return "".join(word[:1].upper() + word[1:].lower() for word in kebab.split("-"))


def table_rows(text: str) -> list[tuple[str, str]]:
    """`(code, kebab name)` of each row of codes.tsv."""
    rows = [line.split("\t") for line in text.splitlines() if line and not line.startswith("#")]
    return [(row[0], row[1]) for row in rows]


def table_findings(table: str, files: Files) -> list[str]:
    rows = table_rows(table)
    codes = [code for code, _ in rows]
    found = [f"data/codes.tsv: `{code}` is not a code (a letter and four digits) or is repeated"
             for code in sorted(set(codes)) if not CODE_TEXT.match(code) or codes.count(code) > 1]
    variants = srckit.enum_variant_names(files[CODES], "Code")
    expected = [pascal(name) for _, name in rows]
    for variant in [v for v in expected if v not in variants]:
        found.append(f"{CODES}:1: the table has `{variant}`, the Code enum does not")
    for variant in [v for v in variants if v not in expected]:
        found.append(f"{CODES}:1: the Code enum has `{variant}`, the table does not")
    if not found and variants != expected:
        found.append(f"{CODES}:1: the Code variants are not in the table's order")
    if ROW_TEXT.findall(files[CODES]) != codes:
        found.append(f"{CODES}:1: the `Row` texts are not the table's codes in order")
    return found


def explain_findings(files: Files, table: str, explain_files: dict[str, str]) -> list[str]:
    names = dict(table_rows(table))
    embedded = dict(EMBED.findall(files[EXPLAIN]))  # constant -> code
    found = []
    for code in sorted(embedded.values()):
        if code not in explain_files:
            found.append(f"{EXPLAIN}:1: embeds explain/{code}.md, which does not exist")
        elif code not in names:
            found.append(f"{EXPLAIN}:1: embeds explain/{code}.md, but {code} is not a code of the table")
    for code in sorted(explain_files):
        if code not in embedded.values():
            found.append(f"explain/{code}.md:1: no constant of {EXPLAIN} embeds this file")
        elif code in names and not explain_files[code].startswith(f"# {code}: {names[code]}\n"):
            found.append(f"explain/{code}.md:1: the first line is not `# {code}: {names[code]}`")
    code_of_variant = {pascal(name): code for code, name in names.items()}
    for variant, constant in ARM.findall(files[EXPLAIN]):
        if constant in embedded and code_of_variant.get(variant) != embedded[constant]:
            found.append(f"{EXPLAIN}:1: `.{variant}` is mapped to explain/{embedded[constant]}.md, which is another code's")
    return found


def coverage_findings(table: str, files: Files, reject: dict[str, str]) -> list[str]:
    """The codes with no test that expects them or no emit site."""
    emitters = "\n".join(text for rel, text in files.items()
                         if not srckit.is_test_file(rel) and rel not in (CODES, EXPLAIN) and "/kit" not in rel
                         and not rel.endswith("suite.charmi"))
    tests = "\n".join(text for rel, text in files.items() if srckit.is_test_file(rel) or rel.endswith("suite.charmi"))
    expected = {code for text in reject.values() for code in EXPECT_ERROR.findall(text)}
    expected |= {name[:5].upper() for name in reject if CODE_TEXT.match(name[:5].upper())}
    found = []
    for code, name in table_rows(table):
        spelled = re.compile(rf"\.{pascal(name)}\b")
        if code not in expected and not spelled.search(tests):
            found.append(f"{code} {name}: no test expects it")
        if not spelled.search(emitters):
            found.append(f"{code} {name}: no emit site")
    return found


def real() -> tuple[str, Files, dict[str, str], dict[str, str]]:
    with open(TABLE, encoding="utf-8") as f:
        table = f.read()
    explain_files = {}
    for name in os.listdir(EXPLAIN_DIR):
        if CODE_TEXT.match(name[:5]) and name.endswith(".md"):
            with open(os.path.join(EXPLAIN_DIR, name), encoding="utf-8") as f:
                explain_files[name[:-3]] = f.read()
    reject = {}
    for name in os.listdir(REJECT_DIR):
        path = os.path.join(REJECT_DIR, name)
        if os.path.isfile(path) and name.endswith(".charmi"):
            with open(path, encoding="utf-8") as f:
                reject[name] = f.read()
    return table, srckit.load(), explain_files, reject


def main() -> int:
    table, files, explain_files, reject = real()
    found = table_findings(table, files) + explain_findings(files, table, explain_files)
    found += coverage_findings(table, files, reject)
    for line in found:
        print(line)
    print(f"diag codes: {len(found)} finding(s)" if found else "diag codes: ok")
    return 1 if found else 0


class RealTree(unittest.TestCase):
    def test_table_enum_and_explanations_agree(self) -> None:
        table, files, explain_files, _ = real()
        self.assertEqual(table_findings(table, files) + explain_findings(files, table, explain_files), [])

    @unittest.skipUnless(COVERAGE_CLEAN, "coverage waits on the checkers: see lint/TODO.md")
    def test_every_code_has_a_test_and_an_emit_site(self) -> None:
        table, files, _, reject = real()
        self.assertEqual(coverage_findings(table, files, reject), [])


class Detection(unittest.TestCase):
    TABLE = "# header\nS0001\tbad-token\tsyntax\terror\tx\nT0001\ttype-mismatch\ttypes\terror\ty\n"
    CODES = ('pub const Code = enum(u16) {\n    BadToken,\n    TypeMismatch,\n\n    pub fn f() void {}\n}\n'
             'const ROWS = [\n    Row {\n        text: "S0001",\n    },\n    Row {\n        text: "T0001",\n    },\n]\n')
    EXPLAIN = ('const A: []u8 = @embed_file("../../explain/T0001.md")\n'
               "pub fn explain(code: Code) []u8 {\n    match code {\n        .TypeMismatch => A,\n        _ => \"\",\n    }\n}\n")
    MD = {"T0001": "# T0001: type-mismatch\n\nbody\n"}

    def files(self) -> Files:
        return {CODES: self.CODES, EXPLAIN: self.EXPLAIN}

    def test_consistent_inputs_pass(self) -> None:
        self.assertEqual(table_findings(self.TABLE, self.files()), [])
        self.assertEqual(explain_findings(self.files(), self.TABLE, self.MD), [])

    def test_an_enum_variant_missing_from_the_table_is_found(self) -> None:
        files = {**self.files(), CODES: self.CODES.replace("TypeMismatch,", "TypeMismatch,\n    Extra,")}
        self.assertTrue(any("`Extra`" in f for f in table_findings(self.TABLE, files)))

    def test_a_code_missing_from_the_enum_and_rows_is_found(self) -> None:
        files = {**self.files(), CODES: self.CODES.replace("    BadToken,\n", "")}
        self.assertTrue(any("`BadToken`" in f for f in table_findings(self.TABLE, files)))

    def test_an_explanation_nobody_embeds_is_found(self) -> None:
        got = explain_findings(self.files(), self.TABLE, {**self.MD, "S0001": "# S0001: bad-token\n"})
        self.assertEqual(got, ["explain/S0001.md:1: no constant of diag/explain.charmi embeds this file"])

    def test_an_embed_of_a_missing_file_is_found(self) -> None:
        self.assertTrue(any("does not exist" in f for f in explain_findings(self.files(), self.TABLE, {})))

    def test_a_wrong_heading_and_a_crossed_arm_are_found(self) -> None:
        got = explain_findings(self.files(), self.TABLE, {"T0001": "# T0001: other\n"})
        self.assertTrue(any("first line" in f for f in got))
        crossed = {**self.files(), EXPLAIN: self.EXPLAIN.replace(".TypeMismatch", ".BadToken")}
        self.assertTrue(any("another code's" in f for f in explain_findings(crossed, self.TABLE, self.MD)))

    def test_coverage_wants_a_test_and_an_emit_site(self) -> None:
        files = {**self.files(), "sema/x.charmi": "fn f() { emit(.TypeMismatch) }\n"}
        got = coverage_findings(self.TABLE, files, {"t0001_mismatch.charmi": "// expect-error: T0001 at line 2\n"})
        self.assertEqual(got, ["S0001 bad-token: no test expects it", "S0001 bad-token: no emit site"])

    def test_a_test_module_or_an_expect_line_counts_as_a_test(self) -> None:
        files = {**self.files(), "a/x.charmi": "fn f() { emit(.BadToken) }\n", "a/x_test.charmi": "x(.TypeMismatch)\n"}
        got = coverage_findings(self.TABLE, files, {"p.charmi": "// expect-error: S0001\n"})
        self.assertEqual(got, ["T0001 type-mismatch: no emit site"])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--list":
        sys.exit(main())
    unittest.main()
