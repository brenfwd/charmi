"""`./x bootstrap`: from a clean checkout to HEAD's charmc, with the wasm seed as the only starting point.

    ./x bootstrap                    seed (fetched, sha256-pinned) -> stage 0 -> stage 1 -> HEAD's charmc
                                     (tests/charmc/wasm_build.py over bootstrap/wasm_bootstrap.sh; cached by key)
    ./x bootstrap --verify [OPTS]    then stages 2 and 3 and their comparison (bootstrap/verify.sh OPTS)

Both are one scope (charmi.slice); a packager without `./x` runs `sh bootstrap/wasm_bootstrap.sh`.
"""

from __future__ import annotations

import os
import sys

from xcli.common import ROOT, exec_or_report

HELP = __doc__


def main(cmd: str, argv: list[str]) -> int:
    if argv[:1] in (["-h"], ["--help"]):
        print(HELP)
        return 0
    os.chdir(ROOT)
    if argv[:1] == ["--verify"]:
        return exec_or_report(["sh", os.path.join("bootstrap", "verify.sh"), *argv[1:]])
    if argv:
        print(f"usage: ./x bootstrap [--verify [--level O0|O2|Os] [-g] [--out DIR] [--stage2-only]]", file=sys.stderr)
        return 2
    code = os.system("uv run python tests/charmc/wasm_build.py")
    if code != 0:
        return 1
    return exec_or_report([os.path.join("build", "bin", "charmi"), "--version"])


HANDLERS = {"bootstrap": main}
