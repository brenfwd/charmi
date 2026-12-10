"""The downstream canary: does a charmc still accept the apps that build with Charmi?  (alloc-sync-2 and bt5-neon,
2026-12-08: borrow-checker lanes passed their unit tests, landed, and gave Tuff 40 and then 50 false errors.)

    ./x canary [--app tuff|fridgie|all] [--compiler PATH] [--stdlib DIR] [--rebaseline] [--timeout S]
               [--test-files N] [--test-budget S] [--jobs J]
    canary.py bug SHA [--since SHA]      file the bug for a red canary of trunk commit SHA, naming the merges since

Each app's tree (its Charmi package) is snapshotted read-only from its source repository into the state directory
(`git archive` of the current tip; an app without a repository is copied), only when its tip changed.  The baseline of
an app is what the installed charmc (the last known good) reports on that snapshot: the error count and the error
keys.  A run checks a scratch copy of the snapshot with the compiler under test (an -O2 charmc; the dev build is far
too slow) in a capped scope under a timeout, and reports the errors whose key is not in the baseline: exit 1 when
there are any, or when the compiler dies without finishing.  An app's own new errors are not new ones: the baseline is
taken again, with the installed charmc, whenever the app's tip moved.

Test files (`*_tests.charmi`, and every .charmi under a `tests/` directory) are not reached from the main entry, and
only `charmc test` compiled them, so a false error there (B0101 in Tuff's portals_tests) went unseen.  `charmc check
FILE...` type- and borrow-checks the test blocks of the files it is given, so the canary also runs it over the test files
(the snapshot holds the whole package), in chunks of CHUNK files (by default the whole window: one process, one package
compile), each in its own scratch copy and capped scope.  Every heavy check (main and test chunks) goes through a
memory admission: at most J at a time (--jobs, default 1), none started while MemAvailable is below the largest peak
RSS measured (state/check-peak-kb; 4 GB until measured) plus 4 GB, at CPUWeight/IOWeight 20 in charmi.slice.  The
baselines are cached by (baseline compiler sha, snapshot tip).  A check costs about one package compile (minutes on Tuff), so a run checks a window of at most N files
(--test-files) that rotates by N on each run (the offset is kept in the state directory), starts no chunk after
--test-budget seconds, and reports the coverage (`tests: 40/81 files checked`).  Their baselines are per file, taken
lazily with the baseline compiler for the files a run checks, and dropped when the app's tip moves.

An error's key is (code, file, text of its source line): stable when the app's lines shift, unlike its line number.
Standard library only.
"""

from __future__ import annotations

import argparse
import collections
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import NamedTuple

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.path.dirname(COORD_DIR)
ROOT = os.path.dirname(TOOLS_DIR)
sys.path.insert(0, COORD_DIR)
sys.path.insert(0, TOOLS_DIR)

INSTALLED = os.path.expanduser("~/.local/bin/charmc")  # the last known good compiler: the baseline's
TIMEOUT = 1500  # seconds per `charmc check` (an -O2 charmc needs minutes on Tuff); timeout(1)'s 124 when exceeded
MAX_SHOWN = 10  # new errors printed
SCOPE = ["systemd-run", "--user", "--scope", "-q", "--slice=charmi.slice", "-p", "MemoryMax=8G", "-p", "MemorySwapMax=2G",
         "-p", "OOMPolicy=continue", "-p", "CPUWeight=20", "-p", "IOWeight=20", "--"]  # low weight: lanes' builds come first
TEST_FILES = 40  # test files checked per run (a rotating window)
TEST_BUDGET = 1800  # seconds after which no new chunk of test files is started
TEST_JOBS = 1  # heavy checks at once (each is a whole package compile, GBs): the admission limit
CHUNK = TEST_FILES  # test files per `charmc check`: one package compile for the whole window
DEFAULT_PEAK_KB = 4 * 1024 * 1024  # assumed peak RSS of a check until one is measured (observed 3.9 GB on Tuff)
MARGIN_KB = 4 * 1024 * 1024  # MemAvailable that must remain beyond the peak when a heavy check starts
ADMIT_POLL = 30  # seconds between MemAvailable looks while a check waits
ADMIT_POLLS = 240  # looks (2 h) before a check is given up as not run
# Every compiler checks with its caches off: the build, check, comptime and generator caches are keyed by the
# compiler, so the installed (baseline) compiler would replay its warm entries while a new one runs everything; a
# generator that runs out of memory then reads as the new compiler's error (the Tuff loot_table hold, 2026-12-09).
COLD = ["env", "CHARMI_NO_CACHE=1"]
# A generator child killed for memory (SIGKILL: rss-guard or the scope's MemoryMax): the host's, not the compiler's
# error.  Retried once (the admission runs it when memory allows), then reported as INFRA and not counted.
OOM_KILLED = re.compile(r"generator `[^`]*` failed \(exit status (9|137)\)")
INCOMPLETE = "(incomplete)"  # the key of the pseudo-error for a compiler that died or ran out of time


class App(NamedTuple):
    name: str
    source: str  # the app's repository (read only: git archive) or plain directory
    subdir: str  # its Charmi package inside it


APPS = (App("tuff", "~/source/tuff", "charmi"), App("fridgie", "~/projects/fridgie", ""))  # fridgie: the package is the repository root


class Err(NamedTuple):
    code: str
    file: str
    line: int
    text: str  # the source line, stripped
    message: str

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.code, self.file, self.text)

    def show(self) -> str:
        return f"{self.file}:{self.line}: {self.code} {self.message}"


def state_dir() -> str:
    return os.path.expanduser("~/.local/share/charmi-coord/canary")


def run_out(argv: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, check=False, **kw)


def run_measured(argv: list[str], cwd: str) -> tuple[subprocess.CompletedProcess, int]:
    """(result, peak RSS in KB of that process tree); the runner of a heavy check, tests replace it."""
    with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
        proc = subprocess.Popen(argv, cwd=cwd, stdout=out, stderr=err, text=True)
        _, status, usage = os.wait4(proc.pid, 0)  # not proc.wait(): the rusage is only given here
        proc.returncode = os.waitstatus_to_exitcode(status)
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(argv, proc.returncode, out.read(), err.read()), usage.ru_maxrss


def mem_available_kb() -> int:
    """MemAvailable of /proc/meminfo; tests replace it."""
    with open("/proc/meminfo", encoding="utf-8") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1])
    return 0


class Admission:
    """Memory admission of heavy checks: `limit` at a time, and none started while MemAvailable is below the measured
    peak (the largest seen, kept in a file) plus MARGIN_KB.  `avail`, `sleep` and `runner` are injectable."""

    def __init__(self, limit: int = TEST_JOBS, avail=None, sleep=None, runner=None):
        import threading
        self.slots = threading.BoundedSemaphore(max(1, limit))
        self.avail = avail or mem_available_kb
        self.sleep = sleep or time.sleep
        self.runner = runner or run_measured

    def set_limit(self, limit: int) -> None:
        import threading
        self.slots = threading.BoundedSemaphore(max(1, limit))

    @staticmethod
    def peak_kb(peak_path: str) -> int:
        text = read(peak_path).strip()
        return int(text) if text.isdigit() else 0

    def run(self, argv: list[str], cwd: str, peak_path: str) -> subprocess.CompletedProcess | None:
        """The finished process, or None when memory never allowed a start."""
        with self.slots:
            need = (self.peak_kb(peak_path) or DEFAULT_PEAK_KB) + MARGIN_KB
            for _ in range(ADMIT_POLLS):
                if self.avail() >= need:
                    break
                self.sleep(ADMIT_POLL)
            else:
                return None
            done, peak = self.runner(argv, cwd)
            if peak > self.peak_kb(peak_path):
                write(peak_path, str(peak))
            return done


ADMISSION = Admission()


def heavy(argv: list[str], cwd: str, snap: str) -> subprocess.CompletedProcess | None:
    """Run one heavy compiler process of the snapshot `snap` (<state>/<app>/<snap>) under the admission."""
    return ADMISSION.run(argv, cwd, os.path.join(state_of(snap), "check-peak-kb"))


@functools.lru_cache(maxsize=None)
def _sha_of(path: str, mtime: float, size: int) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def compiler_id(path: str) -> str:
    """sha256 of the compiler binary (hashed once per file version): half of the baseline's cache key."""
    st = os.stat(path)
    return _sha_of(os.path.realpath(path), st.st_mtime, st.st_size)


def state_of(snap: str) -> str:
    return os.path.dirname(os.path.dirname(snap))


def tip_id(app: App) -> str:
    """What identifies the app's package right now: the git tree id of the package, else a hash of its files."""
    src = os.path.expanduser(app.source)
    if os.path.exists(os.path.join(src, ".git")) or os.path.exists(os.path.join(src, ".jj")):
        done = run_out(["git", "-C", src, "rev-parse", f"HEAD:{app.subdir}"])
        if done.returncode == 0:
            return done.stdout.strip()
    import hashlib
    h = hashlib.sha256()
    top = os.path.join(src, app.subdir)
    for base, dirs, files in sorted(os.walk(top)):
        dirs[:] = sorted(d for d in dirs if d not in ("target", ".git"))
        for name in sorted(files):
            path = os.path.join(base, name)
            h.update(os.path.relpath(path, top).encode())
            with open(path, "rb") as f:
                h.update(f.read())
    return "files-" + h.hexdigest()[:40]


def has_package(tree: str) -> bool:
    return os.path.isfile(os.path.join(tree, "charmi.toml"))


def refresh_snapshot(app: App, state: str) -> tuple[str, str]:
    """(snapshot directory, tip id) of `app`: copied from its source when the tip moved since the last snapshot."""
    tip = tip_id(app)
    root = os.path.join(state, app.name)
    snap, stamp = os.path.join(root, "snap"), os.path.join(root, "snap.tip")
    if read(stamp) == tip and os.path.isdir(snap):
        return snap, tip
    os.makedirs(root, exist_ok=True)
    new = snap + ".new"
    shutil.rmtree(new, ignore_errors=True)
    os.makedirs(new)
    src = os.path.expanduser(app.source)
    if tip.startswith("files-"):
        shutil.copytree(os.path.join(src, app.subdir), new, dirs_exist_ok=True, ignore=shutil.ignore_patterns("target", ".git"))
    else:
        with subprocess.Popen(["git", "-C", src, "archive", f"HEAD:{app.subdir}"], stdout=subprocess.PIPE) as arc:
            subprocess.run(["tar", "-x", "-C", new], stdin=arc.stdout, check=True)
    shutil.rmtree(snap, ignore_errors=True)
    os.rename(new, snap)
    write(stamp, tip)
    return snap, tip


def read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def write(path: str, text: str) -> None:
    # A temporary name of this thread's own: the main check and the test pass write check-peak-kb at once.
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    os.replace(tmp, path)


def parse_errors(ndjson: str, tree: str) -> tuple[list[Err], bool]:
    """(the error diagnostics of `charmc check --json` output, whether its `finished` event arrived)."""
    errors, finished = [], False
    lines_of: dict[str, list[str]] = {}
    for raw in ndjson.splitlines():
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if ev.get("type") == "finished":
            finished = True
        elif ev.get("type") == "diagnostic" and ev.get("level") == "error":
            file, line = ev.get("file") or "", int(ev.get("line") or 0)
            if file not in lines_of:
                lines_of[file] = source_lines(os.path.join(tree, file))
            at = lines_of[file]
            text = at[line - 1].strip() if 0 < line <= len(at) else ""
            errors.append(Err(ev.get("code") or "", file, line, text, ev.get("message") or ""))
    return errors, finished


def source_lines(path: str) -> list[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except OSError:
        return []


def check(compiler: str, stdlib: str, snap: str, timeout: int) -> tuple[list[Err], bool]:
    """Errors of `charmc check` of a scratch copy of `snap` (it writes target/), in a capped scope under `timeout`;
    False when the compiler did not finish."""
    with tempfile.TemporaryDirectory(prefix="canary-", dir=os.path.dirname(os.path.dirname(snap))) as tmp:
        work = os.path.join(tmp, "pkg")
        shutil.copytree(snap, work)
        argv = ["timeout", str(timeout), compiler, "check", "--json"] + (["--stdlib", stdlib] if stdlib else [])
        return checked(argv, work, snap)


def oom_killed(errors: list[Err]) -> list[Err]:
    """The errors that are a generator killed for memory."""
    return [e for e in errors if e.code == "K0203" and OOM_KILLED.search(e.message)]


def checked(argv: list[str], work: str, snap: str) -> tuple[list[Err], bool]:
    """One heavy cold check of the scratch copy `work`, run again once when a generator in it was killed for memory."""
    for _ in range(2):
        done = heavy(SCOPE + COLD + argv, work, snap)
        errors, finished = parse_errors(done.stdout, work) if done else ([], False)
        if not oom_killed(errors):
            break
    return errors, finished


def is_test_file(rel: str) -> bool:
    parts = rel.split("/")
    return rel.endswith(".charmi") and (parts[-1].endswith("_tests.charmi") or "tests" in parts[:-1])


def test_files(snap: str) -> list[str]:
    """The package-relative paths of the snapshot's test files, sorted (not under target/ or vendor/)."""
    found = []
    for base, dirs, files in os.walk(snap):
        dirs[:] = [d for d in dirs if d not in ("target", "vendor", ".git")]
        found += [rel for rel in (os.path.relpath(os.path.join(base, f), snap).replace(os.sep, "/") for f in files) if is_test_file(rel)]
    return sorted(found)


def rotating_window(files: list[str], size: int, offset: int) -> tuple[list[str], int]:
    """(`size` files starting at `offset`, wrapping; the next offset): every file comes up within len/size runs."""
    if size <= 0 or size >= len(files):
        return files, 0
    offset %= len(files)
    return [files[(offset + i) % len(files)] for i in range(size)], (offset + size) % len(files)


def check_test_chunks(compiler: str, stdlib: str, snap: str, files: list[str], timeout: int, jobs: int, deadline: float) -> tuple[dict[str, list[Err]], set[str]]:
    """({file: its errors} for the files of the chunks that finished, the files not checked): chunks of CHUNK files run
    `jobs` at a time; a chunk not started before `deadline` (time.monotonic) or not finished is left out.  The first
    chunk always runs: a spent budget never means no test file was checked."""
    from concurrent.futures import ThreadPoolExecutor

    def one(chunk: list[str]) -> tuple[list[str], list[Err] | None]:
        if time.monotonic() > deadline and chunk is not first:
            return chunk, None
        with tempfile.TemporaryDirectory(prefix="canary-t-", dir=os.path.dirname(os.path.dirname(snap))) as tmp:
            work = os.path.join(tmp, "pkg")
            shutil.copytree(snap, work)
            argv = ["timeout", str(timeout), compiler, "check", "--json"] + (["--stdlib", stdlib] if stdlib else []) + chunk
            errors, finished = checked(argv, work, snap)
            return chunk, (errors if finished else None)

    chunks = [files[i:i + CHUNK] for i in range(0, len(files), CHUNK)]
    first = chunks[0] if chunks else []
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        results = list(pool.map(one, chunks))
    found: dict[str, list[Err]] = {}
    skipped: set[str] = set()
    for chunk, errors in results:
        if errors is None:
            skipped.update(chunk)
            continue
        found.update({f: [] for f in chunk})
        for e in errors:
            if e.file in found:
                found[e.file].append(e)
    return found, skipped


def test_baseline(root: str, tip: str, compiler: str, snap: str, files: list[str], timeout: int, jobs: int, deadline: float,
                  force: bool) -> dict[str, list[Err]]:
    """Baseline errors per test file, kept in tests-baseline.json for this tip; the files not in it yet are checked now."""
    path = os.path.join(root, "tests-baseline.json")
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    fresh = saved.get("tip") == tip and saved.get("compiler") == compiler_id(compiler)
    stored = saved.get("files", {}) if fresh and not force else {}
    todo = [f for f in files if f not in stored]
    if todo:
        got, _ = check_test_chunks(compiler, "", snap, todo, timeout, jobs, deadline)
        stored.update({f: [e._asdict() for e in errs] for f, errs in got.items()})
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"tip": tip, "compiler": compiler_id(compiler), "files": stored}, f, indent=1)
        os.replace(path + ".tmp", path)
    return {f: [Err(**e) for e in stored[f]] for f in files if f in stored}


def canary_tests(app: App, compiler: str, stdlib: str, snap: str, tip: str, state: str, timeout: int, rebaseline: bool, baseline_compiler: str,
                 size: int, budget: int, jobs: int) -> tuple[list[str], int, int]:
    """(report lines, new errors, files checked) of the test-file pass: the next window of the app's test files, against the baseline compiler."""
    files = test_files(snap)
    if not files or size == 0:
        return [], 0, 0
    root = os.path.join(state, app.name)
    offset_path = os.path.join(root, "tests.offset")
    window, nxt = rotating_window(files, size, int(read(offset_path) or 0))
    t0 = time.monotonic()
    # each phase (baseline compiler, compiler under test) has its own budget, counted from its start
    base = test_baseline(root, tip, baseline_compiler or INSTALLED, snap, window, timeout, jobs, t0 + budget, rebaseline)
    skipped = [f for f in window if f not in base]
    if os.path.realpath(compiler) == os.path.realpath(baseline_compiler or INSTALLED) and not stdlib:
        found = base
    else:
        found, more = check_test_chunks(compiler, stdlib, snap, [f for f in window if f in base], timeout, jobs, time.monotonic() + budget)
        skipped += sorted(more)
    fresh: list[Err] = []
    for f, errs in found.items():
        fresh += new_errors(errs, base[f])
    done = len(found)  # files whose chunk finished under both compilers
    write(offset_path, str(nxt))
    head = (f"canary {app.name} tests: {done}/{len(window)} of {len(files)} test files checked (next window at {nxt}), "
            f"{sum(len(v) for v in found.values())} errors, {len(fresh)} new, {time.monotonic() - t0:.0f} s")
    why = [f"canary {app.name} tests skipped: {len(set(skipped))} files, budget {budget} s spent or a chunk did not finish in {timeout} s"] if skipped else []
    return [head] + why + [f"  {e.show()}" for e in fresh[:MAX_SHOWN]] + ([f"  ... and {len(fresh) - MAX_SHOWN} more"] if len(fresh) > MAX_SHOWN else []), len(fresh), done


def load_baseline(root: str) -> dict:
    try:
        with open(os.path.join(root, "baseline.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def ensure_baseline(app: App, snap: str, tip: str, state: str, timeout: int, force: bool = False, baseline_compiler: str = "") -> dict:
    """The last known good charmc's (the installed one, or `baseline_compiler`) errors on `snap`, taken again when the tip moved."""
    root = os.path.join(state, app.name)
    base = load_baseline(root)
    compiler = baseline_compiler or INSTALLED
    if base.get("tip") == tip and base.get("compiler") == compiler_id(compiler) and not force:
        return base  # cached by (compiler sha, snapshot tip)
    errors, finished = check(compiler, "", snap, timeout)
    base = {"tip": tip, "compiler": compiler_id(compiler), "at": time.strftime("%FT%TZ", time.gmtime()), "finished": finished, "count": len(errors),
            "errors": [e._asdict() for e in errors]}
    with open(os.path.join(root, "baseline.json.tmp"), "w", encoding="utf-8") as f:
        json.dump(base, f, indent=1)
    os.replace(os.path.join(root, "baseline.json.tmp"), os.path.join(root, "baseline.json"))
    return base


def new_errors(found: list[Err], baseline: list[Err]) -> list[Err]:
    """The errors of `found` beyond the baseline, matched by key as a multiset (a second copy of a known error is new)."""
    known = collections.Counter(e.key for e in baseline)
    fresh = []
    for e in found:
        if known[e.key] > 0:
            known[e.key] -= 1
        else:
            fresh.append(e)
    return fresh


def canary_app(app: App, compiler: str, stdlib: str, state: str, timeout: int, rebaseline: bool,
               baseline_compiler: str = "", tests: tuple[int, int, int] = (0, 0, 1)) -> tuple[list[str], int]:
    """(report lines, count of new errors) for one app; `tests` = (window size, budget s, jobs) of its test-file pass."""
    t_start = time.monotonic()
    src = os.path.expanduser(app.source)
    if not os.path.isdir(os.path.join(src, app.subdir)):
        return [f"canary {app.name}: no source at {src}/{app.subdir} (skipped)"], 0
    snap, tip = refresh_snapshot(app, state)
    if not has_package(snap):
        return [f"canary {app.name}: no charmi.toml in its package (skipped)"], 0
    def tests_run() -> tuple[list[str], int, int]:
        return canary_tests(app, compiler, stdlib, snap, tip, state, timeout, rebaseline, baseline_compiler, *tests)

    # with jobs >= 2 (the caller has 8 G per job) the test pass runs beside the main check
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=1)
    tests_future = pool.submit(tests_run) if tests[2] >= 2 and tests[0] > 0 else None
    tests_result = tests_future.result if tests_future else tests_run
    base = ensure_baseline(app, snap, tip, state, timeout, rebaseline, baseline_compiler)
    known = [Err(**e) for e in base["errors"]]
    t0 = time.monotonic()
    if os.path.realpath(compiler) == os.path.realpath(baseline_compiler or INSTALLED) and not stdlib:
        found, finished = known, base.get("finished", True)  # the baseline is this compiler's own result
    else:
        found, finished = check(compiler, stdlib, snap, timeout)
    secs = time.monotonic() - t0
    infra = oom_killed(found)
    fresh = [e for e in new_errors(found, known) if e not in infra]
    if not finished and base.get("finished", True):
        fresh.append(Err(INCOMPLETE, "", 0, "", f"{compiler} did not finish `check` within {timeout} s (crash, timeout, or no memory to start it)"))
    head = f"canary {app.name}: {len(found)} errors (baseline {base['count']}, tip {tip[:9]}), {len(fresh)} new, {secs:.0f} s"
    lines = [head] + [f"  {e.show()}" for e in fresh[:MAX_SHOWN]] + ([f"  ... and {len(fresh) - MAX_SHOWN} more"] if len(fresh) > MAX_SHOWN else [])
    lines += [f"  INFRA (not counted, killed for memory twice): {e.show()}" for e in infra]
    t_lines, t_new, t_done = tests_result()
    pool.shutdown()
    verdict = "ok" if not fresh and not t_new else f"{len(fresh) + t_new} new"
    return lines + t_lines + [summary_line(app.name, time.monotonic() - t_start, t_done, verdict)], len(fresh) + t_new


def summary_line(app: str, secs: float, tests_done: int, verdict: str) -> str:
    """The one line the autopilot copies to its log: `CANARY tuff 4m12s main+6 tests ok`."""
    return f"CANARY {app} {int(secs) // 60}m{int(secs) % 60:02d}s main+{tests_done} tests {verdict}"


def run(apps: tuple[App, ...], compiler: str, stdlib: str, state: str, timeout: int, rebaseline: bool = False,
        baseline_compiler: str = "", tests: tuple[int, int, int] = (0, 0, 1)) -> int:
    """Print each app's report; 1 when any has a new error."""
    os.makedirs(state, exist_ok=True)
    ADMISSION.set_limit(tests[2])
    total = 0
    for app in apps:
        lines, n = canary_app(app, compiler, stdlib, state, timeout, rebaseline, baseline_compiler, tests)
        print("\n".join(lines))
        total += n
    return 1 if total else 0


def touches_canary_paths(paths: list[str]) -> bool:
    """Whether a diff can change what charmc accepts of a downstream app: the checkers, sema and std."""
    return any(p.startswith(("charmc/src/checkers/", "charmc/src/sema/", "std/")) for p in paths)


def new_error_counts(report: str) -> list[tuple[str, int]]:
    """(app, new errors) of each app in `report`, the output of `run` (`canary APP: ..., N new, S s`), those with some."""
    found = [(m.group(1), int(m.group(2))) for m in re.finditer(r"^canary (\w+)(?: tests)?: .*, (\d+) new, \d+ s$", report, re.M)]
    return [(app, n) for app, n in found if n]


def file_bug(sha: str, since: str, log: str, repo: str = ROOT, held: bool = False) -> None:
    """Tell the bug queue the canary of trunk commit `sha` is red (`held`: its install was held), naming the merges
    since `since` (the culprits), read in `repo`."""
    import queue_runner as qr
    span = f"{since}..{sha}" if since else f"{sha}~8..{sha}"
    merges = run_out(["git", "-C", repo, "log", "--first-parent", "--format=%h %s", span]).stdout.strip().splitlines()
    qr.append_bug({"id": f"canary-{'held' if held else 'red'}-{sha[:9]}", "area": "downstream canary: new errors on Tuff/fridgie",
                   "severity": "blocks-landing", "lane": "downstream-canary",
                   "detail": f"charmc at {sha[:9]} reports errors on a downstream app that the installed charmc does not (log {log}). "
                             f"Culprit is one of the first-parent commits since {since[:9] or 'the last canary-green'}: "
                             + "; ".join(merges[:12])})


def with_toolchain_path() -> None:
    """Fridgie's `@embed_dir` build step runs bun; the autopilot's service PATH lacks ~/.bun/bin (gate.sh adds it)."""
    bun = os.path.expanduser("~/.bun/bin")
    if bun not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = bun + os.pathsep + os.environ.get("PATH", "")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("check", help="the default")
    for p in (ap, r):
        p.add_argument("--compiler", default=INSTALLED, help="the charmc under test (an -O2 build; default: the installed one)")
        p.add_argument("--stdlib", default="", help="its std directory (default: the compiler's own)")
        p.add_argument("--app", default="all", choices=[a.name for a in APPS] + ["all"])
        p.add_argument("--timeout", type=int, default=TIMEOUT)
        p.add_argument("--baseline-compiler", default="", help="the last known good charmc that takes the baselines (default: the installed one)")
        p.add_argument("--test-files", type=int, default=TEST_FILES, help="test files checked per run, a rotating window (0: none)")
        p.add_argument("--test-budget", type=int, default=TEST_BUDGET, help="seconds after which no new chunk of test files starts")
        p.add_argument("--jobs", type=int, default=TEST_JOBS, help="heavy checks at once (memory admission limit)")
        p.add_argument("--rebaseline", action="store_true", help="take the baselines again with the installed charmc")
    b = sub.add_parser("bug")
    b.add_argument("sha")
    b.add_argument("--since", default="")
    b.add_argument("--log", default="")
    a = ap.parse_args(argv)
    with_toolchain_path()
    if a.cmd == "bug":
        file_bug(a.sha, a.since, a.log)
        return 0
    if not os.access(a.compiler, os.X_OK):
        print(f"canary: {a.compiler} is not an executable compiler", file=sys.stderr)
        return 2
    apps = tuple(x for x in APPS if a.app in ("all", x.name))
    return run(apps, os.path.abspath(a.compiler), a.stdlib, state_dir(), a.timeout, a.rebaseline,
               os.path.abspath(a.baseline_compiler) if a.baseline_compiler else "", (a.test_files, a.test_budget, a.jobs))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
