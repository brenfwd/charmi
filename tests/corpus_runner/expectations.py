"""Parsing and linting of a test's `// expect-*` / `// <-` directives."""

from __future__ import annotations

import re

from .constants import (
    CODE_RE,
    COMPILER_VALUES,
    DIRECTIVE_RE,
    EXPECT_ERROR_RE,
    EXPECT_EXIT_RE,
    EXPECT_MESSAGE_RE,
    HOST_NAMES,
    MANIFEST_NAME,
    MARKER_RE,
    MAX_RUN_TIMEOUT,
    STD_PREFIX,
)
from .stdloc import format_location, resolve_std_location


class Expectations:
    """Everything a test file's comments say about the expected outcome."""

    def __init__(self) -> None:
        self.output: str | None = None  # None: no expect-output block
        self.output_line = 0  # line of the `// expect-output:` directive
        self.exit_code = 0
        self.has_exit = False
        self.errors: list[tuple[str, int]] = []  # expect-error (code, line) in this file
        # expect-error ... in FILE: (file, code, line) in another file of a
        # multi-file test (FILE relative to the test directory).
        self.other_errors: list[tuple[str, str, int]] = []
        # expect-warning (code, line) in this file / (file, code, line) elsewhere.
        self.warnings: list[tuple[str, int]] = []
        self.other_warnings: list[tuple[str, str, int]] = []
        self.markers: list[tuple[str, int]] = []  # `// <- CODE` (code, line)
        # expect-message (file or None for this file, code, line, text).
        self.messages: list[tuple[str | None, str, int, str]] = []
        self.problems: list[str] = []  # malformed headers (test bugs)
        # Phase 5f (D-263): how a run test's program runs and what its
        # standard error must be.  ``stderr`` None: unchecked; ``stdin``
        # None: /dev/null.
        self.stderr: str | None = None
        self.stdin: str | None = None
        self.run_args: list[str] = []
        self.has_run_args = False
        self.run_env: list[tuple[str, str]] = []
        self.run_timeout: float | None = None  # `// run-timeout: SECONDS`, unscaled (D-2779)
        # Phase 6a (D-338): `// c-source: FILE.c` -- C files (relative to
        # the test) compiled with `cc -c` at each build's -O level and
        # linked through `--link-arg`.
        self.c_sources: list[str] = []
        # Phase 6b (D-340): `// c-bindgen: HEADER [FLAGS...] -o MODULE.charmi`
        # -- `charmc bindgen` run before the build (HEADER relative to the
        # test unless absolute), MODULE written to a directory added with
        # `-I`; skipped (reported as passing) under CHARMI_SKIP_BINDGEN=1.
        self.bindgens: list[list[str]] = []
        # `// run-hosts: NAME...` (decisions D-518): the test is about these
        # architectures or OSes (`x86_64`, `aarch64`, `linux`, `macos`,
        # `wasm32`, `wasi`) and is skipped (reported as passing, saying so) on
        # a host that is none.  The wasm corpus (tests/unit/test_wasm.py, D-1947)
        # runs a test whose list names neither `wasm32` nor `wasi` only when
        # it has no list: `// run-hosts: linux macos` keeps a test off wasm.
        self.hosts: list[str] = []
        # `// expect-compiler: charmc` (phase 8za, D-1366): None for every
        # compiler.
        self.compiler: str | None = None

    def has_run_directives(self) -> bool:
        return self.stderr is not None or self.stdin is not None or self.has_run_args or len(self.run_env) > 0


def is_comment_line(line: str) -> bool:
    return line.lstrip().startswith("//")


def strip_output_comment(line: str) -> str:
    """`// text` -> `text`, `//` -> `` (only the first space is removed)."""
    s = line.lstrip()
    s = s[2:]
    if s.startswith(" "):
        s = s[1:]
    return s


def parse_expectations(text: str) -> Expectations:
    exp = Expectations()
    lines = text.split("\n")
    for i in range(len(lines)):
        if lines[i].endswith("\r"):
            lines[i] = lines[i][:-1]

    i = 0
    while i < len(lines):
        line = lines[i]
        lineno = i + 1
        m = DIRECTIVE_RE.match(line)
        if m is None:
            find_markers(line, lineno, exp)
            i += 1
            continue
        full = m.group(1)
        rest = m.group(2)
        name = full[len("expect-"):] if full.startswith("expect-") else full
        if name == "output" or name == "stderr" or name == "run-stdin":
            if rest.strip() != "":
                exp.problems.append(
                    f"line {lineno}: `// {full}:` must be alone on its line"
                )
            block_lines: list[str] = []
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                if not is_comment_line(nxt):
                    break
                if DIRECTIVE_RE.match(nxt) is not None:
                    break
                block_lines.append(strip_output_comment(nxt))
                j += 1
            text = ""
            if len(block_lines) > 0:
                text = "\n".join(block_lines) + "\n"
            if name == "output":
                if exp.output is not None:
                    exp.problems.append(
                        f"line {lineno}: second `// expect-output:` block "
                        f"(first at line {exp.output_line})"
                    )
                else:
                    exp.output_line = lineno
                    exp.output = text
            elif name == "stderr":
                if exp.stderr is not None:
                    exp.problems.append(f"line {lineno}: second `// expect-stderr:` block")
                else:
                    exp.stderr = text
            else:
                if exp.stdin is not None:
                    exp.problems.append(f"line {lineno}: second `// run-stdin:` block")
                else:
                    exp.stdin = text
            i = j
            continue
        if name == "c-source":
            f = rest.strip()
            if f == "" or " " in f or not f.endswith(".c"):
                exp.problems.append(f"line {lineno}: malformed `// c-source: FILE.c`")
            else:
                exp.c_sources.append(f)
            i += 1
            continue
        if name == "c-bindgen":
            words = rest.split()
            out_at = -1
            for k in range(len(words) - 1):
                if words[k] == "-o":
                    out_at = k
            mod = words[out_at + 1] if out_at >= 0 else ""
            if (len(words) < 3 or out_at < 1 or not mod.endswith(".charmi") or mod.startswith("/")
                    or ".." in mod.split("/")):
                exp.problems.append(f"line {lineno}: malformed `// c-bindgen: HEADER [FLAGS...] -o MODULE.charmi`")
            else:
                exp.bindgens.append(words)
            i += 1
            continue
        if name == "run-timeout":
            try:
                secs = float(rest)
            except ValueError:
                secs = 0.0
            if exp.run_timeout is not None or not 0.0 < secs <= MAX_RUN_TIMEOUT:
                exp.problems.append(f"line {lineno}: `// run-timeout:` needs one number of seconds up to "
                                    f"{MAX_RUN_TIMEOUT:g}, once")
            else:
                exp.run_timeout = secs
            i += 1
            continue
        if name == "run-args":
            if exp.has_run_args:
                exp.problems.append(f"line {lineno}: duplicate `// run-args:`")
            exp.has_run_args = True
            exp.run_args = rest.split()
            i += 1
            continue
        if name == "run-hosts":
            words = rest.split()
            if len(words) == 0 or exp.hosts != [] or any(w not in HOST_NAMES for w in words):
                exp.problems.append(f"line {lineno}: malformed `// run-hosts: NAME...` (names: "
                                    + ", ".join(HOST_NAMES) + ")")
            else:
                exp.hosts = words
            i += 1
            continue
        if name == "compiler":
            v = rest.strip()
            if v not in COMPILER_VALUES:
                exp.problems.append(f"line {lineno}: malformed `// expect-compiler: charmc` (the only value is "
                                    "`charmc`)")
            elif exp.compiler is not None:
                exp.problems.append(f"line {lineno}: duplicate `// expect-compiler:`")
            else:
                exp.compiler = v
            i += 1
            continue
        if name == "run-env":
            kv = rest.strip()
            eq = kv.find("=")
            if eq <= 0 or " " in kv[:eq]:
                exp.problems.append(f"line {lineno}: malformed `// run-env: KEY=VALUE`")
            else:
                exp.run_env.append((kv[:eq], kv[eq + 1:]))
            i += 1
            continue
        if name == "exit":
            em = EXPECT_EXIT_RE.match(rest)
            if em is None:
                exp.problems.append(f"line {lineno}: malformed `// expect-exit: N`")
            elif exp.has_exit:
                exp.problems.append(f"line {lineno}: duplicate `// expect-exit:`")
            else:
                exp.exit_code = int(em.group(1))
                exp.has_exit = True
        elif name == "message":
            mm = EXPECT_MESSAGE_RE.match(rest)
            if mm is None or mm.group(5) == "" or not location_fits(mm, 4):
                exp.problems.append(f"line {lineno}: malformed `// expect-message: CODE at line N: TEXT`"
                                    " (`at fn NAME` only with `in <std>/FILE`)")
            else:
                exp.messages.append((mm.group(4), mm.group(1), parsed_location(mm), mm.group(5)))
        elif name == "error" or name == "warning":
            here = exp.errors
            elsewhere = exp.other_errors
            if name == "warning":
                here = exp.warnings
                elsewhere = exp.other_warnings
            rm = EXPECT_ERROR_RE.match(rest)
            if rm is None or not location_fits(rm, 4):
                exp.problems.append(
                    f"line {lineno}: malformed `// expect-{name}: CODE at line N` (`at fn NAME` only with "
                    "`in <std>/FILE`)"
                )
            elif rm.group(4) is not None:
                triple = (rm.group(4), rm.group(1), parsed_location(rm))
                if triple in elsewhere:
                    exp.problems.append(
                        f"line {lineno}: duplicate expectation {triple[1]} at {format_location(triple[2])} "
                        f"in {triple[0]}"
                    )
                else:
                    elsewhere.append(triple)
            else:
                pair = (rm.group(1), int(rm.group(2)))  # `location_fits`: a line
                if pair in here:
                    exp.problems.append(
                        f"line {lineno}: duplicate expectation {pair[0]} at line {pair[1]}"
                    )
                else:
                    here.append(pair)
        else:
            exp.problems.append(f"line {lineno}: unknown directive `{full}`")
        i += 1
    exp.problems += resolve_std_expectations(exp)
    return exp


def location_fits(m: re.Match[str], file_group: int) -> bool:
    """`at fn NAME` names a std function, so it needs `in <std>/FILE` (D-1482)."""
    return m.group(3) is None or (m.group(file_group) or "").startswith(STD_PREFIX)


def parsed_location(m: re.Match[str]) -> int | str:
    """The line (int) or std function NAME (str) of a matched `at line N` / `at fn NAME`."""
    if m.group(2) is not None:
        return int(m.group(2))
    return m.group(3)


def resolve_std_expectations(exp: Expectations) -> list[str]:
    """Make the std locations of ``exp`` canonical (`at fn NAME` -> the full function chain) and return
    their problems: see ``resolve_std_location``."""
    problems: list[str] = []
    for name, items in (("expect-error", exp.other_errors), ("expect-warning", exp.other_warnings)):
        for k in range(len(items)):
            f, code, loc = items[k]
            if f.startswith(STD_PREFIX):
                canon, problem = resolve_std_location(f, code, loc, name)
                items[k] = (f, code, canon)
                if problem != "":
                    problems.append(problem)
    for k in range(len(exp.messages)):
        f, code, loc, text = exp.messages[k]
        if f is not None and f.startswith(STD_PREFIX):
            canon, problem = resolve_std_location(f, code, loc, "expect-message")
            exp.messages[k] = (f, code, canon, text)
            if problem != "":
                problems.append(problem)
    return problems


def find_markers(line: str, lineno: int, exp: Expectations) -> None:
    """Record `// <- CODE` (or `// <- CODE, CODE`) markers on a source line."""
    m = MARKER_RE.search(line)
    if m is None:
        return
    codes: list[str] = []
    if m.group(1) is not None:
        codes = CODE_RE.findall(m.group(1))
    if len(codes) == 0:
        exp.problems.append(f"line {lineno}: `// <-` marker without an error code")
        return
    for code in codes:
        pair = (code, lineno)
        if pair not in exp.markers:
            exp.markers.append(pair)


def lint_expectations(kind: str, exp: Expectations, num_lines: int) -> list[str]:
    """Header problems of a single-file test that make the test itself wrong
    (reported as TEST BUG)."""
    problems = list(exp.problems)
    others = 0
    for f, code, line in exp.other_errors:
        if not f.startswith(STD_PREFIX):
            others += 1
    if others > 0 or len(exp.other_warnings) > 0:
        problems.append(f"`expect-error/warning: ... in FILE` needs a package test (a directory with "
                        f"{MANIFEST_NAME})")
    expected: set[tuple[str, str, int]] = set()
    for code, line in exp.errors:
        expected.add(("", code, line))
    for f, code, line in exp.other_errors:
        if f.startswith(STD_PREFIX):
            expected.add((f, code, line))
    warned: set[tuple[str, str, int]] = set()
    for code, line in exp.warnings:
        warned.add(("", code, line))
    marked: set[tuple[str, str, int]] = set()
    for code, line in exp.markers:
        marked.add(("", code, line))
    return problems + lint_errors(kind, exp, expected, marked, {"": num_lines}, "", warned)


def lint_errors(kind: str, exp: Expectations, expected: set[tuple[str, str, int]],
                marked: set[tuple[str, str, int]], line_counts: dict[str, int], entry: str,
                warned: set[tuple[str, str, int]] | None = None) -> list[str]:
    """The directive/marker problems of a test.  ``exp``: the entry file's
    directives; ``expected`` / ``warned`` / ``marked``: (file, code, line)
    of every expect-error / expect-warning / marker; ``line_counts``: lines
    per file of the test.  Markers must match the errors and warnings."""
    problems: list[str] = []
    if warned is None:
        warned = set()
    for f, code, line in sorted(warned, key=triple_key):
        if f not in line_counts:
            problems.append(f"expect-warning {describe_error(f, code, line, entry)}: no such file in this test")
        elif line < 1 or line > line_counts[f]:
            problems.append(f"expect-warning {describe_error(f, code, line, entry)}: line out of range")
    for f, code, line in sorted(warned & expected, key=triple_key):
        problems.append(f"{describe_error(f, code, line, entry)} is expected both as an error and as a warning")
    if kind == "test":
        # `tests/test` (D-217): errors (compile errors stop the run: exit 1,
        # no report) and warnings are expected with markers, next to the
        # report and the exit status.
        expected = expected | warned
        for f, code, line in sorted(expected, key=triple_key):
            if f.startswith(STD_PREFIX):
                continue
            if f not in line_counts:
                problems.append(f"expect-error {describe_error(f, code, line, entry)}: no such file in this test")
            elif line < 1 or line > line_counts[f]:
                problems.append(f"expect-error {describe_error(f, code, line, entry)}: line out of range")
        for f, code, line in sorted(expected - marked, key=triple_key):
            if f.startswith(STD_PREFIX):
                continue
            problems.append(f"expect-error/warning {describe_error(f, code, line, entry)} has no `// <- {code}` "
                            f"marker on line {line}{in_file(f, entry)}")
        for f, code, line in sorted(marked - expected, key=triple_key):
            problems.append(f"marker `// <- {code}` on line {line}{in_file(f, entry)} has no "
                            f"`// expect-error: {describe_error(f, code, line, entry)}`")
        return problems
    if kind == "run":
        if len(expected) > 0:
            problems.append("run test has `// expect-error:` lines")
        if exp.has_run_args and len(exp.run_args) == 0:
            problems.append("`// run-args:` without arguments")
        for f, code, line in sorted(warned - marked, key=triple_key):
            problems.append(f"expect-warning {describe_error(f, code, line, entry)} has no `// <- {code}` marker "
                            f"on line {line}{in_file(f, entry)}")
        if len(marked - warned) > 0:
            problems.append("run test has `// <-` markers that are not expected warnings")
        return problems
    expected = expected | warned
    # reject
    if exp.has_run_directives():
        problems.append("reject test has `// run-*:` or `// expect-stderr:` directives")
    if exp.output is not None:
        problems.append("reject test has an `// expect-output:` block")
    if exp.has_exit:
        problems.append("reject test has `// expect-exit:`")
    if len(expected - warned) == 0:
        problems.append("reject test has no `// expect-error: CODE at line N` line")
    for f, code, line in sorted(expected, key=triple_key):
        if f.startswith(STD_PREFIX):
            continue  # checked by `resolve_std_expectations`; std files carry no markers
        if f not in line_counts:
            problems.append(f"expect-error {describe_error(f, code, line, entry)}: no such file in this test")
        elif line < 1 or line > line_counts[f]:
            problems.append(f"expect-error {describe_error(f, code, line, entry)}: line out of range")
    for f, code, line in sorted(expected - marked, key=triple_key):
        if f.startswith(STD_PREFIX):
            continue
        problems.append(f"expect-error {describe_error(f, code, line, entry)} has no `// <- {code}` marker "
                        f"on line {line}{in_file(f, entry)}")
    for f, code, line in sorted(marked - expected, key=triple_key):
        problems.append(f"marker `// <- {code}` on line {line}{in_file(f, entry)} has no "
                        f"`// expect-error: {describe_error(f, code, line, entry)}`")
    return problems


def in_file(f: str, entry: str) -> str:
    if f == entry:
        return ""
    return " in " + f


def describe_error(f: str, code: str, line: int | str, entry: str) -> str:
    """``L0001 at line 3`` (in the entry file), ``L0103 at line 5 in util.charmi`` or ``C0005 at fn Box.new in
    <std>/mem.charmi``."""
    return f"{code} at {format_location(line)}{in_file(f, entry)}"


def triple_key(t: tuple[str, str, int | str]) -> tuple[str, int, str, str]:
    if isinstance(t[2], int):
        return (t[0], t[2], "", t[1])
    return (t[0], 0, t[2], t[1])
