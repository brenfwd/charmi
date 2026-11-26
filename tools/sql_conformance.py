#!/usr/bin/env python3
"""SQL conformance of std.db.orm: run tests/sql/*/*.test through the checker and Python's sqlite3, compare with
tests/sql/expected.tsv.

    ./x run -- uv run python tools/sql_conformance.py run [--update] [--jobs N] [FILE...]
    uv run python tools/sql_conformance.py docs [--check]     # the coverage table of docs/std/30-typed-sql.md

CI fails on a regression (a case's status got worse), an unlisted case, or a listed case that did not run; an
improvement is printed and `--update` records it.  Statuses: pass, rejected (invalid and refused), unsupported
(a gap the checker has), fail (a bug)."""

from __future__ import annotations

import argparse
import glob
import os
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)

from sqlconf import coverage, runner, status  # noqa: E402
from sqlconf.cases import parse_test  # noqa: E402

CORPUS = os.path.join(ROOT, "tests", "sql")
EXPECTED = os.path.join(CORPUS, "expected.tsv")
DOC = os.path.join(ROOT, "docs", "std", "30-typed-sql.md")


def corpus_files() -> list[str]:
    return sorted(glob.glob(os.path.join(CORPUS, "*", "*.test")))


def rel(path: str) -> str:
    return os.path.relpath(path, CORPUS).replace(os.sep, "/")


def run_corpus(files: list[str], jobs: int) -> list[status.Result]:
    from tests import compiler  # noqa: E402  (needs ROOT on sys.path)
    import cdep_build  # noqa: E402
    cdep_build.host_lib_dir("sqlite")
    charmc = compiler.command()

    def one(path: str) -> list[status.Result]:
        with open(path, encoding="utf-8") as f:
            return runner.run_file(f.read(), rel(path), charmc)

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return [r for part in pool.map(one, files) for r in part]


def all_cases() -> dict[str, str]:
    out = {}
    for path in corpus_files():
        with open(path, encoding="utf-8") as f:
            out.update({c.id: c.sql for c in parse_test(f.read(), rel(path))})
    return out


def coverage_table() -> str:
    return coverage.table(all_cases(), status.read_expected(EXPECTED))


def cmd_run(args) -> int:
    files = [os.path.abspath(f) for f in args.files] or corpus_files()
    results = run_corpus(files, args.jobs)
    tally: dict[str, int] = {}
    for r in results:
        tally[r.status] = tally.get(r.status, 0) + 1
        if r.status == status.FAIL or args.verbose and r.status == status.UNSUPPORTED:
            print(f"{r.status.upper()} {r.id}: {r.detail}")
    print("sql-conformance: " + ", ".join(f"{n} {s}" for s, n in sorted(tally.items())))
    if args.update:
        status.write_expected(EXPECTED, results)
        print(f"sql-conformance: wrote {os.path.relpath(EXPECTED, ROOT)}")
        return 0
    expected = status.read_expected(EXPECTED)
    if args.files:  # a partial run compares the files it ran
        ran = {rel(f) for f in files}
        expected = {k: v for k, v in expected.items() if k.rsplit(":", 1)[0] in ran}
    diff = status.compare(expected, results)
    for line in diff.improvements:
        print(f"improved {line}  (run with --update)")
    for label, lines in (("REGRESSION", diff.regressions), ("UNLISTED", diff.unlisted), ("MISSING", diff.missing)):
        for line in lines:
            print(f"{label} {line}")
    return 1 if diff.failed else 0


def cmd_docs(args) -> int:
    with open(DOC, encoding="utf-8") as f:
        old = f.read()
    new = coverage.splice(old, coverage_table())
    if args.check:
        if new != old:
            print("docs/std/30-typed-sql.md: the coverage table is stale: run `uv run python tools/sql_conformance.py docs`")
        return int(new != old)
    with open(DOC, "w", encoding="utf-8") as f:
        f.write(new)
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("files", nargs="*")
    r.add_argument("--update", action="store_true")
    r.add_argument("-v", "--verbose", action="store_true", help="also list the unsupported cases and why")
    r.add_argument("--jobs", type=int, default=3)
    d = sub.add_parser("docs")
    d.add_argument("--check", action="store_true")
    args = p.parse_args(argv)
    return cmd_run(args) if args.cmd == "run" else cmd_docs(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
