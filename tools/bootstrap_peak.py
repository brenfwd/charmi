#!/usr/bin/env python3
"""The wasm seed's stage-0 memory guard: the peak RSS of the bootstrap's stage 1 (the seed compiling HEAD's charmc,
tests/charmc/wasm_build.py) must stay under `limits["wasm stage-0 peak RSS (MB)"]` in tools/ratchet.json.  wasm32 has
4 GiB; the limit leaves headroom below it, so charmc/ and std/ growth is caught here, long before the seed cannot
compile them.  Measuring needs the build, so master-ci's bootstrap stage runs it on the bootstrap log (the report
line `stage1: ok, wall N s, peak RSS M MB` that bootstrap/verify.sh prints); a build served from the cache is small.

    bootstrap_peak.py LOG [--root DIR]      exit 1 when the stage-1 peak is over the limit
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIMIT_KEY = "wasm stage-0 peak RSS (MB)"
PEAK_LINE = re.compile(r"^stage1: ok, wall \d+ s, peak RSS (\d+) MB$", re.MULTILINE)


def limit(root: str = ROOT) -> int:
    with open(os.path.join(root, "tools", "ratchet.json"), encoding="utf-8") as f:
        return int(json.load(f)["limits"][LIMIT_KEY])


def peak(log_text: str) -> int | None:
    """The stage-1 peak RSS in MB the bootstrap report states, None when it states none."""
    found = PEAK_LINE.findall(log_text)
    return int(found[-1]) if found else None


def check(log_text: str, root: str = ROOT) -> str:
    """"" when the peak is within the limit (or the log states none), else the failure line."""
    mb, cap = peak(log_text), limit(root)
    if mb is None or mb <= cap:
        return ""
    return (f"bootstrap_peak: FAIL: the wasm seed's stage-0 peak RSS compiling charmc was {mb} MB, over the {cap} MB "
            f"limit ({LIMIT_KEY} in tools/ratchet.json; wasm32 has 4096 MB): shrink what charmc/ or std/ added")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("log")
    ap.add_argument("--root", default=ROOT)
    args = ap.parse_args(argv)
    with open(args.log, encoding="utf-8", errors="replace") as f:
        failure = check(f.read(), args.root)
    if failure:
        print(failure)
    return 1 if failure else 0


if __name__ == "__main__":
    sys.exit(main())
