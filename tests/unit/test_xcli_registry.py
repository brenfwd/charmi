"""./x registry (tools/xcli/__main__.py): every subcommand has help and a handler, the help is generated from it, an
unknown subcommand exits 2 with a hint, and the slice-entering subcommands are the ones CLAUDE.md names."""

import contextlib
import importlib
import io
import os
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import __main__ as xmain  # noqa: E402
from xcli import coord  # noqa: E402
from xcli import registry  # noqa: E402

NEEDS_SLICE = {"loop", "check", "build", "test", "corpus", "fmt", "gate", "selfhost", "selfbuild", "smoke", "land", "preflight", "regen", "run",
               "bootstrap", "sig", "hover", "def", "py", "tla"}


def x(*args: str, env_extra: dict | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ, CHARMI_X_NO_SLICE="1", **(env_extra or {}))
    return subprocess.run([os.path.join(ROOT, "x"), *args], env=env, capture_output=True, text=True, timeout=60)


class RegistryTests(unittest.TestCase):
    def test_names_and_aliases_are_unique(self):
        seen = [n for c in xmain.COMMANDS for n in (c.name, *c.aliases)]
        self.assertEqual(len(seen), len(set(seen)))

    def test_every_subcommand_has_help_and_a_handler(self):
        for c in xmain.COMMANDS:
            self.assertTrue(c.usage.startswith(c.name), c.name)
            self.assertTrue(c.help.strip() and c.group, c.name)
            module = importlib.import_module(c.module if "." in c.module else "xcli." + c.module)
            self.assertTrue(callable(getattr(module, "main", None)), c.name)
            known = getattr(module, "ADDERS", None) or getattr(module, "HANDLERS", None) or coord.SCRIPTS
            # `run` and a command that is its own module (`remote`) have no table of handlers.
            if c.name != "run" and c.module != c.name:
                self.assertIn(c.name, known, c.name)

    def test_every_handler_is_a_subcommand(self):
        # A handler missing from COMMANDS is unreachable: `./x smoke` once said "unknown subcommand" and failed the
        # land gate's smoke stage.
        from xcli import compiler
        names = {c.name for c in xmain.COMMANDS if c.module == "compiler"}
        self.assertEqual(set(compiler.HANDLERS) - names, set())

    def test_land_gate_stages_are_subcommands(self):
        from xcli import compiler_land
        stages = [*compiler_land.FIRST, *compiler_land.BESIDE, compiler_land.SMOKE]
        for name, argv in stages:
            self.assertIsNotNone(xmain.lookup(argv[1]), name)

    def test_help_lists_every_subcommand(self):
        p = x("help")
        self.assertEqual(p.returncode, 0, p.stderr)
        for c in xmain.COMMANDS:
            self.assertIn(f"  ./x {c.usage}", p.stdout, c.name)
        self.assertEqual(x("--help").stdout, p.stdout)
        self.assertEqual(x().stdout, p.stdout)

    def test_unknown_subcommand_exits_2_with_a_hint(self):
        p = x("frobnicate")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, "")
        self.assertIn("unknown subcommand 'frobnicate' (run './x help' for usage)", p.stderr)

    def test_aliases_find_their_command(self):
        command = registry.Command("demo", "demo", "demo", registry.COORD, "coord", aliases=("demo-alias",))
        with mock.patch.object(registry, "COMMANDS", (command,)):
            self.assertIs(xmain.lookup("demo-alias"), command)
            self.assertIs(xmain.lookup("demo"), command)

    def test_dropped_aliases_are_gone(self):
        for alias in ("devbuild", "gatepush", "decisions", "decision", "d", "todo"):
            self.assertIsNone(xmain.lookup(alias))

    def test_the_slice_is_entered_by_the_compile_and_test_subcommands_only(self):
        entering = {c.name for c in xmain.COMMANDS if c.needs_slice}
        self.assertEqual(entering, NEEDS_SLICE)

    def test_the_wrapper_is_a_few_lines_of_sh(self):
        with open(os.path.join(ROOT, "x"), encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip() and not ln.startswith("#")]
        self.assertLessEqual(len(lines), 8)
        self.assertEqual(lines[-1], 'XCLI_PROJECT=$ROOT exec python3 -I "$ROOT/tools/xcore/__main__.py" "$@"')

    def test_the_core_project_command_works_through_the_shim(self):
        done = x("project")  # it once failed: unknown subcommand (the core commands were all switched off)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("project charmi at", done.stdout)
        for name in ("sub", "wait"):
            self.assertIn("usage: ./x " + name, x(name).stderr + x(name).stdout)

    def test_run_without_a_command_is_a_usage_error(self):
        p = x("run")
        self.assertEqual((p.returncode, p.stdout), (2, ""))
        self.assertIn("usage: ./x run [--] <command...>", p.stderr)

    def test_help_function_matches_the_script_output(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(xmain.main(["help"]), 0)
        self.assertTrue(out.getvalue().startswith(xmain.help_text()))  # then the core section (`project`)


if __name__ == "__main__":
    unittest.main()
