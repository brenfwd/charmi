"""Build steps: ``@embed_dir("../web/dist", build = "...")`` (spec 6.1, 7.6 "Build steps").

The fixture's build command is a shell script that appends a line to ``runs.log`` (outside its inputs) each time it
runs, so the tests count work, never time.  Its behaviour comes from its inputs: ``web/mode`` says ``fail`` (error
output, exit 2) or ``noout`` (exits 0 without writing ``dist``).
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HANG = 300  # seconds: only stops a hung compiler

TOML = '[package]\nname = "app"\n'

# The assertion is a compile-time one, so `charmi check` reads what the step made.
MAIN = """const WEB = @embed_dir("../web/dist", build = "./build.sh"{extra})

comptime {{ if WEB.get("index.html") != Some("{want}") {{ @compile_error("another page") }} }}

pub fn main() i32 {{ 0 }}
"""

BUILD = """#!/bin/sh
echo run >> ../runs.log
mode=$(cat mode 2>/dev/null)
if [ "$mode" = fail ]; then
    echo "building for production..."
    echo "error: src/msg.txt:1: Unexpected token" >&2
    exit 2
fi
rm -rf dist
[ "$mode" = noout ] && exit 0
mkdir -p dist
cp src/msg.txt dist/index.html
"""


class BuildStepCase(unittest.TestCase):
    """A package `app` whose `web/dist` its build step makes, and a build cache of its own."""

    def setUp(self) -> None:
        self.work = os.path.realpath(tempfile.mkdtemp(prefix="charmi-steps-"))
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)
        self.app = os.path.join(self.work, "app")

    def write(self, rel: str, text: str, exe: bool = False) -> None:
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        if exe:
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    def package(self, extra: str = "", want: str = "hello") -> None:
        self.write("app/charmi.toml", TOML)
        self.write("app/src/main.charmi", MAIN.format(extra=extra, want=want))
        self.write("app/web/build.sh", BUILD, exe=True)
        self.write("app/web/src/msg.txt", "hello")

    def charmi(self, *args: str, cwd: str | None = None, **env: str) -> subprocess.CompletedProcess:
        environ = {**os.environ, "XDG_CACHE_HOME": os.path.join(self.work, "cache"), "GIT_CONFIG_GLOBAL": os.devnull,
                   "GIT_CONFIG_NOSYSTEM": "1", **env}
        return subprocess.run([*compiler.command(), *args, "--stdlib", os.path.join(ROOT, "std")], cwd=cwd or self.app,
                              env=environ, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=HANG)

    def passes(self, **env: str) -> str:
        done = self.charmi("check", **env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stderr

    def fails(self) -> str:
        done = self.charmi("check")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def runs(self, package: str = "app") -> int:
        """How many times the package's step ran."""
        try:
            with open(os.path.join(self.work, package, "runs.log"), encoding="utf-8") as f:
                return len(f.read().splitlines())
        except FileNotFoundError:
            return 0


class WhenAStepRuns(BuildStepCase):
    def test_a_missing_output_is_made_once(self) -> None:
        self.package()
        self.assertIn("Building web/dist (./build.sh)", self.passes())
        self.assertNotIn("Building", self.passes())
        self.assertEqual(self.runs(), 1)

    def test_an_input_change_runs_it_once_more(self) -> None:
        self.package()
        self.passes()
        self.write("app/web/src/msg.txt", "changed")
        self.write("app/src/main.charmi", MAIN.format(extra="", want="changed"))
        self.passes()
        self.passes()
        self.assertEqual(self.runs(), 2)

    def test_an_emptied_output_is_made_again(self) -> None:
        self.package()
        self.passes()
        os.remove(os.path.join(self.app, "web", "dist", "index.html"))
        self.passes()
        self.assertEqual(self.runs(), 2)

    def test_a_declared_variable_is_part_of_the_key(self) -> None:
        self.package(extra=', env = ["MODE"]')
        self.passes(MODE="a")
        self.passes(MODE="a")
        self.passes(MODE="b")
        self.assertEqual(self.runs(), 2)

    def test_declared_inputs_limit_what_runs_it(self) -> None:
        self.package(extra=', inputs = ["src/**", "build.sh"]')
        self.passes()
        self.write("app/web/README.md", "not an input")
        self.passes()
        self.assertEqual(self.runs(), 1)
        self.write("app/web/src/more.txt", "an input")
        self.passes()
        self.assertEqual(self.runs(), 2)

    def test_git_ignored_files_are_inputs_only_when_declared(self) -> None:
        self.package()
        subprocess.run(["git", "init", "-q", os.path.join(self.app, "web")], check=True, capture_output=True)
        self.write("app/web/.gitignore", "dist/\nscratch.txt\n")
        self.passes()
        self.write("app/web/scratch.txt", "ignored")
        self.passes()
        self.assertEqual(self.runs(), 1)
        self.write("app/web/src/new.txt", "untracked, not ignored")
        self.passes()
        self.assertEqual(self.runs(), 2)
        self.write("app/src/main.charmi", MAIN.format(extra=', inputs = ["src", "scratch.txt"]', want="hello"))
        self.passes()
        self.write("app/web/scratch.txt", "declared")
        self.passes()
        self.assertEqual(self.runs(), 4)

    def test_without_a_cache_it_runs_each_time(self) -> None:
        self.package()
        self.passes(CHARMI_NO_CACHE="1")
        self.passes(CHARMI_NO_CACHE="1")
        self.assertEqual(self.runs(), 2)


class WhatIsReported(BuildStepCase):
    def test_a_failing_command_shows_the_end_of_its_output(self) -> None:
        self.package()
        self.write("app/web/mode", "fail")
        said = self.fails()
        self.assertIn('error[K0206]: the build step of `@embed_dir("../web/dist")` failed: `./build.sh` exited with '
                      "status 2", said)
        self.assertIn("src/main.charmi:1:", said)
        self.assertIn("error: src/msg.txt:1: Unexpected token", said)
        # A failed step is not stamped: the next compile runs it again.
        self.fails()
        self.assertEqual(self.runs(), 2)

    def test_an_output_the_command_does_not_make(self) -> None:
        self.package()
        self.write("app/web/mode", "noout")
        said = self.fails()
        self.assertIn("ran `./build.sh`, but `web/dist` is missing or empty afterwards", said)

    def test_a_program_that_is_not_installed(self) -> None:
        self.package()
        self.write("app/src/main.charmi", MAIN.format(extra="", want="").replace("./build.sh", "no-such-tool build"))
        said = self.fails()
        self.assertIn("runs `no-such-tool`, which is not installed or not on PATH", said)
        self.assertIn("install `no-such-tool` and put it on PATH", said)

    def test_an_input_outside_the_directory(self) -> None:
        self.package(extra=', inputs = ["../src"]')
        self.assertIn("has the input `../src`, which leaves the step's directory", self.fails())
        self.assertEqual(self.runs(), 0)

    def test_options_that_are_no_literals(self) -> None:
        self.package(extra=", inputs = 3")
        self.assertIn("error[C0201]: the `inputs` option of `@embed_dir` must be a list of string literals",
                      self.fails())
        self.write("app/src/main.charmi", 'const W = @embed_dir("../web/dist", env = ["A"])\npub fn main() i32 { 0 }\n')
        self.assertIn("the `env` option of `@embed_dir` belongs to a build step", self.fails())
        self.assertEqual(self.runs(), 0)


class DependencySteps(BuildStepCase):
    def dependency(self, build: str = "") -> None:
        self.write("extweb/charmi.toml", '[package]\nname = "extweb"\n')
        self.write("extweb/src/lib.charmi", 'const ASSETS = @embed_dir("../web/dist", build = "./build.sh")\n'
                   "pub fn count() usize { ASSETS.len() }\n")
        self.write("extweb/web/build.sh", BUILD, exe=True)
        self.write("extweb/web/src/msg.txt", "from a dependency")
        self.write("app/charmi.toml", TOML + build + '\n[dependencies]\nextweb = { path = "../extweb" }\n')
        self.write("app/src/main.charmi",
                   "import extweb.lib\npub fn main() i32 { i32.try_from(lib.count()) ?? 0 }\n")

    def test_a_dependency_runs_none_unless_allowed(self) -> None:
        self.dependency()
        said = self.fails()
        self.assertIn("belongs to the dependency `extweb`, which is not allowed to run build steps", said)
        self.assertIn('allow_dep_steps = ["extweb"]', said)
        self.assertEqual(self.runs("extweb"), 0)
        self.dependency(build='\n[build]\nallow_dep_steps = ["extweb"]\n')
        self.passes()
        self.assertEqual(self.runs("extweb"), 1)


if __name__ == "__main__":
    unittest.main()
