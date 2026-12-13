#!/usr/bin/env python3
"""Checks, or rewrites, the expected bytes of encode.tsv against LLVM's assembler.

Each row of encode.tsv is one instruction: its text (Intel syntax, as `llvm-mc` reads it), the bytes LLVM encodes it
as, and the relocation the object gets for it.  The `test` blocks of backend/x86_64 read the text with
`backend.x86_64.asm_test`, encode it with `backend.x86_64.encode`, and compare both cells.

    python3 encode.py           compare the file with what llvm-mc does; exit 1 on a difference
    python3 encode.py --write   rewrite the bytes and relocation cells

The assembler: `$LLVM_MC` when set, else `llvm-mc` on the PATH (the vendored LLVM's static entry ships no
`llvm-mc`; the encodings of these baseline instructions are the same in every LLVM since 12).  The script prints the
binary and its version.

Two spellings are this table's own, because LLVM's Intel syntax has no "here" for a branch: `jmp short D`, `jne near
D` and `call near D` stand for a branch whose displacement field holds D, the distance from the end of the
instruction (rel8 for `short`, rel32 for `near`).  The script assembles them against a label D bytes past the end.

Cells:

    bytes  = hex pairs separated by spaces, the relocated field zero
    reloc  = "-" | KIND " @" OFFSET " " SYMBOL ADDEND
             KIND is `backend.obj.kinds.RelocKind`'s name, OFFSET the field's offset in the instruction, ADDEND
             signed ("foo-4", "foo+8", "foo+0")
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE = os.path.join(HERE, "encode.tsv")
RELOC_KINDS = {
    "R_X86_64_PC32": "Pc32",
    "R_X86_64_PLT32": "X86Call32",
    "R_X86_64_GOTPCREL": "X86GotLoad32",
    "R_X86_64_GOTPCRELX": "X86GotLoad32",
    "R_X86_64_REX_GOTPCRELX": "X86RexGotLoad32",
    "R_X86_64_TPOFF32": "X86TpOff32",
    "R_X86_64_64": "Abs64",
}
BRANCH = re.compile(r"^(\w+) (short|near) (-?(?:0x[0-9a-f]+|\d+))$")


def tool(name):
    """The LLVM tool `name` beside the assembler."""
    mc = os.environ.get("LLVM_MC") or shutil.which("llvm-mc")
    if mc is None:
        sys.exit("encode.py: no llvm-mc (set LLVM_MC)")
    if name == "llvm-mc":
        return mc
    beside = os.path.join(os.path.dirname(os.path.realpath(mc)), name)
    return beside if os.path.exists(beside) else (shutil.which(name) or sys.exit("encode.py: no " + name))


def source_line(index, text):
    """The assembler lines of one row: a label marking its start, then the instruction."""
    lines = ["case_%d:" % index]
    branch = BRANCH.match(text)
    if branch is None:
        lines.append(text)
        return lines
    mnemonic, width, disp = branch.groups()
    if width == "short":
        size = 2
    elif mnemonic in ("jmp", "call"):
        size = 5
    else:
        size = 6
    lines.append(".set .Ltarget_%d, . + %d + (%s)" % (index, size, disp))
    force = "{disp32} " if width == "near" and mnemonic != "call" else ""
    lines.append("%s%s .Ltarget_%d" % (force, mnemonic, index))
    return lines


def assemble(texts):
    """[(bytes, reloc)] for each instruction text, from one object."""
    source = [".intel_syntax noprefix", ".text"]
    for index, text in enumerate(texts):
        source.extend(source_line(index, text))
    source.append("case_%d:" % len(texts))
    with tempfile.TemporaryDirectory() as tmp:
        asm = os.path.join(tmp, "cases.s")
        obj = os.path.join(tmp, "cases.o")
        raw = os.path.join(tmp, "text.bin")
        with open(asm, "w", encoding="utf-8") as f:
            f.write("\n".join(source) + "\n")
        subprocess.run([tool("llvm-mc"), "-triple=x86_64-unknown-linux-gnu", "-filetype=obj", asm, "-o", obj],
                       check=True)
        subprocess.run([tool("llvm-objcopy"), "-O", "binary", "--only-section=.text", obj, raw], check=True)
        with open(raw, "rb") as f:
            code = f.read()
        starts = symbol_offsets(obj, len(texts))
        relocs = relocations(obj)
    rows = []
    for index in range(len(texts)):
        start, end = starts[index], starts[index + 1]
        found = [r for r in relocs if start <= r[0] < end]
        if len(found) > 1:
            sys.exit("encode.py: more than one relocation in: " + texts[index])
        cell = "-"
        if found:
            at, kind, symbol, addend = found[0]
            cell = "%s @%d %s%+d" % (kind, at - start, symbol, addend)
        rows.append((" ".join("%02x" % b for b in code[start:end]), cell))
    return rows


def symbol_offsets(obj, count):
    """The offset of each `case_N` label."""
    out = subprocess.run([tool("llvm-nm"), "--defined-only", obj], check=True, capture_output=True, text=True)
    offsets = {}
    for line in out.stdout.splitlines():
        value, _, name = line.split()
        if name.startswith("case_"):
            offsets[int(name[5:])] = int(value, 16)
    return [offsets[i] for i in range(count + 1)]


def relocations(obj):
    """(offset, kind, symbol, addend) of each relocation of .text."""
    out = subprocess.run([tool("llvm-readelf"), "-r", "--wide", obj], check=True, capture_output=True, text=True)
    found = []
    for line in out.stdout.splitlines():
        fields = line.split()
        if len(fields) < 5 or not fields[2].startswith("R_X86_64_"):
            continue
        kind = RELOC_KINDS.get(fields[2]) or sys.exit("encode.py: an unexpected relocation " + fields[2])
        sign = -1 if fields[5] == "-" else 1
        found.append((int(fields[0], 16), kind, fields[4], sign * int(fields[6], 16)))
    return found


def main():
    write = "--write" in sys.argv[1:]
    mc = tool("llvm-mc")
    version = subprocess.run([mc, "--version"], check=True, capture_output=True, text=True).stdout
    print("encode.py: %s (%s)" % (mc, " ".join(version.split()[:5])))
    with open(TABLE, encoding="utf-8") as f:
        lines = f.read().splitlines()
    rows = [(i, line.split("\t")) for i, line in enumerate(lines) if line and not line.startswith("#")]
    expected = assemble([cells[0] for _, cells in rows])
    differ = 0
    for (i, cells), (code, reloc) in zip(rows, expected):
        if cells[1:] != [code, reloc]:
            differ += 1
            if not write:
                print("%s\n  table: %s\n  llvm:  %s\t%s" % (cells[0], "\t".join(cells[1:]), code, reloc))
        lines[i] = "\t".join([cells[0], code, reloc])
    if write:
        with open(TABLE, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print("encode.py: %d of %d rows rewritten" % (differ, len(rows)))
        return 0
    print("encode.py: %d of %d rows differ" % (differ, len(rows)))
    return 1 if differ else 0


if __name__ == "__main__":
    sys.exit(main())
