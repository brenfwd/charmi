# Bootstrapping charmc

Charmi's compiler is `charmc` (Charmi, `charmc/`), self-hosted (spec §8.6); its seed was the Python compiler `charmi0`,
now only the tag `charmi0-seed-1` (the first link of the chain below). This page says how to get from a clean checkout to a `charmc` that built
itself, and how to check that the result is a fixed point.

## Why a seed

A compiler written in its own language needs an existing compiler to build its first binary. The chain's last link
builds `charmc` once (stage 1). From then on `charmc` builds itself: stage 2 is `charmc` built by the stage-1 binary,
stage 3 is `charmc` built by stage 2. If the compiler is deterministic and correct, stage 2 and stage 3 are
byte-identical: the output no longer depends on which compiler produced the compiler (decisions D-1361).

## Prerequisites

* Python 3.12 and [uv](https://docs.astral.sh/uv/) for the seed tag's `charmi0` (llvmlite 0.50.0, installed from
  that tag's own lock; the network is needed only for a cold uv cache) and for the test drivers.
* LLVM 22.1 with its static component libraries, found by `tools/llvm_config.py` (D-470: `CHARMI_LLVM_CONFIG`,
  `llvm-config-22` on PATH, or `~/.local/opt/llvm-22`).  The reference host uses upstream 22.1.0, the version
  llvmlite 0.50.0 carries.  `CHARMI_LLVM_FALLBACK=21` takes 21.1.8 instead: charmc then builds and bootstraps, but
  its objects are not comparable with charmi0's (the divergence classes of D-470).  `charmc` links LLVM
  statically through the `--link-arg` words printed by `tools/llvm_config.py --link static`.
* A C compiler for the link: `$CC`, else `clang`, else `cc`.  `zig cc` also works as `$CC`.
* Verified on x86_64 Linux and on arm64 macOS (macOS 27, Apple clang 21, Homebrew `llvm@22` found by
  `tools/llvm_config.py`, GNU `timeout` from Homebrew coreutils; 2026-11-11).  aarch64 Linux is expected to work but
  has not been verified.  On macOS `scripts/bootstrap_chain.sh` adapts the frozen links (no `--build-id`, `__error`
  for errno, the links at -O2 because of an LLVM -O0 GlobalISel/SelectionDAG disagreement on Darwin; the comments
  there say why), and the memory cap is not applied (no systemd).
* About 8 GB of memory: the seed link (`charmi0` building the seed tree's `charmc`) peaks at 6.2 GB, and every later
  stage at 2.7-2.9 GB (-O0 or -O2).

## From a clean clone

```
uv sync
scripts/bootstrap.sh --level O0
./ci.sh --bootstrap
```

The first command installs the test drivers' dependencies.  The second builds the three stages and compares stages 2 and 3
with `cmp`.  The third does the same at -O2 (the level of the chain's HEAD charmc, D-1872) and then runs tests/run,
tests/reject and tests/test under the stage-2 `charmc`.

`scripts/bootstrap.sh` takes stage 1 from the wasm route (`tests/charmc/wasm_build.py`, "The tests' charmc"
below; on macOS the chain's `tests/charmc/build.py`), then stages 2 and 3 into `build/bootstrap/stage2` and
`build/bootstrap/stage3`, and compares them with `cmp`. It exits 0 only when they are identical. Options:

* `--level O0|O2|Os`: the level of stages 2 and 3 (default `O2`, the release build). Stage 1's level does not
  matter: a deterministic `charmc` gives the same output whatever level it was built at.
* `-g`: debug info in stages 2 and 3.
* `--out DIR`: the output directory (default `build/bootstrap`).
* `--stage1 PATH`: start from an existing `charmc` (`./ci.sh --bootstrap` passes the wasm route's HEAD charmc).

Every stage runs inside a memory-capped systemd scope with a `timeout` (CLAUDE.md); set
`CHARMI_BOOTSTRAP_SCOPE` to change the scope command (an empty value runs without one). The wall time and peak
RSS of each stage go to `build/bootstrap/report.txt`. A stage that ends without its result was killed (memory
cap, timeout, crash) and is reported as such; check `~/.local/state/charmi-rss-guard.log`.

## Using the compiler

`scripts/bootstrap_chain.sh` (or `uv run python tests/charmc/build.py`) links `build/bin/charmi` and `build/bin/charmc`
to HEAD's binary (one program under both names, D-2018); put the directory on `PATH` once and use the language's
name from then on (D-2023):

```
export PATH=$PWD/build/bin:$PATH           # before: CHARMC=$(uv run python tests/charmc/build.py)
charmi new kv && cd kv && charmi run       # before: mkdir -p kv/src, a charmi.toml by hand, $CHARMC run src/main.charmi
charmi test && charmi build -O2            # before: $CHARMC test src/main.charmi; $CHARMC build ... -O2 -o kv
```

The binary finds the standard library through the link (its real path has `std/` above it), so neither `--stdlib`
nor `CHARMI_STDLIB` is needed.

A project that pins its compiler (`charmi toolchain pin`, `toolchain = "HASH"` in its charmi.toml, D-2098) says which
build it wants by the 12 hex digits `charmi --version` prints after `charmc`.  Today the way to get that build is to
check out the commit of this repository it was built from (or the chain link tag whose binary prints it) and run the
command above; installing a toolchain by itself is future work (docs/future.md).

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

The Python-rooted audit path (D-1951): the gates and the tests take HEAD's charmc from the wasm seed ("The wasm
seed" below); tools/master_ci.sh builds it through this chain on the first run of each UTC day and fails as
`chain-audit` unless the two are byte-identical.  HEAD's charmc is built from the Python seed through a recorded
chain of seeds, so the path from Python to HEAD is always known and short:

```
scripts/bootstrap_chain.sh
```

`bootstrap/chain.txt` lists git tags, oldest first.  The first, `charmi0-seed-1`, is the Python seed: the charmi0
in that tag's tree (a `git archive` of the tag, never HEAD's charmi0/) builds that tree's charmc.  Each later tag's
charmc is built by the previous link's charmc; then, when it comes after the last tag, the wasm seed's commit
(`commit` in `bootstrap/charmc.wasm.txt`, D-1953) is the chain's last link, and the last link builds HEAD's charmc.  The charmc links and HEAD's charmc are built at -O2 (D-1872: the tests,
the tools and the next build in the chain run several times faster than an -O0 charmc; the Python seed's charmc
stays at its own -O0).  Links are cached in `~/.cache/charmi-chain/links/<commit>-O2/` (the seed's in
`<commit>/`; a tag never changes; `$CHARMI_CHAIN_LINKS` moves them; every checkout on the host shares them; `CHARMI_CHAIN_LINKS=local` keeps them in
`build/chain/links/`) and
HEAD's charmc in `build/chain/head/<hash>/` (the hash covers the level: `--level O0` builds an -O0 HEAD
beside it).  A cold run
takes about 35 minutes on a busy host (measured 2026-11-11, D-1872, at load 20-25: the seed about 100 s at -O0,
charmc-seed-2 846 s, charmc-seed-3 323 s, charmc-seed-5 249 s and HEAD 401 s at -O2, memory-capped); a warm one only
rebuilds HEAD (3-7 minutes; seconds when charmc's build cache already holds that build).  The charmc the chain
builds for HEAD is byte-identical to the wasm route's and to stage 2 of `scripts/bootstrap.sh`; the daily audit
checks the first.

The rule (D-1953): `charmc/` and `std/` use only what the wasm seed's commit accepts.  Before they first use a
construct it cannot compile (new syntax, a new builtin, a std API its std lacks), refresh the seed ("Refreshing the
seed" below); no `charmc-seed-N` link is cut for it.  The feature lands in two phases:

1. Phase A adds the construct to charmc (and std) without using it in `charmc/` or `std/`; it lands on master.
2. The seed is refreshed on A's master commit: `tools/wasm_seed.py` on that commit, the seed and manifest committed
   on top of it (no change under `charmc/` or `std/`), merged `--no-ff` and never squashed, so the manifest's commit
   stays in master's history.  (A lane may cut it on its own phase-A commit instead, inside one change, when that
   change is merged `--no-ff`: its full gate builds both routes through that commit.)
3. Phase B uses the construct.

Both routes then follow: the wasm route's stage 1 is the seed's commit, and the audit chain ends with that commit.
`./ci.sh --bootstrap` fails as soon as the seed's commit cannot build HEAD, so a missing refresh is found on the commit
that needs it.  Tags are added to `bootstrap/chain.txt` only for the audit: when a refresh replaces a seed whose
commit comes after the last tag, that commit is tagged as the next `charmc-seed-N` and appended in the refresh's own
commit (`tools/wasm_seed.py` says so), because the last tag may not build the new seed's commit.  The refresh from
1c6d0a11 to 16989ce1 (D-1953) needed no tag: 1c6d0a11 comes before charmc-seed-46.

## The wasm seed

A second path from source to HEAD's charmc that needs no Python and no chain: a checked-in WebAssembly build of
charmc and a small C interpreter (decisions D-1948..D-1950, D-1952).

```
sh bootstrap/wasm_bootstrap.sh                      # the interpreter runs the seed (the trust root)
sh bootstrap/wasm_bootstrap.sh --runtime wasmtime   # the same with wasmtime, when it is installed
```

It needs a C compiler (`$CC`, default `cc`), `sh`, `gzip`, `git`, clang (`$CLANG`, default the one beside
llvm-config) and LLVM 22's static libraries (`$LLVM_CONFIG`).  Run it in a memory-capped scope (CLAUDE.md): stage 0
takes about 3 GB.  The seed's linear memory must stay inside wasm32's 4 GiB: a seed of charmc after D-1964 compiles
itself in 2,831 MiB of it (576 MiB of stack), one of 1c6d0a11..ab1036a1 in up to 3,627 MiB (before D-1964 the
seed could not be refreshed past 1c6d0a11).  `CHARMI_MEM_STATS=1` (`--env` for the interpreter) shows the
allocator's peak per stage.  The steps, all under `build/wasm-bootstrap/` (`--out DIR`):

1. `gzip -dc bootstrap/charmc.wasm.gz` and check its sha256 against `bootstrap/charmc.wasm.txt`.
2. Measure the host's C facts the seed cannot ask a preprocessor for (`errno`, the `addchdir` file action,
   `struct stat`, `free_sized`) with `$CC`, and pass them as `$CHARMI_C_FACTS`.
3. Stage 0: build `bootstrap/wasm.c` (one C99 file, the interpreter) with `$CC`; the seed, under it (or wasmtime),
   compiles its own source (`charmc/` and `std/` at the manifest's `commit`, taken with `git archive`) for the host
   triple to LLVM IR (`--emit-llvm-raw=PATH --stop-after=irbuild`; the seed has no LLVM, D-1949).
4. Stage 1: clang compiles the IR (`-O1`) and links it with LLVM: the seed's commit as a native charmc.  Stages 0
   and 1 depend only on the seed, the host's C facts and LLVM, so stage 1 is cached under that key in
   `~/.cache/charmi-chain/wasm-stage1/<key>/charmc` (`$CHARMI_WASM_STAGE1_CACHE`; `--no-cache` rebuilds it).
5. Links and head: stage 1 builds each link of `bootstrap/chain.txt` whose commit comes after the seed's (cached
   by commit in `~/.cache/charmi-chain/wasm-links/<commit>-O2/charmc`, `$CHARMI_WASM_LINKS`; D-1951; since D-1953
   there are none: the seed is refreshed instead), and the last of them (or stage 1, when there is none) builds
   this tree's charmc (`--level`, default -O2, the chain's HEAD
   level).  When `charmc/` and `std/` are the seed's commit's, stage 1 already is HEAD's
   charmc and this step is skipped.
6. Stages 2 and 3: head builds charmc, stage 2 builds it again; they must be byte-identical.  Stage 2 is the same
   file as the chain's HEAD charmc (`tests/charmc/build.py`) at the same level.

`--from-tree` makes stage 0 compile this tree instead of the seed's commit (no cache, no head step): it checks
that the seed can still compile HEAD directly.  Outside a git checkout the script does that by itself.

Wall time on the 16-core development host (2026-11-11, seed of 1c6d0a11, -O2): stage 0 212-413 s under
bootstrap/wasm.c (the high end with other builds running; 2.9 GB peak RSS), 16 s under wasmtime; stage 1
(clang -O1 and the LLVM link) 65-147 s; stages 2 and 3 about 150 s each.  The whole interpreted route took 14.5
minutes; with stage 1 cached it is about 5 minutes (stages 2 and 3 only: 114 and 195 s).  The seed of 16989ce1
(D-1953, load 9-11): stage 0 302 s, stage 1 84 s, head 148 s (no links): 9 minutes cold for `tests/charmc/wasm_build.py`.

### The tests' charmc

`uv run python tests/charmc/wasm_build.py` (ci.sh's `charmc-build` stage) runs `bootstrap/wasm_bootstrap.sh
--stop-after head --out build/wasm-head`: the cached stage 1 builds this tree's charmc at -O2 (with charmc's build
cache, as the chain's HEAD build), and the result is kept in `~/.cache/charmi-chain/wasm-head/<key>/charmc`
(`$CHARMI_WASM_HEAD`; the key is `scripts/chain_hash.py`'s `wasm_head_hash`: charmc/, std/, the level and the
seed's manifest), shared by every checkout on the host.  `tests/compiler.py` names the same file; `$CHARMC`
overrides it and `CHARMI_HEAD_ROUTE=chain` (the default on macOS, where charmi.toml's `--build-id=none` needs the
chain's ld64 fix-up) takes the chain's instead.  Cold (no stage 1 for this seed and host yet) it takes the
interpreted stage 0 plus stage 1 plus one build; warm, one build of HEAD, or nothing when another checkout built
the same tree (measured times: docs/checklists/wasm.md item 9).

The seed is `charmc/src/main_wasm.charmi` (the pipeline on the module's own stack: WASI has no threads) built for
`wasm32-wasi` at -O2: 9,620,934 bytes, 3,200,964 gzipped (the seed of 16989ce1).  `bootstrap/charmc.wasm.txt` records the commit it was built from, the sha256 and
size of the `.wasm`, the size of the `.gz`, and the flags.  `uv run python tools/wasm_seed.py` writes both files
from the current tree with HEAD's charmc (tests/compiler.py's) and the pinned WASI SDK (`tools/wasi_sdk.py`); it is
deterministic (`--twice` builds twice and compares), and `git checkout COMMIT && uv run python tools/wasm_seed.py
--check` rebuilds the recorded seed bit for bit.

### Refreshing the seed

Stage 1 is the seed's commit, so the seed has to compile only its own source; what must keep working is stage 1
building HEAD, which the rule of "The chain" guarantees: `charmc/` and `std/` use only what the seed's commit
accepts, and a new construct refreshes the seed (D-1953).  The seed must fit wasm32's 4 GiB while it compiles
itself: from charmc-seed-41 until D-1964 it did not (docs/backlog.md "wasmswitch"), and the route built the chain's
links after 1c6d0a11.  The seed of 1465e894 (refreshed after wave 14; stage 0 under bootstrap/wasm.c passes, so it fits; the figure below is the 16989ce1 seed's, not re-measured) compiles the same way.  The seed of 16989ce1 (D-1953) compiles itself in 2,835 MiB of linear memory (576 MiB of it stack; the allocator's
peak 1,748 MiB, at the end of `lower`): 1.2 GiB to spare.  Refresh it from master (phase A's
commit `A`, "The chain"):

```
git checkout -b seed-A A
cc=$(uv run python tests/compiler.py)     # HEAD's charmc: the manifest is part of its key, so name it first
uv run python tools/wasm_seed.py          # in the memory cap and charmc-slot (CLAUDE.md); writes the .gz and the manifest
CHARMC=$cc uv run python tools/wasm_seed.py --check     # a second cold build: bit for bit
sh bootstrap/wasm_bootstrap.sh --stop-after 0 --no-cache  # the new seed gets through stage 0 under bootstrap/wasm.c
git add bootstrap/charmc.wasm.gz bootstrap/charmc.wasm.txt && git commit -m "wasm seed: refresh from <A>"
```

If `tools/wasm_seed.py` says the outgoing seed's commit comes after the chain's last link, tag that commit as the
next `charmc-seed-N` (`scripts/seed_check.sh` it first: it is a master commit), push the tag and append it to
`bootstrap/chain.txt` in the same commit.  Merge the branch `--no-ff` (never squash, never rebase the seed commit
away from `A`).

The manifest names the commit the seed was built from; it must stay in master's history (stage 0 takes that commit's
source with `git archive`), so commit the seed on top of it, with no change under `charmc/` or `std/`.  tests/unit/test_wasm.py's SeedTests (`./ci.sh`'s `cross` stage) check the
manifest, that the seed builds and runs a small program and checks its own commit's charmc, and, while `charmc/` and
`std/` are the seed's commit's, that `--check` reproduces it; `sh bootstrap/wasm_bootstrap.sh` is the full check.

## The seed tag

The annotated tag `charmi0-seed-1` names the seed tree: `charmi0/`, `charmc/` and `std/` as they were when charmi0 was
frozen.  charmi0 itself was deleted from HEAD afterwards (D-1477); the tag is all that is left of it, and it is the first
link of `bootstrap/chain.txt`, so `scripts/bootstrap_chain.sh` can still build HEAD's charmc from nothing but Python.
Keep that tag: never delete or move it.  `charmc/` and `std/` stay in the language the wasm seed's commit accepts;
when they need more, refresh the seed ("Refreshing the seed" above).

## Cutting a later seed

Two kinds (D-1951, D-1953).  A refreshed wasm seed ("Refreshing the seed" above) is the one a new construct needs;
afterwards `uv run python tests/charmc/wasm_build.py` (its stage 1 builds HEAD) and `./ci.sh --bootstrap`.

### Cutting a chain link

A chain link is cut only for the audit chain (D-1953): when a seed refresh replaces a seed whose commit comes after
the last link, that commit becomes the next link (tag and append; nothing has to be built by hand, the audit builds
it).  The steps below are the older procedure, still how a link's binary is checked from a `charmc` that built itself:

```
scripts/bootstrap.sh --level O2 --stage1 PATH/TO/previous-seed-charmc --out build/seed-N
```

If stage 2 and stage 3 match, `build/seed-N/stage3/charmc` is `charmc-seed-N`.  Tag the commit `charmc-seed-N`
and keep the binary, or its recipe, where the next bootstrap can find it.  The chain is charmi0-seed-1, then
charmc-seed-2, then charmc-seed-3 and so on.  After that, `charmi0` is needed only to rebuild seed 1 from
source.  Seed 2 is cut (D-1374); the next free number is `charmc-seed-3`.

The exact sequence for one seed (11a item 5; the commit `C` is the last one the current last link can build, and
the one that starts using the new construct is its child):

Seeds are cut only from green commits (D-1480): `C` must be origin's `green` tag (the newest master whose full
tier passed in the post-push master run) or a first-parent ancestor of it -- or a commit of the change that appends
the link (a lane's own implementation commit, which that change's full gate validates by building the chain
through it); `scripts/seed_check.sh C [BASE HEAD]` checks it, and gate.sh refuses any other link.

```
scripts/seed_check.sh C                             # C is green (exit 0), else wait for the master run
git tag -a charmc-seed-N C -m "charmc-seed-N: the last commit before <construct>"
git push origin charmc-seed-N                       # the tag first: other clones fetch it with `git fetch --tags`
echo charmc-seed-N >> bootstrap/chain.txt           # in the same commit that starts using the construct
./ci.sh --bootstrap                                 # builds the chain (the new link from the previous one), stage 2 == stage 3
```

A clone without tags (`git clone --no-tags`, a shallow clone) fails in `scripts/bootstrap_chain.sh` with "unknown
ref"; `git fetch --tags` fixes it.

## Packagers

The identity check holds only with the pinned static LLVM (22.1.0) and the controls above.  A distribution build
against a shared or different LLVM produces a working `charmc` whose bytes differ from the reference.  Stage 2 ==
stage 3 still holds within that build, since both stages link the same LLVM.

## Measurements

See D-1361 for the first fixed point (2026-11-08), D-1363 to D-1365 for the -O2, -g, moved-checkout and
repeated runs and their wall times and memory.
