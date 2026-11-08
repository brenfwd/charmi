"""Checks the port bookkeeping (phase 8b item 5, decisions D-486):

* tests/charmc/port_map.txt lists every def of charmi0 once (what
  port_map.py finds), no name that is gone, and only known slices;
* each row of a done slice (one charmc/PORTED.md names) has exactly one
  ``// port: QUALNAME`` line in charmc/, and every ``// port:`` line names a
  row of a done slice (a partial port is ``// port-partial:``);
* no ``not_ported("QUALNAME")`` (I002) in charmc/ names a row of a done slice;
* every PORTED.md row names a charmi0 module whose file still has the
  recorded git blob (``git hash-object``), a known slice and existing
  charmc files;
* charmc/src/usage.charmi is charmi0's usage text (gen_usage.py).

    uv run python tests/charmc/check_port.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gen_usage  # noqa: E402
import harness  # noqa: E402
import port_map  # noqa: E402

ROOT = harness.ROOT
CHARMC = os.path.join(ROOT, "charmc")
PORT_RE = re.compile(r"^\s*// port: ([A-Za-z0-9_.]+)\s*$")
NOT_PORTED_RE = re.compile(r"not_ported\(\s*[a-z_]+\s*,\s*\"([A-Za-z0-9_.]+)\"")


def charmc_sources(top: str = CHARMC) -> list[str]:
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames.sort()
        for fn in sorted(filenames):
            if fn.endswith(".charmi"):
                out.append(os.path.join(dirpath, fn))
    return out


def port_lines(files: list[str]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """``// port:`` names and ``not_ported`` names -> where."""
    ports: dict[str, list[str]] = {}
    stubs: dict[str, list[str]] = {}
    for path in files:
        with open(path, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                where = f"{os.path.relpath(path, ROOT)}:{n}"
                m = PORT_RE.match(line)
                if m is not None:
                    ports.setdefault(m.group(1), []).append(where)
                for m2 in NOT_PORTED_RE.finditer(line):
                    stubs.setdefault(m2.group(1), []).append(where)
    return ports, stubs


def ported_rows(path: str = harness.PORTED_FILE) -> list[list[str]]:
    """PORTED.md's table rows: [module, slice, commit, blob, files]."""
    out: list[list[str]] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                if len(cells) == 5 and re.fullmatch(r"8[a-z]+|tool", cells[1]) is not None:
                    out.append(cells)
    except OSError:
        pass
    return out


def git_blob(path: str) -> str:
    try:
        p = subprocess.run(["git", "hash-object", path], cwd=ROOT, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def check(rows: dict[str, list[str]], defs: list[str], done: set[str], ports: dict[str, list[str]],
          stubs: dict[str, list[str]], ported: list[list[str]], blob_of=git_blob) -> list[str]:
    """Every problem found (empty when the bookkeeping is consistent)."""
    problems: list[str] = []
    seen = set(defs)
    for q in defs:
        if q not in rows:
            problems.append(f"port_map.txt: no row for {q} (run tests/charmc/port_map.py)")
    for q, r in rows.items():
        if q not in seen:
            problems.append(f"port_map.txt: {q} is not a def of charmi0 any more (run tests/charmc/port_map.py)")
        if r[0] not in port_map.SLICES:
            problems.append(f"port_map.txt: {q} has the unknown slice {r[0]}")
    for q, r in rows.items():
        if r[0] not in done:
            continue
        n = len(ports.get(q, []))
        if n == 0:
            problems.append(f"{q} ({r[0]}, done) has no `// port: {q}` in charmc/")
        elif n > 1:
            problems.append(f"{q} has {n} `// port:` lines: {', '.join(ports[q])}")
    for q, where in ports.items():
        r = rows.get(q)
        if r is None:
            problems.append(f"{where[0]}: `// port: {q}` names no row of port_map.txt")
        elif r[0] not in done:
            problems.append(f"{where[0]}: `// port: {q}` but its slice {r[0]} is not done (`// port-partial:`?)")
    for q, where in stubs.items():
        r = rows.get(q)
        if r is not None and r[0] in done:
            problems.append(f"{where[0]}: not_ported(\"{q}\") names a row of the done slice {r[0]}")
    for cells in ported:
        module, slice_, _commit, blob, files = cells
        path = os.path.join("charmi0", module + ".py")
        if slice_ not in port_map.SLICES:
            problems.append(f"PORTED.md: {module} has the unknown slice {slice_}")
        if not os.path.isfile(os.path.join(ROOT, path)):
            problems.append(f"PORTED.md: {path} does not exist")
            continue
        now = blob_of(path)
        if now != blob:
            problems.append(f"PORTED.md: {path} changed since it was ported (blob {blob[:12]} -> {now[:12]}): "
                            "port the change to charmc and update the row in the same commit")
        for f in files.split(","):
            f = f.strip()
            if f != "" and not os.path.isfile(os.path.join(ROOT, f)):
                problems.append(f"PORTED.md: {module}'s charmc file {f} does not exist")
    return problems


def main(argv: list[str]) -> int:
    rows = port_map.read_map()
    defs = [d.qual for d in port_map.all_defs()]
    done = harness.done_slices()
    # The tooling lane's slice (not a compiler stage: harness.done_slices leaves it out).
    if any(cells[1] == "tool" for cells in ported_rows()):
        done.add("tool")
    ports, stubs = port_lines(charmc_sources())
    problems = check(rows, defs, done, ports, stubs, ported_rows())
    if gen_usage.main(["--check"]) != 0:
        problems.append("charmc/src/usage.charmi is stale (tests/charmc/gen_usage.py)")
    for p in problems:
        print("check_port: " + p)
    n_done = sum(1 for r in rows.values() if r[0] in done)
    print(f"check_port: {len(rows)} rows, {n_done} in done slices ({', '.join(sorted(done))}), "
          f"{len(problems)} problems")
    return 1 if len(problems) > 0 else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
