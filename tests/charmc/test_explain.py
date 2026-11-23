"""`charmi explain` and the explanations it prints (charmc/explain/CODE.md, format in charmc/explain/README.md).

* every explanation has the heading `# CODE: name` of a registered code and the parts Example, Fix and Spec, and its
  Spec names a section that exists;
* its Example is rejected by `charmi check` with that code and no other, and its Fix is accepted with no diagnostic,
  so the explanations cannot rot;
* a diagnostic whose code has an explanation ends with `= for more: charmi explain CODE`;
* the command: a code, its name and a pre-w23 code answer; an unknown one and no argument are refused.

    uv run python -m unittest tests.charmc.test_explain   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests.unit.test_codes import read_table  # noqa: E402

EXPLAIN_DIR = os.path.join(ROOT, "charmc", "explain")
TIMEOUT = 120.0
PARTS = ["Example", "Fix", "Spec"]
HEADING = re.compile(r"# ([A-Z]\d{4}): ([a-z0-9-]+)\n")
CODE_BLOCK = re.compile(r"```charmi\n(.*?)```", re.DOTALL)
REPORTED_CODE = re.compile(r"(?:error|warning)\[([A-Z]\d{4})\]")
LEGACY = os.path.join(ROOT, "charmc", "src", "legacy_codes.charmi")
# A sample with an explanation, and its name.
SAMPLE = ("T0001", "type-mismatch")


def explanations() -> dict[str, str]:
    """CODE -> text of every charmc/explain/CODE.md."""
    out = {}
    for name in sorted(os.listdir(EXPLAIN_DIR)):
        if name.endswith(".md") and name != "README.md":
            with open(os.path.join(EXPLAIN_DIR, name), encoding="utf-8") as f:
                out[name[: -len(".md")]] = f.read()
    return out


def old_code_of(code: str) -> str:
    """The pre-w23 code that became `code` (legacy_codes.charmi; written out, it would trip the old-code lint)."""
    with open(LEGACY, encoding="utf-8") as f:
        m = re.search(r'\("([A-Z]\d{3})", "' + code + r'"\)', f.read())
    assert m, f"no old code for {code}"
    return m.group(1)


def parts(text: str) -> dict[str, str]:
    """`## NAME` -> the text below it, in file order."""
    pieces = re.split(r"^## (.+)\n", text, flags=re.MULTILINE)
    return dict(zip(pieces[1::2], pieces[2::2]))


def one_block(case: unittest.TestCase, code: str, part: str, text: str) -> str:
    blocks = CODE_BLOCK.findall(text)
    case.assertEqual(len(blocks), 1, f"{code}.md: `## {part}` needs exactly one ```charmi block")
    return blocks[0]


class FormatTests(unittest.TestCase):
    """The shape of the files, without the compiler."""

    def test_there_are_samples(self) -> None:
        self.assertIn(SAMPLE[0], explanations())

    def test_heading_and_parts(self) -> None:
        _, names, _ = read_table()
        for code, text in explanations().items():
            with self.subTest(code=code):
                m = HEADING.match(text)
                self.assertIsNotNone(m, f"{code}.md must start with `# {code}: NAME`")
                self.assertEqual(m.group(1), code)
                self.assertEqual(m.group(2), names.get(code), f"{code}.md: the name is the registered one")
                self.assertEqual(list(parts(text)), PARTS, f"{code}.md: the parts are ## {', ## '.join(PARTS)}")

    def test_explained_list_is_the_files(self) -> None:
        with open(os.path.join(ROOT, "charmc", "src", "codes.charmi"), encoding="utf-8") as f:
            listed = f.read().partition("pub const EXPLAINED: [_][]u8 = [")[2].partition("]")[0]
        self.assertEqual(sorted(re.findall(r'"([A-Z]\d{4})"', listed)), sorted(explanations()),
                         "codes.EXPLAINED (the footer's list) names exactly the files of charmc/explain")

    def test_spec_section_exists(self) -> None:
        for code, text in explanations().items():
            with self.subTest(code=code):
                spec = parts(text)["Spec"].strip()
                path, _, section = spec.partition(", ")
                self.assertTrue(path.startswith("docs/spec/") and section, f"{code}.md: `PATH, SECTION`")
                with open(os.path.join(ROOT, path), encoding="utf-8") as f:
                    headings = [line for line in f if line.startswith("#")]
                self.assertTrue(any(section in h for h in headings), f"{code}.md: no heading `{section}` in {path}")


class CompilerTests(unittest.TestCase):
    """The examples, the footer and the command, with charmc."""

    def setUp(self) -> None:
        _compiler.skip_without_charmc(self)
        self.tmp = tempfile.mkdtemp(prefix="charmi-explain-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def charmc(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*_compiler.command(), *args], cwd=self.tmp, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=TIMEOUT)

    def check(self, name: str, source: str, *flags: str) -> subprocess.CompletedProcess:
        path = os.path.join(self.tmp, name + ".charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(source)
        return self.charmc("check", path, *flags)

    def test_examples_report_their_code_and_fixes_are_clean(self) -> None:
        for code, text in explanations().items():
            with self.subTest(code=code):
                p = parts(text)
                bad = self.check(f"{code}_example", one_block(self, code, "Example", p["Example"]),
                                 "--error-format", "short")
                out = bad.stdout + bad.stderr
                self.assertNotEqual(bad.returncode, 0, f"{code}.md: the example is accepted\n{out}")
                self.assertEqual(set(REPORTED_CODE.findall(out)), {code}, f"{code}.md: the example\n{out}")
                good = self.check(f"{code}_fix", one_block(self, code, "Fix", p["Fix"]), "--error-format", "short")
                out = good.stdout + good.stderr
                self.assertEqual(good.returncode, 0, f"{code}.md: the fix is rejected\n{out}")
                self.assertEqual(REPORTED_CODE.findall(out), [], f"{code}.md: the fix reports\n{out}")

    def test_footer_points_to_the_explanation(self) -> None:
        code = SAMPLE[0]
        example = one_block(self, code, "Example", parts(explanations()[code])["Example"])
        r = self.check("footer", example)
        self.assertIn(f"= for more: charmi explain {code}\n", r.stdout + r.stderr)

    def test_code_name_and_old_code_print_the_record(self) -> None:
        code, name = SAMPLE
        old = old_code_of(code)
        by_code = self.charmc("explain", code)
        self.assertEqual(by_code.returncode, 0, by_code.stderr)
        self.assertIn(f"{code} {name} (error, types)\n", by_code.stdout)
        self.assertIn("## Example", by_code.stdout)
        self.assertNotIn(f"# {code}:", by_code.stdout)
        by_name = self.charmc("explain", name)
        self.assertEqual((by_name.returncode, by_name.stdout), (0, by_code.stdout))
        by_old = self.charmc("explain", old)
        self.assertEqual(by_old.returncode, 0, by_old.stderr)
        self.assertIn(f"note: `{old}` is the pre-renumbering code of `{code}`", by_old.stdout)

    def test_code_without_explanation_prints_the_summary(self) -> None:
        r = self.charmc("explain", "I0101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.count("\n"), 2, r.stdout)

    def test_unknown_code_and_no_argument_are_refused(self) -> None:
        r = self.charmc("explain", "Z9999")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no diagnostic code or name `Z9999`", r.stderr)
        self.assertEqual(self.charmc("explain").returncode, 2)


if __name__ == "__main__":
    unittest.main()
