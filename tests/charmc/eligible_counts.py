"""How many cases each harness mode can compare at each slice boundary
8d..8x (phase 8b item 3, decisions D-483): one charmi0 `check` reference per
corpus and example case (cached like the harness's) gives the stages it
reaches; a mode's stages are those of `check` cut at the mode's last stage
(`tokens`: the lexer, `ast`: the parser, `modules`: resolve, `check` / `cir`:
all, `run`: all plus code generation and the link for a run case that
checks).  A case is eligible at boundary S when every stage it reaches
belongs to a slice up to S (tests/charmc/stages.txt).  `hir` (through sema) is
the mode 8h-8l compare before comptime is ported (it needs no `comptime` /
`macros` stage); the cases reaching neither are counted too.

    uv run python tests/charmc/eligible_counts.py [-j N]
"""

from __future__ import annotations

import os
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness  # noqa: E402

BOUNDARIES = ("8d", "8e", "8f", "8g", "8h", "8i", "8j", "8k", "8l", "8m", "8n", "8o", "8p", "8q", "8r", "8s", "8t",
              "8u", "8v", "8w", "8x")
FRONT = ("cli", "project.file", "project")
CUT = {
    "tokens": FRONT + ("lex",),
    "ast": FRONT + ("parse_user",),
    "modules": FRONT + ("parse_user", "parse_std", "resolve"),
}
BACK = ["cg_irbuild", "cg_emit", "stack", "object", "link"]


SEMA = FRONT + ("parse_user", "parse_std", "resolve", "sema", "comptime", "macros")


def reached_for(mode: str, check_reached: list[str], kind: str, ok: bool) -> list[str] | None:
    if mode == "hir":
        # Through sema (8g's printer, from 8i): sema checks comptime code with
        # lower, linearity and borrow (D-144), so those count once comptime ran.
        out = [s for s in check_reached if s in SEMA]
        if "comptime" in check_reached:
            out += ["lower", "linearity", "borrow"]
        return out
    if mode in CUT:
        if mode == "tokens":
            return [s for s in check_reached if s in FRONT] + ["lex"]
        return [s for s in check_reached if s in CUT[mode]]
    if mode == "run":
        if kind != "run" or not ok:
            return None
        return check_reached + BACK
    return check_reached


def slice_index(s: str) -> int:
    order = ("8b", "8c") + BOUNDARIES + ("8y", "8z")
    return order.index(s) if s in order else len(order)


def main(argv: list[str]) -> int:
    jobs = harness.charmc_procs() * 2
    if len(argv) == 2 and argv[0] == "-j":
        jobs = int(argv[1])
    stages = harness.read_stages()
    cases = [c for c in harness.corpus_cases() + harness.example_cases() if c.kind != "std"]
    std_cases = [c for c in harness.corpus_cases() if c.kind == "std"]
    ref = harness.Reference()
    try:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            outs = list(pool.map(lambda c: ref.get(c.argv("check"), c.cwd, c.dep_files()), cases))
    finally:
        ref.close()
    modes = ("tokens", "ast", "modules", "hir", "check", "cir", "run")
    print("boundary " + " ".join(f"{m:>8}" for m in modes))
    for b in BOUNDARIES:
        ported = {s for s, sl in stages.items() if slice_index(sl) <= slice_index(b)}
        counts: list[int] = []
        for m in modes:
            n = 0
            for c, o in zip(cases, outs):
                r = reached_for(m, o.reached, c.kind, o.status == 0)
                if r is not None and harness.eligible(r, ported):
                    n += 1
            if m in ("tokens", "ast"):
                n += len(std_cases) if harness.eligible(list(CUT[m][:1]) + ["lex" if m == "tokens" else "parse_user"],
                                                         ported) else 0
            counts.append(n)
        print(f"{b:>8} " + " ".join(f"{n:>8}" for n in counts))
    free = sum(1 for o in outs if "comptime" not in o.reached and "macros" not in o.reached)
    print(f"cases: {len(cases)} corpus and example cases, {len(std_cases)} std modules (tokens/ast); "
          f"{free} cases reach neither comptime nor macros")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
