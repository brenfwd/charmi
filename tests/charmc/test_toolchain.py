"""Toolchain pinning (phase 12n, D-2098) from the outside: ``toolchain = "HEX"`` in ``[workspace]`` or
``[package]``, the warning (an error with ``--locked-toolchain`` / ``CHARMI_LOCKED_TOOLCHAIN=1``), K0001 for a
malformed value, ``charmi toolchain show`` and ``pin``.

    uv run python -m unittest tests.charmc.test_toolchain   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from tests.charmc.test_charmi_cmd import CharmiTest  # noqa: E402

OTHER = "deadbeefcafe"
HELP = ("  = help: use that build (see docs/bootstrap.md), or run `charmi toolchain pin` to pin this one")


class ToolchainTests(CharmiTest):
    def setUp(self) -> None:
        super().setUp()
        v = self.charmi("--version", "--json")
        self.assertEqual(v.returncode, 0, v.stderr)
        self.me = json.loads(v.stdout)["compiler"]
        self.assertEqual(len(self.me), 12)

    def package(self, toolchain: str | None = None, extra: str = "") -> str:
        """A package `p` (with `toolchain` in `[package]`); its directory."""
        d = os.path.join(self.work, "p")
        os.makedirs(os.path.join(d, "src"))
        with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8", newline="") as f:
            f.write('[package]\nname = "p"\n' + (f'toolchain = "{toolchain}"\n' if toolchain else "") + extra)
        with open(os.path.join(d, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main(env: Env) !void {\n    env.finish()\n    Ok()\n}\n")
        return d

    def workspace(self, toolchain: str | None) -> str:
        """A workspace root `w` with one member `m`; the root's directory."""
        d = os.path.join(self.work, "w")
        os.makedirs(os.path.join(d, "m", "src"))
        with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write("# the root\n[workspace]\nmembers = [\"m\"]\n" + (f'toolchain = "{toolchain}"\n' if toolchain else ""))
        with open(os.path.join(d, "m", "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "m"\n')
        with open(os.path.join(d, "m", "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main(env: Env) !void {\n    env.finish()\n    Ok()\n}\n")
        return d

    def warning(self, pin: str) -> str:
        return f"warning: this workspace pins toolchain {pin} but charmi is {self.me}\n{HELP}\n"

    def test_no_key_is_silent(self) -> None:
        d = self.package()
        r = self.charmi("check", cwd=d)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_match_is_silent_for_the_short_hash_and_an_8_digit_prefix(self) -> None:
        for pin in (self.me, self.me[:8]):
            self.remove_package()
            d = self.package(pin)
            r = self.charmi("check", cwd=d)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""), pin)

    def remove_package(self) -> None:
        p = os.path.join(self.work, "p")
        if os.path.isdir(p):
            subprocess.run(["rm", "-rf", p], check=True)

    def test_mismatch_warns_once_and_builds(self) -> None:
        d = self.package(OTHER)
        r = self.charmi("check", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, self.warning(OTHER))
        r = self.charmi("build", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count("warning:"), 1, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(d, "target", "dev", "p")))

    def test_locked_is_an_error_with_exit_2(self) -> None:
        d = self.package(OTHER)
        r = self.charmi("build", "--locked-toolchain", cwd=d)
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.startswith(f"error: this workspace pins toolchain {OTHER} but charmi is {self.me}\n"),
                        r.stderr)
        self.assertFalse(os.path.exists(os.path.join(d, "target")))
        env_old = os.environ.get("CHARMI_LOCKED_TOOLCHAIN")
        os.environ["CHARMI_LOCKED_TOOLCHAIN"] = "1"
        try:
            r = self.charmi("check", cwd=d)
        finally:
            if env_old is None:
                del os.environ["CHARMI_LOCKED_TOOLCHAIN"]
            else:
                os.environ["CHARMI_LOCKED_TOOLCHAIN"] = env_old
        self.assertEqual(r.returncode, 2)

    def test_locked_env_spellings_and_json_finished(self) -> None:
        d = self.package(OTHER)
        old = os.environ.get("CHARMI_LOCKED_TOOLCHAIN")
        try:
            for value, locked in (("true", True), ("yes", True), ("0", False), ("", False)):
                os.environ["CHARMI_LOCKED_TOOLCHAIN"] = value
                r = self.charmi("check", cwd=d)
                self.assertEqual(r.returncode, 2 if locked else 0, value)
            os.environ["CHARMI_LOCKED_TOOLCHAIN"] = "1"
            r = self.charmi("check", "--json", cwd=d)
        finally:
            if old is None:
                del os.environ["CHARMI_LOCKED_TOOLCHAIN"]
            else:
                os.environ["CHARMI_LOCKED_TOOLCHAIN"] = old
        self.assertEqual(r.returncode, 2)
        events = [json.loads(line) for line in r.stdout.splitlines()]
        self.assertEqual(events[0]["level"], "error")
        self.assertEqual(events[-1], {"type": "finished", "status": "failed", "exit": 2})

    def test_show_reports_a_broken_manifest(self) -> None:
        d = self.package(OTHER, extra='toolchain = "cafebabedead"\n')
        r = self.charmi("toolchain", "show", cwd=d)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("is not valid TOML: Cannot overwrite a value", r.stderr)
        self.remove_package()
        d = self.package("1.2")
        r = self.charmi("toolchain", "show", cwd=d)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("error[K0001]: `package.toolchain`", r.stderr)

    def test_locked_match_passes(self) -> None:
        d = self.package(self.me)
        r = self.charmi("check", "--locked-toolchain", cwd=d)
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_malformed_values_are_k0001(self) -> None:
        cases = [
            (self.me[:7], "too short: at least 8 hex digits"),
            (self.me.upper(), "not lowercase hex digits"),
            ("1" * 65, "longer than a compiler identity"),
            ("v1.2.3.4.5", "a toolchain is a build hash, not a version or a name"),
            ("1.2", "a toolchain is a build hash, not a version or a name"),
        ]
        for pin, label in cases:
            self.remove_package()
            d = self.package(pin)
            r = self.charmi("check", cwd=d)
            self.assertEqual(r.returncode, 1, pin)
            self.assertIn("error[K0001]: `package.toolchain` in `charmi.toml` must name a compiler build, found `", r.stderr)
            self.assertIn(label, r.stderr)
            self.assertIn("= help: write 8 to 64 lowercase hex digits of the build hash that `charmi toolchain show` prints "
                          "after `compiler`, e.g. `toolchain = \"3f9a1c07b2e4\"`, or run `charmi toolchain pin` to "
                          "write this compiler's", r.stderr)

    def test_not_a_string(self) -> None:
        d = self.package(extra="")
        with open(os.path.join(d, "charmi.toml"), "a", encoding="utf-8") as f:
            f.write("toolchain = 5\n")
        r = self.charmi("check", cwd=d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("`package.toolchain` in `charmi.toml` must be a string", r.stderr)

    def test_workspace_pin_applies_from_a_member_directory(self) -> None:
        d = self.workspace(OTHER)
        r = self.charmi("check", cwd=os.path.join(d, "m"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, self.warning(OTHER))
        r = self.charmi("check", "--workspace", cwd=d)
        self.assertEqual(r.stderr.count("warning: this workspace pins"), 1, r.stderr)

    def test_short_error_format_is_one_line(self) -> None:
        d = self.package(OTHER)
        r = self.charmi("check", "--error-format=short", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, f"<unknown>:0:0: warning: this workspace pins toolchain {OTHER} but charmi is {self.me}\n")
        r = self.charmi("check", "--error-format=short", "--locked-toolchain", cwd=d)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, f"<unknown>:0:0: error: this workspace pins toolchain {OTHER} but charmi is {self.me}\n")

    def test_json_is_a_diagnostic_event(self) -> None:
        d = self.package(OTHER)
        r = self.charmi("check", "--json", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")
        events = [json.loads(line) for line in r.stdout.splitlines()]
        self.assertEqual(events[0]["type"], "diagnostic")
        self.assertEqual(events[0]["level"], "warning")
        self.assertEqual(events[0]["message"], f"this workspace pins toolchain {OTHER} but charmi is {self.me}")
        self.assertIn("charmi toolchain pin", events[0]["help"])
        self.assertEqual(events[-1]["type"], "finished")

    def test_show(self) -> None:
        d = self.package()
        r = self.charmi("toolchain", "show", cwd=d)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, f"compiler {self.me}\npin none\n", ""))
        self.remove_package()
        d = self.package(OTHER)
        r = self.charmi("toolchain", "show", cwd=d)
        self.assertEqual(r.stdout, f"compiler {self.me}\npin {OTHER}\n")
        r = self.charmi("toolchain", "show", cwd=self.work)
        self.assertEqual((r.returncode, r.stdout), (0, f"compiler {self.me}\npin none\n"))

    def test_pin_keeps_comments_and_replaces_in_place(self) -> None:
        d = self.package(extra="# keep me\n[dependencies]\n")
        before = self.read("p", "charmi.toml")
        r = self.charmi("toolchain", "pin", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, f'charmi.toml: toolchain = "{self.me}"\n')
        after = self.read("p", "charmi.toml")
        self.assertEqual(after, before.replace('name = "p"\n', f'name = "p"\ntoolchain = "{self.me}"\n'))
        r = self.charmi("check", cwd=d)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        # Pinning again changes nothing; an old pin is replaced.
        self.charmi("toolchain", "pin", cwd=d)
        self.assertEqual(self.read("p", "charmi.toml"), after)
        r = self.charmi("toolchain", "pin", cwd=d)
        self.assertEqual(r.stdout, f'charmi.toml: toolchain = "{self.me}" (unchanged)\n')

    def test_pin_with_crlf(self) -> None:
        d = os.path.join(self.work, "p")
        os.makedirs(d)
        with open(os.path.join(d, "charmi.toml"), "w", newline="") as f:
            f.write('# c\r\n[package]\r\nname = "p"\r\ntoolchain = "%s"\r\n' % OTHER)
        r = self.charmi("toolchain", "pin", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(d, "charmi.toml"), newline="") as f:
            text = f.read()
        self.assertEqual(text, '# c\r\n[package]\r\nname = "p"\r\ntoolchain = "%s"\r\n' % self.me)

    def test_pin_in_a_workspace_goes_to_the_root_workspace_table(self) -> None:
        d = self.workspace(None)
        r = self.charmi("toolchain", "pin", cwd=os.path.join(d, "m"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read("w", "charmi.toml"),
                         f'# the root\n[workspace]\nmembers = ["m"]\ntoolchain = "{self.me}"\n')
        self.assertEqual(self.read("w", "m", "charmi.toml"), '[package]\nname = "m"\n')
        r = self.charmi("toolchain", "show", cwd=os.path.join(d, "m"))
        self.assertEqual(r.stdout, f"compiler {self.me}\npin {self.me}\n")

    def test_pin_without_a_package_and_usage(self) -> None:
        r = self.charmi("toolchain", "pin", cwd=self.work)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: `charmi toolchain pin` works on a package, and there is no charmi.toml here or above",
                      r.stderr)
        r = self.charmi("toolchain", "use", cwd=self.work)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, "error: `charmi toolchain use` is not a command: `charmi toolchain` takes `show` or "
                                   "`pin`\nusage: charmi toolchain show | pin\nrun `charmi help toolchain` for its options\n")
        r = self.charmi("help", "toolchain")
        self.assertEqual(r.returncode, 0)
        self.assertIn("usage: charmi toolchain show | pin", r.stdout)

    def test_new_and_init_never_write_it(self) -> None:
        self.charmi("new", "k")
        self.assertNotIn("toolchain", self.read("k", "charmi.toml"))


if __name__ == "__main__":
    unittest.main()
