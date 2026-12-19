"""./x next gate and ./x next selfhost: the landing gate and the stage 1-3 fixed point of charmc2.

`gate` runs every stage the rewrite lands through, writes its logs to build/gate/<UTC stamp>/ and one summary line to
build/gate/last; `gate --push` pushes HEAD to origin/rewrite only when that line is all zeros, HEAD's tree is the one
the gate ran on, and the HEAD commit message carries the line.  `selfhost` builds charmc2 with itself three times and
compares the second and third binaries byte for byte."""

from __future__ import annotations

import datetime
import hashlib
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from xcli import stage0
from xcli.common import ROOT

BRANCH = "rewrite"  # the integration branch every lane lands on
GATE_DIR = os.path.join(ROOT, "build", "gate")
LAST = os.path.join(GATE_DIR, "last")
SELFHOST_DIR = os.path.join(ROOT, "build", "selfhost")
STAGE0 = os.path.join(ROOT, "build", "next", "charmc")
PACKAGE = os.path.join(ROOT, "charmc2")
SELFHOST_TIMEOUT = 3000  # seconds for one stage build
GATE_STEP_TIMEOUT = 300  # seconds for one run of the hello example
STAGES = ("CHECK", "FMT", "DRIFT", "LINT", "PRE", "TEST")  # the summary line's order, then WARM, SELFHOST
TEST_RESULT = re.compile(r"test result: \w+\. (\d+) passed; (\d+) failed; (\d+) (?:skipped|ignored)")
GATE_LINE = re.compile(
    r"^Gate: " + " ".join(rf"{s}=(\d+)" for s in STAGES) + r" \((\d+) passed, (\d+) failed, (\d+) skipped\)"
    r" WARM=(\d+) SELFHOST=(\d+)$", re.MULTILINE)
GATE_USAGE = "usage: ./x next gate [--push]"
SELFHOST_USAGE = "usage: ./x next selfhost [--backend native|llvm]"
SELFBUILD_USAGE = "usage: ./x next selfbuild [--prepare]"
SELFBUILD_OUT = os.path.join(SELFHOST_DIR, "selfbuild-native")
# Any diagnostic fails the self-build: charmc2's own code must compile clean under charmc2.
DIAGNOSTIC_LINE = re.compile(r"^(?:error|warning)(?:\[\w+\])?: ", re.MULTILINE)


def parse_test_counts(text: str) -> tuple[int, int, int]:
    """(passed, failed, skipped), summed over every `test result:` line of a test log."""
    found = [tuple(int(n) for n in m.groups()) for m in TEST_RESULT.finditer(text)]
    return (sum(f[0] for f in found), sum(f[1] for f in found), sum(f[2] for f in found))


def summary_line(codes: dict[str, int], counts: tuple[int, int, int]) -> str:
    stages = " ".join(f"{s}={codes[s]}" for s in STAGES)
    passed, failed, skipped = counts
    return f"Gate: {stages} ({passed} passed, {failed} failed, {skipped} skipped) WARM={codes['WARM']} SELFHOST={codes['SELFHOST']}"


def parse_summary(line: str) -> dict[str, int] | None:
    """The stage codes of a Gate line, or None when `line` holds no well-formed one."""
    m = GATE_LINE.search(line)
    if not m:
        return None
    nums = [int(g) for g in m.groups()]
    codes = dict(zip(STAGES, nums))
    codes["WARM"], codes["SELFHOST"] = nums[-2], nums[-1]
    return codes


def stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True, check=False)


def head_tree() -> str:
    return git("rev-parse", "HEAD^{tree}").stdout.strip()


def run_logged(argv: list[str], log: str, env: dict[str, str] | None = None) -> int:
    """Runs `argv` in the checkout with its output appended to `log`; returns its exit status."""
    with open(log, "a", encoding="utf-8") as f:
        return subprocess.run(argv, cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT, check=False).returncode


def x(*words: str) -> list[str]:
    return [os.path.join(ROOT, "x"), *words]


FIRST_PARTY = os.path.join(ROOT, "pkg")  # the first-party packages, each with its own charmi.lock


def first_party_packages() -> list[str]:
    """The directories of the first-party packages (pkg/NAME with a charmi.toml), in name order."""
    names = sorted(os.listdir(FIRST_PARTY)) if os.path.isdir(FIRST_PARTY) else []
    return [os.path.join(FIRST_PARTY, n) for n in names if os.path.isfile(os.path.join(FIRST_PARTY, n, "charmi.toml"))]


def warm_stage(directory: str) -> int:
    """The cached whole-package test, the build, examples/01_hello.charmi cold, warm and verified, and `pkg verify` of
    every first-party package (its committed charmi.lock is what its manifest needs), in a private cache."""
    log = os.path.join(directory, "warm.log")
    env = {k: v for k, v in os.environ.items() if k != "CHARMI_NO_CACHE"}
    for argv in (x("next", "test"), x("next", "build")):
        if run_logged(argv, log, env) != 0:
            return 1
    private = os.path.join(directory, "xdg")
    os.makedirs(private, exist_ok=True)
    cache = os.path.join(os.path.expanduser("~"), ".cache")
    for name in sorted(os.listdir(cache)) if os.path.isdir(cache) else []:
        if name != "charmi" and not os.path.lexists(os.path.join(private, name)):
            os.symlink(os.path.join(cache, name), os.path.join(private, name))
    env = {**env, "XDG_CACHE_HOME": private, "CHARMI_STDLIB": os.path.join(ROOT, "std")}
    for flag in ([], [], ["--verify-cache"]):
        hello = x("q", "-t", str(GATE_STEP_TIMEOUT), "--", STAGE0, "run", *flag, "examples/01_hello.charmi")
        if run_logged(hello, log, env) != 0:
            return 1
    for package in first_party_packages():
        verify = x("q", "-t", str(GATE_STEP_TIMEOUT), "--", STAGE0, "pkg", "verify", "--manifest-dir", package)
        if run_logged(verify, log, env) != 0:
            return 1
    return 0


def parallel_stages(directory: str) -> dict[str, int]:
    """lint, fmt, preflight, doc drift and the uncached whole-package test, side by side."""
    uncached = {**os.environ, "CHARMI_NO_CACHE": "1"}
    jobs = {
        "LINT": (x("next", "lint"), "lint.log", None),
        "FMT": (x("next", "fmt"), "fmt.log", None),
        "PRE": (x("preflight"), "pre.log", None),
        "DRIFT": (["python3", os.path.join(ROOT, "tools", "doc_drift.py")], "drift.log", None),
        "TEST": (x("next", "test"), "test.log", uncached),
    }
    with ThreadPoolExecutor(len(jobs)) as pool:
        futures = {s: pool.submit(run_logged, argv, os.path.join(directory, log), env) for s, (argv, log, env) in jobs.items()}
        return {s: f.result() for s, f in futures.items()}


def cmd_gate(argv: list[str]) -> int:
    if argv not in ([], ["--push"]):
        sys.exit(GATE_USAGE)
    started_tree = head_tree()
    directory = os.path.join(GATE_DIR, stamp())
    os.makedirs(directory)
    codes = {"CHECK": run_logged(x("next", "check"), os.path.join(directory, "check.log"))}
    codes.update(parallel_stages(directory))
    codes["WARM"] = warm_stage(directory)
    selfhost_log = os.path.join(directory, "selfhost.log")
    codes["SELFHOST"] = run_logged(x("next", "selfhost"), selfhost_log)
    test_log = os.path.join(directory, "test.log")
    counts = parse_test_counts(open(test_log, encoding="utf-8").read() if os.path.exists(test_log) else "")
    line = summary_line(codes, counts)
    with open(LAST, "w", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line)
    print(f"logs: {os.path.relpath(directory, ROOT)}")
    status = 1 if any(codes.values()) else 0
    if status == 0 and argv == ["--push"]:
        return push(line, started_tree)
    return status


def push_refusal(line: str, started_tree: str, runner=git) -> str | None:
    """Why HEAD may not be pushed to origin/rewrite (None when it may): a stage failed, the tree changed after the gate
    started, the HEAD message lacks the Gate line, or origin/rewrite is not an ancestor of HEAD."""
    codes = parse_summary(line)
    if codes is None:
        return "the gate line is malformed"
    bad = [s for s, c in codes.items() if c != 0]
    if bad:
        return "stage failed: " + ", ".join(bad)
    if runner("rev-parse", "HEAD^{tree}").stdout.strip() != started_tree:
        return "HEAD's tree changed since the gate started"
    if line not in runner("log", "-1", "--format=%B", "HEAD").stdout.splitlines():
        return "the HEAD commit message does not contain the Gate line"
    runner("fetch", "-q", "origin", BRANCH)
    if runner("merge-base", "--is-ancestor", f"origin/{BRANCH}", "HEAD").returncode != 0:
        return f"origin/{BRANCH} is not an ancestor of HEAD (rebase on it and gate again)"
    return None


def push(line: str, started_tree: str, runner=git) -> int:
    refusal = push_refusal(line, started_tree, runner)
    if refusal:
        print(f"x next gate: not pushing: {refusal}", file=sys.stderr)
        return 1
    done = runner("push", "origin", f"HEAD:{BRANCH}")  # fast-forward only: never --force
    sys.stderr.write(done.stderr)
    return done.returncode


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def build_stage(compiler: str, out: str, backend: str, log: str) -> tuple[int, float]:
    """`compiler build src/main.charmi -o out` in charmc2/ under `./x q -t`, linking LLVM (`stage0.build_argv`);
    (exit status, seconds).  The build cache is off: its key is the compiler's bytes, so once stage 2 equals stage 1
    a cached stage 3 would replay stage 2's output and make stage 2 == stage 3 hold without compiling anything."""
    stage0.embed_std(PACKAGE, os.path.join(ROOT, "std"))
    argv = x("q", "-t", str(SELFHOST_TIMEOUT), "--",
             *stage0.build_argv(stage0.Stage0(compiler, stage0.CHARMI, ""), out, backend))
    env = {**os.environ, "CHARMI_STDLIB": os.path.join(ROOT, "std"), "CHARMI_NO_CACHE": "1"}
    began = time.monotonic()
    with open(log, "w", encoding="utf-8") as f:
        status = subprocess.run(argv, cwd=PACKAGE, env=env, stdout=f, stderr=subprocess.STDOUT, check=False).returncode
    return status, time.monotonic() - began


def first_difference(a: str, b: str) -> int:
    """The offset of the first differing byte of two files (the shorter's length when one is a prefix of the other)."""
    with open(a, "rb") as fa, open(b, "rb") as fb:
        offset = 0
        while True:
            ba, bb = fa.read(1 << 20), fb.read(1 << 20)
            if ba != bb:
                return offset + next((i for i, (p, q) in enumerate(zip(ba, bb)) if p != q), min(len(ba), len(bb)))
            if not ba:
                return offset
            offset += len(ba)


def cmd_selfhost(argv: list[str]) -> int:
    backend = "native"
    if argv[:1] == ["--backend"] and len(argv) == 2 and argv[1] in ("native", "llvm"):
        backend = argv[1]
    elif argv:
        sys.exit(SELFHOST_USAGE)
    from xcli import next as xnext  # next imports this module: not at the top

    if not xnext.current_binary():
        print("x next selfhost: build/next/charmc could not be built (run `./x next build`)", file=sys.stderr)
        return 1
    return selfhost(STAGE0, SELFHOST_DIR, backend)


def cmd_selfbuild(argv: list[str]) -> int:
    """Stage 1 alone: this tree's charmc2 (build/next/charmc, made current first) builds charmc2, uncached, and
    passes only when the build exits 0, prints no diagnostic and writes its binary.  `--prepare` only makes
    build/next/charmc current and target/embedded-std this tree's std, so a later self-build running beside
    other builds of the package does not rewrite that directory under them."""
    if argv not in ([], ["--prepare"]):
        sys.exit(SELFBUILD_USAGE)
    from xcli import next as xnext  # next imports this module: not at the top

    if not xnext.current_binary():
        print("x next selfbuild: build/next/charmc could not be built (run `./x next build`)", file=sys.stderr)
        return 1
    stage0.embed_std(PACKAGE, os.path.join(ROOT, "std"))
    if argv:
        return 0
    os.makedirs(SELFHOST_DIR, exist_ok=True)
    if os.path.exists(SELFBUILD_OUT):
        os.remove(SELFBUILD_OUT)  # a binary left by an earlier run must not pass for this one's
    log = SELFBUILD_OUT + ".log"
    status, seconds = build_stage(STAGE0, SELFBUILD_OUT, "native", log)
    with open(log, encoding="utf-8", errors="replace") as f:
        text = f.read()
    sys.stdout.write(text)
    verdict = selfbuild_verdict(status, text, os.path.exists(SELFBUILD_OUT))
    print(f"x next selfbuild: {verdict or 'ok'} ({seconds:.0f} s; log {os.path.relpath(log, ROOT)})")
    return 1 if verdict else 0


def selfbuild_verdict(status: int, log_text: str, built: bool) -> str:
    """Why a self-build failed ("" when it passed)."""
    if status:
        return f"FAILED (exit {status})"
    diagnostics = len(DIAGNOSTIC_LINE.findall(log_text))
    if diagnostics:
        return f"FAILED ({diagnostics} diagnostic(s) on charmc2's own code)"
    if not built:
        return "FAILED (no binary written: link failure?)"
    return ""


def selfhost(first: str, directory: str, backend: str) -> int:
    """`first` builds this tree's charmc2 (stage 1), which builds itself (stage 2), which builds itself again
    (stage 3), into `directory`; 0 when stages 2 and 3 are byte-identical."""
    os.makedirs(directory, exist_ok=True)
    compiler, built = first, []
    for n in (1, 2, 3):
        out = os.path.join(directory, f"stage{n}-{backend}")
        status, seconds = build_stage(compiler, out, backend, out + ".log")
        if status != 0 or not os.path.exists(out):
            print(f"stage{n}: FAILED (exit {status}, {seconds:.0f} s); log {os.path.relpath(out, ROOT)}.log")
            return 1
        print(f"stage{n}: {os.path.getsize(out)} bytes, {seconds:.0f} s, sha256 {sha256(out)}")
        built.append(out)
        compiler = out
    stage2, stage3 = built[1], built[2]
    if sha256(stage2) == sha256(stage3):
        print(f"stage2 == stage3 ({backend}): identical")
        return 0
    print(f"stage2 != stage3 ({backend}): first difference at byte {first_difference(stage2, stage3)}")
    return 1
