#!/usr/bin/env python3
"""The equivalence oracle of a compiler performance change (decisions D-1870, docs/internals/12-driver-and-cli.md "Phase times").

    uv run python tests/perf/oracle.py record CHARMC OUT.json [-j N]
    uv run python tests/perf/oracle.py compare A.json B.json

`record` runs `CHARMC check` on every file of tests/run, tests/test, tests/reject and examples (exit status, stdout
and stderr) and `CHARMC build --emit-llvm` on every one outside tests/reject (exit status and the sha256 of the IR),
without the build cache.  `compare` lists the files whose results differ; a pure speed change has none.  Run it
inside a memory-capped scope (CLAUDE.md); about 10 minutes at -j 4 on a busy 16-core host."""

from __future__ import annotations

import concurrent.futures
import glob
import hashlib
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DIRS = ["tests/run", "tests/test", "tests/reject", "examples"]


def one(charmc: str, tmp: str, rel: str) -> tuple[str, dict]:
    f = os.path.join(ROOT, rel)
    std = os.path.join(ROOT, "std")
    out: dict = {}
    try:
        p = subprocess.run([charmc, "check", f, "--stdlib", std, "--no-cache"], capture_output=True, timeout=300,
                           cwd=ROOT)
        out["check"] = [p.returncode, hashlib.sha256(p.stdout + b"\0" + p.stderr).hexdigest()]
    except subprocess.TimeoutExpired:
        out["check"] = ["timeout"]
    if not rel.startswith("tests/reject/"):
        base = os.path.join(tmp, rel.replace("/", "_"))
        ll, exe = base + ".ll", base + ".exe"
        try:
            p = subprocess.run([charmc, "build", f, "--stdlib", std, "--no-cache", "--emit-llvm=" + ll, "-o", exe],
                               capture_output=True, timeout=300, cwd=ROOT)
            digest = None
            if os.path.exists(ll):
                with open(ll, "rb") as fh:
                    digest = hashlib.sha256(fh.read()).hexdigest()
            out["llvm"] = [p.returncode, digest]
        except subprocess.TimeoutExpired:
            out["llvm"] = ["timeout"]
        for x in (ll, exe):
            if os.path.exists(x):
                os.remove(x)
    return rel, out


def record(charmc: str, path: str, jobs: int) -> int:
    files = sorted(os.path.relpath(f, ROOT) for d in DIRS for f in glob.glob(os.path.join(ROOT, d, "*.charmi")))
    res: dict = {}
    with tempfile.TemporaryDirectory(prefix="charmi-oracle-") as tmp:
        with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
            for rel, out in ex.map(lambda r: one(os.path.abspath(charmc), tmp, r), files):
                res[rel] = out
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(res, fh, indent=1, sort_keys=True)
    print(f"oracle: {len(res)} files, {sum(1 for v in res.values() if v.get('llvm', [0, None])[1])} with IR")
    return 0


def compare(a_path: str, b_path: str) -> int:
    with open(a_path, encoding="utf-8") as fh:
        a = json.load(fh)
    with open(b_path, encoding="utf-8") as fh:
        b = json.load(fh)
    diff = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    for k in diff:
        print(f"differs: {k}: {a.get(k)} vs {b.get(k)}")
    print(f"oracle: {len(a)} vs {len(b)} files, {len(diff)} differ")
    return 1 if diff else 0


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[0] == "record":
        jobs = int(argv[argv.index("-j") + 1]) if "-j" in argv else 4
        return record(argv[1], argv[2], jobs)
    if len(argv) == 3 and argv[0] == "compare":
        return compare(argv[1], argv[2])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
