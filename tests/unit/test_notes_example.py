"""examples/notes end to end: `notesd` (rpc service, SQLite, mTLS with a dev CA) and the `notes` client.

* every `notes` command against a real `notesd` over loopback mTLS: add, ls (with a tag filter), show, done, rm;
* the roles: a peer named by `--reader` may read and not write, and the client says so;
* `notesd`'s options layer flag > environment > config file;
* both binaries are built with `--leak-check` and exit 0 (a leak is a nonzero exit).

The dev CA is the per-user one, kept in a scratch XDG_CONFIG_HOME.  Nothing waits for a time: the server serves
exactly the connections the test makes (`--connections N`) and the test reads its "listening on" line; the timeouts
only stop a hung run.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import unittest

from tests.unit.gaps import gap
from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLE = os.path.join(ROOT, "examples", "notes")
BUILD_TIMEOUT = 900
RUN_TIMEOUT = 60
LISTENING = "listening on 127.0.0.1:"


class Notesd:
    """One `notesd` serving `connections` connections (None: its options say), then exiting; its stdout read line by line."""

    def __init__(self, exe: str, env: dict[str, str], connections: int | None, *args: str) -> None:
        flags = [] if connections is None else ["--connections", str(connections)]
        self.proc = subprocess.Popen(
            [exe, *flags, *args], env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True)
        self.stopper = threading.Timer(RUN_TIMEOUT * 3, self.proc.kill)  # only for a hung server
        self.stopper.start()
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline().rstrip("\n")
        if not line.startswith(LISTENING):
            raise AssertionError(f"notesd did not start: {line!r}")
        self.address = line[len("listening on "):]

    def finish(self) -> list[str]:
        """Waits for the server to exit after its last connection; returns the rest of its output."""
        assert self.proc.stdout is not None
        rest = self.proc.stdout.read().splitlines()
        code = self.proc.wait()
        self.stopper.cancel()
        self.proc.stdout.close()
        if code != 0:
            raise AssertionError(f"notesd exited {code}: {rest}")
        return rest


class NotesExample(unittest.TestCase):
    @gap("compiler/src/sema/TODO.md", "examples/notes (N0001 `std`)")
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="charmi-notes-")
        cls.exe = {}
        for name in ("notesd", "notes"):
            exe = os.path.join(cls.tmp.name, name)
            proc = subprocess.run(compiler.command() + ["build", "--leak-check", "-o", exe],
                                  cwd=os.path.join(EXAMPLE, name), capture_output=True, text=True,
                                  timeout=BUILD_TIMEOUT)
            if proc.returncode != 0:
                raise AssertionError(f"building examples/notes/{name} failed:\n{proc.stdout}{proc.stderr}")
            cls.exe[name] = exe
        config = os.path.join(cls.tmp.name, "config")
        os.mkdir(config)
        cls.env = dict(os.environ, XDG_CONFIG_HOME=config)
        for var in ("NOTESD_LISTEN", "NOTESD_DB", "NOTES_SERVER"):
            cls.env.pop(var, None)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def db(self, name: str) -> str:
        return os.path.join(self.tmp.name, name + ".db")

    def notes(self, address: str, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([self.exe["notes"], "--server", address, *args], env=self.env, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=RUN_TIMEOUT)

    def ok(self, address: str, *args: str) -> list[str]:
        proc = self.notes(address, *args)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""), args)
        return proc.stdout.splitlines()

    def test_every_command(self) -> None:
        commands = [
            (["add", "buy", "milk", "--tag", "home"], ["added 1"]),
            (["add", "write", "the", "report", "-t", "work"], ["added 2"]),
            (["add", "no", "tag"], ["added 3"]),
            (["ls"], ["1 [ ] buy milk #home", "2 [ ] write the report #work", "3 [ ] no tag"]),
            (["ls", "--tag", "work"], ["2 [ ] write the report #work"]),
            (["done", "1"], []),
            (["show", "1"], ["1 [x] buy milk #home"]),
            (["rm", "2"], []),
            (["ls"], ["1 [x] buy milk #home", "3 [ ] no tag"]),
        ]
        server = Notesd(self.exe["notesd"], self.env, len(commands) + 1, "--listen", "127.0.0.1:0", "--db",
                        self.db("all"))
        for args, want in commands:
            self.assertEqual(self.ok(server.address, *args), want, args)
        missing = self.notes(server.address, "rm", "99")
        self.assertEqual((missing.returncode, missing.stdout, missing.stderr), (1, "", "notes: no such note\n"))
        self.assertEqual(server.finish(), [f"served {len(commands) + 1} connections"])

    def test_a_reader_cannot_write(self) -> None:
        me = f"spiffe://dev.local/user/{os.getuid()}"
        server = Notesd(self.exe["notesd"], self.env, 3, "--listen", "127.0.0.1:0", "--db", self.db("ro"),
                        "--reader", me)
        # The database is new, so the first client's view is empty, and its write is refused.
        self.assertEqual(self.ok(server.address, "ls"), [])
        denied = self.notes(server.address, "add", "x")
        self.assertEqual((denied.returncode, denied.stdout), (1, ""))
        self.assertIn("read-only", denied.stderr)
        self.assertEqual(self.ok(server.address, "ls"), [])
        server.finish()

    def test_flag_beats_environment_beats_config_file(self) -> None:
        config = os.path.join(self.tmp.name, "notesd.toml")
        with open(config, "w", encoding="utf-8") as f:
            f.write(f'db = "{self.db("from-config")}"\nlisten = "127.0.0.1:1"\nconnections = 2\n')
        env = dict(self.env, NOTESD_LISTEN="127.0.0.1:0", NOTESD_DB=self.db("from-env"))
        server = Notesd(self.exe["notesd"], env, None, "--config", config)
        self.assertEqual(self.ok(server.address, "add", "hello"), ["added 1"])
        self.assertEqual(self.ok(server.address, "ls"), ["1 [ ] hello"])
        self.assertEqual(server.finish(), ["served 2 connections"])
        self.assertTrue(os.path.exists(self.db("from-env")))  # the environment's database, not the file's
        self.assertFalse(os.path.exists(self.db("from-config")))


if __name__ == "__main__":
    unittest.main()
