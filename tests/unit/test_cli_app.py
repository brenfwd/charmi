"""examples/cli_app (`@cli.app`) end to end: where the config file is found.

The search order is `--config`, `$DOORBELL_CONFIG`, `$XDG_CONFIG_HOME/doorbell/doorbell.toml` (`$HOME/.config` when
unset), `<exe>/../etc/doorbell/doorbell.toml`, `/etc/doorbell/doorbell.toml`: the binary is installed into a scratch
prefix (`bin/doorbell`) and each place is given a file whose `listen` names it.  The example's own doorbell.toml is
read with `--config`.
"""

from __future__ import annotations

import os
import socket
import subprocess
import tempfile
import unittest

from tests import compiler
from tests.unit.socket_path import short_socket_path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLE = os.path.join(ROOT, "examples", "cli_app")
BUILD_TIMEOUT = 900
RUN_TIMEOUT = 60


class CliAppExample(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="charmi-cli-app-")
        cls.prefix = os.path.join(cls.tmp.name, "prefix")
        os.makedirs(os.path.join(cls.prefix, "bin"))
        cls.exe = os.path.join(cls.prefix, "bin", "doorbell")
        proc = subprocess.run(compiler.command() + ["build", "--leak-check", "-o", cls.exe], cwd=EXAMPLE,
                              capture_output=True, text=True, timeout=BUILD_TIMEOUT)
        if proc.returncode != 0:
            raise AssertionError(f"building examples/cli_app failed:\n{proc.stdout}{proc.stderr}")
        cls.home = os.path.join(cls.tmp.name, "home")
        os.mkdir(cls.home)
        cls.env = {k: v for k, v in os.environ.items()
                   if not k.startswith("DOORBELL_") and k not in ("XDG_CONFIG_HOME", "CREDENTIALS_DIRECTORY", "NOTIFY_SOCKET")}
        cls.env["HOME"] = cls.home

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def place(self, *parts: str) -> str:
        """Writes a config file at `parts` (below the scratch directory) whose `listen` is its own path."""
        path = os.path.join(self.tmp.name, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f'listen = "{path}"\n')
        return path

    def run_exe(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([self.exe, *args], env=dict(self.env, **env), capture_output=True, text=True,
                              timeout=RUN_TIMEOUT)

    def listen(self, *args: str, **env: str) -> str:
        proc = self.run_exe(*args, **env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.startswith("listening on "), proc.stdout)
        return proc.stdout[len("listening on "):].split(",")[0]

    def test_search_order(self) -> None:
        self.assertEqual(self.listen(), "0.0.0.0:8080")  # no file anywhere: the default
        beside = self.place("prefix", "etc", "doorbell", "doorbell.toml")
        self.assertEqual(self.listen(), beside)  # relocatable: <exe>/../etc/doorbell/doorbell.toml
        home = self.place("home", ".config", "doorbell", "doorbell.toml")
        self.assertEqual(self.listen(), home)
        xdg = self.place("xdg", "doorbell", "doorbell.toml")
        self.assertEqual(self.listen(XDG_CONFIG_HOME=os.path.join(self.tmp.name, "xdg")), xdg)
        named = self.place("named.toml")
        self.assertEqual(self.listen(DOORBELL_CONFIG=named), named)
        given = self.place("given.toml")
        self.assertEqual(self.listen("--config", given, DOORBELL_CONFIG=named), given)
        self.assertEqual(self.listen("--config", given, "--listen", "flag"), "flag")
        proc = self.run_exe("--print-config")
        self.assertIn(f"listen = {home}  ({home}:1)", proc.stdout)
        for path in (beside, home, xdg, named, given):
            os.remove(path)

    def test_the_example_file_and_a_missing_one(self) -> None:
        out = self.run_exe("--config", os.path.join(EXAMPLE, "doorbell.toml"), DOORBELL_TOKEN="t0ken")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout,
                         "listening on 0.0.0.0:8080, keeping rings 604800s, peer front, peer back, "
                         "tls /etc/doorbell/cert.pem, a token of 5 bytes\n")
        missing = self.run_exe("--config", os.path.join(self.tmp.name, "nowhere.toml"))
        self.assertEqual(missing.returncode, 78)
        self.assertIn("error: cannot read the config file", missing.stderr)

    def credentials(self, **files: str) -> str:
        """A fresh credentials directory (as systemd makes it) holding `files`: name -> text."""
        d = tempfile.mkdtemp(dir=self.tmp.name, prefix="creds-")
        for name, text in files.items():
            with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                f.write(text)
        return d

    def token_bytes(self, proc: subprocess.CompletedProcess[str]) -> str:
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.rsplit(", ", 1)[-1].strip()

    def test_a_secret_is_read_from_a_credential_first(self) -> None:
        # the variable in lower case wins over the variable; one trailing newline is not part of it
        creds = self.credentials(doorbell_token="abc\n")
        out = self.run_exe(CREDENTIALS_DIRECTORY=creds, DOORBELL_TOKEN="from-env")
        self.assertEqual(self.token_bytes(out), "a token of 3 bytes")
        # ImportCredential=doorbell.* keeps the program's name, without the variable's DOORBELL_ prefix
        prefixed = self.credentials(**{"doorbell.token": "abcd"})
        self.assertEqual(self.token_bytes(self.run_exe(CREDENTIALS_DIRECTORY=prefixed)), "a token of 4 bytes")
        config = self.run_exe("--print-config", CREDENTIALS_DIRECTORY=prefixed, DOORBELL_TOKEN="x")
        self.assertIn("token = [REDACTED]  (credential doorbell.token)", config.stdout)
        # no credential: the variable, quietly
        empty_dir = self.credentials()
        out = self.run_exe(CREDENTIALS_DIRECTORY=empty_dir, DOORBELL_TOKEN="xy")
        self.assertEqual(self.token_bytes(out), "a token of 2 bytes")
        self.assertEqual(out.stderr, "")

    def test_an_empty_or_unreadable_credential_is_an_error(self) -> None:
        creds = self.credentials(**{"doorbell.token": "\n"})
        out = self.run_exe(CREDENTIALS_DIRECTORY=creds, DOORBELL_TOKEN="xy")
        self.assertEqual(out.returncode, 78, out.stdout)
        self.assertIn("error: `doorbell.token [REDACTED]`: the systemd credential is empty", out.stderr)
        self.assertNotIn("--token", out.stderr)
        self.assertIn(" --> systemd credential doorbell.token", out.stderr)
        self.assertNotIn("xy", out.stderr)
        if os.geteuid() == 0:
            return  # root reads a file of mode 0
        unreadable = self.credentials(doorbell_token="secret")
        os.chmod(os.path.join(unreadable, "doorbell_token"), 0)
        out = self.run_exe(CREDENTIALS_DIRECTORY=unreadable)
        self.assertEqual(out.returncode, 78, out.stdout)
        self.assertIn("error: `doorbell_token [REDACTED]`: the systemd credential cannot be read", out.stderr)
        self.assertNotIn("--token", out.stderr)

    def test_a_credential_in_an_unsearchable_directory_is_an_error_not_absent(self) -> None:
        if os.geteuid() == 0:
            return  # root searches a directory of mode 0
        creds = self.credentials(doorbell_token="secret")
        os.chmod(creds, 0)
        self.addCleanup(os.chmod, creds, 0o700)
        out = self.run_exe(CREDENTIALS_DIRECTORY=creds, DOORBELL_TOKEN="xy")
        self.assertEqual(out.returncode, 78, out.stdout)
        self.assertIn("the systemd credential cannot be read", out.stderr)

    def test_ready_is_sent_to_the_notify_socket(self) -> None:
        path = short_socket_path(self)
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.bind(path)
            sock.settimeout(RUN_TIMEOUT)  # only stops a hung test
            out = self.run_exe(NOTIFY_SOCKET=path)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(sock.recv(64), b"READY=1")
        os.remove(path)
        self.assertEqual(self.run_exe().returncode, 0)  # no socket: nothing to tell


if __name__ == "__main__":
    unittest.main()
