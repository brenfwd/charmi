"""The build cache's speed-up (phase 7c, decisions D-440, D-288's method):
process CPU seconds (the compiler and the children it waits for -- the C
compiler and the linker, ``RUSAGE_CHILDREN``) of ``charmi0 build`` of
examples/packages/incremental in four situations, at -O0 and -O2:

* ``cold``      nothing cached but the parsed files (the ``ast`` namespace
                warm): what a first build costs;
* ``leaf``      one leaf module's function body changed after a full build;
* ``comment``   one leaf module got a comment: the IR is the same, so the
                object comes from the ``obj`` namespace;
* ``wide``      a widely imported module (``config``, whose constants most of
                the package reads) changed after a full build;
* ``noop``      nothing changed after a full build.

Best of N rounds (default 3), the rounds interleaved (every situation once
per round, so a loaded host hits all of them alike).  ``--check`` fails when
a target is missed: the no-op build at least ``NOOP_TARGET`` less CPU than
``cold``, one changed leaf body at -O0 at least ``LEAF_TARGET`` less (the
CIR checkers' results of every other function come from the ``check``
namespace; resolve, sema and lowering run again), and the widely imported
module no more than ``WIDE_FLOOR`` more (its constants are folded into most
functions, whose checks then miss).  D-445 and D-446 record the measured
split and the targets.

    uv run python tests/perf/incremental.py [--rounds N] [--check] [--json FILE]
"""

from __future__ import annotations

import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PACKAGE = os.path.join(ROOT, "examples", "packages", "incremental")

NOOP_TARGET = 0.85
LEAF_TARGET = 0.25  # one changed leaf body at -O0: at least this much less than cold (measured 32%; D-446)
WIDE_FLOOR = 0.10  # the widely imported module changed: at most this much more than cold

SITUATIONS = ("cold", "leaf", "comment", "wide", "noop")
LEVELS = (("-O0", []), ("-O2", ["-O2"]))


def cpu_seconds(args: list[str], cwd: str, env: dict[str, str]) -> float:
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    proc = subprocess.run([sys.executable, "-m", "charmi0"] + args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if proc.returncode != 0:
        raise RuntimeError(f"build failed ({proc.returncode}):\n{proc.stdout}{proc.stderr}")
    return (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)


def edit(path: str, old: str, new: str) -> None:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    assert old in text, (path, old)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace(old, new, 1))


def sample(situation: str, flags: list[str], tmp: str) -> float:
    """CPU seconds of one build in ``situation``: a copy of the package, a
    cache of its own, prepared as the situation says."""
    work = os.path.join(tmp, "work")
    xdg = os.path.join(tmp, "xdg")
    for d in (work, xdg):
        shutil.rmtree(d, ignore_errors=True)
    shutil.copytree(PACKAGE, work)
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    env["XDG_CACHE_HOME"] = xdg
    env.pop("CHARMI0_NO_CACHE", None)
    env.pop("CHARMI0_CACHE_ONLY", None)
    env.pop("CHARMI0_PHASE_TIMES", None)
    out = os.path.join(tmp, "exe")
    args = ["build", "-o", out] + flags
    cpu_seconds(args, work, env)  # a full build fills the cache
    if situation == "cold":
        for ns in ("build", "obj", "check"):
            shutil.rmtree(os.path.join(xdg, "charmi0", ns), ignore_errors=True)
    elif situation == "leaf":
        edit(os.path.join(work, "src", "util", "math.charmi"), "pub fn double(x: i32) i32 { x *% 2 }",
             "pub fn double(x: i32) i32 { x *% 2 +% 0 }")
    elif situation == "comment":
        edit(os.path.join(work, "src", "util", "math.charmi"), "pub fn double(x: i32) i32 { x *% 2 }",
             "// the same function\npub fn double(x: i32) i32 { x *% 2 }")
    elif situation == "wide":
        edit(os.path.join(work, "src", "config.charmi"), "pub const SCALE: i32 = 3", "pub const SCALE: i32 = 4")
    return cpu_seconds(args, work, env)


def main(argv: list[str]) -> int:
    rounds = 3
    check = False
    out_json = ""
    i = 0
    while i < len(argv):
        if argv[i] == "--rounds":
            rounds = int(argv[i + 1])
            i += 1
        elif argv[i] == "--check":
            check = True
        elif argv[i] == "--json":
            out_json = argv[i + 1]
            i += 1
        else:
            print(__doc__)
            return 2
        i += 1
    best: dict[tuple[str, str], float] = {}
    tmp = tempfile.mkdtemp(prefix="charmi-incperf-")
    try:
        for _r in range(rounds):
            for level, flags in LEVELS:
                for situation in SITUATIONS:
                    t = sample(situation, flags, tmp)
                    key = (level, situation)
                    if key not in best or t < best[key]:
                        best[key] = t
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"{'':6}" + "".join(f"{s:>9}" for s in SITUATIONS) + f"   (CPU seconds, best of {rounds}; then the saving of leaf, comment, wide, noop vs cold)")
    ok = True
    for level, _flags in LEVELS:
        row = [best[(level, s)] for s in SITUATIONS]
        cold = row[0]
        saved = [1 - row[k] / cold for k in (1, 2, 3, 4)]
        print(f"{level:6}" + "".join(f"{v:9.3f}" for v in row) + "   " + "".join(f"{s:6.0%}" for s in saved))
        if saved[3] < NOOP_TARGET:
            ok = False
            print(f"  no-op {level}: {saved[3]:.0%} saved, target {NOOP_TARGET:.0%}")
        if level == "-O0" and saved[0] < LEAF_TARGET:
            ok = False
            print(f"  leaf {level}: {saved[0]:.0%} saved, target {LEAF_TARGET:.0%}")
        if saved[2] < -WIDE_FLOOR:
            ok = False
            print(f"  wide {level}: {-saved[2]:.0%} slower than cold, at most {WIDE_FLOOR:.0%} allowed")
    if out_json != "":
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump({f"{k[0]} {k[1]}": v for k, v in best.items()}, f, indent=1, sort_keys=True)
    if check and not ok:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
