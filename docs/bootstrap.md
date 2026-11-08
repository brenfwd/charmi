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

* Python 3.12 and [uv](https://docs.astral.sh/uv/) for `charmi0`; `uv sync` installs llvmlite 0.50.0 (the network is
  needed only for a cold uv cache; `uv sync --offline` works afterwards).
* LLVM 22.1 with its static component libraries, found by `tools/llvm_config.py` (D-470: `CHARMI_LLVM_CONFIG`,
  `llvm-config-22` on PATH, or `~/.local/opt/llvm-22`).  The reference host uses upstream 22.1.0, the version
  llvmlite 0.50.0 carries.  `CHARMI_LLVM_FALLBACK=21` takes 21.1.8 instead: charmc then builds and bootstraps, but
  its objects are not comparable with charmi0's (the divergence classes of D-470).  `charmc` links LLVM
  statically through the `--link-arg` words printed by `tools/llvm_config.py --link static`.
* A C compiler for the link: `$CC`, else `clang`, else `cc`.  `zig cc` also works as `$CC`.
* Verified on x86_64 Linux.  aarch64 Linux is expected to work but has not been verified; macOS is deferred.
* About 8 GB of memory: stage 1 (`charmi0` building `charmc`) peaks at 6.2 GB, and stages 2 and 3 at 2.4 GB (-O0).

## From a clean clone

```
uv sync
scripts/bootstrap.sh --level O0
./ci.sh --bootstrap
```

The first command installs charmi0's dependencies.  The second builds the three stages and compares stages 2 and 3
with `cmp`.  The third does the same at -O0 and then runs tests/run, tests/reject and tests/test under the stage-2
`charmc`.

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

## The chain

HEAD's charmc is built from the Python seed through a recorded chain of seeds, so the path from Python to HEAD
is always known and short:

```
scripts/bootstrap_chain.sh
```

`bootstrap/chain.txt` lists git tags, oldest first.  The first, `charmi0-seed-1`, is the Python seed: the charmi0
in that tag's tree (a `git archive` of the tag, never HEAD's charmi0/) builds that tree's charmc.  Each later tag's
charmc is built by the previous link's charmc, and the last link builds HEAD's charmc.  Links are cached in
`build/chain/links/<commit>/` (a tag never changes) and HEAD's charmc in `build/chain/head/<hash>/`.  A cold run
takes about 6 minutes (the seed 108 s, HEAD 268 s at -O0); a warm one only rebuilds HEAD.  The charmc the chain
builds for HEAD is byte-identical to stage 2 of `scripts/bootstrap.sh`, and `./ci.sh --bootstrap` checks that.

The rule: before charmc's source first uses a construct that the last link cannot compile (new syntax, a new
builtin, a std API the link's std lacks), tag the last commit that the last link can still build as
`charmc-seed-N` (the next number), push the tag and append it to `bootstrap/chain.txt` in the same change that
starts using the construct.  `./ci.sh --bootstrap` fails as soon as the last link cannot build HEAD, so a missing
link is found on the commit that needs it.

## The freeze: charmi0 is the seed

The annotated tag `charmi0-seed-1` names the seed tree: `charmi0/`, `charmc/` and `std/` as they were when the
freeze was cut.  From then on:

* `charmi0/`, apart from `lsp/` and `fmt/`, changes only to keep the seed building, or to fix a wrong-code or
  crash bug that the seed build hits.  Such a commit carries a `Seed-fix: REASON` trailer.
* `charmi0/lsp/` and `charmi0/fmt/` (the language server and the formatter, which still run on charmi0) take bug
  fixes with a `Tooling-fix: REASON` trailer (a `Seed-fix` trailer is accepted too).
* Language work, new error codes and new language decisions go to `charmc` only.  A test that only `charmc`
  passes carries `// expect-compiler: charmc`: charmi0 runs count it as `skipped (charmc-only)`, never as a pass.
* `charmc/` and `std/` stay in the language the seed accepts (the CI's charmi0 build of charmc and `charmi0 test
  std` check this), until a later seed is cut.

`tools/check_frozen.py` enforces the trailers on every commit since the tag, in every CI tier.  It warns about
uncommitted `charmi0/` changes.  With `--table` it prints the table below, and the check fails when the
committed table is out of date.

<!-- seed-fix table (tools/check_frozen.py --table) -->
| trailer | reason | commit |
|---|---|---|
| (none yet) | | |
<!-- end seed-fix table -->

## Cutting a later seed

Once `charmc` must use a feature that `charmi0` lacks, cut a new seed from a `charmc` that built itself:

```
scripts/bootstrap.sh --level O2 --stage1 PATH/TO/previous-seed-charmc --out build/seed-N
```

If stage 2 and stage 3 match, `build/seed-N/stage3/charmc` is `charmc-seed-N`.  Tag the commit `charmc-seed-N`
and keep the binary, or its recipe, where the next bootstrap can find it.  The chain is charmi0-seed-1, then
charmc-seed-2, then charmc-seed-3 and so on.  After that, `charmi0` is needed only to rebuild seed 1 from
source.  No such seed has been cut yet.

## Packagers

The identity check holds only with the pinned static LLVM (22.1.0) and the controls above.  A distribution build
against a shared or different LLVM produces a working `charmc` whose bytes differ from the reference.  Stage 2 ==
stage 3 still holds within that build, since both stages link the same LLVM.

## Measurements

See D-1361 for the first fixed point (2026-11-08), D-1363 to D-1365 for the -O2, -g, moved-checkout and
repeated runs and their wall times and memory.
