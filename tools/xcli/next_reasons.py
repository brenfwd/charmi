"""Why a corpus case did not pass: one reason per case, kept in build/next/corpus.jsonl, and the histogram of them.

The runner (tests/run_tests.py) prints each failing case with indented detail; `reason` reads the first telling line
of it (an internal error, a not-implemented stub, an expectation the compiler missed, the first diagnostic, an output
diff, a timeout or crash).  `./x next corpus --reasons` groups the last run's reasons by `group`."""

from __future__ import annotations

import json
import re

TEXT_LIMIT = 300  # characters of the message kept per case
INDENT = "    "
SAMPLE_CASES = 4  # case names shown after each histogram row

ICE_LINE = re.compile(r"internal (?:compiler )?error[^:\n]*: (.+)")
STUB_LINE = re.compile(r"charmc: not implemented: (.+)")
MISSING_LINE = re.compile(r"^missing:\s+(\w+) at line", re.MULTILINE)
UNEXPECTED_LINE = re.compile(r"^unexpected:\s+(\w+) at line", re.MULTILINE)
EXPECT_MESSAGE = re.compile(r"^expect-message (\w+) at line", re.MULTILINE)
DIAGNOSTIC_LINE = re.compile(r"error\[(\w+)\]: (.+)")
TIMEOUT_LINE = re.compile(r"^(compiler|program|`charmc test`) timed out", re.MULTILINE)
CRASH_LINE = re.compile(r"^compiler crashed.*$", re.MULTILINE)
EXIT_LINE = re.compile(r"^expected exit status .*$", re.MULTILINE)
REPORTED_NONE = re.compile(r"^reported:\s+\(none\)", re.MULTILINE)
OUTPUT_DIFF = re.compile(r"^std(?:out|err) differs:.*", re.MULTILINE | re.DOTALL)


class Reason:
    """`group` is the histogram key; `text` the one message that shows it for this case."""

    def __init__(self, group: str, text: str):
        self.group, self.text = group, text[:TEXT_LIMIT]


def dedent(detail: str) -> str:
    return "\n".join(line.removeprefix(INDENT) for line in detail.splitlines())


def first_line(text: str) -> str:
    return text.strip().splitlines()[0] if text.strip() else ""


def reason(detail: str) -> Reason:
    """The reason for a case that did not pass, from the runner's detail lines of it."""
    text = dedent(detail)
    if m := ICE_LINE.search(text):
        return Reason("ICE: " + m.group(1).strip(), m.group(0))
    if m := STUB_LINE.search(text):
        return Reason("stub: " + m.group(1).strip(), m.group(0))
    if m := TIMEOUT_LINE.search(text):
        return Reason("timeout: " + m.group(1), m.group(0))
    if m := CRASH_LINE.search(text):
        return Reason("crash", m.group(0))
    if m := MISSING_LINE.search(text):
        nothing = " (nothing reported)" if REPORTED_NONE.search(text) else ""
        return Reason("missing " + m.group(1) + nothing, first_line(text[m.start():]))
    if m := UNEXPECTED_LINE.search(text):
        return Reason("unexpected " + m.group(1), first_line(text[m.start():]))
    if m := EXPECT_MESSAGE.search(text):
        return Reason("message differs " + m.group(1), first_line(text[m.start():]))
    if m := DIAGNOSTIC_LINE.search(text):
        return Reason("diagnostic " + m.group(1), m.group(0))
    if m := OUTPUT_DIFF.search(text):
        return Reason("output differs", m.group(0))
    if m := EXIT_LINE.search(text):
        return Reason("exit status differs", m.group(0))
    return Reason("other", first_line(text))


def record(case: str, verdict: str, detail: str) -> dict[str, str]:
    r = reason(detail)
    return {"case": case, "verdict": verdict, "group": r.group, "text": r.text}


def write_records(path: str, records: list[dict[str, str]]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for rec in sorted(records, key=lambda r: r["case"]):
            f.write(json.dumps(rec, sort_keys=True) + "\n")


def read_records(path: str) -> list[dict[str, str]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def histogram(records: list[dict[str, str]], top: int) -> list[str]:
    """Rows `COUNT  GROUP  [cases]` of the `top` biggest groups, then one row for the rest."""
    groups: dict[str, list[dict[str, str]]] = {}
    for rec in records:
        groups.setdefault(rec["group"], []).append(rec)
    ranked = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    lines = []
    for group, recs in ranked[:top]:
        sample = ", ".join(r["case"] for r in recs[:SAMPLE_CASES]) + (", ..." if len(recs) > SAMPLE_CASES else "")
        lines.append(f"{len(recs):5}  {group}  [{sample}]")
    if len(ranked) > top:
        lines.append(f"{sum(len(recs) for _, recs in ranked[top:]):5}  ({len(ranked) - top} more groups)")
    return lines
