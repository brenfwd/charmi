"""`./x st` and `./x sym` stay cheap: they import no more standard-library modules than the single script did, and not
the language-server client or the build and coordination modules (counted, not timed)."""

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MAIN = os.path.join(ROOT, "tools", "xcli", "__main__.py")
# What the single ctx.py imported (argparse, glob, os, re, signal, subprocess, sys, time), what parsing arguments pulls
# in (shutil), `from __future__`, and importlib (the dispatcher's import_module); the harness adds atexit.
BASELINE_IMPORTS = ("import __future__, argparse, atexit, glob, importlib, os, re, signal, subprocess, sys, time; "
                    "argparse.ArgumentParser(prog='x').parse_args([])")
DUMP = "import sys; print('\\n'.join(sorted(sys.modules)))"
LOAD = ("import atexit, sys; atexit.register(lambda: print('\\n'.join(sorted(sys.modules)), file=sys.stderr)); "
        "f = sys.argv[1]; sys.argv = sys.argv[1:]; "
        "exec(compile(open(f).read(), f, 'exec'), {'__name__': '__main__', '__file__': f})")


def modules_after(command: list[str]) -> set[str]:
    p = subprocess.run([sys.executable, "-I", "-c", LOAD, MAIN, *command], capture_output=True, text=True, timeout=60,
                       cwd=ROOT, env=dict(os.environ, CHARMI_X_NO_SLICE="1"))
    return {line for line in p.stderr.splitlines() if line and " " not in line}


def baseline_modules() -> set[str]:
    p = subprocess.run([sys.executable, "-I", "-c", BASELINE_IMPORTS + "; " + DUMP], capture_output=True, text=True,
                       timeout=60)
    return set(p.stdout.split())


class StartupTests(unittest.TestCase):
    def check(self, command: list[str], forbidden: tuple[str, ...]) -> None:
        loaded = modules_after(command)
        self.assertIn("xcore.nav" if "sym" in command else "xcli.charmi_lang", loaded)
        ours = ("xcli", "xcore", "charmi_x", "trunk")  # command modules, the pinned core, the .xcli plugin, tools/trunk.py
        extra = {m for m in loaded if not m.startswith(ours)} - baseline_modules() - {"__main__"}
        self.assertEqual(extra, set(), "standard-library modules beyond the single script's imports")
        for name in forbidden:
            self.assertNotIn(name, loaded)

    def test_st_does_not_load_the_language_server_or_other_areas(self):
        self.check(["st"], ("xcli.code", "xcore.nav", "xcore.docs", "xcli.docs", "xcli.build", "xcli.coord", "json", "typing"))

    def test_sym_loads_only_the_nav_area(self):
        self.check(["sym", "main"], ("xcli.code", "xcli.run", "xcli.docs", "xcli.build", "xcli.coord", "json"))


class StateFileTests(unittest.TestCase):
    """`./x st` points at scratch/STATE.md in a lane's checkout, never in the main checkout on the trunk."""

    def st_output(self, branch: str) -> str:
        import contextlib
        import io
        import tempfile
        from unittest import mock
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        from xcli import run
        with tempfile.TemporaryDirectory() as top:
            os.makedirs(os.path.join(top, "scratch"))
            with open(os.path.join(top, "scratch", "STATE.md"), "w", encoding="utf-8") as f:
                f.write("old\n")

            def fake_git(*argv, cwd=None):
                return {"--show-toplevel": top, "--abbrev-ref": branch}.get(argv[1] if len(argv) > 1 else "", "")

            out = io.StringIO()
            with mock.patch.object(run, "git", fake_git), contextlib.redirect_stdout(out):
                run.cmd_st(mock.Mock(n=3))
        return out.getvalue()

    def test_a_lane_checkout_points_at_its_state_file(self):
        self.assertIn("scratch/STATE.md", self.st_output("my-lane"))

    def test_the_main_checkout_on_the_trunk_does_not(self):
        from trunk import ORIGIN_TRUNK
        self.assertNotIn("scratch/STATE.md", self.st_output(ORIGIN_TRUNK.split("/", 1)[1]))


if __name__ == "__main__":
    unittest.main()
