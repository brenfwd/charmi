"""Clean rooms: a checkout whose root holds a `.clean-room` file (one forbidden path per line, `#` comments) must
not show a line of those paths through any navigation command.

Every path a command reads or searches passes through here once: `guard_file` for a single file or directory a
command opens (`find_file`, `git show`), `guard_pathspecs` for the pathspecs handed to git (`grep`, `diff`,
`ls-files`).  A default search skips the forbidden paths and says so in one line; an explicit forbidden path is
refused with exit status 2.  A path matches by whole components: `compiler/` is not inside `charmc`."""

from __future__ import annotations

import os
import re
import sys

MARKER = ".clean-room"
REFUSED = 2  # exit status of a refused path
GLOB_CHARS = re.compile(r"[*?\[]")
MAGIC = re.compile(r"^:(\([^)]*\)|[!^/]+)")  # a git pathspec's `:(glob)`, `:!` prefix
NOTE = "{n} forbidden paths skipped (clean room)"

_noted = False  # the skip note is printed once per process


def forbidden(root: str) -> list[str]:
    """The forbidden paths of the checkout at `root` (repository-relative, no trailing slash); [] without a marker."""
    try:
        with open(os.path.join(root, MARKER), encoding="utf-8") as f:
            lines = [line.strip() for line in f]
    except OSError:
        return []
    paths = (os.path.normpath(line.removeprefix("./")) for line in lines if line and not line.startswith("#"))
    return [p for p in paths if p != "."]


def active(root: str) -> bool:
    return bool(forbidden(root))


def is_inside(path: str, folder: str) -> bool:
    """`path` is `folder` or below it, by whole components."""
    return path == folder or path.startswith(folder + "/")


def relative(path: str, root: str) -> str:
    """`path` (absolute, or relative to the root) as a normalized repository-relative path, symlinks resolved."""
    full = os.path.realpath(os.path.join(root, path))
    return os.path.relpath(full, os.path.realpath(root))


def covered(path: str, root: str) -> list[str]:
    """The forbidden paths that a search of `path` would reach: those below it (or all of them for the root), and
    the one that holds it."""
    rel = relative(path, root)
    return [f for f in forbidden(root) if rel == "." or is_inside(f, rel) or is_inside(rel, f)]


def is_skipped(path: str, root: str) -> bool:
    """`path` lies inside a forbidden path, so a default listing leaves it out."""
    rel = relative(path, root)
    return any(is_inside(rel, f) for f in forbidden(root))


def allowed(paths: list[str], root: str) -> list[str]:
    """`paths` (repository-relative) without those inside a forbidden path: the one filter for every listing."""
    folders = forbidden(root)
    return [p for p in paths if not any(is_inside(os.path.normpath(p), f) for f in folders)]


def refuse(path: str, folder: str) -> None:
    print(f"x: {path} is forbidden in this clean room ({folder})", file=sys.stderr)
    sys.exit(REFUSED)


def guard_file(path: str, root: str) -> None:
    """Exit with status 2 when the file or directory `path` lies inside a forbidden path."""
    folders = forbidden(root)
    if folders:
        rel = relative(path, root)
        for folder in folders:
            if is_inside(rel, folder):
                refuse(rel, folder)


def pathspec_base(spec: str) -> str | None:
    """The literal directory prefix of a pathspec, or None for an exclusion."""
    if spec.startswith(":!") or spec.startswith(":^") or re.match(r"^:\([^)]*exclude", spec):
        return None
    spec = MAGIC.sub("", spec)
    literal = GLOB_CHARS.split(spec)[0]
    if literal != spec and not literal.endswith("/"):
        literal = literal.rpartition("/")[0]  # `charmc/s*`: the directory `charmc` is searched
    return os.path.normpath(literal) if literal else "."


def guard_pathspecs(specs: list[str], root: str) -> list[str]:
    """`specs` for a git search under `root`: an explicit forbidden path exits with status 2; the forbidden paths
    that a broader spec (none, `.`, `docs`, `*.charmi`) would reach are excluded, with one note."""
    folders = forbidden(root)
    if not folders:
        return specs
    bases = [b for b in (pathspec_base(s) for s in specs) if b is not None] or ["."]
    skipped = []
    for folder in folders:
        for spec, base in zip(specs, map(pathspec_base, specs)):
            if base is not None and is_inside(relative(base, root), folder):
                refuse(spec, folder)
        if any(b == "." or is_inside(folder, relative(b, root)) for b in bases):
            skipped.append(folder)
    note_skipped(len(skipped))
    return [*specs, *(f":(exclude){folder}" for folder in skipped)]


def note_skipped(count: int) -> None:
    """The one-line note that `count` forbidden paths were left out; printed once per process."""
    global _noted
    if count and not _noted:
        _noted = True
        print(NOTE.format(n=count))
