#!/usr/bin/env python3
"""The IR-hash oracle of `./ci.sh --affected`: which cross and static work can be skipped
because the compiler emits the same program and depends on the same transitive std/user sources as a published run of
the trunk did when it passed (`./ci.sh` with CHARMI_IRHASH_PUBLISH=FILE publishes one).

    tools/irhash.py keys --out FILE [-j N]              this tree's keys (JSON)
    tools/irhash.py publish --keys FILE --cross-record FILE --static-rc N --sha SHA --out FILE
                                                        a full run's keys and results (CHARMI_IRHASH_PUBLISH)
    tools/irhash.py find BASE                           the newest published file for BASE or an ancestor
    tools/irhash.py static-verdict --master FILE --keys FILE
                                                        exit 0 (and why) when the static stage can be skipped

A program's KEY (v2) is the sha256 of:
  1. The global SALT (TARGET_SENSITIVE compiler files, test harness/tools, toolchain — NOT all of `std/**`!),
  2. Its own source text and any `// c-source:` files,
  3. Every transitive `.charmi` / embedded / C dependency reported by `charmc build --emit-deps=` (including the
     exact subset of `std/*.charmi` modules the program imports, so a target-conditional branch edit in `std/json.charmi`
     invalidates only programs that transitively import `std.json`, leaving the other ~390 programs cached!), and
  4. The x86-64 -O0 LLVM IR (`--emit-llvm`).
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

VERSION = 2
CROSS_TRIPLES = ("aarch64-unknown-linux-gnu", "aarch64-unknown-linux-llvm", "aarch64-apple-darwin")

# Globs: `**` crosses `/`, `*` does not (glob_re).
TARGET_SENSITIVE = (
    "charmc/charmi.toml", "charmc/src/backend/llvm.charmi", "charmc/src/backend/cabi.charmi", "charmc/src/build/cheaders.charmi",
    "charmc/src/checkers/csyms.charmi", "charmc/src/backend/debuginfo.charmi", "charmc/src/build/driver.charmi", "charmc/src/sema/fold.charmi",
    "charmc/src/checkers/stack.charmi", "charmc/src/backend/staticlink.charmi", "charmc/src/support/sys.charmi", "charmc/src/build/targets.charmi",
    "charmc/src/backend/codegen.charmi", "charmc/src/backend/llvmir.charmi", "charmc/src/sema/ct/**", "charmc/src/sema/declare_fns.charmi",
    "charmc/src/sema/signatures.charmi", "charmc/src/sema/intrinsics.charmi", "charmc/src/sema/reflect_body.charmi",
    # r-split-3's modules of the files above.
    "charmc/src/build/driver/**", "charmc/src/backend/staticlink/**", "charmc/src/backend/codegen/**",
    "charmc/src/backend/llvmir/**",
)
# Cross global salt excludes `std/**` (per-target `--emit-deps` closure hashes `std` per program instead).
SALT_GLOBS = TARGET_SENSITIVE + ("tools/**", "tests/*.py", "tests/unit/test_cross.py", "ci.sh")
# Static stage runs `charmc test std --static`, so `std/**` stays in `STATIC_SALT_GLOBS`.
STATIC_SALT_GLOBS = SALT_GLOBS + (
    "std/**", "tests/unit/test_static.py", "tests/unit/test_static_pie.py",
    "tests/unit/test_c_malloc.py", "tests/unit/test_platform_malloc.py", "tests/unit/__init__.py", "tests/minecraft/**",
    "examples/minecraft/PROTOCOL.md", "tests/c_malloc/**", "tests/c_malloc/**", "tests/run/*/**",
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


def parse_depfile(text: str, root: str = ROOT) -> list[str]:
    """Parse a Makefile depfile (`target: dep1 dep2 ...`, with `\\\n` continuations and `\\ ` spaces) into sorted
    repo-relative paths (normalizing any external checkout's `/std/...` path to `std/...`)."""
    joined = text.replace("\\\r\n", " ").replace("\\\n", " ")
    colon = joined.find(":")
    rhs = joined[colon + 1 :] if colon >= 0 else joined
    tokens: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(rhs):
        ch = rhs[i]
        if ch == "\\" and i + 1 < len(rhs) and rhs[i + 1] in (" ", "\t", "\\", "#"):
            cur.append(rhs[i + 1])
            i += 2
        elif ch.isspace():
            if cur:
                tokens.append("".join(cur))
                cur = []
            i += 1
        else:
            cur.append(ch)
            i += 1
    if cur:
        tokens.append("".join(cur))

    normed: set[str] = set()
    root_prefix = os.path.abspath(root).rstrip(os.sep) + os.sep
    for raw in tokens:
        absp = os.path.abspath(raw)
        if absp.startswith(root_prefix):
            rel = absp[len(root_prefix) :].replace(os.sep, "/")
            normed.add(rel)
        else:
            marker = os.sep + "std" + os.sep
            idx = absp.find(marker)
            if idx >= 0:
                normed.add("std/" + absp[idx + len(marker) :].replace(os.sep, "/"))
            else:
                normed.add(absp)
    return sorted(normed)


def tool_versions() -> list[str]:
    """The toolchain outside the repository: zig, qemu-aarch64, the LLVM-libc and aws-lc entries in use."""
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
            ssl = staticlink.find_awslc(arch, libc)[0] if libc else ""
            out.append(f"llvm-libc {arch}: {os.path.basename(libc)}; aws-lc: {os.path.basename(ssl)}")
    except Exception as e:  # noqa: BLE001
        out.append(f"staticlink: {e!r}")
    return out


def salt(globs: tuple[str, ...], files: list[str], tools: list[str], fhashes: dict[str, str] | None = None) -> str:
    h = hashlib.sha256(f"irhash v{VERSION}\n".encode())
    for p in files:
        if matches(p, globs):
            digest = fhashes[p] if fhashes and p in fhashes else file_hash(os.path.join(ROOT, p))
            h.update(f"{p} {digest}\n".encode())
    for t in tools:
        h.update((t + "\n").encode())
    return h.hexdigest()


C_SOURCE = re.compile(r"^// c-source: (\S+)", re.M)


def programs() -> list[tuple[str, str, str]]:
    """(name, the file or directory to build, cwd) for every program the cross and static stages build."""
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


def program_key(
    salt_hex: str,
    name: str,
    path: str,
    cwd: str,
    cc: list[str],
    fhashes: dict[str, str] | None = None,
    std_fallback_digest: str = "",
) -> str:
    """The key of one program: global salt + own sources + `--emit-deps` transitive closure hashes + x86-64 IR."""
    h = hashlib.sha256(f"{salt_hex}\n{name}\n".encode())
    if path != "":
        with open(path, "rb") as fh:
            h.update(fh.read())
        with open(path, encoding="utf-8", errors="replace") as fh:
            src_text = fh.read()
        for c in C_SOURCE.findall(src_text):
            cp = os.path.join(os.path.dirname(path), c)
            h.update(f"\nc-source {c} {file_hash(cp) if os.path.isfile(cp) else 'missing'}\n".encode())
    tmp = tempfile.mkdtemp(prefix="charmi-irhash-")
    try:
        ll = os.path.join(tmp, "p.ll")
        dep = os.path.join(tmp, "p.d")
        argv = (
            cc
            + ["build"]
            + ([path] if path else [])
            + [
                "--stdlib", os.path.join(ROOT, "std"),
                "--emit-llvm=" + ll,
                "--emit-deps=" + dep,
                "--emit-obj", os.path.join(tmp, "p.o"),
                "--error-format=short",
            ]
        )
        try:
            tmo = 600 * max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1"))
            p = subprocess.run(
                argv, cwd=cwd, capture_output=True, text=True, timeout=tmo,
                stdin=subprocess.DEVNULL, errors="replace",
            )
            ok = p.returncode == 0 and os.path.isfile(ll)
            if ok:
                with open(ll, encoding="utf-8", errors="replace") as fh:
                    what = fh.read()
                if os.path.isfile(dep):
                    with open(dep, encoding="utf-8", errors="replace") as fh:
                        deps = parse_depfile(fh.read(), ROOT)
                    for dp in deps:
                        if fhashes and dp in fhashes:
                            dh = fhashes[dp]
                        else:
                            full_dp = dp if os.path.isabs(dp) else os.path.join(ROOT, dp)
                            dh = file_hash(full_dp) if os.path.isfile(full_dp) else "missing"
                        h.update(f"dep {dp} {dh}\n".encode())
                elif std_fallback_digest:
                    h.update(f"std-fallback {std_fallback_digest}\n".encode())
            else:
                what = f"failed {p.returncode}\n{p.stdout}{p.stderr}"
                if std_fallback_digest:
                    h.update(f"std-fallback {std_fallback_digest}\n".encode())
        except subprocess.TimeoutExpired:
            what = "timed out"
            if std_fallback_digest:
                h.update(f"std-fallback {std_fallback_digest}\n".encode())
        what = what.replace(ROOT + "/", "<root>/").replace(tmp, "<tmp>")
        h.update(what.encode("utf-8", "replace"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return h.hexdigest()


def compute_keys(jobs: int) -> dict:
    from tests import jobserver
    files = git_files()
    fhashes = {p: file_hash(os.path.join(ROOT, p)) for p in files}
    std_digest_h = hashlib.sha256()
    for p in files:
        if p.startswith("std/"):
            std_digest_h.update(f"{p} {fhashes[p]}\n".encode())
    std_fallback = std_digest_h.hexdigest()
    tools = tool_versions()
    s = salt(SALT_GLOBS, files, tools, fhashes)
    ss = salt(STATIC_SALT_GLOBS, files, tools, fhashes)
    cc = charmc()
    progs = programs()

    def one(prog: tuple[str, str, str]) -> str:
        with jobserver.token():
            return program_key(s, prog[0], prog[1], prog[2], cc, fhashes, std_fallback)

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        keys = list(pool.map(one, progs))
    return {"version": VERSION, "salt": s, "static_salt": ss, "keys": {p[0]: k for p, k in zip(progs, keys)}}


def write_json(path: str, data: dict) -> None:
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=0, sort_keys=True)
    os.replace(tmp, path)


def read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def wait_for(path: str, limit: float) -> dict | None:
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
        return False, "the trunk's static stage did not pass"
    if master.get("static_salt") != keys.get("static_salt"):
        return False, "std, the target-specific compiler files, the static tests or the toolchain changed"
    changed = [n for n, k in keys["keys"].items() if n in master["keys"] and master["keys"][n] != k]
    if changed:
        return False, f"{len(changed)} programs' IR changed (e.g. {', '.join(changed[:3])})"
    return True, f"no program's IR changed ({len(keys['keys'])} programs)"


def find(base: str, directory: str, depth: int = 50) -> str:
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
    return os.environ.get("CHARMI_IRHASH_DIR", "") or os.path.join(
        os.path.expanduser("~"), ".cache", "charmi-ci", "irhash"
    )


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
