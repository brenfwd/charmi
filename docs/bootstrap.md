# Bootstrapping charmc

Charmi's compiler is `charmc` (Charmi, `charmc/`), self-hosted (spec §8.6).  Its one seed is the checked-in wasm
seed, `bootstrap/charmc.wasm.gz` ("The wasm seed" below; D-3353).  This page says how to get from a clean checkout to
a `charmc` that built itself, and how to check that the result is a fixed point.

## Why a seed

A compiler written in its own language needs an existing compiler to build its first binary.  The wasm seed's stage 1
builds `charmc` once.  From then on `charmc` builds itself: stage 2 is `charmc` built by HEAD's charmc, stage 3 is
`charmc` built by stage 2.  If the compiler is deterministic and correct, stage 2 and stage 3 are byte-identical: the
output no longer depends on which compiler produced the compiler (decisions D-1361).

## Prerequisites

* Python 3.12 and [uv](https://docs.astral.sh/uv/) for the test drivers.
* LLVM 22.1 with its static component libraries, found by `tools/llvm_config.py` (D-470: `CHARMI_LLVM_CONFIG`,
  `llvm-config-22` on PATH, or `~/.local/opt/llvm-22`).  The reference host uses upstream 22.1.0.
  `CHARMI_LLVM_FALLBACK=21` takes 21.1.8 instead.  `charmc` links LLVM statically through the `--link-arg` words
  printed by `tools/llvm_config.py --link static`.
* A C compiler for the link: `$CC`, else `clang`, else `cc`.  `zig cc` also works as `$CC`.
* Verified on x86_64 Linux and on arm64 macOS (macOS 27, Apple clang 21, Homebrew `llvm@22` found by
  `tools/llvm_config.py`, GNU `timeout` from Homebrew coreutils; 2026-11-11).  aarch64 Linux is expected to work but
  has not been verified.  On macOS the memory cap is not applied (no systemd).
* About 8 GB of memory: stage 0 takes about 3 GB, and every later stage 2.7-2.9 GB (-O0 or -O2).

## From a clean clone

```
uv sync
./x bootstrap
./x bootstrap --verify --level O0
./ci.sh --bootstrap
```

The first command installs the test drivers' dependencies.  The second fetches the seed and builds HEAD's `charmc`
(`build/bin/charmc`; one command, cached).  The third builds the three stages and compares stages 2 and 3
with `cmp`.  The fourth does the same at -O2 (the level of the tests' HEAD charmc, D-1872) and then runs tests/run,
tests/reject and tests/test under the stage-2 `charmc`.

`bootstrap/verify.sh` takes stage 1 from the wasm seed (`tests/charmc/wasm_build.py`, "The tests' charmc"
below), then stages 2 and 3 into `build/bootstrap/stage2` and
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

`uv run python tests/charmc/wasm_build.py` links `build/bin/charmi` and `build/bin/charmc`
to HEAD's binary (one program under both names, D-2018); put the directory on `PATH` once and use the language's
name from then on (D-2023):

```
export PATH=$PWD/build/bin:$PATH           # before: CHARMC=$(uv run python tests/compiler.py)
charmi new kv && cd kv && charmi run       # before: mkdir -p kv/src, a charmi.toml by hand, $CHARMC run src/main.charmi
charmi test && charmi build -O2            # before: $CHARMC test src/main.charmi; $CHARMC build ... -O2 -o kv
```

The binary finds the standard library through the link (its real path has `std/` above it), so neither `--stdlib`
nor `CHARMI_STDLIB` is needed.

A project that pins its compiler (`charmi toolchain pin`, `toolchain = "HASH"` in its charmi.toml, D-2098) says which
build it wants by the 12 hex digits `charmi --version` prints after `charmc`.  Today the way to get that build is to
check out the commit of this repository it was built from and run the command above; installing a toolchain by
itself is future work (docs/future.md).

## What makes the stages identical

* The same source tree (`charmc/`, `std/`) and the same static LLVM.
* A scrubbed environment for stages 2 and 3: `env -i PATH HOME TMPDIR CC LC_ALL=C TZ=UTC`.
* The generic CPU (never `--cpu native`).
* `charmc` itself is deterministic: no hash-order iteration in emitted output, no time stamps, no absolute
  paths in a binary built without `-g`.

## When they differ

`bootstrap/verify.sh` prints the first differing byte and whether the pre-optimization IR (`charmc.ll`, written by
the same run) differs. If the IR differs, the difference is in the front end or the IR builder: diff the two
`charmc.ll` files and find the first differing function. If the IR is identical, it is in code generation or the
link.

## The rule: phase A, seed refresh, phase B

The gates and the tests take HEAD's charmc from the wasm seed ("The wasm seed" below): its stage 1 is the seed's
commit as a native compiler, and that builds HEAD.  So `charmc/` and `std/` use only what the wasm seed's commit
accepts (D-1953).  Before they first use a construct it cannot compile (new syntax, a new builtin, a std API its std
lacks), refresh the seed ("Refreshing the seed" below).  The feature lands in two phases:

1. Phase A adds the construct to charmc (and std) without using it in `charmc/` or `std/`; it lands on master.
2. The seed is refreshed on A's master commit: `tools/wasm_seed.py` on that commit, the seed and manifest committed
   on top of it (no change under `charmc/` or `std/`), merged `--no-ff` and never squashed, so the manifest's commit
   stays in master's history.  (A lane may cut it on its own phase-A commit instead, inside one change, when that
   change is merged `--no-ff`: its full gate builds HEAD through that commit.)
3. Phase B uses the construct.

`./ci.sh --bootstrap` fails as soon as the seed's commit cannot build HEAD, and `./x preflight` checks `charmc/` and
`std/` with the seed's stage 1, so a missing refresh is found on the commit that needs it.
## The wasm seed

The only seed (D-3353): a WebAssembly build of charmc and a small C interpreter, so the path from source
to HEAD's charmc needs nothing but a C compiler, clang and LLVM (decisions D-1948..D-1950, D-1952).

```
sh bootstrap/wasm_bootstrap.sh                      # the interpreter runs the seed (the trust root)
sh bootstrap/wasm_bootstrap.sh --runtime wasmtime   # the same with wasmtime, when it is installed
```

It needs a C compiler (`$CC`, default `cc`), `sh`, `gzip`, `git`, clang (`$CLANG`, default the one beside
llvm-config) and LLVM 22's static libraries (`$LLVM_CONFIG`).  Run it in a memory-capped scope (CLAUDE.md): stage 0
takes about 3 GB.  The seed's linear memory must stay inside wasm32's 4 GiB: a seed of charmc after D-1964 compiles
itself in 2,831 MiB of it (576 MiB of stack), one of 1c6d0a11..ab1036a1 in up to 3,627 MiB (before D-1964 the
seed could not be refreshed past 1c6d0a11).  `CHARMI_MEM_STATS=1` (`--env` for the interpreter) shows the
allocator's peak per stage.

The seed is not in git: each one is the asset `charmc.wasm.gz` of a GitHub release `seed-<short sha>`, pinned (url
and sha256) by the `seed` entry of `third_party/deps.toml` like aws-lc.  `./x deps fetch seed` (and `make vendored`,
and the bootstrap itself) downloads it once, checks the sha256 and keeps it in the deps cache
(`~/.cache/charmi/deps/seed-<sha256[:12]>/`, `$CHARMI_DEPS_CACHE`); a mismatch is fatal.  `$CHARMI_SEED_GZ` names
another file instead (an offline copy, a seed just built).  `bootstrap/charmc.wasm.txt`, the manifest, stays in git.
The seeds before the first release asset are still in history as `bootstrap/charmc.wasm.gz`.

The steps, all under `build/wasm-bootstrap/` (`--out DIR`):

1. Fetch the seed (above), `gzip -dc` it and check its sha256 against `bootstrap/charmc.wasm.txt`.
2. Measure the host's C facts the seed cannot ask a preprocessor for (`errno`, the `addchdir` file action,
   `struct stat`, `free_sized`) with `$CC`, and pass them as `$CHARMI_C_FACTS`.
3. Stage 0: build `bootstrap/wasm.c` (one C99 file, the interpreter) with `$CC`; the seed, under it (or wasmtime),
   compiles its own source (`charmc/` and `std/` at the manifest's `commit`, taken with `git archive`) for the host
   triple to LLVM IR (`--emit-llvm-raw=PATH --stop-after=irbuild`; the seed has no LLVM, D-1949).
4. Stage 1: clang compiles the IR (`-O1`) and links it with LLVM: the seed's commit as a native charmc.  Stages 0
   and 1 depend only on the seed, the host's C facts and LLVM, so stage 1 is cached under that key in
   `~/.cache/charmi-chain/wasm-stage1/<key>/charmc` (`$CHARMI_WASM_STAGE1_CACHE`; `--no-cache` rebuilds it).
5. Head: stage 1 builds this tree's charmc (`--level`, default -O2, the tests' level).  When `charmc/` and `std/`
   are the seed's commit's, stage 1 already is HEAD's charmc and this step is skipped.
6. Stages 2 and 3: head builds charmc, stage 2 builds it again; they must be byte-identical.  Stage 2 is the same
   file as the tests' HEAD charmc (`tests/charmc/wasm_build.py`) at the same level, unless a change since the seed's
   commit alters the code charmc makes of itself (head is compiled by the seed's codegen, stage 2 by HEAD's): then
   `./ci.sh --bootstrap` prints a NOTE, builds stage 3 and runs the stage-2 corpus, and the next seed refresh
   restores the equality (decision bootstrap-codegen-shift).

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
cache), and the result is kept in `~/.cache/charmi-chain/wasm-head/<key>/charmc` (the directory keeps its historical
name; `$CHARMI_WASM_HEAD`; the key is `tools/chain_hash.py`'s `wasm_head_hash`: charmc/, std/, the level and the
seed's manifest), shared by every checkout on the host.  `tests/compiler.py` names the same file; `$CHARMC`
overrides it.  Cold (no stage 1 for this seed and host yet) it takes the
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
building HEAD, which the rule above guarantees: `charmc/` and `std/` use only what the seed's commit accepts, and a
new construct refreshes the seed (D-1953).  The seed must fit wasm32's 4 GiB while it compiles itself: until D-1964
it did not (docs/backlog.md "wasmswitch").  The seed of 16989ce1 (D-1953) compiles itself in 2,835 MiB of linear
memory (576 MiB of it stack; the allocator's peak 1,748 MiB, at the end of `lower`): 1.2 GiB to spare.  Refresh it
from master (phase A's commit `A`, "The rule" above; `./x seed-step` runs the steps below):

```
git checkout -b seed-A A
cc=$(uv run python tests/compiler.py)     # HEAD's charmc: the manifest is part of its key, so name it first
uv run python tools/wasm_seed.py          # in the memory cap and charmc-slot (CLAUDE.md); writes the .gz and the manifest
CHARMC=$cc uv run python tools/wasm_seed.py --check     # a second cold build: bit for bit
CHARMI_SEED_GZ=bootstrap/charmc.wasm.gz sh bootstrap/wasm_bootstrap.sh --stop-after 0 --no-cache  # stage 0 under wasm.c
gh release create seed-<A short> bootstrap/charmc.wasm.gz --target <A>   # the asset deps.toml will name
# third_party/deps.toml [seed]: version, url (.../download/seed-<A short>/charmc.wasm.gz), sha256 of the .gz
git add bootstrap/charmc.wasm.txt third_party/deps.toml && git commit -m "wasm seed: refresh from <A>"
```

Merge the branch `--no-ff` (never squash, never rebase the seed commit away from `A`).  Cut it only from a green
commit (master-ci's `green` tag, D-1480).

The manifest names the commit the seed was built from; it must stay in master's history (stage 0 takes that commit's
source with `git archive`), so commit the seed on top of it, with no change under `charmc/` or `std/`.  tests/unit/test_wasm.py's SeedTests (`./ci.sh`'s `cross` stage) check the
manifest, that the seed builds and runs a small program and checks its own commit's charmc, and, while `charmc/` and
`std/` are the seed's commit's, that `--check` reproduces it; `sh bootstrap/wasm_bootstrap.sh` is the full check.

## History: the Python seed and the audit chain

Until 2026-11-16 a second, Python-rooted path also built HEAD's charmc: the deleted Python compiler `charmi0` (the
annotated tag `charmi0-seed-1`) built its tree's charmc, and each tag of `bootstrap/chain.txt` (`charmc-seed-2` ..
`charmc-seed-N`) built the next, up to the wasm seed's commit; master-ci compared the result with the wasm route's
once a day.  That audit chain is retired (D-3353): the wasm seed is the only seed.  The tags are kept in git as
history (never delete or move them), but nothing builds or checks them any more.
## Packagers

The identity check holds only with the pinned static LLVM (22.1.0) and the controls above.  A distribution build
against a shared or different LLVM produces a working `charmc` whose bytes differ from the reference.  Stage 2 ==
stage 3 still holds within that build, since both stages link the same LLVM.

## Measurements

See D-1361 for the first fixed point (2026-11-08), D-1363 to D-1365 for the -O2, -g, moved-checkout and
repeated runs and their wall times and memory.
