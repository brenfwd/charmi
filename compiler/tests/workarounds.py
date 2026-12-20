"""Workarounds: every limit of the installed compiler that charmi works around is tracked (WORKAROUNDS.md).

Checked: each marker `// TODO(workaround/<id>): ...` in compiler/src or std names a row of the table; each row has a
marker; each row has a probe (compiler/tests/workarounds/<id>.charmi) that the installed compiler still
refuses with the code on the probe's first line (`// refused: CODE`).  A probe that compiles fails the test:
"limit <id> is gone: remove its workarounds".  A bare `TODO(workaround)` or an unknown id fails.

Run: `python3 compiler/tests/workarounds.py` (or `./x lint`).  The compiler is `$CHARMI`, else the stage 0 charmi
(tools/xcli/stage0.py); a probe marked `compiler: in-package` is checked inside the compiler's package.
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
PACKAGE = os.path.dirname(HERE)
ROOT = os.path.dirname(PACKAGE)
TABLE = os.path.join(PACKAGE, "WORKAROUNDS.md")
PROBES = os.path.join(HERE, "workarounds")
STD = os.path.join(ROOT, "std")
MARKED_TREES = (os.path.join(PACKAGE, "src"), STD)

MARKER = re.compile(r"//\s*TODO\(workaround(?:/([a-z0-9-]*))?\)")
ROW = re.compile(r"^\|\s*([a-z0-9]+(?:-[a-z0-9]+)*)\s*\|(.*)\|$")
REFUSED = re.compile(r"^(?://\s*)?refused: ([A-Z][0-9]{4}|run)$")
# `refused: run`: the natural form compiles, but the tests of the checked module fail when they run (a wrong result
# of the compiler, not a refusal); the probe stays until they pass.
FAILED_RUN = "test result: FAILED"
CHECKED = re.compile(r"^check: (\S+)$", re.MULTILINE)
COMMAND = re.compile(r"^command: (check|build|test)$", re.MULTILINE)
CALLS = re.compile(r"^calls: (\S+?)\((.*)\)$", re.MULTILINE)
IN_PACKAGE = re.compile(r"^(?://\s*)?compiler: in-package$", re.MULTILINE)
TEST_BLOCK = re.compile(r'^\s*test\s+"', re.MULTILINE)
SHIM = "probe_shim.charmi"  # in a patched copy's compiler/src, or at the root of a std-only one


def table() -> dict[str, str]:
    """id -> probe column for every row of WORKAROUNDS.md."""
    rows = {}
    with open(TABLE, encoding="utf-8") as f:
        for line in f:
            m = ROW.match(line.strip())
            if m and m.group(1) != "id":
                cells = [c.strip() for c in m.group(2).split("|")]
                rows[m.group(1)] = cells[1]
    return rows


def markers() -> list[tuple[str, int, str | None]]:
    """(file, line, id or None) for every marker below the marked trees."""
    found = []
    for tree in MARKED_TREES:
        for folder, dirs, files in os.walk(tree):
            dirs.sort()
            for name in sorted(files):
                if not name.endswith(".charmi"):
                    continue
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as f:
                    for number, line in enumerate(f, 1):
                        m = MARKER.search(line)
                        if m:
                            found.append((os.path.relpath(path, ROOT), number, m.group(1) or None))
    return found


def compiler() -> str:
    if os.environ.get("CHARMI"):
        return os.environ["CHARMI"]
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    from xcli import stage0

    return stage0.find().path


def probe_file(ident: str) -> str:
    """The probe of `ident`: a program (`.charmi`) or a patch of compiler/src (`.patch`)."""
    for suffix in (".charmi", ".patch"):
        path = os.path.join(PROBES, ident + suffix)
        if os.path.exists(path):
            return path
    return os.path.join(PROBES, ident + ".charmi")


def patched_copy(patch: str, into: str) -> str:
    """Applies `patch` to a copy of charmi and std below `into` (a patch may change either); the path of the file
    the patch's `check:` line names.  The copy's std is the one the check compiles against."""
    with open(patch, encoding="utf-8") as f:
        text = f.read()
    shutil.copytree(PACKAGE, os.path.join(into, "compiler"), ignore=shutil.ignore_patterns("tests"))
    shutil.copytree(STD, os.path.join(into, "std"))
    subprocess.run(["git", "apply", patch], cwd=into, check=True)
    return os.path.join(into, CHECKED.search(text).group(1))


def shim_for(patch_text: str, checked: str, copy: str) -> tuple[str, str]:
    """The program that makes a stage-0 check reach the patched file, and the directory to run it in.

    Stage 0 cannot check a file inside a package, so a patched file is checked through a shim that imports and calls
    what the patch's `calls: MODULE.fn(ARGS)` line names: in the copy's compiler/src (the package's source root) for a
    patch of charmi, at the copy's root (the std there is the stdlib) for a patch of std."""
    call = CALLS.search(patch_text)
    if call is None:
        raise SystemExit(f"{checked}: a patch probe needs a `calls: MODULE.fn(ARGS)` line for its shim")
    item = call.group(1).rsplit(".", 1)[1]
    body = f"import {call.group(1)}\n\npub fn main() void {{\n    _ = {item}({call.group(2)})\n}}\n"
    in_std = os.path.relpath(checked, copy).startswith("std" + os.sep)
    folder = os.path.join(copy, "shim") if in_std else os.path.join(copy, "compiler", "src")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, SHIM)
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    return path, folder if in_std else os.path.join(copy, "compiler")


def refusal(probe: str) -> tuple[int, str]:
    """Exit status and output of the pinned stage 0 checking `probe` (a program, or a patch of the checkout through
    its shim), run through `./x run`; a program is checked against the checkout's std.  A patch whose header says
    `command: build` is built instead: stage 0 finds an unknown intrinsic only when it lowers the program.  A patch
    whose header says `compiler: in-package` is compiled inside the compiler's package (`run_in_package`): a test
    build of its checked module, or with `command: test` a run of its tests (for `refused: run`)."""
    if probe.endswith(".patch"):
        with tempfile.TemporaryDirectory() as tmp:
            checked = patched_copy(probe, tmp)
            with open(probe, encoding="utf-8") as f:
                text = f.read()
            if IN_PACKAGE.search(text):
                with open(checked, encoding="utf-8") as f:
                    if not TEST_BLOCK.search(f.read()):
                        raise SystemExit(f"{probe}: `check:` names {os.path.relpath(checked, tmp)}, which holds no "
                                         "`test` block: a test build of it compiles nothing; name a test module")
                command = COMMAND.search(text)
                no_run = [] if command and command.group(1) == "test" else ["--no-run"]
                return run_in_package(["test", *no_run, *llvm_lld_words(), checked], os.path.join(tmp, "std"),
                                      os.path.join(tmp, "compiler"))
            shim, cwd = shim_for(text, checked, tmp)
            command = COMMAND.search(text)
            return run_stage0(command.group(1) if command else "check", shim, os.path.join(tmp, "std"), cwd, tmp)
    with open(probe, encoding="utf-8") as f:
        if IN_PACKAGE.search(f.read()):
            return run_in_package(["check", probe], STD, PACKAGE)
    return run_stage0("check", probe, STD, ROOT, "")


def run_stage0(command: str, file: str, stdlib: str, cwd: str, scratch: str) -> tuple[int, str]:
    env = {**os.environ, "CHARMI_STDLIB": stdlib}
    argv = [os.path.join(ROOT, "x"), "run", "--", compiler(), command, file]
    if command == "build":
        argv += ["-o", os.path.join(scratch, "probe.out")]
    done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    return done.returncode, done.stdout + done.stderr


def llvm_lld_words() -> list[str]:
    """The link words that make a test build of the compiler link LLVM statically (tools/xcli/build.py)."""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    from xcli.build import llvm_lld_words as words

    return words()


def run_in_package(command: list[str], stdlib: str, package: str) -> tuple[int, str]:
    """Exit status and output of `command` run by the compiler inside the compiler's package `package`: a test build
    without a run of a patched file of the compiler (stage 0 alone builds the compiler without its tests, so a limit met
    only in a test module shows there), or a check of a program probe that imports its modules."""
    argv = [os.path.join(ROOT, "x"), "run", "--", compiler(), *command]
    env = {**os.environ, "CHARMI_STDLIB": stdlib}
    done = subprocess.run(argv, cwd=package, env=env, capture_output=True, text=True, check=False)
    return done.returncode, done.stdout + done.stderr


class Workarounds(unittest.TestCase):
    def test_every_marker_names_a_row(self) -> None:
        rows = table()
        for path, line, ident in markers():
            self.assertIsNotNone(ident, f"{path}:{line}: a TODO(workaround) needs an id: TODO(workaround/<id>)")
            self.assertIn(ident, rows, f"{path}:{line}: `{ident}` is not a row of compiler/WORKAROUNDS.md")

    def test_every_row_has_a_marker_and_a_probe(self) -> None:
        used = {ident for _, _, ident in markers()}
        for ident, probe in table().items():
            self.assertIn(ident, used, f"row `{ident}` has no marker in compiler/src or std: remove the row")
            self.assertEqual(probe, ident, f"row `{ident}`: its probe column names its probe")
            self.assertTrue(os.path.exists(probe_file(ident)), f"no probe for `{ident}`")

    def test_every_probe_is_a_confirmed_row(self) -> None:
        rows = table()
        for name in sorted(os.listdir(PROBES)):
            ident = name.rsplit(".", 1)[0]
            self.assertTrue(name.endswith((".charmi", ".patch")) and ident in rows, f"probe {name} is not a row")

    def test_probes_are_still_refused(self) -> None:
        for ident in table():
            probe = probe_file(ident)
            with open(probe, encoding="utf-8") as f:
                m = REFUSED.match(f.readline().strip())
            self.assertIsNotNone(m, f"{probe}: the first line is `// refused: CODE`")
            code, output = refusal(probe)
            self.assertNotEqual(code, 0, f"limit {ident} is gone: remove its workarounds (see WORKAROUNDS.md)")
            said = FAILED_RUN if m.group(1) == "run" else m.group(1)
            self.assertIn(said, output, f"limit {ident}: the installed compiler no longer says {said}")


class PatchedCopy(unittest.TestCase):
    def test_a_patch_of_std_changes_the_copy_only(self) -> None:
        name = os.path.join("std", "os.charmi")
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            first = f.readline()
            second = f.readline()
        # The second line is context: a hunk without any is taken to end the file.
        patch_text = (
            "check: std/os.charmi\n\n"
            f"--- a/std/os.charmi\n+++ b/std/os.charmi\n@@ -1,2 +1,2 @@\n-{first}+// patched\n {second}"
        )
        with tempfile.TemporaryDirectory() as tmp:
            patch = os.path.join(tmp, "probe.patch")
            with open(patch, "w", encoding="utf-8") as f:
                f.write(patch_text)
            into = os.path.join(tmp, "copy")
            os.mkdir(into)
            checked = patched_copy(patch, into)
            self.assertEqual(os.path.join(into, name), checked)
            with open(checked, encoding="utf-8") as f:
                self.assertEqual("// patched\n", f.readline())
            self.assertTrue(os.path.isdir(os.path.join(into, "compiler", "src")))
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            self.assertEqual(first, f.readline())


if __name__ == "__main__":
    unittest.main()
