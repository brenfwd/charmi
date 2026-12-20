#!/usr/bin/env python3
"""Checks, or rewrites, the layout cells of c_layout.tsv against a C compiler.

Each row of c_layout.tsv names a type, gives its shape, the C declaration the shape stands for, and its layout on
every target as `SIZE ALIGN OFFSETS` (the offsets of the fields, comma-separated, `-` when there are none).  The
`test` blocks of types/layout.charmi build each shape as an `@repr(c)` type and compare the layout they compute
with these cells; this script is how the cells are known to be C's.

    python3 c_layout.py           compare the file with what clang says; exit 1 on a difference
    python3 c_layout.py --write   rewrite the C declarations and the cells

Shapes: a primitive (`bool i8 .. u128 usize isize f32 f64 ptr`), `struct{T,..}`, `packed{T,..}`, `union{T,..}`,
`enum(INT)` (a `@repr(c) enum(INT)`), where a field `T` is a primitive, the name of an earlier row, or `[N]` before
one of those.
"""

import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE = os.path.join(HERE, "c_layout.tsv")
TARGETS = {
    "x86_64-linux": "x86_64-unknown-linux-gnu",
    "aarch64-linux": "aarch64-unknown-linux-gnu",
    "aarch64-macos": "arm64-apple-macos11",
    "wasm32-wasi": "wasm32-unknown-wasi",
}
C_OF = {
    "bool": "_Bool",
    "i8": "signed char",
    "u8": "unsigned char",
    "i16": "short",
    "u16": "unsigned short",
    "i32": "int",
    "u32": "unsigned int",
    "i64": "long long",
    "u64": "unsigned long long",
    "i128": "__int128",
    "u128": "unsigned __int128",
    # `usize` is 64 bits on every target (spec 3), also where C's `size_t` is 32.
    "usize": "unsigned long long",
    "isize": "long long",
    "f32": "float",
    "f64": "double",
    "ptr": "void *",
}
AGGREGATE = re.compile(r"^(struct|packed|union)\{(.*)\}$")
ENUM = re.compile(r"^enum\((\w+)\)$")
FIELD = re.compile(r"^(?:\[(\d+)\])?(\w+)$")


def c_type(name: str, rows: dict[str, str]) -> str:
    """The C spelling of a primitive or of the row `name`."""
    if name in C_OF:
        return C_OF[name]
    if name not in rows:
        raise SystemExit(f"c_layout.tsv: `{name}` is neither a primitive nor an earlier row")
    return f"T_{name}"


def declaration(name: str, shape: str, rows: dict[str, str]) -> tuple[str, int]:
    """The C declaration of a row (a typedef named `T_<name>`) and its number of fields."""
    aggregate = AGGREGATE.match(shape)
    if aggregate:
        kind, fields = aggregate.group(1), [f for f in aggregate.group(2).split(",") if f]
        members = []
        for index, field in enumerate(fields):
            parsed = FIELD.match(field)
            if not parsed:
                raise SystemExit(f"c_layout.tsv: {name}: field `{field}`")
            count, element = parsed.group(1), c_type(parsed.group(2), rows)
            members.append(f"{element} f{index}" + (f"[{count}]" if count else "") + ";")
        keyword = "union" if kind == "union" else "struct"
        attribute = " __attribute__((packed))" if kind == "packed" else ""
        return f"typedef {keyword}{attribute} {{ {' '.join(members)} }} T_{name};", len(fields)
    enum = ENUM.match(shape)
    if enum:
        return f"typedef {c_type(enum.group(1), rows)} T_{name};", 0
    return f"typedef {c_type(shape, rows)} T_{name};", 0


def read_rows() -> tuple[list[str], list[list[str]]]:
    """The comment lines and the rows (lists of cells) of the table."""
    comments, rows = [], []
    with open(TABLE, encoding="utf-8") as table:
        for line in table.read().splitlines():
            if line.startswith("#") or not line.strip():
                comments.append(line)
            else:
                rows.append(line.split("\t"))
    return comments, rows


def measure(rows: list[list[str]], triple: str) -> dict[str, str]:
    """The `SIZE ALIGN OFFSETS` cell of every row on `triple`, from clang."""
    known: dict[str, str] = {}
    source = []
    for name, shape, *_ in rows:
        text, fields = declaration(name, shape, known)
        known[name] = shape
        offsets = "".join(f", __builtin_offsetof(T_{name}, f{i})" for i in range(fields))
        source.append(text)
        source.append(f"const unsigned long long L_{name}[] = {{ sizeof(T_{name}), _Alignof(T_{name}){offsets} }};")
    command = ["clang", f"--target={triple}", "-ffreestanding", "-nostdinc", "-S", "-emit-llvm", "-x", "c", "-", "-o", "-"]
    done = subprocess.run(command, input="\n".join(source), capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise SystemExit(f"clang --target={triple} failed:\n{done.stderr}")
    cells = {}
    for match in re.finditer(r"^@L_(\w+) = .*\[\d+ x i64\] \[(.*)\]", done.stdout, re.MULTILINE):
        numbers = re.findall(r"i64 (\d+)", match.group(2))
        cells[match.group(1)] = f"{numbers[0]} {numbers[1]} {','.join(numbers[2:]) or '-'}"
    return cells


def main() -> int:
    if not shutil.which("clang"):
        print("c_layout: no clang on PATH; nothing checked")
        return 0
    comments, rows = read_rows()
    cells = {target: measure(rows, triple) for target, triple in TARGETS.items()}
    known: dict[str, str] = {}
    fresh = []
    for name, shape, *_ in rows:
        text, _ = declaration(name, shape, known)
        known[name] = shape
        fresh.append([name, shape, text.removeprefix("typedef ").removesuffix(f" T_{name};")] + [cells[t][name] for t in TARGETS])
    if "--write" in sys.argv[1:]:
        with open(TABLE, "w", encoding="utf-8") as table:
            table.write("\n".join(comments + ["\t".join(row) for row in fresh]) + "\n")
        print(f"c_layout: wrote {len(fresh)} rows")
        return 0
    wrong = [f"{old[0]}: the file says {old[2:]}, clang says {new[2:]}" for old, new in zip(rows, fresh) if old != new]
    for line in wrong:
        print("c_layout: " + line)
    print(f"c_layout: {len(fresh) - len(wrong)} of {len(fresh)} rows agree with clang")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
