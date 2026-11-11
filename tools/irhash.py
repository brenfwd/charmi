#!/usr/bin/env python3
"""The IR-hash oracle of `./ci.sh --affected` (decisions D-1479): which cross and static work can be skipped
because the compiler emits the same program as master did when master's post-push run passed it.

    tools/irhash.py keys --out FILE [-j N]              this tree's keys (JSON)
    tools/irhash.py publish --keys FILE --cross-record FILE --static-rc N --sha SHA --out FILE
                                                        a master run's keys and results (tools/master_ci.sh)
    tools/irhash.py find BASE                           the newest published file for BASE or an ancestor
    tools/irhash.py static-verdict --master FILE --keys FILE
                                                        exit 0 (and why) when the static stage can be skipped

A program's KEY is the sha256 of a SALT, its source text (its expectations are comments, so not in the IR), the C
sources it names and the x86-64 -O0 LLVM IR this tree's charmc emits for it (`charmc build --emit-llvm
--emit-obj`, the checkout's path mapped away).  The SALT hashes what the IR does not show: the standard library
(its per-target branches never reach the x86-64 IR), the charmc files with target- or link-specific code
(TARGET_SENSITIVE: the ABI, C headers, targets, the backend, the link driver, comptime target queries), the test
harness and tools, and the toolchain (zig, qemu, the LLVM-libc and OpenSSL entries).

Why the host IR and not each cross triple's: a cross item's CPU is its compile -- the link (zig) and the qemu run
are a few percent of it (measured 2026-11-11 on 25 programs: aarch64 Linux IR+object 65.6 CPU-s against 68.2 for
the whole item; macOS 69.3 against 64.0) -- so a per-triple IR would cost as much as the item it means to skip.
One host compile per program decides all three triples: about a third of the cross stage's work.

The oracle: a cross item (program, triple) is skipped when its key equals the key master's run recorded for that
program and master passed that (program, triple); the static stage is skipped when master passed it, the static
SALT is unchanged and no program present in both trees changed its key (tests/run's programs, the examples, the
Minecraft server and bots).  What it can miss: a front-end change whose effect is confined to a target-specific
branch of std or of the program (the x86-64 IR cannot show it) while no TARGET_SENSITIVE file changed.  The
post-push master run (tools/master_ci.sh) runs every item and finds such a regression after landing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

VERSION = 1
CROSS_TRIPLES = ("aarch64-unknown-linux-gnu", "aarch64-unknown-linux-llvm", "aarch64-apple-darwin")

# Globs: `**` crosses `/`, `*` does not (glob_re).
# charmc's files whose changes can alter a cross or static build without altering the x86-64 IR (each names
# aarch64/macOS or builds the link or the object): every other file of charmc/src acts through the IR.
TARGET_SENSITIVE = (
    "charmc/charmi.toml", "charmc/src/backend.charmi", "charmc/src/cabi.charmi", "charmc/src/cheaders.charmi",
    "charmc/src/csyms.charmi", "charmc/src/debuginfo.charmi", "charmc/src/driver.charmi", "charmc/src/fold.charmi",
    "charmc/src/stack.charmi", "charmc/src/staticlink.charmi", "charmc/src/sys.charmi", "charmc/src/targets.charmi",
    "charmc/src/codegen.charmi", "charmc/src/llvmir.charmi", "charmc/src/ct/**", "charmc/src/sema/declare_fns.charmi",
    "charmc/src/sema/signatures.charmi", "charmc/src/sema/intrinsics.charmi", "charmc/src/sema/reflect_body.charmi",
)
# Everything else the cross items depend on beyond their IR (tools/* covers staticlink.py, targets.py, ci.sh's
# helpers; tests/*.py the harness: parse_expectations, compiler.py, jobserver.py).
SALT_GLOBS = TARGET_SENSITIVE + ("std/**", "tools/**", "tests/*.py", "tests/unit/test_cross.py", "ci.sh",
                                 "bootstrap/chain.txt")
# ... and the static stage's (tools/ci_static.sh is in tools/*).
STATIC_SALT_GLOBS = SALT_GLOBS + (
    "tests/unit/test_static.py", "tests/unit/test_static_pie.py", "tests/unit/test_openssl.py",
    "tests/unit/test_c_malloc.py", "tests/unit/test_phase7h.py", "tests/unit/__init__.py", "tests/minecraft/**",
    "docs/minecraft-protocol.md", "tests/c_malloc/**", "tests/heap7h/**", "tests/run/*/**",
)


def glob_re(pattern: str) -> re.Pattern[str]:
    """A path glob: `**` matches across `/`, `*` and `?` within one name."""
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + r"\Z")


def matches(path: str, globs: tuple[str, ...]) -> bool:
    return any(glob_re(g).match(path) for g in globs)


def git_files() -> list[str]:
    """The tree's files: tracked (as in the working tree) and untracked, not ignored."""
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    return sorted(p for p in set(out.split("\n")) if p != "" and os.path.isfile(os.path.join(ROOT, p)))


def file_hash(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tool_versions() -> list[str]:
    """The toolchain outside the repository: zig, qemu-aarch64, the LLVM-libc and OpenSSL entries in use."""
    out = []
    for argv in (["zig", "version"], ["qemu-aarch64", "--version"]):
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=60)
            out.append(" ".join(argv) + ": " + (p.stdout.split("\n")[0] if p.returncode == 0 else "missing"))
        except (OSError, subprocess.TimeoutExpired):
            out.append(" ".join(argv) + ": missing")
    out.append("binfmt qemu-aarch64: " + str(os.path.exists("/proc/sys/fs/binfmt_misc/qemu-aarch64")))
    try:
        import staticlink
        for arch in ("x86_64", "aarch64"):
            libc = staticlink.find_libc(arch, None)[0]
            ssl = staticlink.find_openssl(arch, libc, None)[0] if libc else ""
            out.append(f"llvm-libc {arch}: {os.path.basename(libc)}; openssl: {os.path.basename(ssl)}")
    except Exception as e:  # noqa: BLE001 -- any failure only makes the salt differ
        out.append(f"staticlink: {e!r}")
    return out


def salt(globs: tuple[str, ...], files: list[str], tools: list[str]) -> str:
    h = hashlib.sha256(f"irhash v{VERSION}\n".encode())
    for p in files:
        if matches(p, globs):
            h.update(f"{p} {file_hash(os.path.join(ROOT, p))}\n".encode())
    for t in tools:
        h.update((t + "\n").encode())
    return h.hexdigest()


C_SOURCE = re.compile(r"^// c-source: (\S+)", re.M)


def programs() -> list[tuple[str, str, str]]:
    """(name, the file or directory to build, cwd) for every program the cross and static stages build:
    tests/run's single files, the examples' single files, the Minecraft server and its bots."""
    out = []
    run = os.path.join(ROOT, "tests", "run")
    for n in sorted(os.listdir(run)):
        if n.endswith(".charmi") and os.path.isfile(os.path.join(run, n)):
            out.append((f"tests/run/{n}", os.path.join(run, n), ROOT))
    ex = os.path.join(ROOT, "examples")
    for n in sorted(os.listdir(ex)):
        if n.endswith(".charmi"):
            out.append((f"examples/{n}", os.path.join(ex, n), ROOT))
    for pkg in ("examples/minecraft", "examples/minecraft/bot"):
        if os.path.isfile(os.path.join(ROOT, pkg, "charmi.toml")):
            out.append((pkg, "", os.path.join(ROOT, pkg)))
    return out


def charmc() -> list[str]:
    from tests import compiler
    return compiler.command()


def program_key(salt_hex: str, name: str, path: str, cwd: str, cc: list[str]) -> str:
    """The key of one program (module doc); a compile that fails keys its output instead of its IR."""
    h = hashlib.sha256(f"{salt_hex}\n{name}\n".encode())
    if path != "":
        h.update(open(path, "rb").read())
        for c in C_SOURCE.findall(open(path, encoding="utf-8", errors="replace").read()):
            cp = os.path.join(os.path.dirname(path), c)
            h.update(f"\nc-source {c} {file_hash(cp) if os.path.isfile(cp) else 'missing'}\n".encode())
    tmp = tempfile.mkdtemp(prefix="charmi-irhash-")
    try:
        ll = os.path.join(tmp, "p.ll")
        argv = cc + ["build"] + ([path] if path else []) + ["--emit-llvm=" + ll, "--emit-obj", os.path.join(tmp, "p.o"),
                                                           "--error-format=short"]
        try:
            p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=600 * max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1")),
                               stdin=subprocess.DEVNULL,
                               errors="replace")
            ok = p.returncode == 0 and os.path.isfile(ll)
            what = open(ll, encoding="utf-8", errors="replace").read() if ok else f"failed {p.returncode}\n{p.stdout}{p.stderr}"
        except subprocess.TimeoutExpired:
            what = "timed out"
        what = what.replace(ROOT + "/", "<root>/").replace(tmp, "<tmp>")
        h.update(what.encode("utf-8", "replace"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return h.hexdigest()


def compute_keys(jobs: int) -> dict:
    from tests import jobserver
    files = git_files()
    tools = tool_versions()
    s = salt(SALT_GLOBS, files, tools)
    ss = salt(STATIC_SALT_GLOBS, files, tools)
    cc = charmc()
    progs = programs()

    def one(prog: tuple[str, str, str]) -> str:
        with jobserver.token():
            return program_key(s, prog[0], prog[1], prog[2], cc)

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        keys = list(pool.map(one, progs))
    return {"version": VERSION, "salt": s, "static_salt": ss, "keys": {p[0]: k for p, k in zip(progs, keys)}}


def write_json(path: str, data: dict) -> None:
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=0, sort_keys=True)
    os.replace(tmp, path)  # readers never see half a file


def read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def wait_for(path: str, limit: float) -> dict | None:
    """``path``'s JSON once it exists (ci.sh computes the keys beside the stages), or None after ``limit`` s or
    when the keys step wrote ``path``.failed."""
    t0 = time.monotonic()
    while not os.path.exists(path):
        if os.path.exists(path + ".failed") or time.monotonic() - t0 > limit:
            return None
        time.sleep(2)
    return read_json(path)


def cross_skips(master: dict, keys: dict) -> set[tuple[str, str]]:
    """The (tests/run/NAME, triple) items master passed with this tree's key."""
    if master.get("version") != VERSION or keys.get("version") != VERSION or master.get("salt") != keys.get("salt"):
        return set()
    out = set()
    for name, triples in master.get("cross_pass", {}).items():
        k = keys["keys"].get(name)
        if k is not None and k == master["keys"].get(name):
            out.update((name, t) for t in triples)
    return out


def static_verdict(master: dict, keys: dict) -> tuple[bool, str]:
    if master.get("version") != VERSION or keys.get("version") != VERSION:
        return False, "the key format changed"
    if not master.get("static_pass"):
        return False, "master's static stage did not pass"
    if master.get("static_salt") != keys.get("static_salt"):
        return False, "std, the target-specific compiler files, the static tests or the toolchain changed"
    changed = [n for n, k in keys["keys"].items() if n in master["keys"] and master["keys"][n] != k]
    if changed:
        return False, f"{len(changed)} programs' IR changed (e.g. {', '.join(changed[:3])})"
    return True, f"no program's IR changed ({len(keys['keys'])} programs)"


def find(base: str, directory: str, depth: int = 50) -> str:
    """The newest published file for ``base`` or one of its first-parent ancestors (keys are content
    addressed: any master run's passes are evidence for the same key)."""
    try:
        revs = subprocess.run(["git", "rev-list", "--first-parent", f"--max-count={depth}", base], cwd=ROOT,
                              capture_output=True, text=True, check=True).stdout.split()
    except subprocess.CalledProcessError:
        return ""
    for r in revs:
        p = os.path.join(directory, r + ".json")
        if os.path.isfile(p):
            return p
    return ""


def default_dir() -> str:
    return os.environ.get("CHARMI_IRHASH_DIR", "") or os.path.join(os.path.expanduser("~"), ".cache", "charmi-ci",
                                                                     "irhash")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keys")
    k.add_argument("--out", required=True)
    k.add_argument("-j", type=int, default=int(os.environ.get("CHARMI_CI_JOBS", "") or (os.cpu_count() or 4)))
    p = sub.add_parser("publish")
    p.add_argument("--keys", required=True)
    p.add_argument("--cross-record", required=True)
    p.add_argument("--static-rc", type=int, required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--out", required=True)
    f = sub.add_parser("find")
    f.add_argument("base")
    f.add_argument("--dir", default="")
    v = sub.add_parser("static-verdict")
    v.add_argument("--master", required=True)
    v.add_argument("--keys", required=True)
    v.add_argument("--wait", type=float, default=3600)
    a = ap.parse_args(argv)
    if a.cmd == "keys":
        t0 = time.monotonic()
        try:
            data = compute_keys(a.j)
        except Exception:
            open(a.out + ".failed", "w").close()
            raise
        write_json(a.out, data)
        print(f"irhash: {len(data['keys'])} keys in {time.monotonic() - t0:.0f} s")
        return 0
    if a.cmd == "publish":
        keys = read_json(a.keys)
        passed: dict[str, list[str]] = {}
        with open(a.cross_record, encoding="utf-8") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) == 3 and parts[2] == "ok":
                    passed.setdefault(parts[0], []).append(parts[1])
        keys["cross_pass"] = {n: sorted(set(t)) for n, t in passed.items()}
        keys["static_pass"] = a.static_rc == 0
        keys["sha"] = a.sha
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        write_json(a.out, keys)
        print(f"irhash: published {a.out}: {sum(len(t) for t in passed.values())} cross items passed, "
              f"static {'passed' if keys['static_pass'] else 'failed'}")
        return 0
    if a.cmd == "find":
        print(find(a.base, a.dir or default_dir()))
        return 0
    if a.cmd == "static-verdict":
        keys = wait_for(a.keys, a.wait)
        if keys is None:
            print("static: the IR keys are missing: running the stage")
            return 1
        ok, why = static_verdict(read_json(a.master), keys)
        print(("static: IR unchanged vs master: " if ok else "static: running: ") + why)
        return 0 if ok else 1
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
