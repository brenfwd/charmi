"""The command line's flags and the cache's entry kinds are documented, both ways.

Flags: the flags of the options model (every field of a `std.cli` struct annotated `@cli.arg(..)` outside a `test`
block that is not `positional`, `flatten` or `subcommand`: `--` and its `long` name, else its name with `_` as `-`, and
`-X` for its `short = 'X'`, plus the built-in `--help` and `-h`) and the rows of `## Flags` in `cli/TODO.md`
(`- `--flag`: what it does`, several flags in a row's backticks allowed) are the same set.  `--help` is generated
from the same structs, so it cannot drift from them.

Cache: every `Kind` of `driver/cache/cache.charmi` is covered by `--explain-cache` and `--verify-cache`: the
stages reach the cache through `Reuse.entry(.Kind, ..)` and `Reuse.say(.Kind, ..)`, which count, explain and verify
each entry.  A kind that no stage calls has a row of `## Rows left` in `driver/cache/TODO.md` that names it
in backticks and says it has no producer; a "no producer" row naming a kind that a stage calls is stale.

Run: `python3 charmc2/tests/cli_flags.py` (or `./x next lint`).
"""

from __future__ import annotations

import re
import sys
import unittest

import srckit
from srckit import Files, ct

OPTIONS = "cli/options.charmi"
CLI_TODO = "cli/TODO.md"
CACHE = "driver/cache/cache.charmi"
CACHE_TODO = "driver/cache/TODO.md"
# `std.cli` answers these on every command.
BUILT_IN = {"--help", "-h"}
# The parts of `@cli.arg` that make a field something other than an option.
NOT_AN_OPTION = {"positional", "flatten", "subcommand"}
BACKTICKED = re.compile(r"`([^`]+)`")
REUSE_CALL = re.compile(r"\b(?:entry|say)\(\s*\.(\w+)")
NO_PRODUCER = "no producer"


def outside_tests(tokens: list[ct.Token]) -> list[ct.Token]:
    """The tokens that are not inside a `test` block."""
    kept: list[ct.Token] = []
    i = 0
    while i < len(tokens):
        if tokens[i].text == "test" and i + 1 < len(tokens) and tokens[i + 1].kind == ct.STRING:
            while tokens[i].text != "{":
                i += 1
            i = srckit.closing(tokens, i) + 1
        else:
            kept.append(tokens[i])
            i += 1
    return kept


def annotation_parts(tokens: list[ct.Token]) -> dict[str, str]:
    """The parts of one `@cli.arg(..)`'s argument tokens: `name -> value` for `name = value`, `name -> "true"` for a
    bare name; the unnamed help text is left out."""
    parts: dict[str, str] = {}
    depth = 0
    start = 0
    for i, tok in enumerate(tokens + [ct.Token("punct", ",", 0)]):
        if tok.text in "([{":
            depth += 1
        elif tok.text in ")]}":
            depth -= 1
        elif tok.text == "," and depth == 0:
            part = tokens[start:i]
            start = i + 1
            if len(part) == 1 and part[0].kind == "ident":
                parts[part[0].text] = "true"
            elif len(part) >= 3 and part[1].text == "=":
                parts[part[0].text] = part[2].text.strip("\"'")
    return parts


def option_flags(text: str) -> set[str]:
    """The flags the `@cli.arg` fields of a source text declare (see the module's doc)."""
    tokens = outside_tests(ct.tokenize(text))
    found: set[str] = set()
    for i, tok in enumerate(tokens):
        if tok.text != "@cli" or tokens[i + 1].text != "." or tokens[i + 2].text != "arg":
            continue
        close = srckit.closing(tokens, i + 3)
        field = tokens[close + 1:close + 4]
        if len(field) < 3 or field[0].text != "pub" or field[2].text != ":":
            continue  # the annotation of a struct: its description
        parts = annotation_parts(tokens[i + 4:close])
        if NOT_AN_OPTION & {name for name, value in parts.items() if value == "true"}:
            continue
        found.add("--" + parts.get("long", field[1].text.replace("_", "-")))
        if "short" in parts:
            found.add("-" + parts["short"])
    return found


def model_flags(files: Files) -> set[str]:
    """Every flag of the options model: `cli/options.charmi` and the command structs beside the code they run."""
    found = set(BUILT_IN)
    for rel, text in files.items():
        if rel.endswith(".charmi") and not srckit.is_test_file(rel) and "@cli.arg" in text:
            found |= option_flags(text)
    return found


def section(text: str, heading: str) -> list[str]:
    """The lines of the `## ` section of a markdown file whose title starts with `heading`."""
    out: list[str] = []
    inside = False
    for line in text.split("\n"):
        if line.startswith("## "):
            inside = line[3:].startswith(heading)
        elif inside:
            out.append(line)
    return out


def todo_flags(todo_text: str) -> set[str]:
    """The flags of the `## Flags` rows: the backticked words before the row's colon, without a `=VALUE`."""
    found = set()
    for line in section(todo_text, "Flags"):
        if line.startswith("- "):
            found.update(w.split("=")[0] for w in BACKTICKED.findall(line.split(":")[0]) if w.startswith("-"))
    return found


def flag_findings(files: Files) -> list[str]:
    declared = model_flags(files)
    todo = todo_flags(files[CLI_TODO])
    found = []
    for flag in sorted(declared - todo):
        found.append(f"{CLI_TODO}:1: the options model declares `{flag}` but no row of `## Flags` documents it")
    for flag in sorted(todo - declared):
        found.append(f"{CLI_TODO}:1: `## Flags` documents `{flag}`, which no options struct declares")
    return found


def cache_findings(files: Files) -> list[str]:
    called = set()
    for rel, text in files.items():
        if rel.endswith(".charmi") and rel.startswith("driver/") and not srckit.is_test_file(rel):
            called.update(REUSE_CALL.findall(text))
    rows = [line for line in section(files[CACHE_TODO], "Rows left") if line.startswith("|")]
    found = []
    for kind in srckit.enum_variant_names(files[CACHE], "Kind"):
        named = [row for row in rows if f"`{kind}`" in row and NO_PRODUCER in row]
        if kind not in called and not named:
            found.append(
                f"{CACHE}:1: kind `{kind}` is reached by no `entry(.{kind}, ..)` or `say(.{kind}, ..)`, and no row "
                f"of `## Rows left` in the cache TODO says it has no producer"
            )
        if kind in called and named:
            found.append(f"{CACHE_TODO}:1: a row says kind `{kind}` has no producer, but a stage calls it")
    return found


def findings(files: Files) -> list[str]:
    return flag_findings(files) + cache_findings(files)


def real_files() -> Files:
    files = srckit.load()
    for rel in (CLI_TODO, CACHE_TODO):
        with open(f"{srckit.SRC}/{rel}", encoding="utf-8") as f:
            files[rel] = f.read()
    return files


def main() -> int:
    found = findings(real_files())
    for line in found:
        print(line)
    print(f"cli flags: {len(found)} finding(s)" if found else "cli flags: ok")
    return 1 if found else 0


class RealTree(unittest.TestCase):
    def test_flags_and_cache_kinds_are_documented(self) -> None:
        self.assertEqual(findings(real_files()), [])


class Detection(unittest.TestCase):
    OPTIONS = (
        '@cli.arg("Tool")\npub const Tool = struct {\n'
        '    @cli.arg("A", short = \'a\') pub all_of: bool,\n'
        '    @cli.arg("B", long = "bee", value_name = "N") pub b: ?u8,\n'
        '    @cli.arg(flatten) pub group: Group,\n'
        '    @cli.arg("File", positional) pub file: []u8,\n'
        '}\n'
        'test "t" { @cli.arg("x") pub only_test: bool }\n'
    )
    CLI_TODO = "## Flags\n\n- `--all-of`, `-a`: one.\n- `--bee=N`: two.\n- `--help`, `-h`: help.\n\n## Other\n"
    CACHE = "pub const Kind = enum(u8) {\n    Queries,\n    Code,\n\n    pub fn dir(self: Kind) []u8 { \"\" }\n}\n"
    CACHE_TODO = "## Rows left\n\n| Row | What |\n|---|---|\n| code | `Code` has no producer |\n"
    STAGE = "fn g(r: &Reuse) { r.say(.Queries, a, b) }\n"
    STAGE_KEY = "driver/build/s.charmi"

    def files(self) -> Files:
        return {OPTIONS: self.OPTIONS, CLI_TODO: self.CLI_TODO, CACHE: self.CACHE,
                CACHE_TODO: self.CACHE_TODO, self.STAGE_KEY: self.STAGE}

    def test_matching_sets_pass(self) -> None:
        self.assertEqual(findings(self.files()), [])

    def test_names_long_and_short_forms_are_read(self) -> None:
        self.assertEqual(option_flags(self.OPTIONS), {"--all-of", "-a", "--bee"})

    def test_a_declared_flag_missing_from_the_todo_is_found(self) -> None:
        files = self.files()
        files[OPTIONS] = self.OPTIONS.replace("pub b: ?u8,", "pub b: ?u8,\n    @cli.arg(\"N\") pub new_one: bool,")
        got = findings(files)
        self.assertEqual(len(got), 1)
        self.assertIn("`--new-one`", got[0])

    def test_a_documented_flag_no_struct_declares_is_found(self) -> None:
        files = self.files()
        files[CLI_TODO] = self.CLI_TODO.replace("two.", "two.\n- `--gone`: x.")
        self.assertEqual(len(findings(files)), 1)

    def test_a_row_after_the_flags_section_is_not_a_flag(self) -> None:
        files = self.files()
        files[CLI_TODO] = self.CLI_TODO + "- `--gone`: x.\n"
        self.assertEqual(findings(files), [])

    def test_test_blocks_do_not_define_flags(self) -> None:
        self.assertNotIn("--only-test", option_flags(self.OPTIONS))

    def test_a_kind_no_stage_reaches_and_no_row_names_is_found(self) -> None:
        files = self.files()
        files[CACHE_TODO] = "## Rows left\n\n| Row | What |\n"
        got = findings(files)
        self.assertEqual(len(got), 1)
        self.assertIn("`Code`", got[0])

    def test_a_stale_no_producer_row_is_found(self) -> None:
        files = self.files()
        files[self.STAGE_KEY] = self.STAGE + "fn h(r: &Reuse) { r.entry(.Code, a, b) }\n"
        got = findings(files)
        self.assertEqual(len(got), 1)
        self.assertIn("a stage calls it", got[0])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--list":
        sys.exit(main())
    unittest.main()
