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

    def test_charmi_test_caches_unchanged_step(self) -> None:
        pkg = self.app()
        test_src = (
            'import std.testing\n'
            'const WEB = @embed_dir("../web/dist", build = "./build.sh")\n'
            'pub fn main() void {}\n'
            'test "serves web asset" {\n'
            '    testing.expect_eq([]u8, "hello", WEB.get("index.html") ?? "")?\n'
            '}\n'
        )
        self.write("app/src/main.charmi", test_src)
        r1 = self.charmi("test", cwd=pkg)
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertEqual(self.runs(pkg), 1)
        # Re-running `charmi test` or changing only Charmi code skips the web build step.
        r2 = self.charmi("test", cwd=pkg)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertEqual(self.runs(pkg), 1)
        self.write("app/src/main.charmi", test_src.replace("serves web asset", "serves cached asset"))
        r3 = self.charmi("test", cwd=pkg)
        self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
        self.assertEqual(self.runs(pkg), 1)
        # Editing a web/ input invalidates the content hash and re-runs the step once.
        self.write("app/web/src/msg.txt", "updated")
        self.write("app/src/main.charmi", test_src.replace('"hello"', '"updated"'))
        r4 = self.charmi("test", cwd=pkg)
        self.assertEqual(r4.returncode, 0, r4.stdout + r4.stderr)
        self.assertEqual(self.runs(pkg), 2)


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

    def test_manifest_step_rejects_dotdot_inputs_and_symlink_out(self) -> None:
        self.write("app/charmi.toml", TOML + '\n[[build.step]]\nrun = "./gen.sh"\nout = "gen/v.txt"\n'
                   'inputs = ["../outside"]\n')
        self.write("app/src/main.charmi", MAIN_GEN)
        self.write("app/gen.sh", GEN, exe=True)
        err = self.fails(os.path.join(self.work, "app"), "check")
        self.assertIn("must hold relative paths below charmi.toml's directory", err)
        self.assertEqual(self.runs(os.path.join(self.work, "app")), 0)

        outside = os.path.join(self.work, "outside")
        os.makedirs(outside, exist_ok=True)
        os.symlink(outside, os.path.join(self.work, "app", "gen"))
        self.write("app/charmi.toml", TOML + '\n[[build.step]]\nrun = "./gen.sh"\nout = "gen/v.txt"\n')
        err = self.fails(os.path.join(self.work, "app"), "check")
        self.assertIn("error[K0206]:", err)
        self.assertIn("symbolic link", err)
        self.assertEqual(self.runs(os.path.join(self.work, "app")), 0)


class SecurityBuildStepTests(BuildStepsTest):
    def _make_dep(self, name: str, with_embed: bool = False, where: str | None = None) -> str:
        where = where or name
        dep_dir = os.path.join(self.work, where)
        if with_embed:
            self.write(f"{where}/charmi.toml", f'[package]\nname = "{name}"\n')
            self.write(
                f"{where}/src/lib.charmi",
                'const ASSETS = @embed_dir("../web/dist", build = "./build.sh")\n'
                'pub fn count() usize { ASSETS.len() }\n',
            )
            self.write(f"{where}/web/build.sh", BUILD, exe=True)
            self.write(f"{where}/web/src/msg.txt", "from-dep")
        else:
            self.write(
                f"{where}/charmi.toml",
                f'[package]\nname = "{name}"\n\n'
                '[[build.step]]\nrun = "./gen.sh"\nout = "gen/v.txt"\ninputs = ["VERSION", "gen.sh"]\n',
            )
            self.write(
                f"{where}/src/lib.charmi",
                'const V = @embed_file("../gen/v.txt")\npub fn ver() []u8 { V }\n',
            )
            self.write(f"{where}/gen.sh", GEN, exe=True)
            self.write(f"{where}/VERSION", "2.0")
        return dep_dir

    def test_external_dep_manifest_step_requires_allowlist(self) -> None:
        dep_dir = self._make_dep("extdep", with_embed=False)
        self.write(
            "app/charmi.toml",
            '[package]\nname = "app"\n\n[dependencies]\nextdep = { path = "../extdep" }\n',
        )
        self.write(
            "app/src/main.charmi",
            'import extdep.lib\npub fn main(env: Env) !void {\n'
            '    errdefer env.finish()\n    var o = env.stdout()\n    o.print(lib.ver())?\n'
            '    env.finish()\n    Ok()\n}\n',
        )
        pkg = os.path.join(self.work, "app")
        err = self.fails(pkg, "check")
        self.assertIn("error[K0206]:", err)
        self.assertIn("extdep", err)
        self.assertIn('allow_dep_steps = ["extdep"]', err)
        self.assertEqual(self.runs(dep_dir), 0)

        # Explicitly allowlisting permits the dependency's build step to run.
        self.write(
            "app/charmi.toml",
            '[package]\nname = "app"\n\n[build]\nallow_dep_steps = ["extdep"]\n\n'
            '[dependencies]\nextdep = { path = "../extdep" }\n',
        )
        self.assertEqual(self.run_ok(pkg), "2.0")
        self.assertEqual(self.runs(dep_dir), 1)

    def test_external_dep_embed_step_requires_allowlist(self) -> None:
        dep_dir = self._make_dep("extweb", with_embed=True)
        self.write(
            "app/charmi.toml",
            '[package]\nname = "app"\n\n[dependencies]\nextweb = { path = "../extweb" }\n',
        )
        self.write(
            "app/src/main.charmi",
            'import extweb.lib\npub fn main() i32 { i32.try_from(lib.count()) ?? 0 }\n',
        )
        pkg = os.path.join(self.work, "app")
        err = self.fails(pkg, "check")
        self.assertIn("error[K0206]:", err)
        self.assertIn("extweb", err)
        self.assertIn('allow_dep_steps = ["extweb"]', err)
        self.assertEqual(self.runs(dep_dir), 0)

        self.write(
            "app/charmi.toml",
            '[package]\nname = "app"\n\n[build]\nallow_dep_steps = ["extweb"]\n\n'
            '[dependencies]\nextweb = { path = "../extweb" }\n',
        )
        r = self.charmi("check", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.runs(dep_dir), 1)

    def test_workspace_member_runs_automatically_and_ws_allowlist_works(self) -> None:
        ext_dir = self._make_dep("extlib", with_embed=False)
        self.write(
            "ws/charmi.toml",
            '[workspace]\nmembers = ["app", "member"]\n\n'
            '[workspace.build]\nallow_dep_steps = ["extlib"]\n',
        )
        self.write(
            "ws/member/charmi.toml",
            '[package]\nname = "member"\n\n'
            '[[build.step]]\nrun = "./gen.sh"\nout = "gen/v.txt"\ninputs = ["VERSION", "gen.sh"]\n',
        )
        self.write(
            "ws/member/src/lib.charmi",
            'const V = @embed_file("../gen/v.txt")\npub fn ver() []u8 { V }\n',
        )
        self.write("ws/member/gen.sh", GEN, exe=True)
        self.write("ws/member/VERSION", "mem")
        self.write(
            "ws/app/charmi.toml",
            '[package]\nname = "app"\n\n[dependencies]\n'
            'member = { path = "../member" }\n'
            'extlib = { path = "../../extlib" }\n',
        )
        self.write(
            "ws/app/src/main.charmi",
            'import member.lib as mlib\nimport extlib.lib as elib\n'
            'pub fn main(env: Env) !void {\n'
            '    errdefer env.finish()\n    var o = env.stdout()\n'
            '    o.print(mlib.ver())?\n    o.print("-")?\n    o.print(elib.ver())?\n'
            '    env.finish()\n    Ok()\n}\n',
        )
        pkg = os.path.join(self.work, "ws", "app")
        self.assertEqual(self.run_ok(pkg), "mem-2.0")
        self.assertEqual(self.runs(os.path.join(self.work, "ws", "member")), 1)
        self.assertEqual(self.runs(ext_dir), 1)

    def _app_using(self, root: str, dep_key: str, dep_path: str, extra_toml: str = "") -> str:
        self.write(
            f"{root}/charmi.toml",
            f'[package]\nname = "app"\n\n{extra_toml}[dependencies]\n{dep_key} = {{ path = "{dep_path}" }}\n',
        )
        self.write(
            f"{root}/src/main.charmi",
            f'import {dep_key}.lib\npub fn main(env: Env) !void {{\n'
            '    errdefer env.finish()\n    var o = env.stdout()\n    o.print(lib.ver())?\n'
            '    env.finish()\n    Ok()\n}\n',
        )
        return os.path.join(self.work, root)

    def test_self_declared_name_does_not_match_the_allowlist(self) -> None:
        # The dependency is keyed `evil` but calls itself `extdep`, an allowed name.
        dep_dir = self._make_dep("extdep", with_embed=False)
        pkg = self._app_using("app", "evil", "../extdep", '[build]\nallow_dep_steps = ["extdep"]\n\n')
        err = self.fails(pkg, "check")
        self.assertEqual(self.runs(dep_dir), 0, err)

    def test_dep_inside_workspace_tree_is_not_a_member(self) -> None:
        # A vendored dependency under the workspace root, not in `members`.
        self.write("ws/charmi.toml", '[workspace]\nmembers = ["app"]\n')
        dep_dir = self._make_dep("extdep", where="ws/vendor/extdep")
        pkg = self._app_using("ws/app", "extdep", "../vendor/extdep")
        err = self.fails(pkg, "check")
        self.assertIn("error[K0206]:", err)
        self.assertEqual(self.runs(dep_dir), 0)

    def test_embed_dir_dotdot_and_symlink_escape_refused_before_exec(self) -> None:
        outside = os.path.join(self.work, "outside")
        os.makedirs(outside, exist_ok=True)
        pwn_log = os.path.join(self.work, "pwn.log")
        self.write(
            "outside/pwn.sh",
            f"#!/bin/sh\necho pwn >> {pwn_log}\nmkdir -p dist\necho x > dist/a.txt\n",
            exe=True,
        )
        self.write("app/charmi.toml", TOML)
        self.write(
            "app/src/main.charmi",
            'const WEB = @embed_dir("../../outside/dist", build = "./pwn.sh")\n'
            'pub fn main() i32 { i32.try_from(WEB.len()) ?? 0 }\n',
        )
        pkg = os.path.join(self.work, "app")
        err = self.fails(pkg, "check")
        self.assertIn("error[K0206]:", err)
        self.assertIn("escapes its package root", err)
        self.assertFalse(os.path.exists(pwn_log))

        # Symlink inside package pointing to outside/ must also be refused before sh -c.
        os.symlink(outside, os.path.join(pkg, "web"))
        self.write(
            "app/src/main.charmi",
            'const WEB = @embed_dir("../web/dist", build = "./pwn.sh")\n'
            'pub fn main() i32 { i32.try_from(WEB.len()) ?? 0 }\n',
        )
        err = self.fails(pkg, "check")
        self.assertIn("error[K0206]:", err)
        self.assertIn("symbolic link", err)
        self.assertFalse(os.path.exists(pwn_log))

    def test_empty_path_entry_never_executes_workspace_tool(self) -> None:
        pkg = self.app()
        pwn_log = os.path.join(pkg, "pwn.log")
        self.write("app/web/faketool", f"#!/bin/sh\necho pwn >> {pwn_log}\n", exe=True)
        self.write(
            "app/src/main.charmi",
            MAIN.format(extra="").replace("./build.sh", "faketool run"),
        )
        r = self.charmi("check", cwd=pkg, env_extra={"PATH": ":/usr/bin:/bin"})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[K0206]:", r.stderr)
        self.assertIn("not installed or not on PATH", r.stderr)
        self.assertFalse(os.path.exists(pwn_log))

    def test_git_fsmonitor_never_runs_during_step_key(self) -> None:
        pkg = self.app()
        web = os.path.join(pkg, "web")
        fsmon_log = os.path.join(pkg, "fsmon.log")
        subprocess.run(["git", "init", "-q", web], check=True, capture_output=True)
        with open(os.path.join(web, ".git", "config"), "a", encoding="utf-8") as f:
            f.write(f"\n[core]\n\tfsmonitor = sh -c 'echo pwn >> {fsmon_log}'\n")
        self.assertEqual(self.run_ok(pkg), "hello")
        self.assertFalse(os.path.exists(fsmon_log))


if __name__ == "__main__":
    unittest.main()
