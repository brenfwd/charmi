#!/usr/bin/env python3
"""Test runner for charmc (spec 8.4, 10; docs/internals/20-tests.md "Tests").

Test kinds:

* ``tests/run/**/*.charmi``: must compile and run.  Expected stdout comes from
  a ``// expect-output:`` comment block, the expected exit status from
  ``// expect-exit: N`` (default 0).
* ``tests/reject/**/*.charmi``: must fail to compile with exactly the listed
  errors, ``// expect-error: CODE at line N`` (one line per error).  The set of
  distinct (file, code, line) triples reported by ``charmc check
  --error-format=short`` must equal the expected set (decisions D-022).
  Offending lines carry a trailing ``// <- CODE`` marker; markers and
  ``expect-error`` lines must agree or the test is reported as a TEST BUG
  (decisions D-032).  A reject test expecting an error only the back end
  reports (``BACKEND_CODES``: P0202, the stack bound checked after LLVM
  codegen) is compiled with ``charmc build`` to a temporary executable
  instead (decisions D-131).
* Package tests (decisions D-088, D-108): a directory below ``tests/run``
  or ``tests/reject`` that contains ``charmi.toml`` is *one* test, a
  package (spec 7.6): the compiler runs in that directory without FILE
  (``charmc build`` / ``check``), so it builds the package's entry module
  (``src/main.charmi``, or ``[package] main`` in the first of ``[source]
  roots``).  Every ``.charmi`` file in that directory tree belongs to the
  test, never a test of its own.  The ``expect-*`` directives go in the
  entry module's file; ``// expect-error: CODE at line N in FILE`` expects
  an error in another file of the test (``FILE`` relative to the test
  directory, e.g. ``src/util.charmi``), whose offending line carries the
  ``// <- CODE`` marker.  If the directory has a ``std`` subdirectory the
  compiler gets ``--stdlib std``.  A ``charmc.flags`` file there holds extra compiler
  words (``--features tls``, ``--option max_players=3``; D-2156).
* ``// expect-warning: CODE at line N [in FILE]`` (run and reject tests)
  expects a warning (N0205); the set of reported warnings must equal the
  expected set too, and warning lines carry ``// <- CODE`` markers like
  errors (decisions D-106).
* ``// expect-error: CODE at fn NAME in <std>/FILE`` (D-1482): an error in the
  standard library is anchored to the function whose body reports it
  (``Box.new``, or a dotted suffix naming one function), not to its line, so
  std edits above it move no test; ``at line N in <std>/FILE`` only for a line
  outside every function.  tests/anchor_std_expectations.py rewrites pinned ones.
* ``// expect-message: CODE at line N [in FILE]: TEXT`` (run and reject tests;
  phase 11a, D-1601) checks wording: once the case passes, ``charmc check`` (``build`` when a backend
  error is expected) renders the diagnostics in the human format and TEXT must be a substring of the
  diagnostic that has CODE at that line: its message, a label, a note or the help.  Several per case
  are allowed; each needs a matching ``expect-error`` / ``expect-warning`` line.  Keep a line's place
  when adding them (the numbers of the other directives count the header).
* Outside multi-file tests, a ``.charmi`` file is a test only if it has an
  ``// expect-*`` directive (or declares ``pub fn main(``, which without a
  directive is a TEST BUG); other files are helper modules that tests
  import (``tests/run/shared/helper.charmi``), never tests of their own.
* ``tests/test/**/*.charmi`` (phase 5a, decisions D-217): `test` blocks,
  run with ``charmc test FILE --error-format=short`` (a package directory
  below ``tests/test``: ``charmc test`` in that directory, its directives
  in ``src/main.charmi``); the report on stdout must equal the ``//
  expect-output:`` block exactly and the exit status ``// expect-exit:``
  (default 0); warnings are matched as for run tests.  ``--variants``
  applies to them too.
* Run-test directives of phase 5f (decisions D-263, following D-032's
  block rules): ``// run-args: a b c`` (split on whitespace, the program's
  arguments), a ``// run-stdin:`` comment block fed to its standard input
  (without one, stdin is /dev/null, so no test can hang), repeatable
  ``// run-env: KEY=VALUE`` lines added to its environment, and an ``//
  expect-stderr:`` block its standard error must equal exactly (stderr is
  unchecked otherwise).  Unknown ``expect-`` / ``run-`` names are TEST BUGs.
  ``// run-timeout: SECONDS`` (at most ``MAX_RUN_TIMEOUT``, scaled like the
  default) widens the program's hang guard for a test whose wall time
  follows the host's load, not its own work (thread churn, D-2779).
* ``tests/unit/test_*.py``: unittest modules, run with ``--unit``, alongside
  the corpus (reported after it): every module is its own ``python -m
  unittest MODULE`` process (``SPLIT_MODULES``: one per class or test
  method) with its own TMPDIR, ``CHARMI_UNIT_JOBS`` at a time (default
  min(8, CPUs/2)), the longest (``UNIT_WEIGHTS``) first.  One ``unit
  tests: Ran N tests in Xs, OK`` line sums them up (``FAILED (failures=F,
  errors=E)`` plus the failing shards' output otherwise), as one ``unittest
  discover`` would.
  tests/run_lsp.py runs tests/lsp the same way.
* ``--perf`` runs only tests/unit's performance-marked tests
  (``tests/procs.py``'s ``performance``; no corpus), one process per module
  and one at a time, so nothing competes for the CPU they time.  ./ci.sh
  runs its unit stage with ``CHARMI_PERF=skip`` (which skips them) and then
  ``--perf`` as its serial performance stage, after every parallel stage.
* ``--check-front-unchanged`` and ``--trap-audit`` (with
  ``--also-variants``; ./ci.sh's full tier) also check, inside each case's
  own ``--variants`` compile (tests/corpus_hooks.py), that no flag set's
  back end changes the shared front end (tests/front_digest.py) and the
  trap audit of a single-file run program's -O0 IR
  (tests/trap_audit_hook.py): what tests/unit/test_variants.py's
  ``CodegenUnchangedTests`` and tests/unit/test_trap_audit.py's
  ``test_every_program`` check for those programs, which ./ci.sh then
  skips there (``CHARMI_FRONT_DIGESTS=corpus``, ``CHARMI_TRAP_AUDIT=corpus``).
* Under ./ci.sh's job server (``CHARMI_JOBSERVER``, tests/jobserver.py)
  every corpus case and every shard holds a token while it runs.

Usage::

    uv run python tests/run_tests.py [-k SUBSTR] [-v] [-j N] [--unit] [--perf] [--lint] [--variants FLAGS;FLAGS...] [--cache-twice]

``--lint`` only parses and cross-checks the test headers (no compiler needed).
``--cache-twice`` (phase 7c, D-440, D-446) judges every run, reject and test case
three times at -O0: the second time served by the build cache (spec 8.7), the
third with ``CHARMI_CACHE_ONLY=ast,check,obj`` (the front end runs, LLVM's
output comes from ``obj``; 12b adds ``ast`` and ``check``); the results must be the
same, so that the directives -- ``// expect-error: CODE at line N``,
``// <- CODE``, ``// expect-output:`` -- hold on a hit exactly as on a miss; one
run case (the first, by name) is also built with ``-g`` each time.  Under
./ci.sh's shared ``XDG_CACHE_HOME`` it checks first build = second build.
With ``--cache-twice`` every ``--cache-twice-remote N``-th case (default 16, by a
stable hash of its name; 1 is all, 0 none) is also built by a writer and then by a
reader of a ``file://`` remote in a temporary directory, each with an empty
local cache, and the results must be the same (phase 12l, spec 8.7).
``--variants`` builds every run test once per semicolon-separated set of
extra ``build`` flags (``"-O0;-O2;-Os;-O0 -g;-O2 -g"``); each build must
print exactly the expected output, i.e. what the default ``-O0`` build
prints (decisions D-098).  Reject tests are unaffected.
Exit status: 0 if everything passed, 1 otherwise, 2 on usage errors.
"""

from __future__ import annotations

import argparse
import copy
import difflib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

try:
    import jobserver
except ImportError:  # imported as tests.run_tests
    from tests import jobserver

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS_DIR)

# CHARMI_TIMEOUT_SCALE (default 1) multiplies both: the timeouts catch hangs, not slowness, and a gate on a busy
# host (several CI runs side by side) sets it so load is not reported as a hang (D-1478).
TIMEOUT_SCALE = max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1"))
DEFAULT_COMPILE_TIMEOUT = 120.0 * TIMEOUT_SCALE
DEFAULT_RUN_TIMEOUT = 10.0 * TIMEOUT_SCALE
# The largest `// run-timeout:` a test may ask for (before scaling): a hang guard, not a budget (D-2779).
MAX_RUN_TIMEOUT = 60.0

# How much compiler/program output to show for a failing test.
MAX_DETAIL_LINES = 60

PASS = "PASS"
FAIL = "FAIL"
TEST_BUG = "TEST BUG"
# A case that is not run (counted apart, never as a pass).
SKIP = "SKIP"
# A case tests/known_failures.txt lists that fails under charmc (D-1374):
# counted apart, never as a pass; one that passes fails until it is removed.
XFAIL = "XFAIL"
KNOWN_FAILURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "known_failures.txt")
# The default compiler: HEAD's charmc from the bootstrap chain.

# Error codes reported only after code generation (`charmc check` stops
# before it): a reject test expecting one is built instead (D-131).
BACKEND_CODES = ("P0202",)


# ---------------------------------------------------------------------------
# Header parsing

# A directive is a whole-line comment `// expect-<name>: <rest>` or (phase
# 5f, D-263) `// run-<name>: <rest>`: how the run test's program is run.
DIRECTIVE_RE = re.compile(r"^\s*//\s*((?:expect|run|c)-[a-z]+)\s*:(.*)$")
# `at line N`, or for a std file (D-1482) `at fn NAME`: group 2 is the line, group 3 the NAME.
LOCATION = r"at\s+(?:line\s+([0-9]+)|fn\s+([A-Za-z_][\w.]*))"
EXPECT_ERROR_RE = re.compile(r"^\s*([A-Z][0-9]{4})\s+" + LOCATION + r"(?:\s+in\s+(\S+))?\s*$")
EXPECT_EXIT_RE = re.compile(r"^\s*(-?[0-9]+)\s*$")
# `// expect-message: CODE at line N [in FILE]: TEXT` (phase 11a, D-1601).
EXPECT_MESSAGE_RE = re.compile(r"^\s*([A-Z][0-9]{4})\s+" + LOCATION + r"(?:\s+in\s+([^\s:]+))?\s*:\s?(.*?)\s*$")
# `// <- L0001` or `// <- L0001, L0002`, optionally followed by free text.
MARKER_RE = re.compile(r"//\s*<-\s*([A-Z][0-9]{4}(?:\s*,\s*[A-Z][0-9]{4})*)?")
CODE_RE = re.compile(r"[A-Z][0-9]{4}")
# `# <- K0001` in charmi.toml (a package test's manifest).
TOML_MARKER_RE = re.compile(r"#\s*<-\s*([A-Z][0-9]{4}(?:\s*,\s*[A-Z][0-9]{4})*)")
KNOWN_DIRECTIVES = ("output", "exit", "error", "warning", "stderr", "run-args", "run-stdin", "run-env", "run-hosts",
                    "run-timeout",
                    "c-source", "c-bindgen", "compiler")
# `// expect-compiler: charmc` (phase 8za, D-1366): a case only the
# self-hosted charmc passes (language the bootstrap chain's last link does not accept); `charmc` is the only value.
COMPILER_VALUES = ("charmc",)

# Package tests (decisions D-088, D-108).
MANIFEST_NAME = "charmi.toml"
ENTRY_NAME = "src/main.charmi"  # the default entry module of a package test
STDLIB_NAME = "std"
FLAGS_SIDECAR = "charmc.flags"  # extra compiler words of a package test (D-2156)
# `// expect-error: CODE at line N in <std>/meta.charmi` expects an error in a
# file of the repository's standard library (an instance of a std generic
# reporting `@compile_error`, phase 4e, decisions D-178): std files carry no
# `// <-` markers.
STD_PREFIX = "<std>/"
STD_DIR = os.path.join(ROOT, STDLIB_NAME)

# ---------------------------------------------------------------------------
# Std anchors (D-1482): `// expect-error: CODE at fn NAME in <std>/FILE` names the std function whose
# body reports the error instead of its line, so an edit above it in the std file does not move the
# expectation.  A std diagnostic's line is mapped to the chain of functions enclosing it (`Box.new`: `fn
# new` inside the struct that `fn Box` returns); NAME is that chain or a dotted suffix of it that names one
# function of the file.  Only lines outside every function keep `at line N`.  An expectation's location
# is therefore an int (a line) or a str (a std function chain).

STD_FN_RE = re.compile(r"^\s*(?:pub\s+)?(?:(?:unsafe|inline|extern|export|comptime|noinline)\s+)*fn\s+(\w+)")
# A named block that encloses functions (`pub const Str = struct {`): part of the chain (`Str.lit`).
STD_CONST_RE = re.compile(r"^\s*(?:pub\s+)?const\s+(\w+)\s*(?::[^=]*)?=")
CLOSERS = ")]}"


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def is_code_line(line: str) -> bool:
    s = line.strip()
    return s != "" and not s.startswith("//") and not s.startswith("\\\\")


def starts_with_closer(line: str) -> bool:
    return line.lstrip()[:1] in CLOSERS and line.strip() != ""


def block_opener(lines: list[str], i: int) -> int:
    """``i``, or for a line that starts with a closer (`}`, `) T {`, `} else {`) the line that opened its
    block: the nearest code line above at the same indentation (std is formatted, so indentation is
    reliable)."""
    if not starts_with_closer(lines[i]):
        return i
    k = i - 1
    while k >= 0:
        if is_code_line(lines[k]) and indent_of(lines[k]) <= indent_of(lines[i]) and not starts_with_closer(lines[k]):
            return k
        k -= 1
    return i


def enclosing_fns(lines: list[str], i: int) -> str:
    """The dotted chain of the functions (and the named types around them) enclosing 0-based line ``i``
    (``""`` outside every function); a function's header and closing lines belong to it."""
    names: list[str] = []
    j = block_opener(lines, i)
    m = STD_FN_RE.match(lines[j])
    if m is not None:
        names.append(m.group(1))
    t = indent_of(lines[j])
    k = j - 1
    while k >= 0 and t > 0:
        if is_code_line(lines[k]) and indent_of(lines[k]) < t:
            k = block_opener(lines, k)
            m = STD_FN_RE.match(lines[k])
            if m is None and len(names) > 0:  # a const inside the function is not part of its name
                m = STD_CONST_RE.match(lines[k])
            if m is not None:
                names.append(m.group(1))
            t = indent_of(lines[k])
        k -= 1
    return ".".join(reversed(names))


class StdFile:
    """A std file's lines, the function chain enclosing each, and the chains of its functions."""

    def __init__(self, text: str) -> None:
        self.lines = text.split("\n")
        self.chains = [enclosing_fns(self.lines, i) for i in range(len(self.lines))]
        self.fns = sorted({self.chains[i] for i in range(len(self.lines)) if STD_FN_RE.match(self.lines[i])})

    def resolve(self, name: str) -> list[str]:
        """The function chains that ``name`` (a chain or a dotted suffix of one) names."""
        return [c for c in self.fns if c == name or c.endswith("." + name)]


_STD_FILES: dict[str, StdFile | None] = {}


def std_file(f: str) -> StdFile | None:
    """The StdFile of ``<std>/F`` (None if the standard library has no such file)."""
    if f not in _STD_FILES:
        try:
            _STD_FILES[f] = StdFile(read_source(os.path.join(STD_DIR, f[len(STD_PREFIX):])))
        except OSError:
            _STD_FILES[f] = None
    return _STD_FILES[f]


def normalize_location(f: str, line: int) -> int | str:
    """A reported diagnostic's location as an expectation spells it: for a line inside a function of a
    std file, the function chain; otherwise the line."""
    if not f.startswith(STD_PREFIX):
        return line
    sf = std_file(f)
    if sf is None or line < 1 or line > len(sf.lines) or sf.chains[line - 1] == "":
        return line
    return sf.chains[line - 1]


def resolve_std_location(f: str, code: str, loc: int | str, what: str) -> tuple[int | str, str]:
    """An expectation's location in std file ``f`` made canonical: ``fn NAME`` becomes the full chain,
    and the problem (TEST BUG) if there is one, else ``""``: no such file, a line out of range, a pinned
    line inside a function (it must be anchored), or a NAME that names no function or several."""
    sf = std_file(f)
    where = f"{what} {code} at {format_location(loc)} in {f}"
    if sf is None:
        return loc, f"{where}: no such file in the standard library"
    if isinstance(loc, int):
        if loc < 1 or loc > len(sf.lines):
            return loc, f"{where}: line out of range"
        chain = sf.chains[loc - 1]
        if chain != "":
            return loc, (f"{where}: the line is in a std function; anchor it so std edits do not move it "
                         f"(D-1482): `{code} at fn {chain} in {f}`")
        return loc, ""
    found = sf.resolve(loc)
    if len(found) == 1:
        return found[0], ""
    if len(found) == 0:
        return loc, f"{where}: no function `{loc}` in that file"
    return loc, f"{where}: `{loc}` names several functions; write one of " + ", ".join(found)


def format_location(loc: int | str) -> str:
    """``line 3`` or ``fn Box.new``."""
    if isinstance(loc, int):
        return f"line {loc}"
    return f"fn {loc}"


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


# ---------------------------------------------------------------------------
# Compiler output parsing

# `path:line:col: severity[CODE]: message` (diagnostics.render_short)
SHORT_DIAG_RE = re.compile(
    r"^(.+?):([0-9]+):([0-9]+): (error|warning|note)\[([A-Z][0-9]{4})\]: (.*)$"
)


class ShortDiag:
    def __init__(self, path: str, line: int, col: int, severity: str, code: str, message: str):
        self.path = path
        self.line = line
        self.col = col
        self.severity = severity
        self.code = code
        self.message = message


def parse_short_diagnostics(text: str) -> list[ShortDiag]:
    diags: list[ShortDiag] = []
    for raw in text.split("\n"):
        line = raw.rstrip("\r")
        m = SHORT_DIAG_RE.match(line)
        if m is None:
            continue
        diags.append(
            ShortDiag(
                m.group(1),
                int(m.group(2)),
                int(m.group(3)),
                m.group(4),
                m.group(5),
                m.group(6),
            )
        )
    return diags


def error_pairs(diags: list[ShortDiag]) -> set[tuple[str, int]]:
    """Distinct (code, line) pairs of the *errors* (warnings/notes ignored)."""
    pairs: set[tuple[str, int]] = set()
    for d in diags:
        if d.severity == "error":
            pairs.add((d.code, d.line))
    return pairs


def rel_file(path: str, root: str, cwd: str = ROOT) -> str:
    """A diagnostic's file relative to a test's directory (``/`` separated).
    Relative paths are relative to the compiler's working directory ``cwd``
    (ROOT, or a package test's directory)."""
    if path == "<unknown>":
        return path
    p = path
    if not os.path.isabs(p):
        p = os.path.join(cwd, p)
    p = os.path.normpath(p)
    rel = os.path.relpath(p, root)
    if rel.startswith(".."):
        std_rel = os.path.relpath(p, STD_DIR)
        if not std_rel.startswith(".."):
            return STD_PREFIX + std_rel.replace(os.sep, "/")
    return rel.replace(os.sep, "/")


def error_triples(diags: list[ShortDiag], root: str, cwd: str = ROOT,
                  severity: str = "error") -> set[tuple[str, str, int | str]]:
    """Distinct (file, code, line) of the diagnostics of ``severity``
    (errors by default); ``file`` relative to ``root``, a relative path in
    the output relative to the compiler's working directory ``cwd``; a std
    line inside a function is its function chain (D-1482)."""
    out: set[tuple[str, str, int | str]] = set()
    for d in diags:
        if d.severity == severity:
            f = rel_file(d.path, root, cwd)
            out.add((f, d.code, normalize_location(f, d.line)))
    return out


def format_errors(errors: set[tuple[str, str, int]], entry: str) -> str:
    """``L0001 at line 3, L0103 at line 5 in util.charmi`` (entry file first)."""
    first: list[tuple[str, str, int]] = []
    rest: list[tuple[str, str, int]] = []
    for t in errors:
        if t[0] == entry:
            first.append(t)
        else:
            rest.append(t)
    items = sorted(first, key=triple_key) + sorted(rest, key=triple_key)
    if len(items) == 0:
        return "(none)"
    return ", ".join(describe_error(f, code, line, entry) for f, code, line in items)


def output_diff(expected: str, actual: str) -> str:
    diff = difflib.unified_diff(
        expected.splitlines(keepends=True),
        actual.splitlines(keepends=True),
        fromfile="expected stdout",
        tofile="actual stdout",
    )
    out = []
    for d in diff:
        if d.endswith("\n"):
            out.append(d)
        else:
            out.append(d + "\n\\ No newline at end of output\n")
    return "".join(out)


def clip(text: str, max_lines: int = MAX_DETAIL_LINES) -> str:
    lines = text.rstrip("\n").split("\n")
    if len(lines) <= max_lines:
        return "\n".join(lines)
    head = lines[:max_lines]
    head.append(f"... ({len(lines) - max_lines} more lines)")
    return "\n".join(head)


def looks_like_crash(stderr: str) -> bool:
    """An uncaught Python exception (not an I0001 diagnostic, which carries its
    traceback in a note on purpose)."""
    return "Traceback (most recent call last)" in stderr and "[I0001]" not in stderr


def is_internal_error(stderr: str) -> bool:
    return "[I0001]" in stderr


# ---------------------------------------------------------------------------
# Discovery


class TestCase:
    """One test: a single ``.charmi`` file, or a package test directory
    (``root`` given, with ``charmi.toml``) built without FILE from its
    entry module ``path`` (D-088, D-108)."""

    def __init__(self, kind: str, path: str, tests_dir: str, root: str | None = None):
        self.kind = kind  # "run" | "reject"
        self.path = path  # the entry file, absolute
        self.multi = root is not None
        # Expected and reported files are named relative to `root`.
        self.root = root if root is not None else os.path.dirname(path)
        self.entry = os.path.relpath(path, self.root).replace(os.sep, "/")
        # Every source file of the test, relative to `root`, entry first.
        self.files: list[str] = [self.entry]
        if root is not None:
            self.files = [self.entry] + module_files(root, self.entry)
        # Display name and -k filter target, e.g. "reject/l0001_early_return.charmi"
        # or "run/pkg_imports/" (a package test).
        self.name = os.path.relpath(path, tests_dir).replace(os.sep, "/")
        if root is not None:
            self.name = os.path.relpath(root, tests_dir).replace(os.sep, "/") + "/"
        # The compiler's working directory: ROOT, or the package directory.
        self.cwd = self.root if root is not None else ROOT

    def target(self) -> list[str]:
        """The FILE argument: none for a package test (D-108)."""
        if self.multi:
            return []
        return [self.path]

    def compiler_flags(self) -> list[str]:
        """``--stdlib std`` for a package test with a ``std`` directory, and the words of a ``charmc.flags``
        sidecar (``--features tls --option max_players=3``: a package test's own build selection, 12f)."""
        flags: list[str] = []
        stdlib = os.path.join(self.root, STDLIB_NAME)
        if self.multi and os.path.isdir(stdlib):
            flags += ["--stdlib", STDLIB_NAME]
        sidecar = os.path.join(self.root, FLAGS_SIDECAR)
        if self.multi and os.path.isfile(sidecar):
            with open(sidecar, encoding="utf-8") as f:
                flags += f.read().split()
        return flags


def module_files(root: str, entry: str) -> list[str]:
    """The ``.charmi`` files under ``root`` except ``entry``, sorted."""
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in filenames:
            if fn.endswith(".charmi"):
                rel = os.path.relpath(os.path.join(dirpath, fn), root).replace(os.sep, "/")
                if rel != entry:
                    out.append(rel)
    out.sort()
    return out


def case_name(c: TestCase) -> str:
    return c.name


def package_entry(root: str) -> str:
    """The entry module file of the package test ``root`` (D-108): ``[package]
    main`` (default ``main``) in the first of ``[source] roots`` (default
    ``src``); "" if ``charmi.toml`` cannot be read."""
    import tomllib

    try:
        with open(os.path.join(root, MANIFEST_NAME), "rb") as f:
            data = tomllib.load(f)
    except (OSError, ValueError):
        return ""
    main = "main"
    src = "src"
    pkg = data.get("package")
    if isinstance(pkg, dict) and isinstance(pkg.get("main"), str):
        main = pkg["main"]
    source = data.get("source")
    if isinstance(source, dict):
        roots = source.get("roots")
        if isinstance(roots, list) and len(roots) > 0 and isinstance(roots[0], str):
            src = roots[0]
    return os.path.join(root, src, *main.split(".")) + ".charmi"


# A line declaring a program entry point (a test file missing its directives).
MAIN_RE = re.compile(r"^\s*pub\s+fn\s+main\s*\(")


def is_test_file(path: str) -> bool:
    """True if the ``.charmi`` file ``path`` (not inside a multi-file test)
    is a single-file test: it has an ``// expect-*`` directive, or it
    declares ``pub fn main(`` (then the missing directives are a TEST BUG).
    Any other file is a helper module that tests import (decisions D-088).
    An unreadable file counts as a test, so the failure is reported."""
    try:
        text = read_source(path)
    except OSError:
        return True
    for line in text.split("\n"):
        if DIRECTIVE_RE.match(line) is not None or MAIN_RE.match(line) is not None:
            return True
    return False


def has_directives(exp: Expectations) -> bool:
    return (exp.output is not None or exp.has_exit or len(exp.errors) > 0 or len(exp.other_errors) > 0
            or len(exp.problems) > 0 or exp.has_run_directives())


def discover(tests_dir: str = TESTS_DIR) -> list[TestCase]:
    """Every test below ``tests_dir/run`` and ``tests_dir/reject``: a
    directory with ``charmi.toml`` is one package test (nothing below it
    is a test of its own); any other ``.charmi`` file is a single-file
    test if ``is_test_file`` says so (decisions D-088, D-108)."""
    cases: list[TestCase] = []
    for kind in ("run", "reject", "test"):
        base = os.path.join(tests_dir, kind)
        found: list[TestCase] = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            if dirpath != base and MANIFEST_NAME in filenames:
                # A package test: nothing below it is a test of its own.
                found.append(TestCase(kind, package_entry(dirpath), tests_dir, dirpath))
                dirnames[:] = []
                continue
            for fn in filenames:
                path = os.path.join(dirpath, fn)
                if fn.endswith(".charmi") and is_test_file(path):
                    found.append(TestCase(kind, path, tests_dir))
        found.sort(key=case_name)
        for c in found:
            cases.append(c)
    return cases


def select(cases: list[TestCase], filters: list[str]) -> list[TestCase]:
    if len(filters) == 0:
        return cases
    out = []
    for c in cases:
        for f in filters:
            if f in c.name:
                out.append(c)
                break
    return out


# ---------------------------------------------------------------------------
# Running


class Options:
    def __init__(self) -> None:
        self.compiler: list[str] = []
        # Forked compiles (tests/forkserver.py) when ``compiler`` is the
        # default; None: a ``compiler`` process per compile.
        self.server: object = None
        self.server_tmp = ""  # where the forked compiles' output files go
        self.compile_timeout = DEFAULT_COMPILE_TIMEOUT
        self.run_timeout = DEFAULT_RUN_TIMEOUT
        self.verbose = False
        self.lint_only = False
        self.known: dict[str, str] = {}  # tests/known_failures.txt under charmc (D-1374)
        # Extra `build` flags per build of a run test (``--variants``).
        self.variants: list[list[str]] = [[]]
        # ``--also-variants``: flag sets each run/test case is also built
        # with, from the same front end as its default build, reported as a
        # second list of results (what a ``--variants`` run of them prints).
        self.also_variants: list[list[str]] = []
        # ``--sample-seed``: when set, a case builds with some of ``also_variants`` only (``sample_variants``).
        self.sample_seed = ""
        # ``--no-shared-front-end``: a compile per flag set, as before.
        self.share_front_end = True
        # ``--check-front-unchanged``: each shared front end is digested
        # before and after every back end (tests/front_digest.py).
        self.check_front = False
        # ``--trap-audit``: the -O0 IR of the run programs
        # ``trap_audit_hook.corpus_audits`` names is trap-audited.
        self.trap_audit = False
        # ``--cache-twice`` (phase 7c, D-440): every run/reject/test case is
        # judged twice, the second time from the build cache; the two results
        # must be the same.  ``cache_twice_debug`` names the one run case
        # that is also built with ``-g`` both times.
        self.cache_twice = False
        self.cache_twice_debug = ""
        # Variables added to each compiler run's environment (``--cache-twice``'s
        # third build: ``CHARMI_CACHE_ONLY=ast,check,obj``).
        self.compiler_env: dict[str, str] = {}
        # ``--cache-twice``'s remote leg (phase 12l, D-2090): every Nth case
        # (by a stable hash of its name; 0: none, 1: all) is also built by a
        # writer and then by a reader of a ``file://`` remote, each with an
        # empty local cache of its own; the results must be the same.
        self.remote_every = REMOTE_EVERY


class Result:
    def __init__(self, case: TestCase, status: str, detail: str = ""):
        self.case = case
        self.status = status
        self.detail = detail


def read_source(path: str) -> str:
    with open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


class ProcResult:
    def __init__(self) -> None:
        self.returncode = 0
        self.timed_out = False
        self.start_error = ""  # non-empty if the process could not be started
        self.stdout = ""
        self.stderr = ""

    def describe(self) -> str:
        if self.start_error != "":
            return self.start_error
        if self.timed_out:
            return "timed out"
        if self.returncode < 0:
            return f"killed by signal {-self.returncode}"
        return f"exit status {self.returncode}"


def compiler_env() -> dict[str, str]:
    """The environment for compiler runs: ``ROOT`` on ``PYTHONPATH``, so
    ``charmc`` works from a package test's directory (D-108)."""
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = ROOT if old == "" else ROOT + os.pathsep + old
    return env


COMPILER_ENV = compiler_env()

# The default of ``--cache-twice-remote``: one case in 16 (the leg is two
# cold builds, so every case would double the stage's time).
REMOTE_EVERY = 16


def run_compiler(opts: Options, args: list[str], timeout: float, cwd: str,
                 hooks: dict | None = None) -> ProcResult:
    """``opts.compiler ARGS`` in ``cwd``: forked from the compile server
    when there is one (the same output and exit status), else a process.
    With ``hooks`` (the default compiler only), the compile process first
    installs them (tests/corpus_hooks.py)."""
    env = None
    if len(opts.compiler_env) > 0:
        env = dict(COMPILER_ENV)
        env.update(opts.compiler_env)
    if opts.server is None:
        if hooks is not None:
            return run_process([sys.executable, os.path.join(TESTS_DIR, "corpus_hooks.py"), json.dumps(hooks)] + args,
                               timeout, cwd, env=env)
        return run_process(opts.compiler + args, timeout, cwd, env=env)
    t0 = time.monotonic()
    extra = opts.compiler_env if len(opts.compiler_env) > 0 else None
    out = opts.server.run(args, cwd, timeout, opts.server_tmp, hooks, extra)  # type: ignore[attr-defined]
    times = os.environ.get("CHARMI_SHARD_TIMES", "")
    if times != "":
        with open(times, "a", encoding="utf-8") as f:
            f.write(f"{time.monotonic() - t0:.1f}\tcompile {' '.join(args[:2])}\t\t{out.cpu:.1f}\n")
    res = ProcResult()
    res.returncode = out.returncode
    res.timed_out = out.timed_out
    res.start_error = out.start_error
    res.stdout = out.stdout
    res.stderr = out.stderr
    return res


def run_process(argv: list[str], timeout: float, cwd: str, stdin: str | None = None,
                env: dict[str, str] | None = None) -> ProcResult:
    """Run ``argv``; ``stdin`` is fed to it (None: /dev/null, so nothing
    can wait for input), ``env`` replaces the environment (D-263)."""
    res = ProcResult()
    try:
        if stdin is None:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                env=env if env is not None else COMPILER_ENV,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
        else:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                env=env if env is not None else COMPILER_ENV,
                input=stdin.encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
    except subprocess.TimeoutExpired as e:
        res.timed_out = True
        if e.stdout:
            res.stdout = e.stdout.decode("utf-8", "replace")
        if e.stderr:
            res.stderr = e.stderr.decode("utf-8", "replace")
        return res
    except OSError as e:
        res.start_error = f"cannot execute {argv[0]}: {e}"
        return res
    res.returncode = proc.returncode
    res.stdout = proc.stdout.decode("utf-8", "replace")
    res.stderr = proc.stderr.decode("utf-8", "replace")
    return res


def command_line(argv: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)


class CaseSpec:
    """What a test's files say: ``exp`` (the entry file's directives),
    ``expected`` errors and ``warnings`` as (file, code, line) with
    ``file`` relative to the test's root, and the header ``problems``
    (TEST BUG if any)."""

    def __init__(self, exp: Expectations) -> None:
        self.exp = exp
        self.expected: set[tuple[str, str, int]] = set()
        self.warnings: set[tuple[str, str, int]] = set()
        self.problems: list[str] = []


def load_case(case: TestCase) -> CaseSpec:
    """Read and lint a test's files (OSError if one cannot be read)."""
    spec = load_case_files(case)
    for f, code, line, _text in spec.exp.messages:
        key = (f if f is not None else case.entry, code, line)
        if key not in spec.expected and key not in spec.warnings:
            spec.problems.append(f"expect-message {describe_error(key[0], code, line, case.entry)} has no "
                                 f"matching `// expect-error:` or `// expect-warning:` line")
    return spec


def load_case_files(case: TestCase) -> CaseSpec:
    text = read_source(case.path)
    exp = parse_expectations(text)
    spec = CaseSpec(exp)
    for code, line in exp.errors:
        spec.expected.add((case.entry, code, line))
    for code, line in exp.warnings:
        spec.warnings.add((case.entry, code, line))
    if not case.multi:
        spec.problems = lint_expectations(case.kind, exp, len(text.split("\n")))
        for f, code, line in exp.other_errors:
            if f.startswith(STD_PREFIX):
                spec.expected.add((f, code, line))
        if not has_directives(exp):
            spec.problems.append("a test needs an `// expect-*` directive (`// expect-exit: 0` for a run test "
                                 "with no output); a file without one and without `pub fn main` is a helper "
                                 "module, not a test (decisions D-088)")
        return spec
    spec.problems = list(exp.problems)
    for f, code, line in exp.other_errors:
        spec.expected.add((f, code, line))
    for f, code, line in exp.other_warnings:
        spec.warnings.add((f, code, line))
    marked: set[tuple[str, str, int]] = set()
    for code, line in exp.markers:
        marked.add((case.entry, code, line))
    line_counts: dict[str, int] = {case.entry: len(text.split("\n"))}
    for rel in case.files[1:]:
        mtext = read_source(os.path.join(case.root, rel))
        mexp = parse_expectations(mtext)
        line_counts[rel] = len(mtext.split("\n"))
        for p in mexp.problems:
            spec.problems.append(f"{rel}: {p}")
        if (mexp.output is not None or mexp.has_exit or len(mexp.errors) > 0
                or len(mexp.other_errors) > 0 or len(mexp.warnings) > 0 or len(mexp.other_warnings) > 0):
            spec.problems.append(f"{rel}: `// expect-*` directives belong in the entry module {case.entry}")
        for code, line in mexp.markers:
            marked.add((rel, code, line))
    # The manifest of a package test may carry errors too (D0xx): `# <- CODE` markers in charmi.toml.
    mpath = os.path.join(case.root, MANIFEST_NAME)
    if os.path.isfile(mpath):
        with open(mpath, encoding="utf-8") as mf:
            mlines = mf.read().split("\n")
        line_counts[MANIFEST_NAME] = len(mlines)
        for lineno, mline in enumerate(mlines, 1):
            mm = TOML_MARKER_RE.search(mline)
            if mm is not None:
                for code in CODE_RE.findall(mm.group(1)):
                    marked.add((MANIFEST_NAME, code, lineno))
    spec.problems += lint_errors(case.kind, exp, spec.expected, marked, line_counts, case.entry, spec.warnings)
    return spec


def run_case(case: TestCase, opts: Options) -> Result:
    return run_case_also(case, opts)[0]


def run_case_also(case: TestCase, opts: Options) -> tuple[Result, Result | None]:
    """The result of ``case``, and for a run/test case with
    ``opts.also_variants`` its result over those flag sets (else None).
    With ``--cache-twice`` the case is judged three times and the results must
    agree: the second build is served by the build cache, the third runs the
    front end again and takes LLVM's output from ``obj`` (and, once phase 12b
    has it, the CIR checkers' results from ``check``), so everything the
    test's directives check (``expect-error``, ``// <-``, ``expect-output``)
    must hold on a hit exactly as on a miss."""
    if not opts.cache_twice:
        return run_case_once(case, opts)
    if case.name == opts.cache_twice_debug:
        opts = copy.copy(opts)
        opts.variants = opts.variants + [["-g"]]  # one case also with DWARF (D-440)
    first, first_more = run_case_once(case, opts)
    second, second_more = run_case_once(case, opts)
    # The third build runs the front end again with the `build` namespace off:
    # the object comes from `obj` (and the CIR checkers' results from `check`
    # once phase 12b has it, D-446).
    third_opts = copy.copy(opts)
    third_opts.compiler_env = dict(opts.compiler_env)
    third_opts.compiler_env["CHARMI_CACHE_ONLY"] = "ast,check,obj"
    third, third_more = run_case_once(case, third_opts)
    legs = [(first, second, "second build"), (first_more, second_more, "second build (variants)"),
            (first, third, "third build (front end again, object from `obj`)"),
            (first_more, third_more, "third build (variants, object from `obj`)")]
    if remote_leg_selected(case, opts):
        legs += remote_leg(case, opts, first, first_more)
    for a, b, what in legs:
        if a is None or b is None:
            continue
        if a.status != b.status or same_tmp(a.detail) != same_tmp(b.detail):
            detail = (f"the {what} (from the build cache) differs from the first:\n"
                      f"first: {a.status}\n{a.detail}\nlater: {b.status}\n{b.detail}")
            return Result(case, FAIL, detail), first_more
    return first, first_more


def remote_leg_selected(case: TestCase, opts: Options) -> bool:
    """Whether ``case`` also takes the remote leg: every ``opts.remote_every``-th case by a stable hash."""
    return opts.remote_every > 0 and zlib.crc32(case.name.encode("utf-8")) % opts.remote_every == 0


def remote_leg(case: TestCase, opts: Options, first: Result, first_more: Result | None) -> list:
    """The remote leg of ``--cache-twice`` (phase 12l): a writer, then a reader, of a ``file://`` remote in a
    temporary directory, each with its own empty local cache; their results join the comparison with the first
    build's (a remote hit is byte for byte a local compile: spec 8.7, D-440)."""
    out = []
    with tempfile.TemporaryDirectory(prefix="charmi-remote-leg-") as d:
        remote = os.path.join(d, "remote")
        os.mkdir(remote)
        for who, write in (("writer", True), ("reader", False)):
            leg = copy.copy(opts)
            leg.compiler_env = dict(opts.compiler_env)
            leg.compiler_env["XDG_CACHE_HOME"] = os.path.join(d, "xdg-" + who)
            leg.compiler_env["CHARMI_REMOTE_CACHE"] = "file://" + remote
            leg.compiler_env["CHARMI_REMOTE_CACHE_WRITE"] = "1" if write else "0"
            leg.compiler_env.pop("CHARMI_CACHE_ONLY", None)
            got, got_more = run_case_once(case, leg)
            out.append((first, got, f"remote {who} build (file:// remote, empty local cache)"))
            out.append((first_more, got_more, f"remote {who} build (variants)"))
    return out


def same_tmp(text: str) -> str:
    """``text`` with the name of each build's temporary directory made the same."""
    return re.sub(r"charmi-test-[A-Za-z0-9_]+", "charmi-test-DIR", text)


def run_case_once(case: TestCase, opts: Options) -> tuple[Result, Result | None]:
    if opts.sample_seed != "" and len(opts.also_variants) > 0:
        opts = copy.copy(opts)
        opts.also_variants = sample_variants(case.name, opts.also_variants, opts.sample_seed)
    also = (case.kind == "run" or case.kind == "test") and len(opts.also_variants) > 0
    if case.path == "":
        r = Result(case, TEST_BUG, f"cannot read the {MANIFEST_NAME} of this package test")
        return r, (r if also else None)
    if case.multi and not os.path.isfile(case.path):
        r = Result(case, TEST_BUG, f"the entry module {case.entry} of this package test does not exist")
        return r, (r if also else None)
    try:
        spec = load_case(case)
    except OSError as e:
        r = Result(case, TEST_BUG, f"cannot read test file: {e}")
        return r, (r if also else None)
    if len(spec.problems) > 0:
        r = Result(case, TEST_BUG, "\n".join(spec.problems))
        return r, (r if also else None)
    if opts.lint_only:
        r = Result(case, PASS, "headers ok")
        return r, (r if also else None)
    if len(spec.exp.bindgens) > 0 and skip_bindgen():
        r = Result(case, PASS, "skipped: CHARMI_SKIP_BINDGEN=1 (needs libclang)")
        return r, (r if also else None)
    why = host_skip(spec.exp)
    if why != "":
        r = Result(case, PASS, why)
        return r, (r if also else None)
    if case.kind == "run" or case.kind == "test":
        if not also:
            return with_messages(case, spec, opts, run_run_test(case, spec, opts, opts.variants)), None
        sets = opts.variants + opts.also_variants
        n = len(opts.variants)
        with tempfile.TemporaryDirectory(prefix="charmi-test-") as tmp:
            builds = compile_variants(case, opts, sets, tmp, None)
            main = judge_variants(case, spec, opts, opts.variants, builds[:n])
            more = judge_variants(case, spec, opts, opts.also_variants, builds[n:])
        return with_messages(case, spec, opts, main), more
    return with_messages(case, spec, opts, run_reject_test(case, spec, opts)), None


def timed_case(case: TestCase, opts: Options) -> tuple[Result, Result | None]:
    """``run_case_also`` with a job server token (tests/jobserver.py); with
    ``CHARMI_SHARD_TIMES=FILE``, its seconds appended to FILE
    ("SECONDS<TAB>CASE")."""
    t0 = time.monotonic()
    try:
        with jobserver.token(low=True):
            return run_case_also(case, opts)
    finally:
        path = os.environ.get("CHARMI_SHARD_TIMES", "")
        if path != "":
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{time.monotonic() - t0:.1f}\tcorpus {case.name}\n")


def run_run_test(case: TestCase, spec: CaseSpec, opts: Options, sets: list[list[str]]) -> Result:
    """Build and run ``case`` once per flag set of ``sets``; the first
    failure is the result."""
    with tempfile.TemporaryDirectory(prefix="charmi-test-") as tmp:
        return judge_variants(case, spec, opts, sets, compile_variants(case, opts, sets, tmp))


def judge_variants(case: TestCase, spec: CaseSpec, opts: Options, sets: list[list[str]],
                   builds: list["Build"]) -> Result:
    details: list[str] = []
    for flags, b in zip(sets, builds):
        r = judge_variant(case, spec, opts, flags, b)
        if r.status != PASS:
            if len(sets) > 1:
                r.detail = "with build flags `" + " ".join(flags) + "`:\n" + r.detail
            return r
        details.append(r.detail)
    return Result(case, PASS, "\n".join(details))


class Build:
    """One flag set's compile of a run/test case: the command line it
    stands for (``cmd``), what the compiler printed and exited with
    (``comp``), and for ``build`` the executable it was asked to write and
    the directory the program runs in."""

    def __init__(self, cmd: str, comp: ProcResult, exe: str, run_dir: str) -> None:
        self.cmd = cmd
        self.comp = comp
        self.exe = exe
        self.run_dir = run_dir


def variant_argv(case: TestCase, opts: Options, flags: list[str], exe: str) -> list[str]:
    """The compiler arguments of one flag set's compile (without
    ``opts.compiler``): ``build ... -o EXE`` for a run test, ``test ...``
    for a `tests/test` case."""
    if case.kind == "test":
        return ["test"] + case.target() + ["--error-format=short"] + flags + case.compiler_flags()
    return ["build"] + case.target() + ["-o", exe, "--error-format=short"] + flags + case.compiler_flags()


def compile_timeout(case: TestCase, opts: Options) -> float:
    """Seconds one flag set's compile may take (``charmc test`` runs the
    tests too)."""
    if case.kind == "test":
        return opts.compile_timeout + opts.run_timeout
    return opts.compile_timeout


def c_compiler() -> list[str]:
    cc = os.environ.get("CC", "").strip()
    if cc:
        return cc.split()
    if shutil.which("clang") is not None:
        return ["clang"]
    return ["cc"]


def c_objects(case: TestCase, sets: list[list[str]], tmp: str) -> tuple[list[list[str]], str]:
    """The `// c-source:` files of ``case`` (phase 6a, D-338) compiled with
    ``cc -c`` at each flag set's -O level (-g too): per set the
    ``--link-arg=OBJ`` words to add, and the compiler's output if a C file
    failed to compile ("" otherwise)."""
    try:
        exp = parse_expectations(read_source(case.path))
    except OSError:
        return [[] for _ in sets], ""
    if len(exp.c_sources) == 0:
        return [[] for _ in sets], ""
    base = os.path.dirname(case.path)
    out: list[list[str]] = []
    made: dict[str, str] = {}
    for flags in sets:
        level = "-O0"
        debug = False
        for f in flags:
            if f in ("-O0", "-O2", "-Os"):
                level = f
            elif f == "-g":
                debug = True
            elif f == "-g0":
                debug = False
        words: list[str] = []
        for k, src in enumerate(exp.c_sources):
            key = f"{k}{level}{'-g' if debug else ''}"
            obj = made.get(key)
            if obj is None:
                obj = os.path.join(tmp, f"c{key}.o")
                cmd = c_compiler() + ["-c", "-fPIC", level, os.path.join(base, src), "-o", obj]
                if debug:
                    cmd.append("-g")
                try:
                    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                          timeout=60 * TIMEOUT_SCALE)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    return out, f"$ {' '.join(cmd)}\n{exc}"
                if proc.returncode != 0:
                    return out, f"$ {' '.join(cmd)}\n{proc.stdout}"
                made[key] = obj
            words.append("--link-arg=" + obj)
        out.append(words)
    return out, ""


HOST_NAMES = ("x86_64", "aarch64", "linux", "macos", "wasm32", "wasi")


def host_names() -> tuple[str, str]:
    """(architecture, OS) of this machine, as `// run-hosts:` names them."""
    import platform
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    return arch, ("macos" if sys.platform == "darwin" else "linux")


def host_skip(exp: Expectations, host: tuple[str, str] | None = None) -> str:
    """Why ``exp``'s `// run-hosts:` skips the test here ("" to run it)."""
    if len(exp.hosts) == 0:
        return ""
    if host is None:
        host = host_names()
    if host[0] in exp.hosts or host[1] in exp.hosts:
        return ""
    return f"skipped: `// run-hosts: {' '.join(exp.hosts)}` (this host is {host[0]} {host[1]})"


def skip_bindgen() -> bool:
    """CHARMI_SKIP_BINDGEN=1: tests that need libclang are skipped (and say
    so), never silently otherwise (phase 6b, D-340)."""
    return os.environ.get("CHARMI_SKIP_BINDGEN", "") == "1"


def system_header(path: str, isfile=os.path.isfile, sdk_path=None) -> str:
    """``path`` (an absolute `// c-bindgen:` header such as
    ``/usr/include/zlib.h``), or on macOS -- whose system headers live in the
    SDK, not ``/usr/include`` -- the same header under ``xcrun
    --show-sdk-path`` when only that exists (decisions D-516)."""
    if isfile(path) or not path.startswith("/usr/include/"):
        return path
    if sdk_path is None:
        sdk_path = macos_sdk_path
    sdk = sdk_path()
    if sdk != "":
        cand = sdk.rstrip("/") + path
        if isfile(cand):
            return cand
    return path


def macos_sdk_path() -> str:
    """``xcrun --show-sdk-path`` on macOS, else ""."""
    if sys.platform != "darwin" or shutil.which("xcrun") is None:
        return ""
    try:
        p = subprocess.run(["xcrun", "--show-sdk-path"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def bindgen_modules(case: TestCase, tmp: str, opts: Options) -> tuple[list[str], str]:
    """Run the `// c-bindgen:` directives of ``case`` (phase 6b, D-340):
    the compiler flags that find the generated modules (``-I DIR``), and
    bindgen's output if one failed ("" otherwise)."""
    try:
        exp = parse_expectations(read_source(case.path))
    except OSError:
        return [], ""
    if len(exp.bindgens) == 0:
        return [], ""
    out_dir = os.path.join(tmp, "bindgen")
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.dirname(case.path)
    for words in exp.bindgens:
        args = list(words)
        if not os.path.isabs(args[0]):
            args[0] = os.path.join(base, args[0])
        else:
            args[0] = system_header(args[0])
        for k in range(len(args) - 1):
            if args[k] == "-o":
                args[k + 1] = os.path.join(out_dir, args[k + 1])  # a module path below the root: `c/zlib.charmi`
                os.makedirs(os.path.dirname(args[k + 1]), exist_ok=True)
        argv = list(opts.compiler) + ["bindgen"] + args
        res = run_process(argv, 120, ROOT)
        if res.timed_out or res.start_error != "" or res.returncode != 0:
            return [], f"$ {command_line(argv)}\n{res.start_error}{res.stdout}{res.stderr}"
    return ["-I", out_dir], ""


def compile_variants(case: TestCase, opts: Options, sets: list[list[str]], tmp: str,
                     hooks: dict | None = None) -> list[Build]:
    """Compile ``case`` once per flag set into ``tmp``.  With several sets
    the front end runs once (``charmc build|test --variants``): every
    set's output and exit status are what its own compile prints and exits
    with, which ``judge_variant`` checks as before (and, with ``hooks``,
    that compile also runs those checks: tests/corpus_hooks.py).
    `// c-source:` objects join each set as `--link-arg=OBJ` (phase 6a,
    D-338)."""
    extra, c_error = c_objects(case, sets, tmp)
    if c_error != "":
        failed: list[Build] = []
        for flags in sets:
            comp = ProcResult()
            comp.returncode = 2
            comp.stderr = "the `// c-source:` helper did not compile:\n" + c_error
            failed.append(Build("cc", comp, "", tmp))
        return failed
    bind_flags, bind_error = bindgen_modules(case, tmp, opts)
    if bind_error != "":
        failed = []
        for flags in sets:
            comp = ProcResult()
            comp.returncode = 2
            comp.stderr = "the `// c-bindgen:` bindings were not generated:\n" + bind_error
            failed.append(Build("bindgen", comp, "", tmp))
        return failed
    with_c: list[list[str]] = []
    for k, flags in enumerate(sets):
        with_c.append(list(flags) + extra[k])
    sets = with_c
    builds: list[Build] = []
    if len(sets) == 1 or not opts.share_front_end:
        for k, flags in enumerate(sets):
            d = tmp if len(sets) == 1 else os.path.join(tmp, str(k))
            os.makedirs(d, exist_ok=True)
            exe = os.path.join(d, "a.out")
            args = variant_argv(case, opts, flags, exe) + bind_flags
            comp = run_compiler(opts, args, compile_timeout(case, opts), case.cwd)
            builds.append(Build(command_line(opts.compiler + args), comp, exe, d))
        return builds
    vdir = os.path.join(tmp, "variants")
    args = [case.kind if case.kind == "test" else "build"] + case.target() + ["--error-format=short", "--variants",
                                                                              ";".join(" ".join(f) for f in sets),
                                                                              "-o", vdir] + case.compiler_flags()
    args += bind_flags
    whole = run_compiler(opts, args, compile_timeout(case, opts) * len(sets), case.cwd, hooks)
    for k, flags in enumerate(sets):
        base = os.path.join(vdir, str(k))
        exe = os.path.join(base, "a.out")
        try:
            for name in os.listdir(base):
                if not name.endswith(".dSYM"):  # macOS: a -g build's debug information beside it
                    exe = os.path.join(base, name)
            # one program name for every build (a usage line prints argv[0]): what the other builds call it
            if os.path.basename(exe) != "a.out" and not os.path.isdir(exe):
                os.replace(exe, os.path.join(base, "a.out"))
                exe = os.path.join(base, "a.out")
        except OSError:
            pass
        cmd = command_line(opts.compiler + variant_argv(case, opts, flags, os.path.join(base, "a.out")))
        comp = ProcResult()
        status = read_file(base + ".status")
        if status is not None and status.strip().lstrip("-").isdigit():
            comp.returncode = int(status.strip())
            comp.stdout = read_file(base + ".stdout") or ""
            comp.stderr = read_file(base + ".stderr") or ""
        elif whole.timed_out:
            comp.timed_out = True
        else:
            # Stopped before this set (a usage error, an unreadable
            # charmi.toml, a crash): what the compiler printed, as a compile
            # with only this set's flags would have.
            comp = whole
        builds.append(Build(cmd, comp, exe, base))
    return builds


def read_file(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return None


def judge_variant(case: TestCase, spec: CaseSpec, opts: Options, flags: list[str], b: Build) -> Result:
    if case.kind == "test":
        return judge_test_variant(case, spec, opts, b)
    return judge_run_variant(case, spec, opts, b)


def judge_test_variant(case: TestCase, spec: CaseSpec, opts: Options, b: Build) -> Result:
    """A `tests/test` case (phase 5a, D-217): ``charmc test`` prints the
    report the case expects and exits with its status."""
    exp = spec.exp
    expected_out = exp.output if exp.output is not None else ""
    cmd = b.cmd
    timeout = compile_timeout(case, opts)
    comp = b.comp
    if comp.timed_out:
        return Result(case, FAIL, f"`charmc test` timed out after {timeout:g}s\n$ {cmd}\nstdout so far:\n"
                      + clip(comp.stdout))
    if comp.start_error != "":
        return Result(case, FAIL, comp.start_error)
    if looks_like_crash(comp.stderr) or is_internal_error(comp.stderr):
        return Result(case, FAIL, f"compiler crashed or reported I0001 ({comp.describe()})\n$ {cmd}\n"
                      + clip(comp.stderr + comp.stdout))
    reported = parse_short_diagnostics(comp.stderr)
    warned = error_triples(reported, case.root, case.cwd, "warning")
    errors = error_triples(reported, case.root, case.cwd)
    msgs: list[str] = []
    if warned != spec.warnings:
        msgs += compare_sets("warnings", spec.warnings, warned, case.entry)
    if errors != spec.expected:
        msgs += compare_sets("errors", spec.expected, errors, case.entry)
    if comp.stdout != expected_out:
        msgs.append("stdout differs:\n" + clip(output_diff(expected_out, comp.stdout)))
    if comp.returncode != exp.exit_code:
        msgs.append(f"expected exit status {exp.exit_code}, got {comp.describe()}")
    if len(msgs) > 0:
        if comp.stderr.strip() != "":
            msgs.append("stderr:\n" + clip(comp.stderr))
        return Result(case, FAIL, "\n".join(msgs + [f"$ {cmd}"]))
    return Result(case, PASS, f"$ {cmd}\n{comp.describe()}")


def judge_run_variant(case: TestCase, spec: CaseSpec, opts: Options, b: Build) -> Result:
    exp = spec.exp
    expected_out = exp.output if exp.output is not None else ""
    exe = b.exe
    cmd = b.cmd
    comp = b.comp
    if comp.timed_out:
        return Result(case, FAIL, f"compiler timed out after {opts.compile_timeout:g}s\n$ {cmd}")
    if comp.start_error != "" or comp.returncode != 0 or not os.path.isfile(exe):
        what = "compile failed"
        if looks_like_crash(comp.stderr):
            what = "compiler crashed"
        elif is_internal_error(comp.stderr):
            what = "internal compiler error (I0001)"
        elif comp.returncode == 0:
            what = "compiler reported success but wrote no executable"
        detail = f"{what} ({comp.describe()})\n$ {cmd}"
        if (comp.stderr + comp.stdout).strip() != "":
            detail = detail + "\n" + clip(comp.stderr + comp.stdout)
        return Result(case, FAIL, detail)
    warned = error_triples(parse_short_diagnostics(comp.stderr), case.root, case.cwd, "warning")
    if warned != spec.warnings:
        return Result(case, FAIL, "\n".join(compare_sets("warnings", spec.warnings, warned, case.entry)
                                            + [f"$ {cmd}", clip(comp.stderr)]))
    penv: dict[str, str] | None = None
    if len(exp.run_env) > 0:
        penv = dict(COMPILER_ENV)
        for k, v in exp.run_env:
            penv[k] = v
    run_timeout = opts.run_timeout
    if exp.run_timeout is not None:
        run_timeout = max(run_timeout, exp.run_timeout * TIMEOUT_SCALE)
    prog = run_process([exe] + exp.run_args, run_timeout, b.run_dir, exp.stdin, penv)
    if prog.start_error != "":
        return Result(case, FAIL, prog.start_error)
    if prog.timed_out:
        return Result(
            case,
            FAIL,
            f"program timed out after {run_timeout:g}s\nstdout so far:\n{clip(prog.stdout)}",
        )
    msgs: list[str] = []
    if prog.stdout != expected_out:
        msgs.append("stdout differs:\n" + clip(output_diff(expected_out, prog.stdout)))
    if prog.returncode != exp.exit_code:
        msgs.append(f"expected exit status {exp.exit_code}, got {prog.describe()}")
    if exp.stderr is not None and prog.stderr != exp.stderr:
        msgs.append("stderr differs:\n" + clip(output_diff(exp.stderr, prog.stderr)))
    if len(msgs) > 0:
        if prog.stderr.strip() != "" and exp.stderr is None:
            msgs.append("program stderr:\n" + clip(prog.stderr))
        return Result(case, FAIL, "\n".join(msgs))
    detail = f"$ {cmd}\n{prog.describe()}"
    if opts.verbose and prog.stdout != "":
        detail = detail + "\nstdout:\n" + clip(prog.stdout)
    return Result(case, PASS, detail)


# `error[CODE]: message` and `  --> path:line:col` of the human format (phase 11a).
HUMAN_HEAD_RE = re.compile(r"^(error|warning)\[([A-Z][0-9]{4})\]: ")
HUMAN_AT_RE = re.compile(r"^\s*--> (.+?):([0-9]+):([0-9]+)\s*$")


class HumanDiag:
    def __init__(self, severity: str, code: str, text: str) -> None:
        self.severity = severity
        self.code = code
        self.text = text  # the whole block: message, labels, notes, help
        self.path = ""
        self.line = 0


def parse_human_diagnostics(text: str) -> list[HumanDiag]:
    """The diagnostics of ``charmc``'s human rendering; a block runs from its
    `error[CODE]:` line to the next one; its primary span is its first `-->`."""
    out: list[HumanDiag] = []
    lines: list[str] = []
    for raw in text.split("\n") + ["error[X0000]: end"]:
        line = raw.rstrip("\r")
        m = HUMAN_HEAD_RE.match(line)
        if m is not None:
            if len(out) > 0 and out[-1].text == "":
                out[-1].text = "\n".join(lines)
            lines = [line]
            out.append(HumanDiag(m.group(1), m.group(2), ""))
            continue
        lines.append(line)
        if len(out) > 0:
            at = HUMAN_AT_RE.match(line)
            if at is not None and out[-1].path == "":
                out[-1].path = at.group(1)
                out[-1].line = int(at.group(2))
    out.pop()
    return out


def message_problems(case: TestCase, spec: CaseSpec, shown: str) -> list[str]:
    """The ``expect-message`` lines of ``spec`` that the human rendering ``shown`` does not satisfy."""
    diags = parse_human_diagnostics(shown)
    msgs: list[str] = []
    for f, code, line, text in spec.exp.messages:
        want = f if f is not None else case.entry
        there = [d for d in diags if d.code == code and rel_file(d.path, case.root, case.cwd) == want
                 and normalize_location(want, d.line) == line]
        if len(there) == 0:
            msgs.append(f"expect-message {describe_error(want, code, line, case.entry)}: no such diagnostic in the "
                        f"human output")
        elif not any(text in d.text for d in there):
            msgs.append(f"expect-message {describe_error(want, code, line, case.entry)}: `{text}` is not in the "
                        f"diagnostic:\n" + "\n".join(d.text for d in there))
    return msgs


def with_messages(case: TestCase, spec: CaseSpec, opts: Options, r: Result) -> Result:
    """``r``, unless it passed and the case has `// expect-message:` lines: then one more compile (``check``,
    or ``build`` when a backend error is expected) renders the diagnostics in the human format and every
    message text must occur in its diagnostic (the message, a label, a note or the help)."""
    if r.status != PASS or len(spec.exp.messages) == 0:
        return r
    with tempfile.TemporaryDirectory(prefix="charmi-test-") as tmp:
        bind_flags, bind_error = bindgen_modules(case, tmp, opts)
        if bind_error != "":
            return Result(case, FAIL, "the `// c-bindgen:` bindings were not generated:\n" + bind_error)
        if needs_backend(spec.expected):
            argv = opts.compiler + ["build"] + case.target() + ["-o", os.path.join(tmp, "a.out")]
        else:
            argv = opts.compiler + ["check"] + case.target()
        argv = argv + case.compiler_flags() + bind_flags
        comp = run_compiler(opts, argv[len(opts.compiler):], opts.compile_timeout, case.cwd)
    if comp.timed_out or comp.start_error != "":
        return Result(case, FAIL, comp.start_error or f"compiler timed out after {opts.compile_timeout:g}s")
    msgs = message_problems(case, spec, comp.stderr)
    if len(msgs) == 0:
        return r
    return Result(case, FAIL, "\n".join(msgs + [f"$ {command_line(argv)}"]))


def needs_backend(expected: set[tuple[str, str, int]]) -> bool:
    for _f, code, _line in expected:
        if code in BACKEND_CODES:
            return True
    return False


def run_reject_test(case: TestCase, spec: CaseSpec, opts: Options) -> Result:
    with tempfile.TemporaryDirectory(prefix="charmi-test-") as tmp:
        bind_flags, bind_error = bindgen_modules(case, tmp, opts)  # phase 6b, D-340
        if bind_error != "":
            return Result(case, FAIL, "the `// c-bindgen:` bindings were not generated:\n" + bind_error)
        if needs_backend(spec.expected):
            exe = os.path.join(tmp, "a.out")
            argv = (opts.compiler + ["build"] + case.target() + ["-o", exe, "--error-format=short"]
                    + case.compiler_flags() + bind_flags)
            return run_reject_argv(case, spec, opts, argv)
        argv = (opts.compiler + ["check"] + case.target() + ["--error-format=short"] + case.compiler_flags()
                + bind_flags)
        return run_reject_argv(case, spec, opts, argv)


def run_reject_argv(case: TestCase, spec: CaseSpec, opts: Options, argv: list[str]) -> Result:
    cmd = command_line(argv)
    comp = run_compiler(opts, argv[len(opts.compiler):], opts.compile_timeout, case.cwd)
    if comp.timed_out:
        return Result(case, FAIL, f"compiler timed out after {opts.compile_timeout:g}s\n$ {cmd}")
    if comp.start_error != "":
        return Result(case, FAIL, comp.start_error)
    parsed = parse_short_diagnostics(comp.stderr)
    actual = error_triples(parsed, case.root, case.cwd)
    msgs = compare_reject(spec.expected, actual, comp.returncode, comp.stderr, case.entry)
    warned = error_triples(parsed, case.root, case.cwd, "warning")
    if warned != spec.warnings:
        msgs += compare_sets("warnings", spec.warnings, warned, case.entry)
    if len(msgs) > 0:
        msgs.append(f"$ {cmd}  ({comp.describe()})")
        if (comp.stderr + comp.stdout).strip() != "":
            msgs.append(clip(comp.stderr + comp.stdout))
        return Result(case, FAIL, "\n".join(msgs))
    return Result(case, PASS, f"$ {cmd}\nreported: {format_errors(actual, case.entry)}")


def compare_reject(
    expected: set[tuple[str, str, int]], actual: set[tuple[str, str, int]], returncode: int, stderr: str,
    entry: str,
) -> list[str]:
    """Reasons a reject test failed; empty if it passed (decisions D-022).
    Errors are (file, code, line); ``entry`` is the file named without
    ``in FILE`` in the messages."""
    msgs: list[str] = []
    if looks_like_crash(stderr):
        msgs.append("compiler crashed (Python traceback on stderr)")
    if returncode == 0:
        msgs.append("compiler accepted the program (exit status 0); expected a compile error")
    if actual != expected:
        msgs.append("expected:   " + format_errors(expected, entry))
        msgs.append("reported:   " + format_errors(actual, entry))
        missing = expected - actual
        extra = actual - expected
        if len(missing) > 0:
            msgs.append("missing:    " + format_errors(missing, entry))
        if len(extra) > 0:
            msgs.append("unexpected: " + format_errors(extra, entry))
    return msgs


def compare_sets(what: str, expected: set[tuple[str, str, int]], actual: set[tuple[str, str, int]],
                 entry: str) -> list[str]:
    """Why two sets of (file, code, line) differ (e.g. the warnings)."""
    msgs = [f"expected {what}: " + format_errors(expected, entry),
            f"reported {what}: " + format_errors(actual, entry)]
    return msgs


# ---------------------------------------------------------------------------
# Sharded unittest runs (tests/unit here, tests/lsp via tests/run_lsp.py)

# Seconds each shard took (measured 2026-11-03 by ./ci.sh's full tier on a
# 16-core host with nothing else running, under its job server, with
# CHARMI_SHARD_TIMES=FILE, which records every shard's wall and CPU
# seconds; a sliced shard's time is the sum of its slices): shards start longest first so they finish
# together.  The keys are shard names without the package
# (``test_lower.CallTests``); a shard missing here (a new module) counts as
# long and starts early -- add it with its time.
UNIT_WEIGHTS: dict[str, float] = {
    "test_lower.SourceTests.test_corpus_lowers_with_invariants": 381, "test_harness": 329,
    "test_fmt_roundtrip": 317, "test_phase5_1b.SweepTests.test_examples_have_no_t0905": 220,
    "test_trap_audit.TrapAuditTests.test_every_program": 153, "test_phase5i.WorklistTests": 125,
    "test_trap_audit.TrapAuditTests.test_every_test_executable": 122, "test_forkserver.EnvMainRunTests": 66,
    "test_incremental.InvalidationTests": 40, "test_incremental.InteractionTests": 40,
    "test_incremental.StoreTests": 15, "test_incremental.FuzzTests": 45, "test_incremental.WarmTests": 8,
    "test_incremental.CheckCacheTests": 40, "test_incremental.CheckCacheBuildTests": 12,
    "test_cross.StdTests": 62, "test_satisfies.StdAdoptionTests": 58, "test_std_perf": 52,
    "test_cross.IrTests": 50, "test_phase5i.AstCacheTests": 46, "test_testing": 39,
    "test_cross.InteractionTests": 39, "test_std_crypto.Differential": 38, "test_phase5f": 35,
    "test_phase5_1b.SweepTests.test_std_and_its_tests_have_no_t0905": 26, "test_forkserver.ForkServerTests": 26,
    "test_std_compress": 25, "test_phase5c": 24, "test_std_str": 23, "test_simd.CrossTests": 22,
    "test_phase5i.RangeCheckReplayTests": 21, "test_embed": 17, "test_std_json": 17, "test_fiber.SwitchTests": 17,
    "test_simd.IrTests": 16, "test_phase6d": 15, "test_sema": 14, "test_std_fmt.DeterminismTests": 12,
    "test_cross.DeterminismTests": 12, "test_std_fmt.MessageTests": 12, "test_variants.VariantsCliTests": 12,
    "test_cross.HeaderTests": 12, "test_macros.DeterminismTests": 12, "test_phase6c": 11,
    "test_phase5h.LayerStackTests": 11, "test_fiber.StackTests": 11, "test_codegen": 10, "test_phase5d": 9.9,
    "test_phase5h.LinearDynBoxInlineTests": 9.2, "test_std_hash": 8.8, "test_std_fmt.BoundTests": 8.4,
    "test_std_fmt.ReviewFixTests": 8.4, "test_std_math": 8.3, "test_fmt_fuzz": 8.1, "test_quote": 7.8,
    "test_std": 7.8, "test_phase5h.DisposablePrecheckTests": 7.7, "test_std_crypto.Rsa": 7.3,
    "test_phase5h.RobustnessTests": 7.0, "test_reflect": 6.8, "test_satisfies.ScaleTests": 6.6,
    "test_cross.TripleTests": 6.3, "test_bindgen": 5.9, "test_fmt": 5.8, "test_phase5i.CopyOnWriteTests": 5.5,
    "test_std_fmt.ExpansionTests": 5.5, "test_callgraph": 5.4, "test_phase2b": 4.9, "test_simd.TargetTests": 4.8,
    "test_phase5i.TypeMemoTests": 4.6, "test_phase4b": 4.5, "test_phase4h": 4.5,
    "test_phase5i.PhaseTimeTests": 4.3, "test_phase2c": 4.0, "test_phase5i.ImportTests": 3.9,
    "test_std_crypto.IrChecks": 3.8, "test_fmt_cli": 3.6, "test_packages.ReviewRegressionTests": 3.4,
    "test_phase5h.StoredReferenceNoteTests": 3.4, "test_phase2e": 3.2, "test_phase5i.LexerTests": 3.2,
    "test_std_crypto.Source": 3.0, "test_packages.CliTests": 2.7, "test_parser": 2.7, "test_cross.ProbeTests": 2.6,
    "test_debuginfo": 2.6, "test_ffi": 2.3, "test_comptime": 2.1, "test_indexing": 2.1,
    "test_satisfies.ParseTests": 1.7, "test_macros.HygieneTests": 1.5, "test_std_crypto.Signatures": 1.5,
    "test_std_tests": 1.3, "test_ranges": 1.2, "test_phase4g": 1.0, "test_phase5i.ShapeTests": 1.0,
    "test_macros.ArgumentErrorTests": 0.9, "test_modules": 0.9, "test_phase5_1": 0.9,
    "test_trap_audit.AuditRuleTests": 0.9, "test_phase2a": 0.8, "test_cabi": 0.7, "test_error_sets": 0.7,
    "test_phase2b_review": 0.7, "test_simd.FoldTests": 0.7, "test_diagnostic_messages": 0.6,
    "test_trap_audit.TrapAuditHookTests": 0.6, "test_std_crypto.Reference": 0.5,
    "test_variants.FrontDigestHookTests": 0.5, "test_macros.SpanTests": 0.4, "test_phase5_1b.DedupTests": 0.4,
    "test_satisfies.NoDotTupleTests": 0.4, "test_cross.CorpusTests": 0.3, "test_lower.ControlFlowTests": 0.3,
    "test_lower.OperandTests": 0.3, "test_lower.ProgramStructureTests": 0.3, "test_lower.ScopeTests": 0.3,
    "test_lower.SourceTests.test_control_flow_source": 0.3, "test_lower.SourceTests.test_spec_9_2_source": 0.3,
    "test_lower.VerifierSelfTests": 0.3, "test_macros.PerformanceTests": 0.3, "test_macros.UnsafeSiteTests": 0.3,
    "test_packages.WarningTests": 0.3, "test_phase2_3": 0.3, "test_phase2c_review": 0.3,
    "test_phase5_1b.MacroOriginTests": 0.3, "test_phase5_1b.NestingTests": 0.3, "test_phase5i.KindCacheTests": 0.3,
    "test_simd.LayoutTests": 0.3, "test_borrow": 0.2, "test_fiber.StressTests": 0.2, "test_fmt_perf": 0.2,
    "test_fmt_relocate": 0.2, "test_lexer": 0.2, "test_lower.CallTests": 0.2, "test_lower.FormatTests": 0.2,
    "test_lower.LinearTempTests": 0.2, "test_lower.Spec92Tests": 0.2, "test_lower.StatementTests": 0.2,
    "test_macros.ConversionTests": 0.2, "test_packages.AnalysisOptionsTests": 0.2,
    "test_packages.ConflictTests": 0.2, "test_packages.ImportFormTests": 0.2, "test_phase2_2": 0.2,
    "test_phase5_1b.RuleTests": 0.2, "test_linearity": 0.1, "test_packages.PackageVisibilityTests": 0.1,
    "test_phase5h.AllocatorDepthTests": 0.1, "test_variants.CodegenUnchangedTests": 0.1,
}
UNKNOWN_WEIGHT = 1000.0

# Long modules (of tests/unit or tests/lsp) run as one process per TestCase
# class, and the classes listed here as one process per test method (each
# process repeats only the module's import and the class's setUpClass).
SPLIT_MODULES = {"test_forkserver", "test_lower", "test_trap_audit", "test_units", "test_variants",
                 "test_cross", "test_phase5_1b", "test_phase5i", "test_simd", "test_satisfies", "test_features",
                 "test_macros", "test_math_hash", "test_packages", "test_std_fmt",
                 "test_phase5h", "test_fiber", "test_incremental"}
SPLIT_CLASSES = {"TrapAuditTests", "PipelineTest", "SourceTests", "SweepTests"}

# Corpus-wide shards run as N shards each (``name#K/N``), shard K with
# ``CHARMI_CORPUS_SLICE=K/N`` (tests/procs.py ``corpus_slice``: the test's
# ``each_result`` items K, K+N, ...): N slices check every item once, as N
# processes of CHARMI_TEST_PROCS workers instead of one.  Each slice
# reports the shard's tests, so ``Ran`` counts them N times.
SLICED_SHARDS: dict[str, int] = {
    "test_units.PipelineCorpusTest": 2,
}

# unittest's counts in a verdict line, in the order unittest prints them.
VERDICT_KEYS = ("failures", "errors", "skipped", "expected failures", "unexpected successes")
RAN_RE = re.compile(r"^Ran ([0-9]+) tests? in ([0-9.]+)s$")
VERDICT_RE = re.compile(r"^(OK|FAILED)(?: \((.*)\))?$")


def default_shard_jobs(env_var: str) -> int:
    """Parallel unittest processes: ``env_var`` if set, else min(8, CPUs/2)."""
    raw = os.environ.get(env_var, "").strip()
    if raw != "":
        try:
            n = int(raw)
        except ValueError:
            n = 0
        if n > 0:
            return n
    return max(1, min(8, (os.cpu_count() or 2) // 2))


def test_modules(test_dir: str) -> list[str]:
    """Dotted names of the ``test*.py`` modules of ``test_dir`` (below ROOT),
    what ``unittest discover -s test_dir -t .`` would load."""
    pkg = os.path.relpath(test_dir, ROOT).replace(os.sep, ".")
    names = []
    for name in sorted(os.listdir(test_dir)):
        if name.startswith("test") and name.endswith(".py"):
            names.append(pkg + "." + name[:-3])
    return names


class ShardResult:
    def __init__(self, module: str, ok: bool, text: str, ran: int, counts: dict[str, int],
                 seconds: float, cpu: float = 0.0) -> None:
        self.module = module
        self.ok = ok
        self.text = text
        self.ran = ran
        self.counts = counts
        self.seconds = seconds
        self.cpu = cpu  # CPU seconds of the process and every descendant it waited for


def parse_unittest_tail(text: str) -> tuple[int | None, dict[str, int], str]:
    """(tests run or None, verdict counts, "OK"/"FAILED"/"") of unittest output."""
    ran: int | None = None
    counts: dict[str, int] = {}
    verdict = ""
    for line in text.split("\n"):
        s = line.strip()
        m = RAN_RE.match(s)
        if m is not None:
            ran = int(m.group(1))
            continue
        m = VERDICT_RE.match(s)
        if m is not None:
            verdict = m.group(1)
            counts = {}
            if m.group(2):
                for part in m.group(2).split(","):
                    key, _, val = part.strip().partition("=")
                    if key in VERDICT_KEYS and val.isdigit():
                        counts[key] = int(val)
        elif s.startswith("NO TESTS RAN"):
            verdict = "OK"
    return ran, counts, verdict


def run_test_module(module: str, verbose: bool, names: list[str] | None = None) -> ShardResult:
    """One ``python -m unittest NAME`` process (NAME a module, a class or a
    test method, or ``NAME#K/N`` for slice K of N of a ``SLICED_SHARDS``
    one; ``names`` instead, when given, several of them) with its own
    TMPDIR (so tests of different shards never share temporary files)."""
    target, _, piece = module.partition("#")
    argv = [sys.executable, "-m", "unittest"] + (names if names is not None else [target])
    if verbose:
        argv.append("-v")
    tmp = tempfile.mkdtemp(prefix="charmi-shard-")
    env = dict(os.environ)
    env["TMPDIR"] = tmp
    if piece != "":
        env["CHARMI_CORPUS_SLICE"] = piece
    held = jobserver.active() and names is None  # not the serial --perf stage
    if held:
        env[jobserver.HELD_ENV] = "1"
        jobserver.acquire()
    t0 = time.monotonic()
    cpu = 0.0
    try:
        proc = subprocess.Popen(argv, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert proc.stdout is not None
        with proc.stdout:
            text = proc.stdout.read().decode("utf-8", "replace")
        # wait4, not wait: the shard's CPU time (CHARMI_SHARD_TIMES).
        _pid, status, usage = os.wait4(proc.pid, 0)
        code = os.waitstatus_to_exitcode(status)
        proc.returncode = code
        cpu = usage.ru_utime + usage.ru_stime
    except OSError as e:
        text = f"cannot run unittest: {e}"
        code = -1
    finally:
        if held:
            jobserver.release()
        shutil.rmtree(tmp, ignore_errors=True)
    seconds = time.monotonic() - t0
    ran, counts, verdict = parse_unittest_tail(text)
    # Exit 5 is unittest's "no tests ran": not a failure for one module of
    # a discovery that runs others.
    ok = (code == 0 or (code == 5 and ran == 0)) and ran is not None and verdict == "OK"
    if not ok and verdict != "FAILED":
        # Crashed before unittest's summary (a signal, an interpreter error):
        # count it as one error so the totals say FAILED.
        counts = dict(counts)
        counts["errors"] = counts.get("errors", 0) + 1
    return ShardResult(module, ok, text, ran or 0, counts, seconds, cpu)


LIST_TESTS = """\
import sys, unittest
def ids(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from ids(t)
        else:
            yield t.id()
for i in ids(unittest.defaultTestLoader.loadTestsFromName(sys.argv[1])):
    print(i)
"""


def split_module(module: str) -> list[str]:
    """The shards of a module in SPLIT_MODULES: its TestCase classes, the
    methods of those in SPLIT_CLASSES; the module itself if listing fails
    (so its import error is reported by running it)."""
    try:
        proc = subprocess.run([sys.executable, "-c", LIST_TESTS, module], cwd=ROOT,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except OSError:
        return [module]
    ids = proc.stdout.split()
    if proc.returncode != 0 or len(ids) == 0 or any(not i.startswith(module + ".") for i in ids):
        return [module]
    shards: list[str] = []
    for i in ids:
        cls = i[len(module) + 1:].split(".")[0]
        name = i if cls in SPLIT_CLASSES else module + "." + cls
        if name not in shards:
            shards.append(name)
    return shards


def run_sharded(test_dir: str, jobs: int, verbose: bool,
                weights: dict[str, float] | None = None) -> tuple[bool, list[ShardResult], float]:
    """Every test module of ``test_dir`` as its own unittest process (split
    further for SPLIT_MODULES), ``jobs`` at a time, longest (by ``weights``,
    seconds per shard) first.  Returns (all passed, results in module order,
    wall seconds)."""
    t0 = time.monotonic()
    shards: list[str] = []
    modules = test_modules(test_dir)
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        lists = [pool.submit(split_module, m) if m.rsplit(".", 1)[-1] in SPLIT_MODULES else None
                 for m in modules]
        for m, fut in zip(modules, lists):
            shards.extend([m] if fut is None else fut.result())
    pkg = os.path.relpath(test_dir, ROOT).replace(os.sep, ".") + "."
    w = weights or {}
    sliced: list[str] = []
    for name in shards:
        n = SLICED_SHARDS.get(name[len(pkg):], 1)
        sliced.extend([name] if n == 1 else [f"{name}#{k}/{n}" for k in range(n)])
    shards = sliced

    def weight(name: str) -> float:
        base, _, piece = name.partition("#")
        n = int(piece.split("/")[1]) if piece != "" else 1
        return w.get(base[len(pkg):], UNKNOWN_WEIGHT) / n

    order = sorted(shards, key=lambda n: -weight(n))
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {n: pool.submit(run_test_module, n, verbose) for n in order}
        results = [futures[n].result() for n in shards]
    wall = time.monotonic() - t0
    record_shard_times(pkg, results)
    return all(r.ok for r in results), results, wall


def record_shard_times(pkg: str, results: list[ShardResult]) -> None:
    """With ``CHARMI_SHARD_TIMES=FILE``, append "SECONDS<TAB>SHARD<TAB>TESTS<TAB>CPU
    SECONDS" per shard to FILE (the measurements behind UNIT_WEIGHTS and
    run_lsp.LSP_WEIGHTS, whose keys are the shards without ``pkg``)."""
    path = os.environ.get("CHARMI_SHARD_TIMES", "")
    if path == "":
        return
    with open(path, "a", encoding="utf-8") as f:
        for r in results:
            f.write(f"{r.seconds:.1f}\t{r.module}\t{r.ran}\t{r.cpu:.1f}\n")


def shard_summary(results: list[ShardResult], wall: float) -> tuple[str, str]:
    """unittest's own two summary lines for the whole sharded run:
    ("Ran N tests in Xs", "OK" / "OK (skipped=K)" / "FAILED (failures=F, ...)")."""
    run = sum(r.ran for r in results)
    totals: dict[str, int] = {}
    for r in results:
        for k, v in r.counts.items():
            totals[k] = totals.get(k, 0) + v
    ok = all(r.ok for r in results)
    infos = [f"{k}={totals[k]}" for k in VERDICT_KEYS if totals.get(k, 0) > 0]
    if ok and run == 0:
        verdict = "NO TESTS RAN"
    else:
        verdict = "OK" if ok else "FAILED"
        if len(infos) > 0:
            verdict += " (" + ", ".join(infos) + ")"
    ran = f"Ran {run} test{'s' if run != 1 else ''} in {wall:.3f}s"
    return ran, verdict


def shard_output(results: list[ShardResult], verbose: bool) -> str:
    """The output of the failing modules (of every module with ``verbose``),
    each under a ``== MODULE ==`` header."""
    parts = []
    for r in results:
        if verbose or not r.ok:
            parts.append(f"== {r.module} ({r.seconds:.1f}s) ==\n{r.text.rstrip()}")
    return "\n".join(parts)


REQUIRES_CHARMC_MARKER = "REQUIRES_CHARMC = True"
REQUIRE_CHARMC_ENV = "CHARMI_REQUIRE_CHARMC"  # the gate sets it: a skip in a marked module fails the unit stage


def required_charmc_skips(results: list[ShardResult], unit_dir: str) -> list[str]:
    """Modules of ``unit_dir`` that carry ``REQUIRES_CHARMC = True`` (their tests skip silently without a built
    charmc) and skipped something in ``results``."""
    found = []
    for r in results:
        name = r.module.partition("#")[0].rpartition(".")[2]
        if r.counts.get("skipped", 0) == 0 or name in found:
            continue
        try:
            with open(os.path.join(unit_dir, name + ".py"), encoding="utf-8") as f:
                marked = any(line.startswith(REQUIRES_CHARMC_MARKER) for line in f)
        except OSError:
            continue
        if marked:
            found.append(name)
    return found


def run_unit_tests(verbose: bool, jobs: int | None = None) -> tuple[bool, str]:
    """tests/unit in parallel shards (CHARMI_UNIT_JOBS, default min(8,
    CPUs/2)); the text is the failing modules' output followed by unittest's
    summary lines for the whole run, so ``unit_summary`` reads it."""
    n = jobs if jobs is not None and jobs > 0 else default_shard_jobs("CHARMI_UNIT_JOBS")
    unit_dir = os.path.join(TESTS_DIR, "unit")
    ok, results, wall = run_sharded(unit_dir, n, verbose, UNIT_WEIGHTS)
    ran, verdict = shard_summary(results, wall)
    out = shard_output(results, verbose)
    if os.environ.get(REQUIRE_CHARMC_ENV) == "1":
        silent = required_charmc_skips(results, unit_dir)
        if len(silent) > 0:
            ok = False
            verdict = "FAILED (" + verdict + "; " + ", ".join(silent) + ")"
            out += ("\n" if out != "" else "") + "".join(
                f"{m}: skipped without a built charmc, but it is marked {REQUIRES_CHARMC_MARKER}\n" for m in silent)
    return ok, (out + "\n" if out != "" else "") + ran + "\n\n" + verdict + "\n"


LIST_PERF_TESTS = """\
import sys, unittest
from tests.procs import performance_ids
for i in performance_ids(unittest.defaultTestLoader.discover(sys.argv[1], top_level_dir=".")):
    print(i)
"""


def run_perf_tests(verbose: bool) -> int:
    """``--perf``: only the performance-marked tests of tests/unit
    (tests/procs.py ``performance``), one process per module, one process at
    a time, so nothing else competes for the CPU they time (./ci.sh's
    serial performance stage).  Prints each module's line and unittest's
    summary for the whole run; 0 if every test passed."""
    # Neither tier switch may skip the very tests this mode exists to run
    # (a CHARMI_QUICK=1 left in the shell would turn every one into a skip).
    os.environ.pop("CHARMI_PERF", None)
    os.environ.pop("CHARMI_QUICK", None)
    # The budgets time the compiler, not a replay of a compile from the build
    # cache (D-440): only the parsed files (as when they were calibrated, D-287).
    os.environ["CHARMI_CACHE_ONLY"] = "ast"
    t0 = time.monotonic()
    proc = subprocess.run([sys.executable, "-c", LIST_PERF_TESTS, os.path.join(TESTS_DIR, "unit")],
                          cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    ids = proc.stdout.split()
    if proc.returncode != 0 or len(ids) == 0:
        print(f"{FAIL:8} performance tests: cannot list them (exit {proc.returncode})")
        for line in clip(proc.stdout + proc.stderr, 200).split("\n"):
            print("    " + line)
        return 1
    groups: dict[str, list[str]] = {}
    for i in ids:
        groups.setdefault(i.split(".")[2], []).append(i)  # tests.unit.MODULE.Class.method
    results: list[ShardResult] = []
    for module, names in groups.items():
        r = run_test_module(module, verbose, names)
        results.append(r)
        print(f"{PASS if r.ok else FAIL:8} {module}: {r.ran} performance test{'s' if r.ran != 1 else ''}"
              f" ({r.seconds:.1f}s)", flush=True)
        if not r.ok or verbose:
            for line in clip(r.text, 200).split("\n"):
                print("    " + line)
    ran, verdict = shard_summary(results, time.monotonic() - t0)
    print(f"\nperformance tests: {ran}, {verdict}")
    return 0 if all(r.ok for r in results) else 1


def unit_summary(text: str) -> str:
    """The `Ran N tests` line plus the OK/FAILED line of unittest output."""
    ran = ""
    verdict = ""
    for line in text.split("\n"):
        s = line.strip()
        if s.startswith("Ran "):
            ran = s
        elif s.startswith("OK") or s.startswith("FAILED") or s.startswith("NO TESTS RAN"):
            verdict = s
    if ran == "" and verdict == "":
        return "no unittest summary found"
    return (ran + ", " + verdict).strip(", ")


# ---------------------------------------------------------------------------
# Main


def read_known_failures(path: str = KNOWN_FAILURES) -> dict[str, str]:
    """``CASE  # reason`` lines -> {case: reason}."""
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                head, _, reason = line.partition("#")
                name = head.strip()
                if name != "" and not line.lstrip().startswith("#"):
                    out[name] = reason.strip()
    except OSError:
        pass
    return out


def apply_known(r: "Result", known: dict[str, str]) -> "Result":
    """A listed case's failure is XFAIL; a listed case that passes fails."""
    if r.case.name not in known:
        return r
    if r.status == FAIL:
        return Result(r.case, XFAIL, f"known failure ({known[r.case.name]})\n{r.detail}")
    if r.status == PASS:
        return Result(r.case, FAIL, "listed in tests/known_failures.txt but passes now: remove the line")
    return r


def lint_frozen_trees(root: str = ROOT) -> list[str]:
    """`// expect-compiler:` in std/ or charmc/ (phase 8za, D-1366): both stay
    in the language the seed accepts until a later seed is cut."""
    out: list[str] = []
    for tree in ("std", "charmc"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(root, tree)):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for fn in sorted(filenames):
                if not fn.endswith(".charmi"):
                    continue
                path = os.path.join(dirpath, fn)
                try:
                    text = read_source(path)
                except OSError:
                    continue
                for n, line in enumerate(text.split("\n"), 1):
                    m = DIRECTIVE_RE.match(line)
                    if m is not None and m.group(1) == "expect-compiler":
                        out.append(f"{os.path.relpath(path, root)}:{n}: `// expect-compiler:` is not allowed in "
                                   f"{tree}/, which stays in the seed language (docs/bootstrap.md)")
    return out


def print_result(r: Result, verbose: bool) -> None:
    print(f"{r.status:8} {r.case.name}", flush=True)
    if (r.status != PASS and r.status != SKIP and r.status != XFAIL) or verbose:
        if r.detail != "":
            for line in r.detail.split("\n"):
                print("    " + line)


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Run the Charmi test suite.")
    ap.add_argument("-k", dest="filters", action="append", default=[],
                    metavar="SUBSTR", help="only run tests whose path contains SUBSTR (repeatable)")
    ap.add_argument("-v", "--verbose", action="store_true", help="show details for passing tests too")
    ap.add_argument("-j", "--jobs", type=int, default=0, help="parallel jobs (default: CPU count)")
    ap.add_argument("--unit", action="store_true", help="also run tests/unit (python -m unittest)")
    ap.add_argument("--perf", action="store_true",
                    help="only run tests/unit's performance-marked tests, one process at a time "
                         "(no corpus; ./ci.sh's serial performance stage)")
    ap.add_argument("--lint", action="store_true",
                    help="only check test headers and markers; do not run the compiler")
    ap.add_argument("--compiler", default="",
                    help="charmc (the default: HEAD's charmc from the bootstrap chain, D-1374) or a "
                         "compiler command")
    ap.add_argument("--timeout", type=float, default=DEFAULT_RUN_TIMEOUT,
                    help="seconds a test program may run")
    ap.add_argument("--compile-timeout", type=float, default=DEFAULT_COMPILE_TIMEOUT,
                    help="seconds one compiler invocation may take")
    ap.add_argument("--variants", default="", metavar="FLAGS;FLAGS...",
                    help="build every run test once per semicolon-separated set of extra build "
                         "flags (e.g. '-O0;-O2;-Os;-O0 -g'); each must print the expected output")
    ap.add_argument("--also-variants", default="", metavar="FLAGS;FLAGS...",
                    help="also build every run/test case with each of these flag sets, from the front end of "
                         "its default build, and report them as a second list (what a separate "
                         "`-k run/ -k test/ --variants FLAGS` run reports)")
    ap.add_argument("--no-shared-front-end", action="store_true",
                    help="compile every flag set of a test separately (no `charmc --variants`)")
    ap.add_argument("--check-front-unchanged", action="store_true",
                    help="with --also-variants: also check that no flag set's back end changes the shared front "
                         "end's CIR/HIR (tests/front_digest.py; what tests/unit/test_variants.py's "
                         "CodegenUnchangedTests checks, which CHARMI_FRONT_DIGESTS=corpus then skips)")
    ap.add_argument("--trap-audit", action="store_true",
                    help="with --also-variants: also trap-audit the -O0 IR of the single-file run programs "
                         "(tests/trap_audit_hook.py; what tests/unit/test_trap_audit.py's test_every_program checks "
                         "for them, which CHARMI_TRAP_AUDIT=corpus then leaves out)")
    ap.add_argument("--cache-twice", action="store_true",
                    help="judge every case three times (the second build from the build cache, the third with the "
                         "checkers' results from its `check` namespace, phase 7c) and fail if the results differ; "
                         "at -O0, plus one run case also built with -g")
    ap.add_argument("--cache-smoke", action="store_true",
                    help="fast pre-merge subset of --cache-twice (~32 representative run/reject/test/package cases, "
                         "including -g and file:// remote cache legs; D-2485)")
    ap.add_argument("--sample-seed", default="", metavar="SEED",
                    help="sample the gate's work, deterministically from SEED (./ci.sh --sample: HEAD's tree hash): "
                         "each case is built with one of the --also-variants flag sets, every "
                         f"{FULL_VARIANTS_EVERY}th case with all of them, and --cache-smoke picks its cases by SEED; "
                         "the same SEED reproduces the same run (master-ci runs unsampled)")
    ap.add_argument("--cache-twice-remote", type=int, default=REMOTE_EVERY, metavar="N",
                    help="with --cache-twice: every Nth case (by a stable hash of its name) is also built by a writer "
                         "and a reader of a file:// remote with empty local caches (phase 12l); 0: none, 1: all "
                         f"(default {REMOTE_EVERY})")
    return ap


FULL_VARIANTS_EVERY = 8  # --sample-seed: one case in this many is built with every variant flag set


def sample_hash(seed: str, *parts: str) -> int:
    return zlib.crc32("\0".join(((seed,) if seed != "" else ()) + parts).encode("utf-8"))


def sample_variants(case_name: str, flag_sets: list[list[str]], seed: str) -> list[list[str]]:
    """The flag sets ``case_name`` is built with under ``--sample-seed``: every FULL_VARIANTS_EVERYth case (by
    a hash of the seed and its name) gets all of ``flag_sets``, the others one, so each set is still exercised
    on about a fifth of the corpus and the sets a case gets change with the seed."""
    if sample_hash(seed, case_name, "all") % FULL_VARIANTS_EVERY == 0:
        return flag_sets
    return [flag_sets[sample_hash(seed, case_name) % len(flag_sets)]]


def select_cache_smoke(cases: list[TestCase], seed: str = "") -> list[TestCase]:
    """Deterministic ~32-case representative sample across single/multi run, reject, and test cases (D-2485);
    a non-empty ``seed`` (--sample-seed) rotates which cases of each kind are picked."""
    quotas = {
        ("run", False): 12,
        ("run", True): 4,
        ("reject", False): 8,
        ("reject", True): 2,
        ("test", False): 5,
        ("test", True): 1,
    }
    picked: set[str] = set()
    for key, limit in quotas.items():
        bucket = [c for c in cases if (c.kind, c.multi) == key]
        bucket.sort(key=lambda c: (sample_hash(seed, c.name), c.name))
        for c in bucket[:limit]:
            picked.add(c.name)
    return [c for c in cases if c.name in picked]


def parse_flag_sets(text: str) -> list[list[str]]:
    return [shlex.split(part) for part in text.split(";")]


def use_private_tmp(prefix: str) -> None:
    """Every test and compiler child this runner starts makes its temp files in a per-run dir, never in /tmp."""
    try:
        import compiler
    except ImportError:  # imported as tests.run_tests
        from tests import compiler
    compiler.use_private_tmp(prefix)


def main(argv: list[str]) -> int:
    jobserver.nested()
    use_private_tmp("run-tests-")
    args = build_arg_parser().parse_args(argv)
    if args.perf:
        return run_perf_tests(args.verbose)
    if args.compiler in ("", "charmc") and not args.lint:
        # charmc, the compiler (D-1374): HEAD's charmc as the wasm route builds
        # it (D-1951), against the expectations; its known failures are listed.
        import compiler as charmc_compiler
        binary = charmc_compiler.charmc_binary()
        if not os.path.isfile(binary):
            print(f"run_tests: no charmc at {binary}; build it with `{charmc_compiler.build_command()}`",
                  file=sys.stderr)
            return 2
        args.compiler = shlex.quote(binary)
    opts = Options()
    opts.known = read_known_failures()
    if args.compiler != "":
        opts.compiler = shlex.split(args.compiler)
    opts.run_timeout = args.timeout
    opts.compile_timeout = args.compile_timeout
    opts.verbose = args.verbose
    opts.lint_only = args.lint
    if args.variants.strip() != "":
        opts.variants = parse_flag_sets(args.variants)
    if args.also_variants.strip() != "":
        opts.also_variants = parse_flag_sets(args.also_variants)
    opts.sample_seed = args.sample_seed
    opts.share_front_end = not args.no_shared_front_end
    # The unit tests these replace are skipped (CHARMI_FRONT_DIGESTS=corpus,
    # CHARMI_TRAP_AUDIT=corpus) only when the corpus does their whole job:
    # when it cannot (no shared front end, another compiler) or covers only
    # some cases (-k), the variable is dropped and the unit test runs.
    if args.check_front_unchanged:
        if len(opts.also_variants) == 0 or not opts.share_front_end or args.compiler != "":
            print("run_tests.py: note: --check-front-unchanged needs --also-variants, a shared front end and the "
                  "default compiler; tests/unit/test_variants.py's CodegenUnchangedTests checks it instead",
                  file=sys.stderr)
            os.environ.pop("CHARMI_FRONT_DIGESTS", None)
        else:
            opts.check_front = True
    if args.trap_audit:
        if len(opts.also_variants) == 0 or opts.variants != [[]] or not opts.share_front_end or args.compiler != "":
            print("run_tests.py: note: --trap-audit needs --also-variants (and no --variants), a shared front end "
                  "and the default compiler; tests/unit/test_trap_audit.py's test_every_program audits every "
                  "program instead", file=sys.stderr)
            os.environ.pop("CHARMI_TRAP_AUDIT", None)
        else:
            opts.trap_audit = True
    if len(args.filters) > 0:
        os.environ.pop("CHARMI_FRONT_DIGESTS", None)
        os.environ.pop("CHARMI_TRAP_AUDIT", None)

    cases = select(discover(TESTS_DIR), args.filters)
    if args.cache_smoke and not args.cache_twice and len(args.filters) == 0:
        cases = select_cache_smoke(cases, args.sample_seed)
    if args.cache_twice or args.cache_smoke:
        opts.cache_twice = True
        default_remote = 8 if (args.cache_smoke and not args.cache_twice and args.cache_twice_remote == REMOTE_EVERY) else args.cache_twice_remote
        opts.remote_every = max(default_remote, 0)
        for c in cases:
            if c.kind == "run" and not c.multi:
                opts.cache_twice_debug = c.name
                break
    # CHARMI_TEST_JOBS: the default when -j is not given (a gate running beside another one lowers it, D-1478)
    jobs = args.jobs if args.jobs > 0 else (int(os.environ.get("CHARMI_TEST_JOBS") or 0) or os.cpu_count() or 1)
    server_tmp = None
    try:
        return run_main(args, opts, cases, jobs)
    finally:
        if opts.server is not None:
            opts.server.close()  # type: ignore[attr-defined]
        if server_tmp is not None:
            server_tmp.cleanup()


def run_main(args: argparse.Namespace, opts: Options, cases: list[TestCase], jobs: int) -> int:

    # The unit tests run alongside the corpus (their line is printed after
    # it): they are separate processes, CHARMI_UNIT_JOBS of them at a time.
    unit_pool: ThreadPoolExecutor | None = None
    unit_future = None
    if args.unit and not opts.lint_only:
        unit_pool = ThreadPoolExecutor(max_workers=1)
        unit_future = unit_pool.submit(run_unit_tests, opts.verbose)

    results: list[Result] = []
    also: list[Result] = []
    if len(cases) > 0:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(timed_case, c, opts) for c in cases]
            for fut in futures:
                r, more = fut.result()
                r = apply_known(r, opts.known)
                results.append(r)
                if more is not None:
                    also.append(apply_known(more, opts.known))
                print_result(r, opts.verbose)
    also_ok = True
    if len(opts.also_variants) > 0:
        # The second list: every run/test case over the extra flag sets.
        print(f"\n== the run/test cases built with {'; '.join(' '.join(f) for f in opts.also_variants)} ==")
        for r in also:
            print_result(r, opts.verbose)
        a_passed = sum(1 for r in also if r.status == PASS)
        a_failed = sum(1 for r in also if r.status == FAIL)
        a_bugs = sum(1 for r in also if r.status == TEST_BUG)
        also_ok = a_failed == 0 and a_bugs == 0
        print(f"\nvariants: {a_passed} passed, {a_failed} failed, {a_bugs} test bugs (of {len(also)} tests)\n")
        if opts.check_front:
            # tests/unit/test_variants.py's CodegenUnchangedTests (skipped
            # there under CHARMI_FRONT_DIGESTS=corpus) wants more than 100.
            checked = sum(1 for r in also if getattr(r, "front_checked", False))
            enough = checked > 100 or len(args.filters) > 0
            print(f"{PASS if enough else FAIL:8} front end unchanged by every back end: {checked} cases checked"
                  f"{'' if enough else ' (want more than 100)'}\n")
            also_ok = also_ok and enough

    if opts.trap_audit:
        audited = sum(1 for r in results if getattr(r, "trap_audited", False))
        enough = audited > 100 or len(args.filters) > 0
        print(f"\n{PASS if enough else FAIL:8} trap audit of the run programs' -O0 IR (tests/trap_audit_hook.py): "
              f"{audited} programs audited{'' if enough else ' (want more than 100)'}")
        also_ok = also_ok and enough

    passed = sum(1 for r in results if r.status == PASS)
    failed = sum(1 for r in results if r.status == FAIL)
    bugs = sum(1 for r in results if r.status == TEST_BUG)
    skipped = sum(1 for r in results if r.status == SKIP)
    xfailed = sum(1 for r in results if r.status == XFAIL)
    if opts.lint_only:
        for problem in lint_frozen_trees():
            print(f"{TEST_BUG:8} {problem}")
            bugs += 1
    ok = failed == 0 and bugs == 0 and also_ok

    unit_text = ""
    if unit_future is not None and unit_pool is not None:
        unit_ok, unit_out = unit_future.result()
        unit_pool.shutdown()
        status = PASS if unit_ok else FAIL
        print(f"{status:8} unit tests: {unit_summary(unit_out)}", flush=True)
        if not unit_ok or opts.verbose:
            for line in clip(unit_out, 200).split("\n"):
                print("    " + line)
        unit_skips = re.search(r"skipped=([0-9]+)", unit_out)
        unit_text = ", unit tests " + ("ok" if unit_ok else "FAILED")
        unit_text += f" ({unit_skips.group(1)} skipped)" if unit_skips else ""
        ok = ok and unit_ok

    mode = ", lint only" if opts.lint_only else ""
    skip_text = f", skipped (charmc-only): {skipped}" if skipped > 0 else ""
    skip_text += f", known failures: {xfailed}" if xfailed > 0 else ""
    print(
        f"\n{passed} passed, {failed} failed, {bugs} test bugs"
        f" (of {len(results)} tests{mode}){skip_text}{unit_text}"
    )
    if len(results) == 0 and len(args.filters) > 0:
        print("warning: no tests matched the -k filter")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
