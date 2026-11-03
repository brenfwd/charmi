"""Offline git repositories for the package-manager tests (phase 7a; reused
by 7b).

``make_bare_repo`` builds a bare repository from a list of commits in a
temporary directory, with the clean git environment ``charmi0`` itself uses
(no system or user configuration, no prompts), and returns its ``file://``
URL.  Everything is skipped when ``git`` is not installed (``HAVE_GIT``).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile

HAVE_GIT = shutil.which("git") is not None


def clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_AUTHOR_NAME"] = "t"
    env["GIT_AUTHOR_EMAIL"] = "t@example.com"
    env["GIT_COMMITTER_NAME"] = "t"
    env["GIT_COMMITTER_EMAIL"] = "t@example.com"
    return env


def git(cwd: str, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, env=clean_env(), capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', 'replace')}")
    return proc.stdout.decode("utf-8", "replace").strip()


def rmtree_force(path: str) -> None:
    """``shutil.rmtree`` for trees the package cache made read-only."""
    for root, dirs, _files in os.walk(path):
        try:
            os.chmod(root, 0o755)
        except OSError:
            pass
        for d in dirs:
            full = os.path.join(root, d)
            if not os.path.islink(full):
                try:
                    os.chmod(full, 0o755)
                except OSError:
                    pass
    shutil.rmtree(path, ignore_errors=True)


class Repo:
    """A work tree plus its bare clone ``bare`` (``url`` is its
    ``file://`` URL).  ``commit`` adds a commit to the work tree (files
    ``{path: text}`` replace the tree; ``None`` as a text deletes), and
    ``push`` updates the bare repository (forced)."""

    def __init__(self, root: str, name: str):
        self.root = root
        self.work = os.path.join(root, name + "-work")
        self.bare = os.path.join(root, name + ".git")
        self.url = "file://" + self.bare
        os.makedirs(self.work)
        git(self.work, "init", "-q", "-b", "main")
        git(root, "init", "-q", "--bare", self.bare)

    def commit(self, files: dict[str, str | None], message: str = "c", tag: str | None = None,
               symlinks: dict[str, str] | None = None) -> str:
        for rel, text in files.items():
            full = os.path.join(self.work, rel)
            if text is None:
                if os.path.lexists(full):
                    os.unlink(full)
                continue
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as f:
                f.write(text)
        for rel, target in (symlinks or {}).items():
            full = os.path.join(self.work, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            os.symlink(target, full)
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "--allow-empty", "-m", message)
        if tag is not None:
            git(self.work, "tag", "-f", tag)
        return git(self.work, "rev-parse", "HEAD")

    def branch(self, name: str) -> None:
        git(self.work, "checkout", "-q", "-B", name)

    def push(self) -> None:
        git(self.work, "push", "-q", "--force", "--prune", self.bare, "refs/heads/*:refs/heads/*",
            "+refs/tags/*:refs/tags/*")

    def reset(self, commit: str) -> None:
        git(self.work, "reset", "-q", "--hard", commit)


def make_bare_repo(root: str, name: str, files: dict[str, str], tag: str | None = None,
                   symlinks: dict[str, str] | None = None) -> Repo:
    """A repository ``root/name.git`` with one commit holding ``files`` on
    branch ``main`` (tagged ``tag``); returns it for further commits."""
    repo = Repo(root, name)
    repo.commit(files, "initial", tag, symlinks)
    repo.push()
    return repo


def make_temp_root() -> str:
    return tempfile.mkdtemp(prefix="charmi-git-")
