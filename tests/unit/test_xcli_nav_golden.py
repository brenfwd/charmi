"""The navigation commands that moved into the xcore core (outline, at, map, grep, find, uses, sym, changed, doc, q)
print byte for byte what Charmi's own implementation printed.

`data/xcli_nav/cases.json` holds the outputs of the pre-split `./x` (tools/xcli/nav.py, docs.py, run.py of the previous implementation)
for fixed invocations on the fixture repository in `data/xcli_nav/files`.  The test builds that repository in a
temporary directory, runs this checkout's `./x` and compares.  To record again from another checkout:
`uv run python tests/unit/test_xcli_nav_golden.py --record CHECKOUT` (its tools/xcli and x run the cases)."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "tests", "unit", "data", "xcli_nav")
CASES = os.path.join(DATA, "cases.json")

GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}
Q_SCRIPT = "echo ok; echo 'error: boom' >&2; exit 3"
CASE_ARGS = [
    ["help"],
    ["outline", "compiler/src/demo.charmi"], ["outline", "compiler/src/demo.charmi", "--all"],
    ["outline", "compiler/src/demo.charmi", "5-20"], ["outline", "compiler/src/demo.charmi", "-k", "helper"],
    ["outline", "compiler/src/demo.charmi", "--rev", "HEAD"], ["outline", "tools/helper.py"], ["outline", "guide"],
    ["outline", "docs/guide.md", "-k", "Beta"], ["outline", "nosuch.charmi"], ["outline", "compiler/src/demo.charmi", "bad"],
    ["at", "compiler/src/demo.charmi:9"], ["at", "compiler/src/demo.charmi:5-14", "compiler/src/demo.charmi@HEAD:20"],
    ["at", "compiler/src/demo.charmi:999"], ["at", "compiler/src/demo.charmi:30-999"], ["at", "nonsense"],
    ["at", "tools/helper.py:9", "--rev", "HEAD"], ["at", "docs/guide.md:20"],
    ["map"], ["map", "std"], ["map", "-k", "util"], ["map", "nosuchdir"],
    ["sym", "helper"], ["sym", "helper", "-b"], ["sym", "Counter", "tools"], ["sym", "nothere"], ["sym", "norm", "clamp"],
    ["uses", "helper"], ["uses", "LIMIT", "compiler"], ["uses", "nothere"],
    ["grep", "helper"], ["grep", "-i", "POINT"], ["grep", "-l", "helper"], ["grep", "-c", "helper"],
    ["grep", "-e", "clamp", "-e", "twice"], ["grep", "-w", "-m", "2", "helper"], ["grep", "-k", "Beta", "helper"],
    ["grep", "helper", "--at"], ["grep", "-A1", "-B1", "fn clamp"], ["grep", "fn ("], ["grep", "--rev", "HEAD", "helper"],
    ["grep", "zzzunmatched"], ["grep", "helper", "--include", "*.py"], ["grep", "helper", "--exclude", "*.md"],
    ["find", "helper", "tools"], ["find", "Counter"], ["find", "nothere"],
    ["changed"], ["changed", "HEAD"], ["changed", "HEAD", "--diff"], ["changed", "HEAD", "--diff", "-k", "bump"],
    ["changed", "HEAD", "tools"],
    ["doc", "guide"], ["doc", "guide", "Beta"], ["doc", "guide", "-k", "Alpha"], ["doc", "guide", "--items"],
    ["doc", "guide", "--lead", "1"], ["doc", "SKILL"], ["doc", "Types"], ["doc", "nosuchthing"], ["doc", "spec", "Syntax"],
    ["doc", "guide", "-k", ""],
    ["q", "--", "sh", "-c", Q_SCRIPT], ["q", "--last"], ["q", "--last", "-k", "boom"], ["q"],
]


def copy_tools(source: str, fixture: str, with_core: bool) -> None:
    os.makedirs(os.path.join(fixture, "tools"), exist_ok=True)
    # tools/trunk.py and tools/TRUNK: the trunk branch name tools/xcli imports (trunk-const).
    trunk = (os.path.join("tools", "trunk.py"), os.path.join("tools", "TRUNK"))
    for name in ("x", os.path.join("tools", "xcli")) + trunk + ((os.path.join("tools", "xcore"), ".xcli") if with_core else ()):
        src, dst = os.path.join(source, name), os.path.join(fixture, name)
        if os.path.isdir(src):
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(src, dst)


def sh(fixture: str, *argv: str) -> None:
    subprocess.run(argv, cwd=fixture, check=True, capture_output=True, env={**os.environ, **GIT_ENV})


def build_fixture(fixture: str, source: str, with_core: bool) -> None:
    shutil.copytree(os.path.join(DATA, "files"), fixture, dirs_exist_ok=True)
    copy_tools(source, fixture, with_core)
    sh(fixture, "git", "init", "-q")
    with open(os.path.join(fixture, ".git", "info", "exclude"), "w", encoding="utf-8") as f:
        f.write("/x\n/.xcli/\n/tools/xcli/\n/tools/xcore/\n/tools/trunk.py\n/tools/TRUNK\n")  # the implementation under test is not fixture content
    sh(fixture, "git", "add", "-A")
    sh(fixture, "git", "commit", "-q", "-m", "fixture")
    with open(os.path.join(fixture, "compiler/src/demo.charmi"), "a", encoding="utf-8") as f:
        f.write("\npub fn extra(a: i32) i32 {\n    helper(a)\n}\n")
    with open(os.path.join(fixture, "tools/helper.py"), "a", encoding="utf-8") as f:
        f.write("\n\ndef later(c):\n    return c.bump(2)\n")
    with open(os.path.join(fixture, "tools/helper.py"), encoding="utf-8") as f:
        text = f.read().replace("self.n += by", "self.n += by * 1")
    with open(os.path.join(fixture, "tools/helper.py"), "w", encoding="utf-8") as f:
        f.write(text)


def run_case(fixture: str, argv: list[str]) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("CHARMI_Q_DIR", "XCLI_PROJECT")}
    env.update(GIT_ENV, CHARMI_X_NO_SLICE="1")
    done = subprocess.run([os.path.join(fixture, "x"), *argv], cwd=fixture, env=env, capture_output=True, text=True,
                          timeout=120, check=False)
    out = done.stdout + ("\n-- stderr --\n" + done.stderr if done.stderr else "")
    out = out.replace(os.path.realpath(fixture), "ROOT").replace(fixture, "ROOT")
    return {"argv": argv, "code": done.returncode, "out": re.sub(r"log=\S+", "log=LOG", out)}


def run_all(source: str, with_core: bool) -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        fixture = os.path.join(tmp, "repo")
        build_fixture(fixture, source, with_core)
        return [run_case(fixture, argv) for argv in CASE_ARGS]


class NavGoldenTest(unittest.TestCase):
    def test_moved_commands_print_what_the_charmi_implementation_printed(self):
        with open(CASES, encoding="utf-8") as f:
            expected = json.load(f)
        self.assertEqual([c["argv"] for c in expected], CASE_ARGS, "cases.json is out of date: record it again")
        for want, got in zip(expected, run_all(ROOT, with_core=True)):
            with self.subTest(argv=" ".join(want["argv"])):
                self.assertEqual((got["code"], got["out"]), (want["code"], want["out"]))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--record"]:
        with open(CASES, "w", encoding="utf-8") as f:
            json.dump(run_all(os.path.abspath(sys.argv[2]), with_core=False), f, indent=1, ensure_ascii=False)
            f.write("\n")
    else:
        unittest.main()
