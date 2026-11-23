"""Test discovery: TestCase, package tests, filters."""

from __future__ import annotations

import os
import re

from .constants import DIRECTIVE_RE, FLAGS_SIDECAR, MANIFEST_NAME, ROOT, STDLIB_NAME, TESTS_DIR
from .expectations import Expectations
from .util import read_source


class TestCase:
    """One test: a single ``.charmi`` file, or a package test directory
    (``root`` given, with ``charmi.toml``) built without FILE from its
    entry module ``path`` (D-088, D-108)."""

    def __init__(self, kind: str, path: str, tests_dir: str, root: str | None = None):
        self.kind = kind  # "run" | "reject"
        self.path = path  # the entry file, absolute
        self.multi = root is not None
        # Expected and reported files are named relative to `root`.
        self.root = root if root is not None else os.path.dirname(path)
        self.entry = os.path.relpath(path, self.root).replace(os.sep, "/")
        # Every source file of the test, relative to `root`, entry first.
        self.files: list[str] = [self.entry]
        if root is not None:
            self.files = [self.entry] + module_files(root, self.entry)
        # Display name and -k filter target, e.g. "reject/l0001_early_return.charmi"
        # or "run/pkg_imports/" (a package test).
        self.name = os.path.relpath(path, tests_dir).replace(os.sep, "/")
        if root is not None:
            self.name = os.path.relpath(root, tests_dir).replace(os.sep, "/") + "/"
        # The compiler's working directory: ROOT, or the package directory.
        self.cwd = self.root if root is not None else ROOT

    def target(self) -> list[str]:
        """The FILE argument: none for a package test (D-108)."""
        if self.multi:
            return []
        return [self.path]

    def compiler_flags(self) -> list[str]:
        """``--stdlib std`` for a package test with a ``std`` directory, and the words of a ``charmc.flags``
        sidecar (``--features tls --option max_players=3``: a package test's own build selection, 12f)."""
        flags: list[str] = []
        stdlib = os.path.join(self.root, STDLIB_NAME)
        if self.multi and os.path.isdir(stdlib):
            flags += ["--stdlib", STDLIB_NAME]
        sidecar = os.path.join(self.root, FLAGS_SIDECAR)
        if self.multi and os.path.isfile(sidecar):
            with open(sidecar, encoding="utf-8") as f:
                flags += f.read().split()
        return flags


def module_files(root: str, entry: str) -> list[str]:
    """The ``.charmi`` files under ``root`` except ``entry``, sorted."""
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in filenames:
            if fn.endswith(".charmi"):
                rel = os.path.relpath(os.path.join(dirpath, fn), root).replace(os.sep, "/")
                if rel != entry:
                    out.append(rel)
    out.sort()
    return out


def case_name(c: TestCase) -> str:
    return c.name


def package_entry(root: str) -> str:
    """The entry module file of the package test ``root`` (D-108): ``[package]
    main`` (default ``main``) in the first of ``[source] roots`` (default
    ``src``); "" if ``charmi.toml`` cannot be read."""
    import tomllib

    try:
        with open(os.path.join(root, MANIFEST_NAME), "rb") as f:
            data = tomllib.load(f)
    except (OSError, ValueError):
        return ""
    main = "main"
    src = "src"
    pkg = data.get("package")
    if isinstance(pkg, dict) and isinstance(pkg.get("main"), str):
        main = pkg["main"]
    source = data.get("source")
    if isinstance(source, dict):
        roots = source.get("roots")
        if isinstance(roots, list) and len(roots) > 0 and isinstance(roots[0], str):
            src = roots[0]
    return os.path.join(root, src, *main.split(".")) + ".charmi"


# A line declaring a program entry point (a test file missing its directives).
MAIN_RE = re.compile(r"^\s*pub\s+fn\s+main\s*\(")


def is_test_file(path: str) -> bool:
    """True if the ``.charmi`` file ``path`` (not inside a multi-file test)
    is a single-file test: it has an ``// expect-*`` directive, or it
    declares ``pub fn main(`` (then the missing directives are a TEST BUG).
    Any other file is a helper module that tests import (decisions D-088).
    An unreadable file counts as a test, so the failure is reported."""
    try:
        text = read_source(path)
    except OSError:
        return True
    for line in text.split("\n"):
        if DIRECTIVE_RE.match(line) is not None or MAIN_RE.match(line) is not None:
            return True
    return False


def has_directives(exp: Expectations) -> bool:
    return (exp.output is not None or exp.has_exit or len(exp.errors) > 0 or len(exp.other_errors) > 0
            or len(exp.problems) > 0 or exp.has_run_directives())


def discover(tests_dir: str = TESTS_DIR) -> list[TestCase]:
    """Every test below ``tests_dir/run`` and ``tests_dir/reject``: a
    directory with ``charmi.toml`` is one package test (nothing below it
    is a test of its own); any other ``.charmi`` file is a single-file
    test if ``is_test_file`` says so (decisions D-088, D-108)."""
    cases: list[TestCase] = []
    for kind in ("run", "reject", "test"):
        base = os.path.join(tests_dir, kind)
        found: list[TestCase] = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            if dirpath != base and MANIFEST_NAME in filenames:
                # A package test: nothing below it is a test of its own.
                found.append(TestCase(kind, package_entry(dirpath), tests_dir, dirpath))
                dirnames[:] = []
                continue
            for fn in filenames:
                path = os.path.join(dirpath, fn)
                if fn.endswith(".charmi") and is_test_file(path):
                    found.append(TestCase(kind, path, tests_dir))
        found.sort(key=case_name)
        for c in found:
            cases.append(c)
    return cases


def select(cases: list[TestCase], filters: list[str]) -> list[TestCase]:
    if len(filters) == 0:
        return cases
    out = []
    for c in cases:
        for f in filters:
            if f in c.name:
                out.append(c)
                break
    return out
