#!/usr/bin/env python3
"""One-command Phase A -> Wasm seed step (`./x seed-step`, D-1953, D-2486).

Automates the bootstrap seed refresh workflow on top of a clean Phase A commit:
1. Verifies the working tree is clean and `charmc/` + `std/` pass the outgoing seed's `$STAGE1 check`.
2. Builds `HEAD`'s compiler via `tests/charmc/wasm_build.py`.
3. Runs `tools/wasm_seed.py --compiler <head-charmc>` (recording both `commit <sha>` and `tree <hash>`).
4. Warms and verifies the new seed's Stage 1 binary via `sh bootstrap/wasm_bootstrap.sh --stop-after 1`.
5. Commits `bootstrap/charmc.wasm.gz` and `bootstrap/charmc.wasm.txt` on top of Phase A (unless `--no-commit`).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.path.dirname(os.path.dirname(COORD_DIR))


def _run(cmd: list[str], cwd: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default="", help="repository root (default: git toplevel)")
    ap.add_argument("-m", "--message", default="", help="custom commit message for the seed refresh commit")
    ap.add_argument("--no-commit", action="store_true", help="leave bootstrap/charmc.wasm.{gz,txt} uncommitted")
    ap.add_argument("--skip-warm", action="store_true", help="skip warming wasm-stage1 after refreshing the seed")
    args = ap.parse_args(argv)

    root = args.root
    if not root:
        p = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        root = p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else DEFAULT_ROOT

    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=root, capture_output=True, text=True, check=True,
    ).stdout.strip()
    if dirty:
        print("seed-step: working tree has uncommitted tracked changes; commit Phase A first:", file=sys.stderr)
        print(dirty, file=sys.stderr)
        return 2

    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True,
    ).stdout.strip()
    short_sha = head_sha[:8]

    # 1. Preflight check on Phase A before building seed
    pf = _run([sys.executable, "-I", os.path.join(root, "tools", "preflight.py")], cwd=root)
    if pf.returncode != 0:
        print("seed-step: Phase A preflight failed (fix before refreshing the wasm seed)", file=sys.stderr)
        return 1

    # 2. Build HEAD compiler via wasm_build.py
    slot = os.path.join(COORD_DIR, "charmc-slot")
    wb_cmd = [slot, "uv", "run", "python", "tests/charmc/wasm_build.py"] if os.access(slot, os.X_OK) else ["uv", "run", "python", "tests/charmc/wasm_build.py"]
    if _run(wb_cmd, cwd=root).returncode != 0:
        print("seed-step: failed to build Phase A compiler via wasm_build.py", file=sys.stderr)
        return 1

    compiler_bin = subprocess.run(
        [sys.executable, "-I", os.path.join(root, "tests", "compiler.py")],
        cwd=root, capture_output=True, text=True, check=True,
    ).stdout.strip()

    # 3. Refresh bootstrap/charmc.wasm.{gz,txt}
    ws_cmd = ["uv", "run", "python", "tools/wasm_seed.py", "--compiler", compiler_bin]
    if _run(ws_cmd, cwd=root).returncode != 0:
        print("seed-step: tools/wasm_seed.py failed", file=sys.stderr)
        return 1

    # 4. Warm and verify the new seed's host-wide stage 1 cache
    if not args.skip_warm:
        warm_cmd = [slot, "sh", "bootstrap/wasm_bootstrap.sh", "--stop-after", "1"] if os.access(slot, os.X_OK) else ["sh", "bootstrap/wasm_bootstrap.sh", "--stop-after", "1"]
        if _run(warm_cmd, cwd=root).returncode != 0:
            print("seed-step: new wasm seed failed Stage 1 bootstrap verification", file=sys.stderr)
            return 1

    # 5. Commit on top of Phase A
    if args.no_commit:
        print(f"seed-step: refreshed bootstrap/charmc.wasm.{{gz,txt}} on {short_sha} (--no-commit)")
        return 0

    subprocess.run(["git", "add", "--", "bootstrap/charmc.wasm.gz", "bootstrap/charmc.wasm.txt"], cwd=root, check=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=root).returncode == 0:
        print(f"seed-step: bootstrap/charmc.wasm.{{gz,txt}} already up to date on {short_sha}")
        return 0

    msg = args.message.strip() or f"bootstrap: refresh wasm seed on {short_sha}"
    subprocess.run(["git", "commit", "-m", msg], cwd=root, check=True)
    new_sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True, check=True).stdout.strip()
    print(f"seed-step: committed {new_sha} ({msg}); Phase B edits can now use the new language/std constructs")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
