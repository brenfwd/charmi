#!/usr/bin/env python3
"""Moves the llvm-project commit LLVM-libc is built from (decisions D-500).

    uv run python tools/llvm_libc_bump.py [--commit SHA|main] [--work DIR] [--export]

LLVM-libc is built from LLVM's main branch, pinned to one commit
(``LLVM_COMMIT`` in tools/llvm_libc_build.py).  This tool:

1. resolves ``--commit`` (default ``main``: the branch's current head),
2. makes a sparse, blobless git checkout of it in ``--work`` (default
   ``<cache>/bump/llvm-project``; blobs are fetched as git needs them),
3. rebases third_party/patches/llvm-libc onto it with ``git am --3way`` (the old
   pinned commit is fetched too, so the merges have their base; a patch whose merge
   fails for want of blobs is retried as ``git apply -C1 --index`` + ``git am --continue``),
4. and, when every patch applied, exports the series back into
   third_party/patches/llvm-libc, rewrites third_party/deps.toml's ``[llvm]`` pin (commit, date,
   version) and regenerates
   tests/data/llvm_libc_entrypoints/ from the new commit.

    uv run python tools/llvm_libc_bump.py --check-malloc LIBC_DIR

checks a built LLVM-libc (``LIBC_DIR/lib/libc.a``) after a bump: the C
functions Scudo's wrappers define must be exactly the malloc family
std.heap.cexport exports (``C_MALLOC_FAMILY`` in tools/staticlink.py and
charmc/src/build/driver/ld.charmi).  A wrapper Scudo gained would be linked beside
Charmi's allocator under ``--c-malloc=charmi`` (D-511); one it lost is an
export nothing replaces (decisions D-2906).

When a patch does not apply, it stops in the work tree: resolve it there
(``git am --continue``; a patch the new commit makes unnecessary is ``git am
--skip``), then run again with ``--export`` to do step 4 from the work tree's
history.  Afterwards build both architectures and run the full ./ci.sh before
committing (third_party/patches/llvm-libc/README.md).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import deps  # noqa: E402  (third_party/deps.toml: the [llvm] pin)
import llvm_libc_build as b  # noqa: E402
import staticlink  # noqa: E402  (tools/staticlink.py, stdlib only)

ENTRYPOINT_DATA = os.path.join(ROOT, "tests", "data", "llvm_libc_entrypoints")


def git(work: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run([b.git_tool(), *args], cwd=work, check=check, capture_output=True, text=True)


def resolve(commit: str) -> str:
    if re.fullmatch(r"[0-9a-f]{40}", commit):
        return commit
    out = subprocess.run([b.git_tool(), "ls-remote", b.LLVM_REPO, "refs/heads/" + commit],
                         check=True, capture_output=True, text=True).stdout.split()
    if len(out) == 0:
        sys.exit("llvm_libc_bump: no branch " + commit + " in " + b.LLVM_REPO)
    return out[0]


def checkout(work: str, new: str) -> None:
    if not os.path.isdir(os.path.join(work, ".git")):
        os.makedirs(work, exist_ok=True)
        git(work, "init", "-q")
        git(work, "remote", "add", "origin", b.LLVM_REPO)
        git(work, "config", "user.name", "llvm_libc_bump")
        git(work, "config", "user.email", "llvm_libc_bump@localhost")
        git(work, "sparse-checkout", "set", "--cone", *b.SRC_DIRS)
    for c in (b.LLVM_COMMIT, new):
        git(work, "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", c)
    git(work, "checkout", "-q", "--detach", new)


def apply_series(work: str, patches: list[str]) -> subprocess.CompletedProcess[str]:
    """Applies ``patches`` in order onto the checkout's HEAD, one commit each (the failing result, or the last).

    ``git am --3way`` needs the blobs a patch's `index` line names; the blobless checkout may not have them
    and the merge then fails for a patch that applies.  That patch is retried as `git apply -C1 --index` (one
    line of context may differ) followed by `git am --continue`, which commits it with its author and message.
    """
    done = subprocess.CompletedProcess([], 0, "", "")
    for patch in patches:
        done = git(work, "am", "-q", "--3way", "--keep-non-patch", patch, check=False)
        if done.returncode == 0:
            continue
        git(work, "reset", "-q", "--hard", "HEAD", check=False)
        applied = git(work, "apply", "-C1", "--index", patch, check=False)
        if applied.returncode != 0:
            return done
        done = git(work, "am", "--continue", check=False)
        if done.returncode != 0:
            return done
    return done


def version_of(work: str) -> str:
    with open(os.path.join(work, "cmake", "Modules", "LLVMVersion.cmake"), encoding="utf-8") as f:
        text = f.read()
    parts = []
    for k in ("MAJOR", "MINOR", "PATCH"):
        m = re.search(r"set\(LLVM_VERSION_" + k + r" (\d+)\)", text)
        if m is None:
            sys.exit("llvm_libc_bump: no LLVM_VERSION_" + k + " in LLVMVersion.cmake")
        parts.append(m.group(1))
    m = re.search(r"set\(LLVM_VERSION_SUFFIX (\w+)\)", text)
    return ".".join(parts) + (m.group(1) if m else "")


def export(work: str, base: str) -> None:
    for p in b.patch_files():
        os.unlink(p)
    git(work, "format-patch", "-q", "--zero-commit", "--no-signature", "--no-numbered",
        base + "..HEAD", "-o", b.patch_dir())
    date = git(work, "log", "-1", "--format=%cs", base).stdout.strip()
    with open(deps.MANIFEST, encoding="utf-8") as f:
        text = f.read()
    text = deps.set_entry(text, "llvm", {"commit": base, "date": date, "version": version_of(work)})
    with open(deps.MANIFEST, "w", encoding="utf-8") as f:
        f.write(text)
    # charmc's copy (a package cannot embed third_party/): its LLVM-libc entries are this label's.
    with open(os.path.join(os.path.dirname(deps.MANIFEST), "..", "charmc", "llvm_label.txt"), "w",
              encoding="utf-8") as f:
        f.write(version_of(work) + "-" + base[:12] + "\n")
    for arch in ("x86_64", "aarch64"):
        rel = "libc/config/linux/" + arch + "/entrypoints.txt"
        upstream = git(work, "show", base + ":" + rel).stdout
        names = sorted(set(re.findall(r"libc\.src\.[A-Za-z0-9_.]+", re.sub(r"#.*", "", upstream))))
        with open(os.path.join(ENTRYPOINT_DATA, arch + ".txt"), "w", encoding="utf-8") as f:
            f.write("# The entrypoint names of LLVM-libc's full build for " + arch + " Linux, from\n")
            f.write("# llvm-project main " + base[:12] + " (" + date + "; tools/llvm_libc_build.py LLVM_COMMIT) "
                    + rel + " (Apache-2.0 WITH\n")
            f.write("# LLVM-exception), one `libc.src.<header>.<name>` per line, sorted; the input of\n")
            f.write("# tests/unit/test_static.py's coverage tests (decisions D-450, D-454).\n")
            f.write("".join(n + "\n" for n in names))
    sys.stdout.write("llvm_libc_bump: pinned " + base + " (" + date + ", LLVM " + version_of(work) + "), "
                     + str(len(b.patch_files())) + " patches; now build both architectures, run --check-malloc on each"
                     " and ./ci.sh\n")


def malloc_family_drift(libc_dir: str) -> list[str]:
    """What differs between the Scudo wrappers of the LLVM-libc at
    ``libc_dir`` and ``C_MALLOC_FAMILY`` (one line each; empty when they
    agree); one line when the libc has no Scudo member."""
    got = staticlink.libc_malloc_family(libc_dir)
    if not got:
        return ["no " + staticlink.MALLOC_MEMBER + " in " + os.path.join(libc_dir, "lib", "libc.a")]
    want = set(staticlink.C_MALLOC_FAMILY)
    out = ["Scudo defines `" + n + "`: add it to std/heap/cexport.charmi and C_MALLOC_FAMILY "
           "(tools/staticlink.py, charmc/src/build/driver/ld.charmi)" for n in sorted(got - want)]
    out += ["Scudo no longer defines `" + n + "`: drop it from std/heap/cexport.charmi and C_MALLOC_FAMILY"
            for n in sorted(want - got)]
    return out


def main(argv: list[str]) -> int:
    commit = "main"
    work = os.path.join(staticlink.cache_root(), "bump", "llvm-project")
    only_export = False
    i = 0
    while i < len(argv):
        if argv[i] == "--commit" and i + 1 < len(argv):
            commit = argv[i + 1]
            i += 1
        elif argv[i] == "--work" and i + 1 < len(argv):
            work = os.path.abspath(argv[i + 1])
            i += 1
        elif argv[i] == "--export":
            only_export = True
        elif argv[i] == "--check-malloc" and i + 1 < len(argv):
            drift = malloc_family_drift(os.path.abspath(argv[i + 1]))
            sys.stdout.write("".join("llvm_libc_bump: " + d + "\n" for d in drift)
                             or "llvm_libc_bump: Scudo's wrappers are the malloc family std.heap.cexport exports\n")
            return 1 if drift else 0
        else:
            sys.stderr.write(__doc__ or "")
            return 2
        i += 1
    if only_export:
        # the commit the series was rebased onto, recorded by the first run
        export(work, git(work, "config", "bump.base").stdout.strip())
        return 0
    new = resolve(commit)
    if new == b.LLVM_COMMIT:
        sys.stdout.write("llvm_libc_bump: already pinned to " + new + "\n")
        return 0
    shutil.rmtree(work, ignore_errors=True)
    checkout(work, new)
    git(work, "config", "bump.base", new)
    r = apply_series(work, b.patch_files())
    if r.returncode != 0:
        sys.stderr.write(r.stdout + r.stderr)
        sys.stderr.write("llvm_libc_bump: a patch did not apply to " + new + "; resolve it in " + work
                         + " (`git am --continue`, or `git am --skip` for one the new commit makes unnecessary),"
                         " then run `uv run python tools/llvm_libc_bump.py --export --work " + work + "`\n")
        return 1
    export(work, new)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
