"""`./x next smoke`: the built compiler is run the way a user runs it.

The self-built binary (build/selfhost/selfbuild-native) is copied to a fresh temporary directory outside the repository
and driven there with CHARMI_STDLIB and CHARMC unset: `--version`, then `run`, `build -o`, `check` and `test` of
one-file programs and `run` and `test` of a two-module package.  Each command has a timeout.  A failure prints the
command, its exit code and the first lines of its output; the stage fails when any command does."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field

from xcli.common import ROOT

SMOKE_USAGE = "usage: ./x next smoke"
STEP_TIMEOUT = 600  # seconds for one command (a build links statically)
TIMED_OUT = 124  # the status reported for a command that hit STEP_TIMEOUT
SHOWN_LINES = 12  # lines of a failing command's output that are printed
UNSET_ENV = ("CHARMI_STDLIB", "CHARMC")
BINARY_NAME = "charmi"
HELLO_OUT = "Hello\n"
HELLO_FILE = "hello.charmi"
HELLO_SOURCE = 'pub fn main(env: &Env) !void {\n    env.stdout().print("Hello\\n")\n}\n'
UNIT_FILE = "unit.charmi"
UNIT_SOURCE = 'import std.testing\n\ntest "one" {\n    testing.expect_eq(i32, 4, 2 + 2)?\n}\n'
PACKAGE_DIR = "pkg"
PACKAGE_FILES = {
    "charmi.toml": '[package]\nname = "pkg"\nversion = "0.1.0"\n',
    "src/main.charmi": 'import greet\n\npub fn main(env: &Env) !void {\n    env.stdout().print(greet.greeting())\n}\n',
    "src/greet.charmi": ('import std.testing\n\npub fn greeting() []u8 { "Hello\\n" }\n\n'
                         'test "greeting" {\n    testing.expect_eq([]u8, "Hello\\n", greeting())?\n}\n'),
}


@dataclass
class Step:
    """One command of the smoke run: `argv` after the binary, from `cwd` (relative to the temp directory), the
    stdout it must print (None: not compared) and text its output must hold.  `then` names the file `build -o`
    wrote, which is run next and must print HELLO_OUT."""
    name: str
    argv: list[str]
    cwd: str = "."
    stdout: str | None = None
    then: str = ""
    expect_in_output: list[str] = field(default_factory=list)


def steps() -> list[Step]:
    """The commands, in the order they run."""
    return [
        Step("version", ["--version"]),
        Step("run hello", ["run", HELLO_FILE], stdout=HELLO_OUT),
        Step("build hello", ["build", "-o", "hello-bin", HELLO_FILE], then="hello-bin"),
        Step("check hello", ["check", HELLO_FILE]),
        Step("test one file", ["test", UNIT_FILE], expect_in_output=["1 passed"]),
        Step("run package", ["run"], cwd=PACKAGE_DIR, stdout=HELLO_OUT),
        Step("test package", ["test"], cwd=PACKAGE_DIR, expect_in_output=["1 passed"]),
    ]


def write_fixtures(directory: str) -> None:
    files = {HELLO_FILE: HELLO_SOURCE, UNIT_FILE: UNIT_SOURCE,
             **{os.path.join(PACKAGE_DIR, p): t for p, t in PACKAGE_FILES.items()}}
    for name, text in files.items():
        path = os.path.join(directory, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)


def clean_env(env: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if k not in UNSET_ENV}


def verdict(step: Step, status: int, stdout: str, output: str) -> str:
    """Why a command failed ("" when it passed); `output` is stdout and stderr together."""
    if status:
        return f"exit {status}" if status > 0 else f"killed by signal {-status}"
    if step.stdout is not None and stdout != step.stdout:
        return f"stdout {stdout!r}, wanted {step.stdout!r}"
    missing = [s for s in step.expect_in_output if s not in output]
    return f"output lacks {missing[0]!r}" if missing else ""


def describe(step: Step, why: str, argv: list[str], output: str) -> str:
    head = output.splitlines()[:SHOWN_LINES]
    return f"FAIL {step.name}: {' '.join(argv)} (cwd {step.cwd}): {why}\n" + "".join(f"    {line}\n" for line in head)


def run_command(argv: list[str], cwd: str, env: dict[str, str]) -> tuple[int, str, str]:
    """(status, stdout, stderr); a timeout is TIMED_OUT with a note."""
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, errors="replace",
                              timeout=STEP_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return TIMED_OUT, "", f"timed out after {STEP_TIMEOUT} s"
    return done.returncode, done.stdout, done.stderr


def smoke(binary: str, directory: str) -> list[str]:
    """Runs every step with a copy of `binary` in `directory`; the failures' descriptions (none: green)."""
    write_fixtures(directory)
    copy = os.path.join(directory, BINARY_NAME)
    with open(binary, "rb") as src, open(copy, "wb") as dst:
        dst.write(src.read())
    os.chmod(copy, 0o755)
    env = clean_env(dict(os.environ))
    failures = []
    for step in steps():
        argv = [copy, *step.argv]
        cwd = os.path.join(directory, step.cwd)
        status, out, err = run_command(argv, cwd, env)
        why = verdict(step, status, out, out + err)
        if not why and step.then:
            argv = [os.path.join(cwd, step.then)]
            status, out, err = run_command(argv, cwd, env)
            why = verdict(Step(step.name, [], stdout=HELLO_OUT), status, out, out + err)
        print(f"{'FAIL' if why else 'ok  '} {step.name}")
        if why:
            failures.append(describe(step, why, argv, out + err))
    return failures


def cmd_smoke(argv: list[str]) -> int:
    from xcli import next_gate  # not at the top: next_gate imports next

    if argv:
        sys.exit(SMOKE_USAGE)
    if not os.path.exists(next_gate.SELFBUILD_OUT):
        print(f"x next smoke: {os.path.relpath(next_gate.SELFBUILD_OUT, ROOT)} is missing (run `./x next selfbuild`)",
              file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="charmi-smoke-") as directory:
        failures = smoke(next_gate.SELFBUILD_OUT, directory)
    sys.stdout.write("".join(failures))
    total = len(steps())
    print(f"x next smoke: {f'FAILED ({len(failures)} of {total})' if failures else 'ok'}")
    return 1 if failures else 0
