"""Build steps: ``@embed_dir("../web/dist", build = "...")`` and ``[[build.step]]`` (decision build-steps).

The fixture's build command is a shell script that appends a line to ``runs.log`` (outside its inputs) each time
it runs, so the tests count work, never time.  Its behaviour comes from its inputs: ``web/mode`` says ``fail``
(error output, exit 2) or ``noout`` (exits 0 without writing ``dist``).

    uv run python -m unittest tests.charmc.test_build_steps   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_charmi_cmd import CharmiTest, TIMEOUT  # noqa: E402

TOML = """[package]
name = "app"
"""

MAIN = """const WEB = @embed_dir("../web/dist", build = "./build.sh"{extra})

pub fn main(env: Env) !void {{
    errdefer env.finish()
    var out = env.stdout()
    out.print(WEB.get("index.html") ?? "none")?
    env.finish()
    Ok()
}}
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

GEN = """#!/bin/sh
echo run >> runs.log
mkdir -p gen
cat VERSION > gen/v.txt
"""

MAIN_GEN = """const V = @embed_file("../gen/v.txt")

pub fn main(env: Env) !void {
    errdefer env.finish()
    var out = env.stdout()
    out.print(V)?
    env.finish()
    Ok()
}
"""


class BuildStepsTest(CharmiTest):
    def write(self, rel: str, text: str, exe: bool = False) -> str:
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        if exe:
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def app(self, extra: str = "") -> str:
        self.write("app/charmi.toml", TOML)
        self.write("app/src/main.charmi", MAIN.format(extra=extra))
        self.write("app/web/build.sh", BUILD, exe=True)
        self.write("app/web/src/msg.txt", "hello")
        return os.path.join(self.work, "app")

    def charmi(self, *args: str, cwd: str | None = None, env_extra: dict | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env.pop("MODE", None)
        env.update(env_extra or {})
        return subprocess.run([*_compiler.command(), *args], cwd=cwd or self.work, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def runs(self, pkg: str) -> int:
        """How many times the step ran so far."""
        try:
            with open(os.path.join(pkg, "runs.log")) as f:
                return len(f.read().splitlines())
        except FileNotFoundError:
            return 0

    def run_ok(self, pkg: str, *args: str, **kw) -> str:
        r = self.charmi("run", *args, cwd=pkg, **kw)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def fails(self, pkg: str, cmd: str = "build") -> str:
        r = self.charmi(cmd, cwd=pkg)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        return r.stderr


class EmbedStepTests(BuildStepsTest):
    def test_first_build_runs_the_step(self) -> None:
        pkg = self.app()
        r = self.charmi("run", cwd=pkg)
        self.assertEqual((r.returncode, r.stdout), (0, "hello"), r.stderr)
        self.assertIn("Building ", r.stderr)
        self.assertIn("(./build.sh)", r.stderr)
        self.assertEqual(self.runs(pkg), 1)

    def test_an_unchanged_step_does_not_run_again(self) -> None:
        pkg = self.app()
        self.run_ok(pkg)
        self.assertEqual(self.run_ok(pkg), "hello")
        self.charmi("check", cwd=pkg)
        self.assertEqual(self.charmi("build", cwd=pkg).returncode, 0)
        self.assertEqual(self.runs(pkg), 1)

    def test_an_input_change_runs_the_step_once(self) -> None:
        pkg = self.app()
        self.run_ok(pkg)
        self.write("app/web/src/msg.txt", "changed")
        self.assertEqual(self.run_ok(pkg), "changed")
        self.assertEqual(self.run_ok(pkg), "changed")
        self.assertEqual(self.runs(pkg), 2)

    def test_a_deleted_output_is_made_again(self) -> None:
        pkg = self.app()
        self.run_ok(pkg)
        os.remove(os.path.join(pkg, "web", "dist", "index.html"))
        self.assertEqual(self.run_ok(pkg), "hello")
        self.assertEqual(self.runs(pkg), 2)

    def test_a_declared_variable_is_part_of_the_key(self) -> None:
        pkg = self.app(extra=', env = ["MODE"]')
        self.run_ok(pkg, env_extra={"MODE": "a"})
        self.run_ok(pkg, env_extra={"MODE": "a"})
        self.run_ok(pkg, env_extra={"MODE": "b"})
        self.assertEqual(self.runs(pkg), 2)

    def test_declared_inputs_limit_what_invalidates(self) -> None:
        pkg = self.app(extra=', inputs = ["src/**", "build.sh"]')
        self.run_ok(pkg)
        self.write("app/web/README.md", "not an input")
        self.run_ok(pkg)
        self.assertEqual(self.runs(pkg), 1)
        self.write("app/web/src/msg.txt", "again")
        self.assertEqual(self.run_ok(pkg), "again")
        self.assertEqual(self.runs(pkg), 2)

    def test_git_ignored_files_are_not_default_inputs(self) -> None:
        pkg = self.app()
        web = os.path.join(pkg, "web")
        subprocess.run(["git", "init", "-q", web], check=True, capture_output=True)
        self.write("app/web/.gitignore", "dist/\nscratch.txt\n")
        self.run_ok(pkg)
        self.write("app/web/scratch.txt", "ignored")
        self.run_ok(pkg)
        self.assertEqual(self.runs(pkg), 1)
        self.write("app/web/src/new.txt", "untracked but not ignored")
        self.run_ok(pkg)
        self.assertEqual(self.runs(pkg), 2)

    def test_a_failing_command_shows_its_error_output_at_the_call(self) -> None:
        pkg = self.app()
        self.write("app/web/mode", "fail")
        err = self.fails(pkg)
        self.assertIn("error[K0206]: the build step of `@embed_dir(\"../web/dist\")` failed: `./build.sh` exited "
                      "with status 2", err)
        self.assertIn("src/main.charmi:1:", err)
        self.assertIn("error: src/msg.txt:1: Unexpected token", err)
        self.assertEqual(self.runs(pkg), 1)
        # A failed step is not stamped: the next build runs it again.
        self.fails(pkg)
        self.assertEqual(self.runs(pkg), 2)

    def test_a_missing_output_is_an_error_at_the_call(self) -> None:
        pkg = self.app()
        self.write("app/web/mode", "noout")
        err = self.fails(pkg, "check")
        self.assertIn("error[K0206]: the build step of `@embed_dir(\"../web/dist\")` ran `./build.sh`, but ", err)
        self.assertIn("is missing or empty afterwards", err)
        self.assertIn("src/main.charmi:1:", err)

    def test_a_trailing_slash_still_checks_the_output(self) -> None:
        pkg = self.app()
        self.write("app/src/main.charmi", MAIN.format(extra="").replace('"../web/dist"', '"../web/dist/"'))
        self.write("app/web/mode", "noout")
        self.assertIn("is missing or empty afterwards", self.fails(pkg, "check"))

    def test_a_declared_input_may_be_git_ignored(self) -> None:
        pkg = self.app(extra=', inputs = ["src", ".env"]')
        subprocess.run(["git", "init", "-q", os.path.join(pkg, "web")], check=True, capture_output=True)
        self.write("app/web/.gitignore", "dist/\n.env\n")
        self.write("app/web/.env", "A=1")
        self.run_ok(pkg)
        self.write("app/web/.env", "A=2")
        self.run_ok(pkg)
        self.assertEqual(self.runs(pkg), 2)

    def test_a_missing_tool_says_how_to_install_it(self) -> None:
        self.app()
        self.write("app/src/main.charmi", MAIN.format(extra="").replace("./build.sh", "bun run build"))
        # A PATH without bun (the compiler finds its own tools without it).
        r = self.charmi("check", cwd=os.path.join(self.work, "app"), env_extra={"PATH": "/usr/bin:/bin"})
        err = r.stderr
        self.assertEqual(r.returncode, 1, err)
        self.assertIn("error[K0206]: the build step of `@embed_dir(\"../web/dist\")` runs `bun`, which is not "
                      "installed or not on PATH", err)
        self.assertIn("https://bun.sh", err)

    def test_a_badly_written_option_is_refused(self) -> None:
        self.app(extra=", inputs = 3")
        err = self.fails(os.path.join(self.work, "app"), "check")
        self.assertIn("error[C0201]: the `inputs` option of `@embed_dir` must be a list of non-empty string "
                      "literals", err)
        self.assertEqual(self.runs(os.path.join(self.work, "app")), 0)


class ManifestStepTests(BuildStepsTest):
    def test_a_manifest_step_runs_once_and_again_on_change(self) -> None:
        self.write("app/charmi.toml", TOML + '\n[[build.step]]\nrun = "./gen.sh"\nout = "gen/v.txt"\n'
                   'inputs = ["VERSION", "gen.sh"]\n')
        self.write("app/src/main.charmi", MAIN_GEN)
        self.write("app/gen.sh", GEN, exe=True)
        self.write("app/VERSION", "1.0")
        pkg = os.path.join(self.work, "app")
        self.assertEqual(self.run_ok(pkg), "1.0")
        self.assertEqual(self.run_ok(pkg), "1.0")
        self.assertEqual(self.runs(pkg), 1)
        self.write("app/VERSION", "1.1")
        self.assertEqual(self.run_ok(pkg), "1.1")
        self.assertEqual(self.runs(pkg), 2)

    def test_a_manifest_step_needs_run_and_out(self) -> None:
        self.write("app/charmi.toml", TOML + '\n[[build.step]]\nrun = "./gen.sh"\n')
        self.write("app/src/main.charmi", MAIN_GEN)
        err = self.fails(os.path.join(self.work, "app"), "check")
        self.assertIn("needs `run` and `out`", err)


if __name__ == "__main__":
    unittest.main()
