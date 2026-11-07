"""Writes an N-line charmc-shaped package for the perf gate (phase 8b item 8,
decisions D-489): modules of about 300 lines with structs and methods,
enums with payloads and `match`, error enums, `?` and inferred error sets,
a generic function and its instances, loops and wrapping arithmetic -- the
kinds of code charmc is made of -- and a `main` that calls every module.

    uv run python tests/charmc/gen_synthetic.py N DIR

DIR gets charmi.toml, src/main.charmi and src/m0000.charmi ...; build it
with ``charmi0 build -O0`` (tests/charmc/perf_gate.py times it).
"""

from __future__ import annotations

import os
import sys

MODULE_LINES = 300


def header(k: int) -> list[str]:
    m = f"{k:04d}"
    return [
        f"// m{m}: a generated module of the perf gate (tests/charmc/gen_synthetic.py).",
        "",
        "import std.collections.List",
        "import std.mem.Allocator",
        "",
        f"pub const Err{m} = enum {{ Empty, Big, Odd }}",
        "",
        f"pub const Shape{m} = enum {{",
        "    Circle(u32),",
        "    Rect(u32),",
        "    Dot,",
        "}",
        "",
        f"pub const Point{m} = struct {{",
        "    pub x: i64,",
        "    pub y: i64,",
        "",
        f"    pub fn new(x: i64, y: i64) Point{m} {{ Point{m} {{ x: x, y: y }} }}",
        "",
        "    pub fn sum(self: &Self) i64 { self.x +% self.y }",
        "",
        "    pub fn scaled(self: &Self, k: i64) Self { Self { x: self.x *% k, y: self.y *% k } }",
        "}",
        "",
        f"pub fn area{m}(s: Shape{m}) u64 {{",
        "    match s {",
        f"        Shape{m}.Circle(r) => (r as u64) *% (r as u64) *% 3,",
        f"        Shape{m}.Rect(w) => (w as u64) *% (w as u64),",
        f"        Shape{m}.Dot => 0,",
        "    }",
        "}",
        "",
        f"pub fn check{m}(x: u32) Err{m}!u32 {{",
        f"    if x == 0 {{ return Err(Err{m}.Empty) }}",
        f"    if x > 100000 {{ return Err(Err{m}.Big) }}",
        f"    if x % 2 == 1 {{ return Err(Err{m}.Odd) }}",
        "    Ok(x +% 1)",
        "}",
        "",
        f"pub fn pick{m}(comptime T: type, a: T, b: T, first: bool) T {{",
        "    comptime assert_free(T)",
        "    if first { a } else { b }",
        "}",
        "",
    ]


def filler(k: int, j: int) -> list[str]:
    """One 16-line function of module ``k``."""
    m = f"{k:04d}"
    return [
        f"fn work{m}_{j}(n: u32, alloc: Allocator) !u64 {{",
        "    var xs = List(u32).init(alloc)",
        "    errdefer xs.deinit()",
        "    var i: u32 = 0",
        "    while i < n {",
        f"        xs.push(i *% {j + 3})?",
        "        i = i +% 1",
        "    }",
        "    var total: u64 = 0",
        "    for x in xs.iter() {",
        f"        let s = if *x % 3 == 0 {{ Shape{m}.Circle(*x) }} else if *x % 3 == 1 {{ Shape{m}.Rect(*x) }} else {{ Shape{m}.Dot }}",
        f"        total = total +% area{m}(s) +% (pick{m}(u32, *x, {j}, *x > 5) as u64)",
        "    }",
        "    xs.deinit()",
        "    Ok(total)",
        "}",
        "",
    ]


def footer(k: int, count: int) -> list[str]:
    m = f"{k:04d}"
    out = [
        f"pub fn run{m}(alloc: Allocator) !u64 {{",
        f"    let p = Point{m}.new({k}, 2).scaled(3)",
        "    var total: u64 = u64.try_from(p.sum()) ?? 0",
        f"    total = total +% (match check{m}(4) {{ Ok(v) => v as u64, Err(_) => 0 }})",
    ]
    j = 0
    while j < count:
        out.append(f"    total = total +% work{m}_{j}({(j % 7) + 2}, alloc)?")
        j += 1
    out += ["    Ok(total)", "}", ""]
    return out


def module(k: int, lines: int) -> list[str]:
    out = header(k)
    per = len(filler(k, 0)) + 1
    count = max(1, (lines - len(out) - 8) // per)
    j = 0
    while j < count:
        out += filler(k, j)
        j += 1
    out += footer(k, count)
    return out


def generate(n: int, directory: str) -> int:
    """Writes the package; returns the number of lines written."""
    src = os.path.join(directory, "src")
    os.makedirs(src, exist_ok=True)
    with open(os.path.join(directory, "charmi.toml"), "w", encoding="utf-8") as f:
        f.write('[package]\nname = "synthetic"\nversion = "0.1.0"\n')
    total = 0
    k = 0
    modules: list[int] = []
    while total < n:
        lines = module(k, min(MODULE_LINES, max(60, n - total)))
        with open(os.path.join(src, f"m{k:04d}.charmi"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        total += len(lines)
        modules.append(k)
        k += 1
    main = ["// The perf gate's entry: every module's `run`.", "", "import std.io", "import std.str.fmt"]
    for k in modules:
        main.append(f"import m{k:04d}")
    main += ["", "pub fn main(env: Env) !void {", "    errdefer env.finish()", "    let a = env.allocator()",
             "    var total: u64 = 0"]
    for k in modules:
        main.append(f"    total = total +% m{k:04d}.run{k:04d}(a)?")
    main += ["    var out = env.stdout()", "    fmt(\"{}\\n\", total).write_to(dyn io.Writer(&mut out))?",
             "    env.finish()", "    Ok({})", "}"]
    with open(os.path.join(src, "main.charmi"), "w", encoding="utf-8") as f:
        f.write("\n".join(main) + "\n")
    return total + len(main)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not argv[0].isdigit():
        print("usage: gen_synthetic.py N DIR", file=sys.stderr)
        return 2
    n = generate(int(argv[0]), argv[1])
    print(f"gen_synthetic: {n} lines in {argv[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
