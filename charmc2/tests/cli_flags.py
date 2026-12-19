"""The command line's flags and the cache's entry kinds are documented, both ways.

Flags: the flags `cli/args.charmi` accepts (a string literal starting with `-` outside a `test` block, the part
before an `=`), the flags of the `HELP` text in `cli/run.charmi`, and the rows of `## Flags` in `cli/TODO.md`
(`- `--flag`: what it does`, several flags in a row's backticks allowed) are the same set.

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

ARGS = "cli/args.charmi"
RUN = "cli/run.charmi"
CLI_TODO = "cli/TODO.md"
CACHE = "driver/cache/cache.charmi"
CACHE_TODO = "driver/cache/TODO.md"
# Commands with a parser of their own outside `cli/`, read by `charmi pkg` and `charmi doc`.
COMMAND_ARGS = ["driver/pkg/args.charmi", "doc/args.charmi"]
FLAG_IN_TEXT = re.compile(r"(?<![\w-])(-{1,2}[A-Za-z][\w-]*)")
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


def parsed_flags(args_text: str) -> set[str]:
    """The flags the parser accepts, as the word before any `=`; the lone `--` that ends the options is not one."""
    found = set()
    for tok in outside_tests(ct.tokenize(args_text)):
        if tok.kind == ct.STRING and re.match(r'"-', tok.text):
            word = tok.text[1:-1].split("=")[0]
            if word not in ("--", "-"):
                found.add(word)
    return found


def parser_files(files: Files) -> list[str]:
    """`cli/args.charmi`, the sub-command parsers beside it (`cli/fmt.charmi`, ...) and the parsers of `charmi pkg` and
    `charmi doc` (`COMMAND_ARGS`), not the dispatch."""
    return [ARGS] + sorted(
        rel for rel in files
        if rel.startswith("cli/") and rel.endswith(".charmi") and "/" not in rel[4:]
        and rel not in (ARGS, RUN) and not srckit.is_test_file(rel)
    ) + [rel for rel in COMMAND_ARGS if rel in files]


def help_flags(run_text: str) -> set[str]:
    """The flags the string of `const HELP` mentions."""
    tokens = ct.tokenize(run_text)
    for i, tok in enumerate(tokens):
        if tok.text == "HELP" and tokens[i - 1].text == "const":
            text = next(t.text for t in tokens[i:] if t.kind == ct.STRING)
            return set(FLAG_IN_TEXT.findall(text))
    return set()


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
    """The flags of the `## Flags` rows: the backticked words before the row's colon."""
    found = set()
    for line in section(todo_text, "Flags"):
        if line.startswith("- "):
            found.update(w for w in BACKTICKED.findall(line.split(":")[0]) if w.startswith("-"))
    return found


def flag_findings(files: Files) -> list[str]:
    parsed = set()
    for rel in parser_files(files):
        parsed |= parsed_flags(files[rel])
    helped = help_flags(files[RUN])
    todo = todo_flags(files[CLI_TODO])
    found = []
    for flag in sorted(parsed - helped):
        found.append(f"{RUN}:1: the parser accepts `{flag}` but the HELP text does not mention it")
    for flag in sorted(helped - parsed):
        found.append(f"{ARGS}:1: the HELP text mentions `{flag}` but the parser does not accept it")
    for flag in sorted(parsed - todo):
        found.append(f"{CLI_TODO}:1: the parser accepts `{flag}` but no row of `## Flags` documents it")
    for flag in sorted(todo - parsed):
        found.append(f"{CLI_TODO}:1: `## Flags` documents `{flag}`, which the parser does not accept")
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
    ARGS = 'fn f(w: []u8) { match w { "--a" => {}, "--b=x" => {}, "--" => {}, "-o" => {} } }\n' \
           'test "t" { let x = "--only-test" }\n'
    RUN = 'const HELP: []u8 = "usage\\n  --a  one\\n  --b[=x]  two\\n  -o OUT\\n"\n'
    CLI_TODO = "## Flags\n\n- `--a`: one.\n- `--b`, `-o`: two.\n\n## Other\n"
    CACHE = "pub const Kind = enum(u8) {\n    Queries,\n    Code,\n\n    pub fn dir(self: Kind) []u8 { \"\" }\n}\n"
    CACHE_TODO = "## Rows left\n\n| Row | What |\n|---|---|\n| code | `Code` has no producer |\n"
    STAGE = "fn g(r: &Reuse) { r.say(.Queries, a, b) }\n"
    STAGE_KEY = "driver/build/s.charmi"

    def files(self) -> Files:
        return {ARGS: self.ARGS, RUN: self.RUN, CLI_TODO: self.CLI_TODO, CACHE: self.CACHE,
                CACHE_TODO: self.CACHE_TODO, self.STAGE_KEY: self.STAGE}

    def test_matching_sets_pass(self) -> None:
        self.assertEqual(findings(self.files()), [])

    def test_a_parsed_flag_missing_from_help_and_todo_is_found(self) -> None:
        files = self.files()
        files[ARGS] = self.ARGS.replace('"-o" => {}', '"-o" => {}, "--new" => {}')
        got = findings(files)
        self.assertEqual(len(got), 2)
        self.assertIn("`--new`", got[0])

    def test_a_documented_flag_the_parser_lacks_is_found(self) -> None:
        files = self.files()
        files[CLI_TODO] = self.CLI_TODO.replace("two.", "two.\n- `--gone`: x.")
        self.assertEqual(len(findings(files)), 1)

    def test_a_row_after_the_flags_section_is_not_a_flag(self) -> None:
        files = self.files()
        files[CLI_TODO] = self.CLI_TODO + "- `--gone`: x.\n"
        self.assertEqual(findings(files), [])

    def test_a_flag_only_in_the_help_text_is_found(self) -> None:
        files = self.files()
        files[RUN] = self.RUN.replace("-o OUT", "-o OUT  --ghost")
        got = findings(files)
        self.assertEqual(len(got), 1)
        self.assertIn("`--ghost`", got[0])

    def test_test_blocks_do_not_define_flags(self) -> None:
        self.assertNotIn("--only-test", parsed_flags(self.ARGS))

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
