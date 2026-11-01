"""Format the repository's Charmi trees and move every test expectation with
its diagnostic (spec 11 Phase 5.2; checklist item 12(b); decisions D-316).

Usage (from the repository root, under the memory scope of CLAUDE.md):

    uv run python tests/fmt_relocate.py [--write] [-j N]

Without ``--write`` nothing is written: the script reports what it would
change and every case it cannot relocate.  The trees are std, examples,
tests/run, tests/reject and tests/test (tests/fmt is already canonical).

For each test that expects diagnostics -- a reject test, a run or ``test``
test with ``// expect-warning:`` lines, an examples/rejected file -- the
compiler is run first, on the unformatted tree, with the command
tests/run_tests.py runs (``check``, ``build`` for a back-end code, ``test``
for a tests/test case; ``check`` for a run test's warnings), and its short
diagnostics are compared with the test's expectations (they must agree, or
the case is reported).  Then every file is formatted in memory, and each
diagnostic's start (line, col) is mapped through its file's
``FormatResult.offset_map``: the nearest mapped token or comment at or
before it, plus the newlines between them in the source, gives its new
line.  From those new lines:

* every ``// expect-error:`` / ``// expect-warning: CODE at line N [in
  FILE]`` header gets its new N (also ``in <std>/...`` ones, mapped
  through std's own formatting, and examples/rejected's headers);
* every ``// <- CODE`` marker that no longer sits on its diagnostic's line
  is removed there and written as a trailing comment on the right line (a
  marker that landed on the right line is left as it is, free text and
  all), so markers follow the diagnostic, never their old token.

The result is formatted again to confirm it is a fixed point (a moved
trailing comment may be realigned; its line never changes).  The script
stops -- writes nothing -- if a diagnostic maps nowhere, if one expectation
now stands for diagnostics on two lines, or if two expectations of one code
land on one line (the run_tests "duplicate expectation" case): each is fixed
by hand (for example by splitting a statement) and the script run again.
Files with ``// fmt: ignore-file`` and files that do not parse keep their
text, but their headers still follow std's moved lines.

Afterwards run ``tests/run_tests.py --lint``, the full suite and
examples/check.py (``./ci.sh``).
"""

from __future__ import annotations

import bisect
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import run_tests as RT  # noqa: E402
from charmi0.fmt import OK, format_source, normalize  # noqa: E402

TREES = ["std", "examples", "tests/run", "tests/reject", "tests/test"]
COMPILER = [sys.executable, "-m", "charmi0"]
TIMEOUT = 300
HEADER_RE = re.compile(r"^(\s*//\s*expect-(?:error|warning)\s*:\s*[A-Z][0-9]{3}\s+at\s+line\s+)([0-9]+)(.*)$")
EXAMPLES_REJECTED = os.path.join(ROOT, "examples", "rejected")


def tree_files() -> list[str]:
    """Every ``.charmi`` file of TREES (absolute), sorted, dot-dirs skipped."""
    out: list[str] = []
    for t in TREES:
        base = os.path.join(ROOT, t)
        for dirpath, dirnames, filenames in os.walk(base):
            keep: list[str] = []
            for d in sorted(dirnames):
                if not d.startswith(".") and d != "node_modules":
                    keep.append(d)
            dirnames[:] = keep
            for fn in sorted(filenames):
                if fn.endswith(".charmi"):
                    out.append(os.path.normpath(os.path.join(dirpath, fn)))
    return out


class Formatted:
    """A file's original and formatted text and its line mapping."""

    def __init__(self, path: str, original: str) -> None:
        self.path = path
        self.original = original
        self.text = original
        self.keys: list[int] = []
        self.values: list[int] = []
        self.status = ""
        self.message = ""
        res = format_source(original, path)
        self.status = res.status
        self.message = res.message
        self.source, _cr = normalize(original)
        if res.status == OK:
            self.text = res.text
            keys = sorted(res.offset_map.keys())
            for k in keys:
                self.keys.append(k)
                self.values.append(res.offset_map[k])
        self.src_starts = line_starts(self.source)
        self.out_starts = line_starts(self.text)

    def new_line(self, line: int, col: int) -> int:
        """The new 1-based line of source (line, col); 0: maps nowhere."""
        if len(self.keys) == 0:
            if self.text == self.original:
                return line
            return 0
        if line < 1 or line > len(self.src_starts):
            return 0
        off = self.src_starts[line - 1] + col - 1
        i = bisect.bisect_right(self.keys, off) - 1
        if i < 0:
            return 0
        k = self.keys[i]
        base = bisect.bisect_right(self.out_starts, self.values[i])
        return base + self.source.count("\n", k, off)


def line_starts(text: str) -> list[int]:
    out = [0]
    i = text.find("\n")
    while i >= 0:
        out.append(i + 1)
        i = text.find("\n", i + 1)
    return out


class Case:
    """A test whose expectations name lines: its files (absolute), the
    command that reports its diagnostics, and what it expects."""

    def __init__(self, name: str, kind: str, entry: str, root: str, cwd: str, files: list[str],
                 argv: list[str], multi: bool) -> None:
        self.name = name
        self.kind = kind  # run | reject | test | example
        self.entry = entry
        self.root = root
        self.cwd = cwd
        self.files = files
        self.argv = argv
        self.multi = multi
        self.diags: list[RT.ShortDiag] = []
        self.problem = ""


def collect_cases() -> list[Case]:
    cases: list[Case] = []
    for tc in RT.discover():
        try:
            spec = RT.load_case(tc)
        except OSError:
            continue
        exp = spec.exp
        if len(spec.expected) == 0 and len(spec.warnings) == 0 and len(exp.markers) == 0:
            continue
        files: list[str] = []
        for rel in tc.files:
            files.append(os.path.normpath(os.path.join(tc.root, rel)))
        if tc.kind == "reject":
            if RT.needs_backend(spec.expected):
                argv = ["build"] + tc.target() + ["-o", os.devnull, "--error-format=short"] + tc.compiler_flags()
            else:
                argv = ["check"] + tc.target() + ["--error-format=short"] + tc.compiler_flags()
        elif tc.kind == "test":
            argv = ["test"] + tc.target() + ["--error-format=short"] + tc.compiler_flags()
        else:
            argv = ["check"] + tc.target() + ["--error-format=short"] + tc.compiler_flags()
        cases.append(Case(tc.name, tc.kind, tc.path, tc.root, tc.cwd, files, argv, tc.multi))
    for fn in sorted(os.listdir(EXAMPLES_REJECTED)):
        if fn.endswith(".charmi"):
            p = os.path.join(EXAMPLES_REJECTED, fn)
            cases.append(Case("examples/rejected/" + fn, "example", p, EXAMPLES_REJECTED, ROOT, [p],
                              ["check", p, "--error-format=short"], False))
    return cases


def run_case(c: Case) -> None:
    try:
        proc = subprocess.run(COMPILER + c.argv, cwd=c.cwd, env=RT.COMPILER_ENV, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        c.problem = "the compiler timed out"
        return
    for d in RT.parse_short_diagnostics(proc.stderr):
        if d.severity == "error" or d.severity == "warning":
            c.diags.append(d)


def abs_path(c: Case, path: str) -> str:
    p = path
    if not os.path.isabs(p):
        p = os.path.join(c.cwd, p)
    return os.path.normpath(p)


def rel_name(c: Case, path: str) -> str:
    """How a header names the file of ``path``: "" for the entry."""
    if path == os.path.normpath(c.entry):
        return ""
    return RT.rel_file(path, c.root, ROOT)


def check_against_headers(c: Case, text: str) -> str:
    """'' if the reported diagnostics are what the test expects."""
    exp = RT.parse_expectations(text)
    want: set[tuple[str, str, str, int]] = set()
    for code, line in exp.errors:
        want.add(("error", "", code, line))
    for code, line in exp.warnings:
        want.add(("warning", "", code, line))
    for f, code, line in exp.other_errors:
        want.add(("error", f, code, line))
    for f, code, line in exp.other_warnings:
        want.add(("warning", f, code, line))
    got: set[tuple[str, str, str, int]] = set()
    for d in c.diags:
        f = rel_name(c, abs_path(c, d.path))
        if c.kind == "run" and d.severity == "error":
            continue
        got.add((d.severity, f, d.code, d.line))
    if c.kind == "test":
        # A tests/test case may also fail its own tests; only diagnostics count.
        pass
    if want != got:
        return f"expected {sorted(want)}, the compiler reported {sorted(got)}"
    return ""


class Plan:
    def __init__(self) -> None:
        self.texts: dict[str, str] = {}  # path -> new text
        self.problems: list[str] = []


def relocate_case(c: Case, fm: dict[str, Formatted], plan: Plan) -> None:
    entry = os.path.normpath(c.entry)
    # (severity, header file name, code, old line) -> new lines
    moves: dict[tuple[str, str, str, int], set[int]] = {}
    # file -> new line -> codes (the markers it needs)
    need: dict[str, dict[int, set[str]]] = {}
    for d in c.diags:
        if c.kind == "run" and d.severity == "error":
            continue
        p = abs_path(c, d.path)
        f = fm.get(p)
        nl = d.line
        if f is not None:
            nl = f.new_line(d.line, d.col)
        if nl <= 0:
            plan.problems.append(f"{c.name}: {d.code} at {d.path}:{d.line}:{d.col} maps nowhere")
            continue
        name = rel_name(c, p)
        key = (d.severity, name, d.code, d.line)
        if key not in moves:
            moves[key] = set()
        moves[key].add(nl)
        if p in c.files and c.kind != "example":
            if p not in need:
                need[p] = {}
            if nl not in need[p]:
                need[p][nl] = set()
            need[p][nl].add(d.code)
    landed: dict[tuple[str, str, str, int], tuple[str, str, str, int]] = {}
    for key in sorted(moves.keys()):
        lines = moves[key]
        if len(lines) > 1:
            plan.problems.append(f"{c.name}: {key[2]} at line {key[3]} {key[1]} now stands for lines "
                                 f"{sorted(lines)}")
            continue
        nk = (key[0], key[1], key[2], min(lines))
        if nk in landed:
            plan.problems.append(f"{c.name}: {key[2]} at lines {landed[nk][3]} and {key[3]} {key[1]} both "
                                 f"land on line {nk[3]}")
        landed[nk] = key
    for p in c.files:
        f = fm.get(p)
        if f is None:
            plan.problems.append(f"{c.name}: {p} is not in the formatted trees")
            continue
        text = plan.texts.get(p, f.text)
        if c.kind != "example":
            text = move_markers(text, need.get(p, {}))
        if p == entry:
            text = rewrite_headers(c, text, moves)
        plan.texts[p] = text


def move_markers(text: str, need: dict[int, set[str]]) -> str:
    lines = text.split("\n")
    exp = RT.parse_expectations(text)
    present: dict[int, set[str]] = {}
    for code, line in exp.markers:
        if line not in present:
            present[line] = set()
        present[line].add(code)
    touched: set[int] = set()
    for line in present:
        touched.add(line)
    for line in need:
        touched.add(line)
    saved: dict[str, str] = {}  # sorted codes -> the marker's own text
    for line in sorted(touched):
        have = present.get(line, set())
        want = need.get(line, set())
        if have == want:
            continue
        if len(have) > 0:
            s = lines[line - 1]
            m = RT.MARKER_RE.search(s)
            if m is not None:
                saved[",".join(sorted(have))] = s[m.start():]
                lines[line - 1] = s[:m.start()].rstrip(" \t")
    for line in sorted(touched):
        have = present.get(line, set())
        want = need.get(line, set())
        if have == want or len(want) == 0:
            continue
        key = ",".join(sorted(want))
        marker = saved.get(key, "// <- " + ", ".join(sorted(want)))
        s = lines[line - 1]
        if s.strip() == "":
            lines[line - 1] = s + marker
        else:
            lines[line - 1] = s + "  " + marker
    return "\n".join(lines)


def rewrite_headers(c: Case, text: str, moves: dict[tuple[str, str, str, int], set[int]]) -> str:
    lines = text.split("\n")
    for i in range(len(lines)):
        m = HEADER_RE.match(lines[i])
        if m is None:
            continue
        sev = "warning" if "expect-warning" in m.group(1) else "error"
        code_m = re.search(r"[A-Z][0-9]{3}", m.group(1))
        assert code_m is not None
        code = code_m.group(0)
        old = int(m.group(2))
        rest = m.group(3)
        name = ""
        im = re.match(r"^\s+in\s+(\S+)\s*$", rest)
        if im is not None:
            name = im.group(1)
        new = moves.get((sev, name, code, old))
        if new is None or len(new) != 1:
            continue
        lines[i] = m.group(1) + str(min(new)) + rest
    return "\n".join(lines)


def verify(c: Case, plan: Plan, fm: dict[str, Formatted]) -> None:
    """The new texts are fixed points with markers matching the headers."""
    for p in c.files:
        t = plan.texts.get(p)
        if t is None:
            continue
        f = fm[p]
        if f.status != OK:
            continue
        again = format_source(t, p)
        if again.status != OK:
            plan.problems.append(f"{c.name}: {os.path.relpath(p, ROOT)} no longer formats ({again.status}: "
                                 f"{again.message})")
        elif again.changed:
            # A moved trailing comment may be realigned; take the formatter's text.
            third = format_source(again.text, p)
            if third.status != OK or third.changed:
                plan.problems.append(f"{c.name}: {os.path.relpath(p, ROOT)} is not a fixed point after the "
                                     f"markers moved")
            elif marker_lines(again.text) != marker_lines(t):
                plan.problems.append(f"{c.name}: {os.path.relpath(p, ROOT)}: reformatting moved a marker")
            else:
                plan.texts[p] = again.text


def marker_lines(text: str) -> list[tuple[str, int]]:
    return sorted(RT.parse_expectations(text).markers)


def main(argv: list[str]) -> int:
    write = False
    jobs = os.cpu_count() or 1
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--write":
            write = True
        elif a == "-j" and i + 1 < len(argv):
            jobs = int(argv[i + 1])
            i += 1
        else:
            print(__doc__)
            return 2
        i += 1
    files = tree_files()
    fm: dict[str, Formatted] = {}
    bad: list[str] = []
    for p in files:
        with open(p, encoding="utf-8", newline="") as fh:
            f = Formatted(p, fh.read())
        fm[p] = f
        if f.status == "internal":
            bad.append(f"{os.path.relpath(p, ROOT)}: I001 {f.message}")
    cases = collect_cases()
    print(f"{len(files)} files, {len(cases)} cases with positions; running the compiler ...", flush=True)
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        list(ex.map(run_case, cases))
    plan = Plan()
    for b in bad:
        plan.problems.append(b)
    for c in cases:
        if c.problem != "":
            plan.problems.append(f"{c.name}: {c.problem}")
            continue
        with open(c.entry, encoding="utf-8") as fh:
            why = check_against_headers(c, fh.read())
        if why != "":
            plan.problems.append(f"{c.name}: before formatting, {why}")
            continue
        relocate_case(c, fm, plan)
        verify(c, plan, fm)
    for p in files:
        if p not in plan.texts:
            plan.texts[p] = fm[p].text
    changed: list[str] = []
    for p in files:
        if plan.texts[p] != fm[p].original:
            changed.append(p)
    for pr in plan.problems:
        print("PROBLEM: " + pr)
    print(f"{len(changed)} of {len(files)} files would change; {len(plan.problems)} problem(s)")
    if len(plan.problems) > 0:
        return 1
    if write:
        for p in changed:
            with open(p, "w", encoding="utf-8", newline="") as fh:
                fh.write(plan.texts[p])
        print(f"wrote {len(changed)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
