"""The equivalence oracle of phase 5i (docs/checklists/phase5i-compiler-perf.md
item 1 (c)): what charmi0 says about every program in the repository.

For every ``.charmi`` file under tests/, examples/ and std/ it records the
exit status, standard output and standard error of ``charmi0 check FILE
--error-format=short`` (``charmi0 test FILE --error-format=short`` for the
files under tests/test), and, for every run test (tests/run/*.charmi), the
sha256 of ``--emit-llvm`` at -O0.  Every compile runs from the repository
root, once under each of two ``PYTHONHASHSEED``s (each seed gets its own
compile server, tests/forkserver.py, so its forked compiles inherit it).

    uv run python tests/perf/snapshot.py OUT.json [-j N] [-k SUBSTR]
    uv run python tests/perf/snapshot.py --compare A.json B.json

The first form writes the snapshot (and reports any file whose record
differs between the two seeds); the second prints every file whose record
differs between two snapshots and exits 1 if there is one (a file only in
the second one, a test added since the first, is counted, not compared).  A performance
change must leave the snapshot byte-identical.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import forkserver  # noqa: E402

SEEDS = ("0", "12345")
TIMEOUT = 300.0


def corpus_files() -> list[str]:
    """Every .charmi under tests/, examples/ and std/, relative to ROOT, sorted."""
    out: list[str] = []
    for top in ("tests", "examples", "std"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(ROOT, top)):
            dirnames.sort()
            for name in filenames:
                if name.endswith(".charmi"):
                    out.append(os.path.relpath(os.path.join(dirpath, name), ROOT))
    out.sort()
    return out


def is_run_test(rel: str) -> bool:
    parts = rel.split(os.sep)
    return len(parts) == 3 and parts[0] == "tests" and parts[1] == "run"


def is_test_file(rel: str) -> bool:
    parts = rel.split(os.sep)
    return len(parts) >= 3 and parts[0] == "tests" and parts[1] == "test"


class Runner:
    """Compiles through a forked server (or ``python -m charmi0``) with one hash seed."""

    def __init__(self, seed: str, tmp: str):
        self.seed = seed
        self.tmp = tmp
        self.env = dict(os.environ)
        self.env["PYTHONHASHSEED"] = seed
        for k in ("CHARMI0_PHASE_TIMES", "CHARMI0_DATAFLOW_CHECK"):
            self.env.pop(k, None)
        self.server = None
        if forkserver.available():
            self.server = forkserver.CompileServer(self.env)

    def run(self, argv: list[str]) -> tuple[int, str, str]:
        if self.server is not None:
            out = self.server.run(argv, ROOT, TIMEOUT, self.tmp)
            if out.start_error != "":
                raise RuntimeError(out.start_error)
            rc = out.returncode
            if out.timed_out:
                rc = -1000
            return rc, out.stdout, out.stderr
        p = subprocess.run([sys.executable, "-m", "charmi0"] + argv, cwd=ROOT, env=self.env,
                           capture_output=True, timeout=TIMEOUT)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")

    def close(self) -> None:
        if self.server is not None:
            self.server.close()


counter_lock = threading.Lock()
counter = [0]


def record_one(runner: Runner, rel: str) -> dict:
    rec: dict = {}
    cmd = "check"
    if is_test_file(rel):
        cmd = "test"
    rc, out, err = runner.run([cmd, rel, "--error-format=short"])
    rec["rc"] = rc
    rec["stdout"] = out
    rec["stderr"] = err
    if is_run_test(rel):
        with counter_lock:
            counter[0] += 1
            n = counter[0]
        ll = os.path.join(runner.tmp, f"emit-{runner.seed}-{n}.ll")
        exe = os.path.join(runner.tmp, f"exe-{runner.seed}-{n}")
        rc2, out2, err2 = runner.run(["build", rel, "-O0", "--error-format=short", "--emit-llvm=" + ll, "-o", exe])
        digest = ""
        try:
            with open(ll, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
        except OSError:
            digest = "(none)"
        for p in (ll, exe):
            try:
                os.unlink(p)
            except OSError:
                pass
        rec["build_rc"] = rc2
        rec["build_stderr"] = err2
        rec["llvm_sha256"] = digest
    return rec


def snapshot(out_path: str, jobs: int, substr: str) -> int:
    files = [f for f in corpus_files() if substr in f]
    tmp = tempfile.mkdtemp(prefix="charmi-snap-")
    result: dict = {"seeds": list(SEEDS), "files": {}}
    try:
        per_seed: dict[str, dict] = {}
        for seed in SEEDS:
            runner = Runner(seed, tmp)
            try:
                with ThreadPoolExecutor(jobs) as ex:
                    futs = [ex.submit(record_one, runner, f) for f in files]
                    recs = [fu.result() for fu in futs]
            finally:
                runner.close()
            per_seed[seed] = dict(zip(files, recs))
        differ = 0
        for f in files:
            a = per_seed[SEEDS[0]][f]
            b = per_seed[SEEDS[1]][f]
            if a != b:
                differ += 1
                print(f"seed-dependent: {f}")
                result["files"][f] = {"seed " + SEEDS[0]: a, "seed " + SEEDS[1]: b}
            else:
                result["files"][f] = a
        with open(out_path, "w") as fh:
            json.dump(result, fh, indent=1, sort_keys=True)
        print(f"snapshot: {len(files)} files, {differ} seed-dependent, written to {out_path}")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def compare(a_path: str, b_path: str) -> int:
    with open(a_path) as f:
        a = json.load(f)["files"]
    with open(b_path) as f:
        b = json.load(f)["files"]
    bad = 0
    added = 0
    for k in sorted(set(a) | set(b)):
        if k not in a:
            added += 1  # a program added since A (a new test): nothing to compare
        elif a.get(k) != b.get(k):
            bad += 1
            print(f"differs: {k}")
    print(f"compare: {len(a)} vs {len(b)} files ({added} only in B), {bad} differ")
    return 1 if bad > 0 else 0


def main(argv: list[str]) -> int:
    if len(argv) >= 1 and argv[0] == "--compare":
        if len(argv) != 3:
            print(__doc__)
            return 2
        return compare(argv[1], argv[2])
    out = ""
    jobs = os.cpu_count() or 4
    substr = ""
    i = 0
    while i < len(argv):
        if argv[i] == "-j":
            jobs = int(argv[i + 1])
            i += 2
        elif argv[i] == "-k":
            substr = argv[i + 1]
            i += 2
        else:
            out = argv[i]
            i += 1
    if out == "":
        print(__doc__)
        return 2
    return snapshot(out, jobs, substr)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
