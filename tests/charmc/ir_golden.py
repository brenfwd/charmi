"""The IR oracle: hashes of the typed tree (HIR, what sema makes) and of the lowered CIR (what lowering makes) for a
fixed set of programs, against a checked-in table, tests/charmc/goldens/ir.tsv (`PATH<TAB>HIR<TAB>CIR` per line).  A step
that must not change what charmc produces (a refactoring of sema, lower or resolve) leaves the table as it is; a step that
means to change it regenerates it in the same commit (`--update`) and says so in its message.

    ./x golden                      # whole set against the table (exit 1 and the inputs that differ, else 0)
    ./x golden --fast               # the fast subset (FAST below), a few seconds
    ./x golden -k PATTERN [-k ..]   # inputs whose path contains PATTERN (several: any of them)
    ./x golden --dump DIR [-k P]    # write PATH.hir and PATH.cir of the selected inputs into DIR, for `diff -r`
    ./x golden --update [-k P]      # rewrite the table (only the selected rows with -k/--fast)
    ./x golden --list               # the inputs

Inputs (`inputs()`): every program of tests/run and tests/test (single files and packages), the examples (the numbered
programs and each package), every std module with its tests (std/*.charmi), and charmc itself (charmc/src/main.charmi).
One input is one `charmc check --dump-hir --dump-cir=lowered` run, which makes the program with its tests (check
compiles the tests of its FILE) and prints the HIR, then a `;; cir` line, then the CIR.

The compiler is the one of the tree under test: `--charmc PATH`, `$CHARMC`, else tests/compiler.py's (the HEAD build of
the wasm route, else `./x dev`'s build/dev/charmc, with a warning when charmc/ or std/ is newer than it).  The dumps are
deterministic: nothing in them depends on the directory, the run, or the order of a hash map, and a dump that names
the checkout's path fails the run (`leak`)."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from tests import compiler  # noqa: E402
from tests.corpus_runner.cases import discover  # noqa: E402
from tests.corpus_runner.constants import MANIFEST_NAME, TESTS_DIR  # noqa: E402

TABLE = os.path.join(HERE, "goldens", "ir.tsv")
CIR_MARK = b";; cir\n"  # charmc/src/build/driver/irdump.charmi
TARGET = "x86_64-unknown-linux-llvm"  # the one target every row is made for (the dumps do not depend on the host)
DUMP_FLAGS = ["--dump-hir", "--dump-cir=lowered", "--target", TARGET]
TIMEOUT = 600
DIGEST = 16  # hex characters of a row's hash

# The fast subset: a language tour (the numbered examples), the std modules that carry the most generic and comptime
# code, and the corpus programs of the checks that touch sema most (comptime, generics, interfaces, closures, linear
# types, error sets, macros, patterns).  Chosen for coverage per second: each input is a whole compile with std.
FAST_PARTS = (
    "examples/0", "examples/1", "std/collections.charmi", "std/fmt.charmi", "std/json.charmi", "std/testing.charmi",
    "std/str.charmi", "tests/run/comptime", "tests/run/generic", "tests/run/interface", "tests/run/closure",
    "tests/run/linear", "tests/run/error_set", "tests/run/macro", "tests/run/pattern", "tests/run/match",
    "tests/run/dyn", "tests/run/saturating", "tests/test/",
)


# Inputs `check` cannot compile alone: they need a module a build step generates.
SKIP = (
    "tests/test/bindgen_tests.charmi", "tests/run/bindgen_clib.charmi", "tests/run/bindgen_regress.charmi",  # `clib` is generated
    "examples/notes/api/",  # a package without an entry module
    "tests/run/std_linear_dyn_box_ref_ok.charmi",  # does not compile on its own: `assert` is not in scope (N0001)
)


class Input:
    def __init__(self, name: str, cwd: str, args: list[str]) -> None:
        self.name = name  # the row's path, relative to the checkout
        self.cwd = cwd
        self.args = args  # FILE and the case's own flags


def inputs() -> list[Input]:
    out: list[Input] = []
    for tc in discover(TESTS_DIR):
        if tc.kind == "reject":
            continue
        rel = os.path.relpath(tc.root if tc.multi else tc.path, ROOT).replace(os.sep, "/")
        out.append(Input(rel + "/" if tc.multi else rel, tc.cwd, [*([os.path.relpath(tc.path, ROOT)] if not tc.multi else []), *tc.compiler_flags()]))
    ex = os.path.join(ROOT, "examples")
    for fn in sorted(os.listdir(ex)):
        if fn.endswith(".charmi"):
            out.append(Input("examples/" + fn, ROOT, ["examples/" + fn]))
    for dirpath, dirnames, filenames in os.walk(ex):
        dirnames.sort()
        if dirpath != ex and MANIFEST_NAME in filenames:
            out.append(Input(os.path.relpath(dirpath, ROOT).replace(os.sep, "/") + "/", dirpath, []))
            dirnames[:] = []
    std = os.path.join(ROOT, "std")
    for fn in sorted(os.listdir(std)):
        if fn.endswith(".charmi"):
            out.append(Input("std/" + fn, ROOT, ["std/" + fn]))
    out[:] = [i for i in out if i.name not in SKIP]
    out.append(Input("charmc/src/main.charmi", ROOT, ["charmc/src/main.charmi"]))
    out.sort(key=lambda i: i.name)
    return out


def select(all_inputs: list[Input], patterns: list[str], fast: bool) -> list[Input]:
    pats = patterns + (list(FAST_PARTS) if fast else [])
    if not pats:
        return all_inputs
    return [i for i in all_inputs if any(p in i.name for p in pats)]


def run_input(cc: list[str], i: Input) -> tuple[bytes, bytes, str]:
    """(HIR text, CIR text, problem): the dumps of one input; a problem is the failure in one line."""
    try:
        p = subprocess.run([*cc, "check", *DUMP_FLAGS, *i.args], cwd=i.cwd, capture_output=True, timeout=TIMEOUT,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return b"", b"", f"timeout after {TIMEOUT}s"
    hir, mark, cir = p.stdout.partition(CIR_MARK)
    if p.returncode != 0 or not mark:
        why = p.stderr.decode(errors="replace").strip().splitlines()
        return b"", b"", f"exit {p.returncode}, no CIR dump: " + (why[-1] if why else "(no stderr)")
    if ROOT.encode() in p.stdout:
        return b"", b"", f"leak: the dump names the checkout path {ROOT}"
    return hir, cir, ""


def digest(text: bytes) -> str:
    return hashlib.sha256(text).hexdigest()[:DIGEST]


def read_table() -> dict[str, tuple[str, str]]:
    rows: dict[str, tuple[str, str]] = {}
    if os.path.isfile(TABLE):
        with open(TABLE, encoding="utf-8") as f:
            for line in f.read().splitlines():
                path, hir, cir = line.split("\t")
                rows[path] = (hir, cir)
    return rows


def write_table(rows: dict[str, tuple[str, str]]) -> None:
    with open(TABLE, "w", encoding="utf-8") as f:
        for path in sorted(rows):
            f.write(f"{path}\t{rows[path][0]}\t{rows[path][1]}\n")


def warn_if_stale(binary: str) -> None:
    """A build/dev/charmc older than the sources would hash the previous tree."""
    if not os.path.isfile(binary) or os.environ.get("CHARMC"):
        return
    built = os.path.getmtime(binary)
    newest = 0.0
    for top in ("charmc", "std"):
        for dirpath, _, files in os.walk(os.path.join(ROOT, top)):
            for fn in files:
                if fn.endswith(".charmi"):
                    newest = max(newest, os.path.getmtime(os.path.join(dirpath, fn)))
    if newest > built and "wasm-bin" not in binary:
        print(f"warning: {binary} is older than the sources: run ./x dev first", file=sys.stderr)


def dump_files(directory: str, name: str, hir: bytes, cir: bytes) -> None:
    os.makedirs(directory, exist_ok=True)
    stem = os.path.join(directory, name.strip("/").replace("/", "__"))
    for ext, text in (("hir", hir), ("cir", cir)):
        with open(f"{stem}.{ext}", "wb") as f:
            f.write(text)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="./x golden", description="HIR and CIR hashes against tests/charmc/goldens/ir.tsv")
    ap.add_argument("-k", action="append", default=[], metavar="PATTERN", help="inputs whose path contains PATTERN")
    ap.add_argument("--fast", action="store_true", help="the fast subset")
    ap.add_argument("--update", action="store_true", help="rewrite the table (the selected rows)")
    ap.add_argument("--dump", metavar="DIR", help="write PATH.hir and PATH.cir of the selected inputs into DIR")
    ap.add_argument("--list", action="store_true", help="print the selected inputs")
    ap.add_argument("--charmc", help="the compiler (default: $CHARMC, else tests/compiler.py's)")
    ap.add_argument("-j", type=int, default=0, help="parallel compiles (default: CHARMI_CI_JOBS or 4, at most the cores)")
    args = ap.parse_args(argv)

    chosen = select(inputs(), args.k, args.fast)
    if args.list:
        print("\n".join(i.name for i in chosen))
        return 0
    if not chosen:
        print("no input matches", file=sys.stderr)
        return 2
    binary = args.charmc or compiler.charmc_binary()
    if not os.path.isfile(binary):
        print(f"no charmc at {binary}: run ./x dev (or set CHARMC)", file=sys.stderr)
        return 2
    warn_if_stale(binary)
    jobs = args.j or min(os.cpu_count() or 1, int(os.environ.get("CHARMI_CI_JOBS", "4")))

    got: dict[str, tuple[str, str]] = {}
    problems: dict[str, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {pool.submit(run_input, [binary], i): i for i in chosen}
        for fut in concurrent.futures.as_completed(futures):
            i = futures[fut]
            hir, cir, problem = fut.result()
            if problem:
                problems[i.name] = problem
                continue
            got[i.name] = (digest(hir), digest(cir))
            if args.dump:
                dump_files(args.dump, i.name, hir, cir)
    for name in sorted(problems):
        print(f"FAIL {name}: {problems[name]}")
    if problems:
        print(f"{len(problems)} of {len(chosen)} inputs did not compile to a dump; the table is untouched")
        return 2

    table = read_table()
    if args.update:
        whole = not (args.k or args.fast)
        rows = dict(got) if whole else {**table, **got}
        changed = sum(1 for k, v in rows.items() if table.get(k) != v) + sum(1 for k in table if k not in rows)
        write_table(rows)
        print(f"{TABLE}: {len(rows)} rows, {changed} changed")
        return 0

    bad = 0
    for name in sorted(got):
        want = table.get(name)
        if want is None:
            print(f"MISSING {name} (not in the table: ./x golden --update)")
            bad += 1
        elif want != got[name]:
            parts = [n for n, w, g in (("hir", want[0], got[name][0]), ("cir", want[1], got[name][1])) if w != g]
            print(f"DIFF {name}: {' and '.join(parts)} changed")
            bad += 1
    if not (args.k or args.fast):
        for name in sorted(set(table) - set(got)):
            print(f"STALE {name} (in the table, no longer an input: ./x golden --update)")
            bad += 1
    if bad:
        print(f"{bad} of {len(chosen)} inputs differ; see one with: ./x golden -k NAME --dump DIR  (then diff the two "
              "runs' directories)")
        return 1
    print(f"ok: {len(chosen)} inputs match {os.path.relpath(TABLE, ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
