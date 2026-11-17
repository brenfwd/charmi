"""Fail unless every given executable is fully static (docs/decisions/unassigned/dlopen.md).

Linux (ELF): no program interpreter and no ``DT_NEEDED`` entry (``readelf -ld``).  macOS (Mach-O):
the only dylib is libSystem (``otool -L``), the one library macOS supports linking.

    uv run python tools/check_static.py build/bin/charmc ...
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys

LIBSYSTEM = "/usr/lib/libSystem"  # libSystem.B.dylib (and any other libSystem* stub)
ELF_MAGIC = b"\x7fELF"
NEEDED = re.compile(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]")
INTERP = re.compile(r"\[Requesting program interpreter: ([^\]]+)\]")


def elf_problems(readelf_out: str) -> list[str]:
    """What ``readelf -lWd`` output shows that a static executable must not have."""
    out = [f"program interpreter {m}" for m in INTERP.findall(readelf_out)]
    out += [f"DT_NEEDED {m}" for m in NEEDED.findall(readelf_out)]
    return out


def macho_problems(otool_out: str) -> list[str]:
    """The dylibs other than libSystem in ``otool -L`` output (its first line names the file)."""
    libs = [line.strip().split(" (")[0] for line in otool_out.splitlines()[1:] if line.strip()]
    return [f"links {lib}" for lib in libs if not lib.startswith(LIBSYSTEM)]


def problems(path: str) -> list[str]:
    with open(path, "rb") as f:
        magic = f.read(4)
    if magic == ELF_MAGIC:
        readelf = shutil.which("llvm-readelf") or shutil.which("readelf") or "readelf"
        r = subprocess.run([readelf, "-lWd", path], capture_output=True, text=True, check=True)
        return elf_problems(r.stdout)
    r = subprocess.run(["otool", "-L", path], capture_output=True, text=True, check=True)
    return macho_problems(r.stdout)


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: check_static.py EXECUTABLE...", file=sys.stderr)
        return 2
    bad = 0
    for path in argv:
        found = problems(path)
        for p in found:
            print(f"{path}: not static: {p}", file=sys.stderr)
        bad += bool(found)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
