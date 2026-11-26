"""Case statuses and the expected-status file (tests/sql/expected.tsv: `<case id>\\t<status>` per line)."""

from __future__ import annotations

import os
from dataclasses import dataclass

PASS = "pass"  # accepted by the checker, rows equal SQLite's
REJECTED = "rejected"  # SQLite rejects the text and so does the checker (right answer)
UNSUPPORTED = "unsupported"  # SQLite accepts it, the checker refuses it: a gap, expected until fixed
FAIL = "fail"  # wrong rows, a runtime error, or invalid SQL accepted: a bug
RANK = {FAIL: 0, UNSUPPORTED: 1, PASS: 2, REJECTED: 2}


@dataclass
class Result:
    id: str
    status: str
    detail: str = ""


def read_expected(path: str) -> dict[str, str]:
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return dict(line.rstrip("\n").split("\t") for line in f if line.strip())


def write_expected(path: str, results: list[Result]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(f"{r.id}\t{r.status}\n" for r in sorted(results, key=lambda r: r.id))


@dataclass
class Diff:
    regressions: list[str]  # case, expected -> got
    improvements: list[str]
    unlisted: list[str]  # run, absent from the expected file
    missing: list[str]  # in the expected file, not run

    @property
    def failed(self) -> bool:
        return bool(self.regressions or self.unlisted or self.missing)


def compare(expected: dict[str, str], results: list[Result]) -> Diff:
    """CI fails on a regression (a lower rank), a case the file does not list, or a listed case that did not run."""
    diff = Diff([], [], [], [])
    got = {r.id: r.status for r in results}
    for cid, status in sorted(got.items()):
        want = expected.get(cid)
        if want is None:
            diff.unlisted.append(f"{cid}: {status}")
        elif RANK[status] < RANK[want]:
            diff.regressions.append(f"{cid}: {want} -> {status}")
        elif RANK[status] > RANK[want]:
            diff.improvements.append(f"{cid}: {want} -> {status}")
    diff.missing = [c for c in sorted(expected) if c not in got]
    return diff
