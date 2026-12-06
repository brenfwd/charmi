"""Helpers the build and tool scripts in this directory share (standard library only).

A script puts its own directory on sys.path first (`./x` runs some of them with -I) and then `import _common`.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys

CHUNK = 1 << 20


def die(tool: str, text: str) -> None:
    """Exits with `tool: text` on stderr (a script binds its name: `die = functools.partial(_common.die, "x")`)."""
    sys.exit(f"{tool}: {text}")


def sha256_file(path: str) -> str:
    """The hex SHA-256 of a file, read in chunks."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def git(*args: str, cwd: str | None = None) -> str:
    """Stdout of `git ARGS` (in `cwd`); raises subprocess.CalledProcessError on a non-zero exit."""
    import vcs  # tools/vcs.py: git or jj checkouts (tools/ is on sys.path for every _common user)
    return vcs.git(cwd or ".", *args, check=True).stdout


def run(tool: str, cmd: list[str], cwd: str, env: dict[str, str]) -> None:
    """Echoes and runs a command; dies (`tool: ...`) when it exits non-zero."""
    sys.stderr.write("+ " + " ".join(cmd) + "\n")
    code = subprocess.run(cmd, cwd=cwd, env=env, check=False).returncode
    if code != 0:
        die(tool, f"`{cmd[0].rsplit('/', 1)[-1]}` failed (exit status {code}): " + " ".join(cmd))
