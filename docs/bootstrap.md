# Bootstrapping charmc

Charmi has two compilers. `charmi0` (Python, `charmi0/`) is the seed; `charmc` (Charmi, `charmc/`) is the
self-hosted compiler (spec §8.6). This page says how to get from a clean checkout to a `charmc` that built
itself, and how to check that the result is a fixed point.

## Why a seed

A compiler written in its own language needs an existing compiler to build its first binary. `charmi0` builds
`charmc` once (stage 1). From then on `charmc` builds itself: stage 2 is `charmc` built by the stage-1 binary,
stage 3 is `charmc` built by stage 2. If the compiler is deterministic and correct, stage 2 and stage 3 are
byte-identical: the output no longer depends on which compiler produced the compiler (decisions D-1361).

## Prerequisites

* Python 3.12 and [uv](https://docs.astral.sh/uv/) (for `charmi0`; `uv sync` once, network only for a cold cache).
* The pinned static LLVM that `tools/llvm_config.py` finds (decisions of phase 8a/8w); `charmc` links it
  statically through `--link-arg` words printed by `tools/llvm_config.py --link static`.
* A C compiler for the link: `$CC`, else `clang`, else `cc`.
* Verified on x86_64 Linux. aarch64 Linux is expected to work but unverified; macOS is deferred.
* About 8 GB of memory: stage 1 (`charmi0` building `charmc`) peaks at 6.2 GB, stages 2 and 3 at 2.4 GB (-O0).

## From a clean clone

```
uv sync
scripts/bootstrap.sh --level O0
```

`scripts/bootstrap.sh` builds stage 1 with `charmi0` (8b's cache in `build/charmc/<hash>/charmc`, reused when
`charmc/`, `std/` and `charmi0/` are unchanged), then stages 2 and 3 into `build/bootstrap/stage2` and
`build/bootstrap/stage3`, and compares them with `cmp`. It exits 0 only when they are identical. Options:

* `--level O0|O2|Os`: the level of stages 2 and 3 (default `O2`, the release build). Stage 1's level does not
  matter: a deterministic `charmc` gives the same output whatever level it was built at.
* `-g`: debug info in stages 2 and 3.
* `--out DIR`: the output directory (default `build/bootstrap`).
* `--stage1 PATH`: start from an existing `charmc` (skipping `charmi0`); this is how a later seed is cut.

Every stage runs inside a memory-capped systemd scope with a `timeout` (CLAUDE.md); set
`CHARMI_BOOTSTRAP_SCOPE` to change the scope command (an empty value runs without one). The wall time and peak
RSS of each stage go to `build/bootstrap/report.txt`. A stage that ends without its result was killed (memory
cap, timeout, crash) and is reported as such; check `~/.local/state/charmi-rss-guard.log`.

## What makes the stages identical

* The same source tree (`charmc/`, `std/`) and the same static LLVM.
* A scrubbed environment for stages 2 and 3: `env -i PATH HOME TMPDIR CC LC_ALL=C TZ=UTC`.
* The generic CPU (never `--cpu native`).
* `charmc` itself is deterministic: no hash-order iteration in emitted output, no time stamps, no absolute
  paths in a binary built without `-g`.

## When they differ

`scripts/bootstrap.sh` prints the first differing byte and whether the pre-optimization IR (`charmc.ll`, written by
the same run) differs. If the IR differs, the difference is in the front end or the IR builder: diff the two
`charmc.ll` files and find the first differing function. If the IR is identical, it is in code generation or the
link.

## Measurements

See decisions D-1361 for the first fixed point (2026-11-08) and its wall times and memory.
