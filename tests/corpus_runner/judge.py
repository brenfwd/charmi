"""Judging a built case: run/test variants and reject expectations."""

from __future__ import annotations

import os
import re
import tempfile

from .constants import BACKEND_CODES, FAIL, PASS, TIMEOUT_SCALE
from .build import Build, bindgen_modules, compile_timeout
from .process import COMPILER_ENV, Options, Result, run_compiler, run_process
from .spec import CaseSpec
from .cases import TestCase
from .diagnostics import (
    clip,
    error_triples,
    format_errors,
    is_internal_error,
    looks_like_crash,
    output_diff,
    parse_short_diagnostics,
    rel_file,
)
from .util import command_line, memory_folder
from .expectations import describe_error
from .stdloc import normalize_location




def judge_variant(case: TestCase, spec: CaseSpec, opts: Options, flags: list[str], b: Build) -> Result:
    if case.kind == "test":
        return judge_test_variant(case, spec, opts, b)
    return judge_run_variant(case, spec, opts, b)


def judge_test_variant(case: TestCase, spec: CaseSpec, opts: Options, b: Build) -> Result:
    """A `tests/test` case: ``charmi test`` prints the
    report the case expects and exits with its status."""
    exp = spec.exp
    expected_out = exp.output if exp.output is not None else ""
    cmd = b.cmd
    timeout = compile_timeout(case, opts)
    comp = b.comp
    if comp.timed_out:
        return Result(case, FAIL, f"`charmi test` timed out after {timeout:g}s\n$ {cmd}\nstdout so far:\n"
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
    # In memory: a program that forces its files to disk waits seconds for a busy one, and its timeout is for hangs.
    with tempfile.TemporaryDirectory(prefix="charmi-run-", dir=memory_folder()) as run_dir:
        prog = run_process([exe] + exp.run_args, run_timeout, run_dir, exp.stdin, penv)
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


# `error[CODE]: message` and `  --> path:line:col` of the human format.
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
    """The diagnostics of ``charmi``'s human rendering; a block runs from its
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
        bind_flags, bind_error = bindgen_modules(case, tmp, opts)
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
    """Reasons a reject test failed; empty if it passed.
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


# Sharded unittest runs (tests/unit here, tests/lsp via tests/run_lsp.py)
