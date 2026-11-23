#!/usr/bin/env python3
"""Rewrite pinned std lines in test expectations to std function anchors (D-1482).

`// expect-error: C0005 at line 484 in <std>/mem.charmi` becomes `// expect-error: C0005 at fn Box.new in
<std>/mem.charmi` (also expect-warning and expect-message), for every test below tests/ and examples/.
The harness rejects a pinned std line inside a function (TEST BUG), so run this after merging a branch
that adds such tests:

    uv run python tests/anchor_std_expectations.py [--base REV] [--check]

``--base REV`` reads the std the pinned lines were written against from git revision REV (the merge base
of the branch that added them), so a std that moved since still maps each line to the right function;
default: the working tree's std.  ``--check`` changes nothing and exits 1 if a file would change.
Two pinned lines of one test that land in the same function collapse into one expectation; the script
prints them and leaves an empty `//` line in place of the second, so the test's own line numbers stay;
the anchor no longer tells the two apart (use that line for an `expect-message` if it matters).
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import run_tests  # noqa: E402

PINNED_RE = re.compile(r"^(\s*//\s*expect-(?:error|warning|message)\s*:\s*[A-Z][0-9]{3}\s+)at\s+line\s+([0-9]+)"
                       r"(\s+in\s+(<std>/[^\s:]+))")


def std_files(base: str | None) -> dict[str, run_tests.StdFile | None]:
    cache: dict[str, run_tests.StdFile | None] = {}

    def get(f: str) -> run_tests.StdFile | None:
        if f not in cache:
            rel = "std/" + f[len(run_tests.STD_PREFIX):]
            if base is None:
                cache[f] = run_tests.std_file(f)
            else:
                proc = subprocess.run(["git", "show", f"{base}:{rel}"], cwd=ROOT, capture_output=True, text=True)
                cache[f] = run_tests.StdFile(proc.stdout) if proc.returncode == 0 else None
        return cache[f]
    return get  # type: ignore[return-value]


def convert(text: str, get, rel: str) -> str:
    out: list[str] = []
    seen: set[str] = set()
    for line in text.split("\n"):
        m = PINNED_RE.match(line)
        if m is not None:
            sf = get(m.group(4))
            n = int(m.group(2))
            if sf is not None and 1 <= n <= len(sf.lines) and sf.chains[n - 1] != "":
                line = m.group(1) + "at fn " + sf.chains[n - 1] + m.group(3) + line[m.end():]
                if line in seen:  # an empty comment keeps the line numbers of the test's own expectations
                    print(f"{rel}: collapsed into one: {line.strip()}")
                    line = line[:len(line) - len(line.lstrip())] + "//"
        if PINNED_RE.match(line) is None and "at fn " in line:
            seen.add(line)
        out.append(line)
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", help="git revision whose std the pinned lines refer to (default: the working tree)")
    ap.add_argument("--check", action="store_true", help="change nothing; exit 1 if a file would change")
    args = ap.parse_args()
    get = std_files(args.base)
    files = subprocess.run(["git", "grep", "-l", "-E", r"at line [0-9]+ in <std>/", "--", "tests", "examples"],
                           cwd=ROOT, capture_output=True, text=True).stdout.split()
    changed = 0
    for rel in files:
        if not rel.endswith(".charmi"):
            continue
        path = os.path.join(ROOT, rel)
        text = run_tests.read_source(path)
        new = convert(text, get, rel)
        if new != text:
            changed += 1
            print(("would update " if args.check else "updated ") + rel)
            if not args.check:
                with open(path, "w", encoding="utf-8", newline="") as f:
                    f.write(new)
    print(f"{changed} file(s) {'to update' if args.check else 'updated'}")
    return 1 if args.check and changed > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
