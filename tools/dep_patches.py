"""Patches of a vendored dependency (third_party/deps.toml ``patches``; docs/internals/14-standard-library.md "Patching a vendored
library").  Stdlib only.

An entry's ``patches`` names a directory of this repository, or a list of them, holding git-format patches
(``NNNN-topic.patch``, as ``git format-patch`` writes them).  They are applied in order (each directory's files in
name order, the directories in list order) with ``git apply`` to a copy of the pristine fetched tree, before the
build; a patch that does not apply stops the build with the patch's name and the upstream version.  Every patch's
name and contents are part of the entry's recipe hash (``digest``), so a changed patch makes a new cache entry.

``./x deps patch NAME`` (``open_work``) makes a git checkout of the patched tree, one commit per patch on top of
the commit ``upstream``; ``./x deps patch NAME --save`` (``save_work``) writes the commits back as the patch files.
"""
from __future__ import annotations

import functools
import hashlib
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common
import cache_entry

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "patches"
DEFAULT_DIR = "third_party/patches/{name}/"
UPSTREAM_TAG = "upstream"   # the work checkout's commit of the pristine tree
WORK_DIR = os.path.join(ROOT, "build", "deps-patch")
APPLIED = ".patched"        # a patched tree's marker: the patches' names
# git-format patches without commit hashes or a signature, unnumbered, 8-digit blob ids (as most of the llvm-libc series\n# has; a fixed width keeps a re-save byte-identical): the files `git am` reads back
FORMAT_PATCH = ("-c", "core.abbrev=8", "format-patch", "-q", "--zero-commit", "--no-signature", "--no-numbered")
FIXED_IDENTITY = {"GIT_AUTHOR_NAME": "deps", "GIT_AUTHOR_EMAIL": "deps@localhost", "GIT_COMMITTER_NAME": "deps",
                  "GIT_COMMITTER_EMAIL": "deps@localhost", "GIT_AUTHOR_DATE": "1970-01-01T00:00:00Z",
                  "GIT_COMMITTER_DATE": "1970-01-01T00:00:00Z"}


die = functools.partial(_common.die, "deps")


def dirs_of(pin: dict) -> list[str]:
    """The absolute patch directories of an entry's ``patches`` (a path or a list; none when absent)."""
    value = pin.get(KEY, [])
    rels = [value] if isinstance(value, str) else list(value)
    return [os.path.join(ROOT, r) for r in rels]


def files(pin: dict) -> list[str]:
    """The entry's patches in the order they are applied."""
    out: list[str] = []
    for d in dirs_of(pin):
        if not os.path.isdir(d):
            die(f"patch directory {os.path.relpath(d, ROOT)} does not exist")
        out += [os.path.join(d, n) for n in sorted(os.listdir(d)) if n.endswith(".patch")]
    return out


def digest(patches: list[str]) -> str:
    """The hash of a patch series: each file's name and contents, in order (a recipe input)."""
    h = hashlib.sha256()
    for path in patches:
        h.update(os.path.basename(path).encode("utf-8") + b"\n")
        with open(path, "rb") as f:
            h.update(hashlib.sha256(f.read()).hexdigest().encode("ascii") + b"\n")
    return h.hexdigest()[:12]


def changed_paths(patch: str) -> list[str]:
    """The files a git-format patch changes or creates (``diff --git a/X b/X``)."""
    out: list[str] = []
    with open(patch, encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^diff --git a/(\S+) b/(\S+)$", line.rstrip("\n"))
            if m is not None and m.group(2) not in out:
                out.append(m.group(2))
    return out


def git() -> str:
    found = shutil.which("git")
    if found is None:
        die("git not found (it applies the patches of a vendored dependency)")
    return found


def apply(root: str, patches: list[str], upstream: str) -> None:
    """Applies ``patches`` in order to the tree at ``root`` (``git apply``, which works outside a repository);
    stops at the first one that does not apply cleanly, naming it and ``upstream`` (the dependency and version)."""
    for patch in patches:
        name = os.path.basename(patch)
        r = subprocess.run([git(), "apply", "--check", "-p1", patch], cwd=root, capture_output=True, text=True)
        if r.returncode != 0:
            die(f"{name} does not apply to {upstream}:\n{r.stderr}refusing to build; rebase it with "
                f"`./x deps patch NAME` (docs/internals/14-standard-library.md \"Patching a vendored library\")")
        subprocess.run([git(), "apply", "-p1", patch], cwd=root, check=True)
        sys.stderr.write(f"deps: applied {name}\n")


def patched_tree(pristine: str, out: str, patches: list[str], upstream: str) -> str:
    """``out/<basename of pristine>``: a copy of ``pristine`` with ``patches`` applied, made once (atomically; the
    pristine tree stays as fetched).  ``out`` should name the patches' ``digest``."""
    root = os.path.join(out, os.path.basename(pristine))
    marker = os.path.join(out, APPLIED)
    if os.path.isfile(marker):
        return root
    with cache_entry.exclusive(out):
        if not os.path.isfile(marker):
            stage = cache_entry.stage_dir(out)
            shutil.copytree(pristine, os.path.join(stage, os.path.basename(pristine)), symlinks=True)
            apply(os.path.join(stage, os.path.basename(pristine)), patches, upstream)
            with open(os.path.join(stage, APPLIED), "w", encoding="utf-8") as f:
                f.write("".join(os.path.basename(p) + "\n" for p in patches))
            cache_entry.publish(stage, out, replace=True)
    return root


def run_git(work: str, *args: str) -> subprocess.CompletedProcess[str]:
    r = subprocess.run([git(), *args], cwd=work, capture_output=True, text=True, env=dict(os.environ, **FIXED_IDENTITY))
    if r.returncode != 0:
        die(f"git {' '.join(args[:2])} in {work} failed:\n{r.stdout}{r.stderr}")
    return r


def commit_patch(work: str, patch: str) -> None:
    """One commit of ``patch``: ``git am`` for a git-format patch, else ``git apply`` and a commit named after it."""
    with open(patch, encoding="utf-8", errors="replace") as f:
        is_mail = f.readline().startswith("From ")
    if is_mail:
        r = subprocess.run([git(), "am", "-q", "--keep-non-patch", patch], cwd=work, capture_output=True, text=True,
                           env=dict(os.environ, **FIXED_IDENTITY))
        if r.returncode != 0:
            subprocess.run([git(), "am", "--abort"], cwd=work, capture_output=True)
            die(f"{os.path.basename(patch)} does not apply in {work}:\n{r.stderr}")
        return
    run_git(work, "apply", "-p1", patch)
    run_git(work, "add", "-A", "-f")
    run_git(work, "commit", "-q", "--no-verify", "-m", os.path.splitext(os.path.basename(patch))[0])


def work_dir(name: str) -> str:
    return os.path.join(WORK_DIR, name)


def open_work(name: str, pristine: str, patches: list[str], upstream: str, work: str = "") -> str:
    """A git checkout of ``pristine`` (commit ``upstream``, tagged ``upstream``) with one commit per patch; an
    existing checkout is kept (it may hold edits not saved yet)."""
    work = work or work_dir(name)
    if os.path.isdir(os.path.join(work, ".git")):
        sys.stderr.write(f"deps: {work} is already open (`--save` writes it back; delete it to start over)\n")
        return work
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(pristine, work, symlinks=True)
    run_git(work, "init", "-q")
    run_git(work, "add", "-A", "-f")   # the tree as fetched, its .gitignore files notwithstanding
    run_git(work, "commit", "-q", "--no-verify", "-m", upstream)
    run_git(work, "tag", UPSTREAM_TAG)
    for p in patches:
        commit_patch(work, p)
    return work


def save_work(name: str, pin: dict, work: str = "") -> tuple[str, list[str]]:
    """Writes the commits after ``upstream`` of ``name``'s work checkout as its patch files, replacing the old ones;
    returns (the directory, the files written).  An entry with no ``patches`` gets ``DEFAULT_DIR``."""
    work = work or work_dir(name)
    if not os.path.isdir(os.path.join(work, ".git")):
        die(f"no work checkout of `{name}` at {work}; open one with `./x deps patch {name}`")
    if run_git(work, "status", "--porcelain").stdout.strip():
        die(f"{work} has uncommitted changes; commit them (one commit per patch) before --save")
    dirs = dirs_of(pin) or [os.path.join(ROOT, DEFAULT_DIR.format(name=name))]
    if len(dirs) != 1:
        die(f"`{name}` lists {len(dirs)} patch directories; --save writes one (list a single directory)")
    out = dirs[0]
    os.makedirs(out, exist_ok=True)
    for n in os.listdir(out):
        if n.endswith(".patch"):
            os.unlink(os.path.join(out, n))
    run_git(work, *FORMAT_PATCH, UPSTREAM_TAG + "..HEAD", "-o", out)
    return out, [os.path.join(out, n) for n in sorted(os.listdir(out)) if n.endswith(".patch")]
