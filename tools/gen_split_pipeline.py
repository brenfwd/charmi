#!/usr/bin/env python3
"""Regenerate std/llvm/passes.charmi's pinned halves of `default<O2>` (D-3340, CS1).

    uv run tools/gen_split_pipeline.py           rewrite passes.charmi from the linked LLVM's `opt`
    uv run tools/gen_split_pipeline.py --check   exit 1 (with the reason) unless it is up to date

`CHARMI_OPT` names the `opt` to use when the linked LLVM has none beside its llvm-config (the static entry
builds no tools: `ninja -C <entry>.build opt` builds one at the same commit).

LLVM names no half of `default<O2>`, so `passes.split_pipeline` keeps the texts `opt
-passes='default<O2>' -print-pipeline-passes` prints for x86-64 and AArch64, cut before
`recompute-globalsaa`, and `pinned_llvm` the major.minor they come from.  An LLVM pin bump
(tools/llvm_config.py's `PIN`) runs this once; tests/unit/test_codegen_split.py fails until then,
so the -O2 split never falls back to whole-module passes unnoticed.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASSES = os.path.join(ROOT, "std", "llvm", "passes.charmi")
# The per-partition half starts here (D-3340): everything before it needs the whole module.
CUT = "recompute-globalsaa,"
# passes.charmi's constant per triple, and the per-partition one (the same on both).
SERIAL = (("x86_64-unknown-linux-gnu", "O2_SERIAL_X86_64"), ("aarch64-unknown-linux-gnu", "O2_SERIAL_AARCH64"))
PER_PARTITION = "O2_PER_PARTITION"
VERSION_RE = re.compile(r"major == (\d+) and minor == (\d+)")
COMMENT_VERSION_RE = re.compile(r"as LLVM \d+\.\d+ prints them")


def constant_re(name: str) -> re.Pattern[str]:
    """passes.charmi's `const NAME: []u8 =` line and its one-line string (as `./x fmt` writes it)."""
    return re.compile(r'^(const ' + name + r': \[\]u8 =\s*")([^"]*)("$)', re.M)


def pinned_version(text: str) -> tuple[int, int]:
    """The major.minor `pinned_llvm` in passes.charmi's `text` accepts."""
    m = VERSION_RE.search(text)
    if not m:
        raise ValueError("passes.charmi: no `major == N and minor == M` in pinned_llvm")
    return int(m.group(1)), int(m.group(2))


def pinned_text(text: str, name: str) -> str:
    m = constant_re(name).search(text)
    if not m:
        raise ValueError("passes.charmi: no one-line constant " + name)
    return m.group(2)


def halves(printed: dict[str, str]) -> dict[str, str]:
    """The constants' texts from each triple's printed `default<O2>`: its serial half, and the
    per-partition half all triples share."""
    out: dict[str, str] = {}
    for triple, name in SERIAL:
        whole = printed[triple]
        if whole.count(CUT) != 1:
            raise ValueError(triple + ": `" + CUT.rstrip(",") + "` is not in default<O2> exactly once; "
                             "choose a new cut (D-3340) by hand")
        serial, rest = whole.split(CUT)
        rest = CUT + rest
        if out.setdefault(PER_PARTITION, rest) != rest:
            raise ValueError(triple + ": the per-partition half differs from x86-64's")
        out[name] = serial.rstrip(",")
    return out


def rewrite(text: str, version: tuple[int, int], texts: dict[str, str]) -> str:
    """passes.charmi's `text` with `pinned_llvm` at `version` and the constants set to `texts`."""
    pinned_version(text)
    text = VERSION_RE.sub("major == %d and minor == %d" % version, text, count=1)
    text = COMMENT_VERSION_RE.sub("as LLVM %d.%d prints them" % version, text, count=1)
    for name, value in texts.items():
        pinned_text(text, name)
        text = constant_re(name).sub(lambda m: m.group(1) + value + m.group(3), text, count=1)
    return text


def opt_path() -> str:
    named = os.environ.get("CHARMI_OPT", "")
    if named != "":
        return named
    config = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "llvm_config.py"), "--config"],
                            capture_output=True, text=True, timeout=120, check=True).stdout.strip()
    bindir = subprocess.run([config, "--bindir"], capture_output=True, text=True, timeout=60,
                            check=True).stdout.strip()
    opt = os.path.join(bindir, "opt")
    if shutil.which(opt) is None:
        raise SystemExit("gen_split_pipeline: no `opt` beside " + config)
    return opt


def opt_version(opt: str) -> tuple[int, int]:
    out = subprocess.run([opt, "--version"], capture_output=True, text=True, timeout=60, check=True).stdout
    m = re.search(r"version (\d+)\.(\d+)", out)
    if not m:
        raise SystemExit("gen_split_pipeline: no version in `" + opt + " --version`")
    return int(m.group(1)), int(m.group(2))


def printed_pipelines(opt: str) -> dict[str, str]:
    """`default<O2>` as `opt` prints it for each triple, with charmc's options (std.llvm.init)."""
    return {triple: subprocess.run(
        [opt, "-vectorize-slp=false", "-mtriple=" + triple, "-passes=default<O2>",
         "-print-pipeline-passes", "-disable-output", "-"],
        input="", capture_output=True, text=True, timeout=120, check=True).stdout.strip()
        for triple, _ in SERIAL}


def main(argv: list[str]) -> int:
    check = argv == ["--check"]
    if argv and not check:
        print(__doc__, file=sys.stderr)
        return 2
    opt = opt_path()
    with open(PASSES, encoding="utf-8") as f:
        old = f.read()
    new = rewrite(old, opt_version(opt), halves(printed_pipelines(opt)))
    if check:
        if new != old:
            print("std/llvm/passes.charmi's pinned pipeline texts are not the linked LLVM's: "
                  "run `uv run tools/gen_split_pipeline.py`", file=sys.stderr)
            return 1
        return 0
    if new != old:
        with open(PASSES, "w", encoding="utf-8") as f:
            f.write(new)
        print("rewrote " + os.path.relpath(PASSES, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
