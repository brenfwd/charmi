"""Where two bootstrap stages differ (phase 8z item 4; docs/bootstrap.md).

    python3 -I tools/bootstrap_diff.py STAGE_A STAGE_B

Each STAGE is a directory scripts/bootstrap.sh wrote (charmc, charmc.ll).
Compared in order: the pre-optimization IR (the first differing function,
with 20 lines of context), then the executables (size, the first differing
offset, the section holding it per `readelf -S -W` when readelf exists, the
presence of a build-id note, and strings naming /tmp/ or a build directory).
Exit status 0 when both are identical, 1 when they differ, 2 on bad usage.
Standard library only."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

DEFINE = re.compile(r"^define\b.*?@(\"[^\"]*\"|[\w.$-]+)")


def functions(text: str) -> list[tuple[str, list[str]]]:
    """The IR split into (name, lines) chunks: each `define` to its closing `}`,
    everything else under the name ""."""
    out: list[tuple[str, list[str]]] = []
    cur_name = ""
    cur: list[str] = []
    for line in text.split("\n"):
        m = DEFINE.match(line)
        if m is not None:
            if cur:
                out.append((cur_name, cur))
            cur_name = m.group(1)
            cur = [line]
            continue
        cur.append(line)
        if line == "}" and cur_name != "":
            out.append((cur_name, cur))
            cur_name = ""
            cur = []
    if cur:
        out.append((cur_name, cur))
    return out


def diff_ir(a: str, b: str) -> list[str]:
    """Lines describing the first differing IR chunk (empty when equal)."""
    if a == b:
        return []
    fa = functions(a)
    fb = functions(b)
    k = 0
    while k < len(fa) and k < len(fb) and fa[k] == fb[k]:
        k += 1
    if k >= len(fa) or k >= len(fb):
        return [f"IR: one file has {abs(len(fa) - len(fb))} more chunks after chunk {k}"]
    name_a, la = fa[k]
    name_b, lb = fb[k]
    j = 0
    while j < len(la) and j < len(lb) and la[j] == lb[j]:
        j += 1
    out = [f"IR: first difference in chunk {k}: {name_a or '(top level)'} vs {name_b or '(top level)'}, line {j + 1}"]
    lo = max(0, j - 10)
    out.append("--- a")
    out += ["  " + x for x in la[lo:j + 10]]
    out.append("--- b")
    out += ["  " + x for x in lb[lo:j + 10]]
    return out


def first_offset(a: bytes, b: bytes) -> int:
    n = min(len(a), len(b))
    for i in range(n):
        if a[i] != b[i]:
            return i
    return n


def section_of(path: str, offset: int) -> str:
    """The section whose file range holds `offset` (readelf), else ""."""
    if shutil.which("readelf") is None:
        return ""
    p = subprocess.run(["readelf", "-S", "-W", path], capture_output=True, text=True)
    for line in p.stdout.split("\n"):
        m = re.match(r"\s*\[\s*\d+\]\s+(\S+)\s+\S+\s+[0-9a-f]+\s+([0-9a-f]+)\s+([0-9a-f]+)", line)
        if m is None:
            continue
        off = int(m.group(2), 16)
        size = int(m.group(3), 16)
        if off <= offset < off + size:
            return m.group(1)
    return ""


def suspicious_strings(data: bytes, extra: list[str]) -> list[str]:
    hits: list[str] = []
    for needle in ["/tmp/"] + extra:
        if needle and needle.encode() in data:
            hits.append(needle)
    return hits


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: bootstrap_diff.py STAGE_A STAGE_B", file=sys.stderr)
        return 2
    a_dir, b_dir = argv
    report: list[str] = []
    ll_a = os.path.join(a_dir, "charmc.ll")
    ll_b = os.path.join(b_dir, "charmc.ll")
    if os.path.exists(ll_a) and os.path.exists(ll_b):
        with open(ll_a, encoding="utf-8", errors="replace") as f:
            ta = f.read()
        with open(ll_b, encoding="utf-8", errors="replace") as f:
            tb = f.read()
        report += diff_ir(ta, tb)
    exe_a = os.path.join(a_dir, "charmc")
    exe_b = os.path.join(b_dir, "charmc")
    if os.path.exists(exe_a) and os.path.exists(exe_b):
        with open(exe_a, "rb") as f:
            ba = f.read()
        with open(exe_b, "rb") as f:
            bb = f.read()
        if ba != bb:
            off = first_offset(ba, bb)
            sec = section_of(exe_a, off)
            report.append(f"executables: sizes {len(ba)} and {len(bb)}, first difference at offset {off}"
                          + (f" (section {sec})" if sec else ""))
            for name, data in (("a", ba), ("b", bb)):
                if b".note.gnu.build-id" in data:
                    report.append(f"executable {name}: has a .note.gnu.build-id section")
                hits = suspicious_strings(data, [os.path.abspath(a_dir), os.path.abspath(b_dir)])
                if hits:
                    report.append(f"executable {name}: contains the strings {hits}")
    if not report:
        print("bootstrap_diff: identical")
        return 0
    print("\n".join(report))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
