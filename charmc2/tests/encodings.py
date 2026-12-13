"""The x86-64 encoding table agrees with LLVM's assembler.

`src/backend/x86_64/fixtures/encode.tsv` records, for each instruction, the bytes and the relocation that
`backend.x86_64.encode` must give; the `test` blocks of that directory compare the encoder with the table.  This
check compares the table with `llvm-mc` itself (`encode.py`), so that a row cannot drift from LLVM's encoding.
Without `llvm-mc` (neither `$LLVM_MC` nor one on the PATH) it says so and passes: the table is then only checked
against the encoder.

Run: `python3 charmc2/tests/encodings.py` (or `./x next lint`).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "src", "backend", "x86_64", "fixtures", "encode.py")


def main() -> int:
    if not (os.environ.get("LLVM_MC") or shutil.which("llvm-mc")):
        print("encodings.py: skipped, no llvm-mc (set LLVM_MC)")
        return 0
    return subprocess.run([sys.executable, SCRIPT], check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
