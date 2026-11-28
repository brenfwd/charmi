"""Every diagnostic code charmc emits tells the user what to write instead: each
code in charmc/src/codes.charmi has, at some call site, a `help` or a `note`
(`error_help`, `set_help`, `add_note`, a `Some(help)` argument, ...).  Internal
codes (an ICE, a bookkeeping marker) are allowlisted with a reason.

The scan is textual, without the compiler: an occurrence of a code literal
(`"T0001"`) is helped when the call it starts, or the lines after it up to the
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

CODE = re.compile(r'"([A-Z]\d{4})"')
# A help or a note attached in the call or the statements after it.
HELP = re.compile(
    r"set_help|add_note|error_help|err_help|_help\b|\bhelps?\b|Some\(h\w*\??\)|,\s*hp\)|\bnotes?\b|\bhint",
    re.IGNORECASE,
)
# The lines read after an occurrence, unless another code literal comes first.
WINDOW = 8
# An occurrence that creates a diagnostic: an error / warning call on its line or the two before.
CALL = re.compile(r"\b(error|err|warning|warn|fail|report|diag)\w*\(", re.IGNORECASE)

# Codes whose diagnostics need no help line, with the reason.
ALLOWED = {
    "K0107": "a feature notice whose message is the whole story (`--explain` covers it)",
    "F0002": "a `charmi audit` violation line, not a diagnostic: the line names the `[audit] allow_unsafe` setting to edit",
    "F0003": "a `charmi audit` violation line, not a diagnostic: the line names the missing `// SAFETY:` comment to add",
}


# Codes whose help is attached away from the code literal (a helper that takes the code as a value and sets the help
# from a table, a renderer), with where: the scan cannot follow the call.
HELPED_ELSEWHERE: dict[str, str] = {
    "F0102": "sema/ffi.charmi:check_ffi_type: `Some(prob.help)` goes to `error_full`",
    "B0001": "checkers/borrow_fn/conflict_reports.charmi:report_conflict: the code is a variable; `help` is set there",
    "B0002": "checkers/borrow_fn/conflict_reports.charmi:report_conflict: the code is a variable; `help` is set there",
    "L0104": "checkers/borrow_fn/conflict_reports.charmi:conflict_fix_help: the code is a variable; the consumed-linear `help` is set there",
    "X0101": "fmt/lint.charmi: the rule's `help` is set with `ds.set_help(id, h)` after `open_error(FORBID_CODE, ..)`",
    "X0102": "fmt/lint.charmi: the rule's `help` is set with `ds.set_help(id, h)` after `open_warning(LINT_CODE, ..)`",
    "L0204": "linearity.charmi:warn_dead_defers: `ds.set_help(id, ..)` ten lines below `open_warning`",
}


def codes() -> list[str]:
    with open(CODES, encoding="utf-8") as f:
        head = f.read().partition("pub const CODE_NAMES")[0]
    return re.findall(r'^\s*\("([A-Z]\d{4})",', head, re.MULTILINE)


def sources() -> list[str]:
    out = []
    for d, _, files in os.walk(SRC):
        out += [os.path.join(d, f) for f in files if f.endswith(".charmi") and f not in ("codes.charmi", "legacy_codes.charmi")]
    return sorted(out)


FN_DEF = re.compile(r"\bfn (\w+)\(([^)]*)\)")
HELP_PARAM = re.compile(r"\b(help|hint|note)\w*:\s*[^?\s]")  # a required help, not an optional one

def open_callee(text: str) -> str:
    """The function whose argument list is still open at the end of `text` ("" when none)."""
    stack = []
    for m in re.finditer(r"(\w*)\(|\)", text):
        if m.group(0) == ")":
            if stack:
                stack.pop()
        else:
            stack.append(m.group(1))
    return stack[-1] if stack else ""


def help_taking_fns(text: str) -> set[str]:
    """Names of the functions `text` defines with a `help` parameter: a diagnostic they build carries the caller's help."""
    return {m.group(1) for m in FN_DEF.finditer(text) if HELP_PARAM.search(m.group(2))}


def helpless_fns(text: str) -> set[str]:
    return {m.group(1) for m in FN_DEF.finditer(text) if not HELP_PARAM.search(m.group(2))}


def global_help_fns() -> set[str]:
    """Help-taking names no source defines without one (a method `error` is helpless in diagnostics.charmi)."""
    with_help, without = set(), set()
    for p in sources():
        with open(p, encoding="utf-8") as f:
            text = f.read()
        with_help |= help_taking_fns(text)
        without |= helpless_fns(text)
    return with_help - without


HELP_FNS = global_help_fns()
# `x.help = Some(..)` a few lines above `error(.., "L0101", .., x)`: the help rides in the extras the helper takes.
SET_ABOVE = re.compile(r"\.help = ")
LOOKBACK = 14
# `let id = ds.error("N0101", ..)` then `ds.add_note(id, ..)` / `ds.set_help(id, ..)` further down.
BY_ID = re.compile(r"let (\w+) = \w+\.(?:error|warning)\(")
BY_ID_REACH = 30


def test_block_lines(lines: list[str]) -> set[int]:
    """Indexes of the lines inside a `test "..." { .. }` block (closed by a `}` in column 0): they build diagnostics to render."""
    out, inside = set(), False
    for i, line in enumerate(lines):
        inside = inside or line.startswith("test \"")
        if inside:
            out.add(i)
            inside = line != "}"
    return out


def by_id_helped(lines: list[str], i: int) -> bool:
    """`let id = ds.error(CODE, ..)` on line `i`, and a note or help for `id` within BY_ID_REACH lines."""
    m = BY_ID.search(lines[i])
    if not m:
        return False
    tail = "\n".join(lines[i + 1 : i + 1 + BY_ID_REACH])
    return bool(re.search(rf"\b(set_help|add_note)\({m.group(1)},", tail))


def occurrences(path: str):
    """(code, line number, helped, is a diagnostic call) for each code literal in `path`."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    lines = text.split("\n")
    # A helper defined in this file decides by this file's definition (`err` is a different function in each module).
    local_help, local_helpless = help_taking_fns(text), helpless_fns(text)
    in_test = test_block_lines(lines)
    for i, line in enumerate(lines):
        if line.lstrip().startswith("//") or i in in_test:
            continue
        for m in CODE.finditer(line):
            opener = [l for l in lines[max(0, i - 2) : i] if l.rstrip().endswith("_help(")]
            named = ["help"] if re.search(r"_help\([^()]*$", line[: m.start()]) else []
            window = opener + named + [line[m.end() :]]  # `fail_help(p, "S0001", ..)` names the help before the code
            for j in range(i + 1, min(i + 1 + WINDOW, len(lines))):
                if CODE.search(lines[j]):
                    break
                window.append(lines[j])
            before = "\n".join(lines[max(0, i - 2):i] + [line[: m.start()]])
            callee = open_callee("\n".join(lines[max(0, i - 3):i] + [line[: m.start()]]))
            by_param = callee in local_help or (callee in HELP_FNS and callee not in local_helpless)  # `err_plain(ck, "N0005", msg, sp, label, help)`
            above = bool(SET_ABOVE.search("\n".join(lines[max(0, i - LOOKBACK):i])))
            helped = by_param or above or bool(HELP.search("\n".join(window))) or by_id_helped(lines, i)
            yield m.group(1), i + 1, helped, bool(CALL.search(before))


def pending_split_codes() -> set[str]:
    """Codes the w23 mapping adds by `split` that no emitter reports yet: a later lane carves them out of their old
    code (tools/codes/mapping.tsv), and they are checked like any code once a call site names them."""
    with open(os.path.join(ROOT, "tools", "codes", "mapping.tsv"), encoding="utf-8") as f:
        split = {line.split("\t")[1] for line in f if line.rstrip("\n").split("\t")[5:6] == ["split"]}
    return split - {code for p in sources() for code, _, _, _ in occurrences(p)}


def helped_codes() -> set[str]:
    return {code for p in sources() for code, _, helped, _ in occurrences(p) if helped}


class DiagnosticHelpCoverage(unittest.TestCase):
    def test_every_code_has_a_help_or_note(self) -> None:
        helped = helped_codes()
        pending = pending_split_codes()
        missing = [
            c for c in codes() if c not in helped and c not in ALLOWED and c not in HELPED_ELSEWHERE and c not in pending
        ]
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
        self.assertTrue(HELP.search('ds.error_help("T0001", m, Some(sp), "here", "write `x`")'))
        self.assertTrue(HELP.search("ds.set_help(id, h)"))
        self.assertFalse(HELP.search('ds.error("T0001", m, Some(sp), diagnostics.EMPTY)?'))


def main(paths: list[str]) -> int:
    for path in paths:
        for code, line, helped, call in occurrences(path):
            if call and not helped and code not in ALLOWED and not code.startswith("I"):  # I: internal errors
                print(f"{os.path.relpath(path, ROOT)}:{line}: {code} has no help")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(main(sys.argv[1:]))
    unittest.main()
