"""Every diagnostic code charmc emits tells the user what to write instead: each
code in charmc/src/codes.charmi has, at some call site, a `help` or a `note`
(`error_help`, `set_help`, `add_note`, a `Some(help)` argument, ...).  Internal
codes (an ICE, a bookkeeping marker) are allowlisted with a reason.

The scan is textual, without the compiler: an occurrence of a code literal
(`"T001"`) is helped when the call it starts, or the lines after it up to the
next code literal, attach a help or a note.  A user-facing error site with no
help can be listed with

    uv run python tests/unit/test_diag_help_coverage.py charmc/src/FILE.charmi ...
"""

from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.path.join(ROOT, "charmc", "src")
CODES = os.path.join(SRC, "codes.charmi")

CODE = re.compile(r'"([A-Z]\d{3})"')
# A help or a note attached in the call or the statements after it.
HELP = re.compile(
    r"set_help|add_note|error_help|err_help|_help\b|\bhelps?\b|Some\(h\w*\)|\bnotes?\b|\bhint",
    re.IGNORECASE,
)
# The lines read after an occurrence, unless another code literal comes first.
WINDOW = 8
# An occurrence that creates a diagnostic: an error / warning call on its line or the two before.
CALL = re.compile(r"\b(error|err|warning|warn|fail|report|diag)\w*\(", re.IGNORECASE)

# Codes whose diagnostics need no help line, with the reason.
ALLOWED = {
    "I002": "internal compiler error: the user reports it, there is nothing to write instead",
    "W004": "a feature notice whose message is the whole story (`--explain` covers it)",
    "D010": "a `charmi audit` violation line, not a diagnostic: the line names the `[audit] allow_unsafe` setting to edit",
    "D011": "a `charmi audit` violation line, not a diagnostic: the line names the missing `// SAFETY:` comment to add",
}


# Codes whose help is attached away from the code literal (a helper that takes the code as a value and sets the help
# from a table, a renderer), with where: the scan cannot follow the call.
HELPED_ELSEWHERE: dict[str, str] = {
    "N013": "resolve.charmi: both sites end in `ds.set_help(id, help)` (more than 8 lines below the warning)",
    "T041": "sema/vecops.charmi: the help is the `hp` argument of `casts.err`",
    "T042": "sema/vecops.charmi: the help is the `hp` argument of `casts.err`",
    "T043": "sema/vecops.charmi:vector_not_iterable: the help is the `hp` argument of `casts.err`",
    "T049": "sema/ffi.charmi:check_ffi_type: `Some(prob.help)` goes to `error_full`",
    "L002": "linearity.charmi: `x.help` (part_assign_help or the use-before-that-point text) is passed to `error`",
    "L003": "linearity.charmi: `x.help = Some(help)` before `error`",
    "L004": "linearity.charmi: `x.help = Some(help)` before `error`",
    "B001": "borrow_fn/threads.charmi:report_conflict: the code is a variable; `help` is set there",
    "B002": "borrow_fn/threads.charmi:report_conflict: the code is a variable; `help` is set there",
    "D030": "fmt/lint.charmi: the rule's `help` is set with `ds.set_help(id, h)` after `open_error(FORBID_CODE, ..)`",
    "W009": "fmt/lint.charmi: the rule's `help` is set with `ds.set_help(id, h)` after `open_warning(LINT_CODE, ..)`",
    "W011": "linearity.charmi:warn_dead_defers: `ds.set_help(id, ..)` ten lines below `open_warning`",
}


def codes() -> list[str]:
    with open(CODES, encoding="utf-8") as f:
        head = f.read().partition("pub const WARNING_CODES")[0]
    return re.findall(r'^\s*\("([A-Z]\d{3})",', head, re.MULTILINE)


def sources() -> list[str]:
    out = []
    for d, _, files in os.walk(SRC):
        out += [os.path.join(d, f) for f in files if f.endswith(".charmi") and f != "codes.charmi"]
    return sorted(out)


def occurrences(path: str):
    """(code, line number, helped, is a diagnostic call) for each code literal in `path`."""
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    for i, line in enumerate(lines):
        if line.lstrip().startswith("//"):
            continue
        for m in CODE.finditer(line):
            window = [line[m.end():]]
            for j in range(i + 1, min(i + 1 + WINDOW, len(lines))):
                if CODE.search(lines[j]):
                    break
                window.append(lines[j])
            before = "\n".join(lines[max(0, i - 2):i] + [line[: m.start()]])
            yield m.group(1), i + 1, bool(HELP.search("\n".join(window))), bool(CALL.search(before))


def helped_codes() -> set[str]:
    return {code for p in sources() for code, _, helped, _ in occurrences(p) if helped}


class DiagnosticHelpCoverage(unittest.TestCase):
    def test_every_code_has_a_help_or_note(self) -> None:
        helped = helped_codes()
        missing = [c for c in codes() if c not in helped and c not in ALLOWED and c not in HELPED_ELSEWHERE]
        self.assertEqual(
            missing,
            [],
            "these codes have no call site with a help or note: give the error a help saying what to write "
            "instead (`ds.error_help(code, msg, Some(sp), label, help)`), or allowlist an internal code in "
            "ALLOWED with the reason",
        )

    def test_allowlist_is_current(self) -> None:
        known = set(codes())
        helped = helped_codes()
        listed = list(ALLOWED) + list(HELPED_ELSEWHERE)
        stale = sorted(c for c in listed if c not in known or c in helped)
        self.assertEqual(stale, [], "ALLOWED or HELPED_ELSEWHERE names a code that is unregistered or already has a help")

    def test_scan_sees_helps(self) -> None:
        # The scan itself: a help attached after the call counts, a bare error does not.
        self.assertTrue(HELP.search('ds.error_help("T001", m, Some(sp), "here", "write `x`")'))
        self.assertTrue(HELP.search("ds.set_help(id, h)"))
        self.assertFalse(HELP.search('ds.error("T001", m, Some(sp), diagnostics.EMPTY)?'))


def main(paths: list[str]) -> int:
    for path in paths:
        for code, line, helped, call in occurrences(path):
            if call and not helped:
                print(f"{os.path.relpath(path, ROOT)}:{line}: {code} has no help")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(main(sys.argv[1:]))
    unittest.main()
