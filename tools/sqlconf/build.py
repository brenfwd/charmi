"""Compile and run a generated program with charmi; read its diagnostics and output."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass

TIMEOUT = 600
DIAGNOSTIC = re.compile(r"^error(?:\[\w+\])?: (.*)\n\s*--> (?:.*?src/main\.charmi):(\d+):\d+", re.M)


@dataclass
class Outcome:
    errors: list[tuple[int, str]]  # (line in the program, message) of each compile error
    rows: dict[int, str]  # case number -> JSON rows printed
    stderr: str
    exit_code: int


def parse_output(stdout: str) -> dict[int, str]:
    out = {}
    for line in stdout.split("\n"):
        head, _, rest = line.partition("\t")
        if head.isdigit():
            out[int(head)] = rest
    return out


def build_and_run(charmi: list[str], workdir: str, source: str) -> Outcome:
    os.makedirs(os.path.join(workdir, "src"), exist_ok=True)
    with open(os.path.join(workdir, "charmi.toml"), "w", encoding="utf-8") as f:
        f.write('[package]\nname = "sqlconf"\nversion = "0.1.0"\n')
    with open(os.path.join(workdir, "src", "main.charmi"), "w", encoding="utf-8") as f:
        f.write(source)
    proc = subprocess.run(charmi + ["run", "src/main.charmi"], cwd=workdir, capture_output=True, text=True, timeout=TIMEOUT)
    errors = [(int(m.group(2)), m.group(1)) for m in DIAGNOSTIC.finditer(proc.stderr)]
    return Outcome(errors, parse_output(proc.stdout), proc.stderr, proc.returncode)
