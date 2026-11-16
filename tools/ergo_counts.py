#!/usr/bin/env python3
"""Ergonomics counts (phase 11a, D-1601): the `grep -E` rows of
docs/ergonomics-charmc.md appendix B and docs/ergonomics-minecraft.md's
appendix, one named row each, over charmc/src, std and examples/minecraft
(src and bot/src).  A row counts the lines of the `.charmi` files below a
target that match its pattern, as `cat FILES | grep -cE PATTERN` does (the
rows marked "runs" count runs of consecutive matching lines instead).

    python tools/ergo_counts.py                 Markdown table of every row
    python tools/ergo_counts.py --rows release,errdefer
    python tools/ergo_counts.py --json          {"row": {"charmc": n, ..}} for diffs
    python tools/ergo_counts.py --list          row names and patterns

Every phase 11 slice records its rows before and after in its decision entry.
Standard library only; no compiler is run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# target name -> directories (relative to the repository root)
TARGETS: dict[str, list[str]] = {
    "charmc": ["charmc/src"],
    "std": ["std"],
    "minecraft": ["examples/minecraft/src", "examples/minecraft/bot/src"],
}

CMP = r"(==|!=)"
LIT = r"(\"[^\"]*\"|'[^']*'|[0-9]+)"
LIT_COMPARE = re.compile(rf"({CMP} *{LIT}|mem\.eql\(u8, [^,]+, *\"[^\"]*\"\))")
INT_TY = r"(u8|u16|u32|u64|usize|i8|i16|i32|i64|isize)"

# (name, pattern, what it counts).  Patterns are ERE-compatible (they also work with `grep -E`).
ROWS: list[tuple[str, str, str]] = [
    ("lines", r"", "all lines (grep -c '')"),
    ("functions", r"^\s*(pub )?fn ", "function definitions"),
    ("match", r"\bmatch\b", "`match` (word)"),
    ("question", r"\?\s*$", "`?` at end of line"),
    ("coalesce", r"\?\?", "`??`"),
    ("coalesce-return", r"\?\? *return", "`?? return`"),
    ("internal", r"\?\? return Err\((Abort\.Internal|LOWER_ERROR|PErr\.Internal)",
     "`?? return Err(Abort.Internal)` and its LOWER_ERROR / PErr.Internal spellings"),
    ("release", r"^\s*[a-z_][a-z_0-9.]*\.(deinit|close|join|unlock|free_empty)\(\)\s*$",
     "bare release statements: `x.deinit()` etc. alone on a line"),
    ("errdefer", r"\berrdefer\b", "`errdefer`"),
    ("defer-call", r"^\s*defer [^{\s]", "`defer <call>` statements (phase 11c)"),
    ("ok-unit", r"Ok\(\{\}\)", "`Ok({})`"),
    ("oom(", r"\boom[a-z_0-9]*\(", "`oom(` adapter calls"),
    ("fn oom", r"\bfn oom[a-z_0-9]*\(", "`fn oom*` adapter definitions"),
    ("none-empty", r"None => \{\}", "`None => {}`"),
    ("wild-empty", r"_ => \{\}", "`_ => {}`"),
    ("ok-empty", r"Ok\(_\) => \{\}", "`Ok(_) => {}`"),
    ("err-empty", r"Err\(_\) => \{\}", "`Err(_) => {}`"),
    ("arm-return", r"(_|None) => return\b", "`_ => return` and `None => return` arms"),
    ("arm-continue-break", r"=> (continue|break)\b", "`=> continue` / `=> break` arms"),
    ("arm-match", r"=> match\b", "`=> match`"),
    ("extract-tuple", r"[A-Za-z_)\]]\.[0-9]\b", "tuple field reads `x.0`, `f().1`"),
    ("bool-arm", r"=> true,\s*_ => false", "`P => true, _ => false` on one line"),
    ("mem.eql(u8", r"mem\.eql\(u8", "`mem.eql(u8, ..)`"),
    ("mem.eql-literal", r"mem\.eql\(u8, [^,]+, *\"", "`mem.eql(u8, x, \"lit\")`"),
    ("literal-chain", "", "runs of 4+ consecutive lines that compare against a literal (runs)"),
    ("tag-const", r"^\s*(pub )?const [A-Za-z_0-9]+: " + INT_TY + r" = [0-9]", "integer tag constants `const X: uN = <int>`"),
    ("as-cast-compare", rf"(\bas {INT_TY} *(==|!=|<=|>=|<|>)|(==|!=|<=|>=|<|>) *[A-Za-z_.()0-9]+ as {INT_TY}\b)",
     "a comparison with an `as` cast on one side"),
    (".get(as usize)", r"\.get\([^()]* as usize\)", "`.get(x as usize)`"),
    (".get_mut(as usize)", r"\.get_mut\([^()]* as usize\)", "`.get_mut(x as usize)`"),
    ("u32.try_from(len)", r"u32\.try_from\([^()]*len", "`u32.try_from(..len..)`"),
    ("NONE", r"\bNONE\b", "`NONE`"),
    ("== NONE", r"(==|!=) *NONE\b", "`== NONE` / `!= NONE`"),
    ("accessor fn", r"\{ *&(mut )?self\.[a-z_0-9]+ *\}", "accessor fns `{ &mut self.f }`"),
    ("ck.ds()", r"\bck\.ds\(\)", "`ck.ds()`"),
    ("Text", r"\bText\b", "`Text`"),
    ("packed-key", r"<< 32\) *\|", "`(a << 32) | b` keys"),
    ("Map(u64", r"Map\(u64", "`Map(u64, ..)`"),
    ("[0]T = []", r": \[0\][^=]*= *\[\]", "`const X: [0]T = []`"),
    ("[0..0]", r"\[0\.\.0\]", "`[0..0]`"),
    ("no_labels()", r"\bno_labels\(\)", "`no_labels()`"),
    ("heap.page()", r"heap\.page\(\)", "`heap.page()`"),
    ("coalesce-&0", r"\?\? *&0\b", "`?? &0`"),
    ("+% 1", r"\+% 1\b", "`+% 1`"),
    ("while i <", r"\bwhile i <", "`while i < ..`"),
    ("for i in 0..", r"\bfor [a-z_]+ in 0\.\.", "`for i in 0..`"),
    ("let _ =", r"\blet _ =", "`let _ =`"),
    ("copy-out", r"= \*\(", "`= *(..)` copy-outs"),
    ("name-arm", r"\.[A-Z][A-Za-z0-9]* => \"[A-Za-z0-9_]*\",", "`.Variant => \"Variant\",` arms"),
    ("map_err", r"\bmap_err\b", "`map_err`"),
    ("unlock", r"\.unlock\(", "`.unlock()`"),
    ("hand-back-arm", r"Err\(\(_, [a-z_]+\)\)", "hand-back arms `Err((_, back))`"),
    ("sort-fn", r"\bfn [a-z_0-9]*sort[a-z_0-9]*\(", "hand-written sort functions"),
    ("String.new", r"String\.new\(", "`String.new(`"),
    ("Str.lit", r"Str\.lit\(", "`Str.lit(` (a string literal coerces to `Str`, D-1821)"),
    ("bytes-call", r"\.bytes\(\)", "`.bytes()` (the old name of `as_bytes()`, D-1825)"),
    ("dyn-writer", r"dyn io\.Writer\(", "`dyn io.Writer(` (D-1829: `write_to(&mut out)` infers it)"),
    ("unsafe", r"\bunsafe\b", "`unsafe`"),
    ("closure-typed-params", r"\bfn (\|[^|]*\| *)?\([a-z_][a-z_0-9]*: [^)]*\) *[^{]*\{",
     "closure literals with typed parameters (phase 11x: types from the expected `fn` type)"),
    ("closure-empty-captures", r"\bfn \|\|", "`fn ||` (phase 11x: `fn (..)` without captures)"),
    ("explicit-comptime-arg", r"\bmem\.(swap|replace)\(([A-Z]\w*(\([^)]*\))?|[iu](8|16|32|64|128|size)|bool|f32|f64), ",
     "`mem.swap(T, ..)` / `mem.replace(T, ..)` with the type written (phase 11x: inferred)"),
    ("mem-slice-explicit-T",
     r"\bmem\.(eql|compare|index_of|index_of_slice|starts_with|ends_with)\(([A-Z]\w*(\([^)]*\))?|[iu](8|16|32|64|128|size)|bool|f32|f64), ",
     "`mem.eql(u8, a, b)` and the other slice helpers with `T` written (D-1833 infers it; comptime-type-infer phase B)"),
]

NAMES = [r[0] for r in ROWS]


def source_files(target: str) -> list[str]:
    out: list[str] = []
    for d in TARGETS[target]:
        base = os.path.join(ROOT, d)
        for dirpath, dirnames, files in os.walk(base):
            dirnames.sort()
            for f in sorted(files):
                if f.endswith(".charmi"):
                    out.append(os.path.join(dirpath, f))
    return out


def read_lines(target: str) -> list[str]:
    lines: list[str] = []
    for path in source_files(target):
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        parts = text.split("\n")
        if parts and parts[-1] == "":
            parts.pop()
        lines.extend(parts)
    return lines


def count_runs(lines: list[str], min_run: int) -> int:
    """Runs of at least ``min_run`` consecutive lines that compare against a literal."""
    runs = 0
    cur = 0
    for line in lines:
        if LIT_COMPARE.search(line):
            cur += 1
        else:
            if cur >= min_run:
                runs += 1
            cur = 0
    if cur >= min_run:
        runs += 1
    return runs


def count_row(name: str, pattern: str, lines: list[str]) -> int:
    if name == "literal-chain":
        return count_runs(lines, 4)
    rx = re.compile(pattern)
    return sum(1 for line in lines if rx.search(line))


def compute(rows: list[str]) -> dict[str, dict[str, int]]:
    by_name = {r[0]: r for r in ROWS}
    lines = {t: read_lines(t) for t in TARGETS}
    result: dict[str, dict[str, int]] = {}
    for name in rows:
        _, pattern, _ = by_name[name]
        result[name] = {t: count_row(name, pattern, lines[t]) for t in TARGETS}
    return result


def markdown(result: dict[str, dict[str, int]]) -> str:
    out = ["| Row | " + " | ".join(TARGETS) + " |", "| --- | " + " | ".join("---:" for _ in TARGETS) + " |"]
    for name, counts in result.items():
        out.append(f"| `{name}` | " + " | ".join(f"{counts[t]:,}" for t in TARGETS) + " |")
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Ergonomics counts over charmc/src, std and examples/minecraft.")
    ap.add_argument("--rows", default="", help="comma-separated row names (default: all)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of a Markdown table")
    ap.add_argument("--list", action="store_true", help="print the row names, patterns and meanings")
    args = ap.parse_args(argv)
    if args.list:
        for name, pattern, what in ROWS:
            print(f"{name}\t{pattern}\t{what}")
        return 0
    rows = NAMES if args.rows == "" else [r.strip() for r in args.rows.split(",") if r.strip() != ""]
    unknown = [r for r in rows if r not in NAMES]
    if unknown:
        print("unknown row(s): " + ", ".join(unknown) + "; --list shows the names", file=sys.stderr)
        return 2
    result = compute(rows)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=False))
    else:
        sys.stdout.write(markdown(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
