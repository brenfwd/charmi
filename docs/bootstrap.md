# Bootstrapping charmc

Charmi's compiler is `charmc` (Charmi, `charmc/`), self-hosted (spec §8.6).  Its one seed is a WebAssembly build of
`charmc`, a release asset of this repository ("The wasm seed" below).  This page says how to get from a clean clone to
a `charmc` that built itself, what that needs, how long it takes, and how to check that the result is a fixed point.

## Why a seed

A compiler written in its own language needs an existing compiler to build its first binary.  The wasm seed's stage 1
builds `charmc` once.  From then on `charmc` builds itself: stage 2 is `charmc` built by HEAD's charmc, stage 3 is
`charmc` built by stage 2.  If the compiler is deterministic and correct, stage 2 and stage 3 are byte-identical: the
output no longer depends on which compiler produced the compiler.

## Prerequisites

* [uv](https://docs.astral.sh/uv/): it brings Python 3.12 and the pinned cmake and ninja the build tools use.
* An LLVM 22 release with clang and lld, found by `tools/llvm_config.py`: `CHARMI_LLVM_CONFIG`, `llvm-config-22` on
  `PATH`, `~/.local/opt/llvm-22`, or Homebrew's `llvm@22` on macOS.  Without one, `make install` stops at `make deps`
  with "missing: LLVM 22".  The host LLVM supplies only tools: `charmc` links the LLVM that `make vendored` builds.
* A C compiler: `$CC`, else `clang`, else `cc`.
* zig 0.14: LLVM-libc is built with its kernel headers and linker.
* git, and network access once (the seed and the pinned sources are downloaded).
* Optional: wasmtime.  It runs the seed in about a minute where the bundled C interpreter (`bootstrap/wasm.c`)
  takes several (the table below).

Every Linux program, `charmc` included, links statically against LLVM-libc; on macOS only libSystem.  Run builds
inside a memory cap (8 GB): `./x` does, through the `charmi.slice` systemd scope (Linux).

## From a clean clone

```
uv sync
make vendored                         # LLVM-libc, libc++, aws-lc, SQLite, ... and a static LLVM
make compiler                         # the seed builds HEAD's charmc: build/bin/charmc
./x bootstrap --verify --level O0     # stages 2 and 3, compared with cmp
./x bootstrap                         # the new compiler, charmi, from the seed ("The frozen bootstrap")
make install                          # copy the compiler and std; link charmi and charmc into ~/.local/bin
```

`make vendored` (`tools/vendored.py`) builds from pinned, sha256-checked sources (`third_party/deps.toml`):
LLVM-libc, libc++ (two profiles), aws-lc, SQLite, zlib, zstd, BLAKE2, wamr, libjpeg-turbo, lz4, and LLVM, clang and
lld as static libraries from a pinned llvm-project commit.  Results are cached under `~/.cache/charmc` and
`~/.cache/charmi/deps`, keyed by recipe hashes, so a second run is a no-op.  `make install` runs it first;
`make` alone only builds the compiler.

`make compiler` fetches the seed and builds HEAD's `charmc` (`build/bin/charmc`; cached).  `./x bootstrap --verify`
then builds stages 2 and 3 and compares them.  `./ci.sh --bootstrap` does the same at -O2 (the level of the tests'
HEAD charmc) and then runs tests/run, tests/reject and tests/test under the stage-2 `charmc`.

`make install` copies the compiler and a snapshot of std to `<prefix>/share/charmi/<build>/` and links
`<prefix>/bin/charmi` and `charmc` to it (default prefix `~/.local`; three builds are kept: `tools/install.py`).

### How long it takes

Measured on a 16-core x86-64 Linux host, from a fresh clone, with wasmtime:

| Step | Time |
|---|---|
| `make vendored` (cold; later runs are cached) | 24 min |
| stage 0: the seed compiles its own commit's source to LLVM IR | 50 s |
| stage 1: clang compiles that IR and links it (the seed's commit as a native compiler) | 142 s |
| head: stage 1 compiles this tree | 127 s |
| `make compiler` in all | 5 min 20 s |

Stage 1 and the head compiler are cached in `~/.cache/charmi-chain`.  Without wasmtime, stage 0 under the bundled C
interpreter took 605 s on the same machine (with other work running).  Stages 2 and 3 (`--verify`) take about
130 s each.  The seed's own peak while it checks its own commit (`CHARMI_MEM_STATS=1`): 2.3 GiB of its 4 GiB, with
the syntax trees freed before `lower` (also for `charmc check`).

## Checking the fixed point

`bootstrap/verify.sh` takes stage 1 from the wasm seed (`tests/charmc/wasm_build.py`, "The tests' charmc" below),
then builds stages 2 and 3 into `build/bootstrap/stage2` and `build/bootstrap/stage3`, and compares them with `cmp`
(the executables and the pre-optimization IR).  It exits 0 only when they are identical.  `./x bootstrap --verify`
passes its options through:

* `--level O0|O2|Os`: the level of stages 2 and 3 (default `O2`, the release build).  Stage 1's level does not
  matter: a deterministic `charmc` gives the same output whatever level it was built at.
* `-g`: debug info in stages 2 and 3.
* `--out DIR`: the output directory (default `build/bootstrap`).
* `--stage1 PATH`: start from an existing `charmc` (`./ci.sh --bootstrap` passes the wasm route's HEAD charmc).
* `--stage2-only`: build stage 2 and stop.
* `--keep`: accepted and ignored; the stage directories are always kept.

Every stage runs inside a memory-capped systemd scope with a `timeout`; set `CHARMI_BOOTSTRAP_SCOPE` to change the
scope command (an empty value runs without one).  The wall time and peak RSS of each stage go to
`build/bootstrap/report.txt`.  A stage that ends without its result was killed (memory cap, timeout, crash) and is
reported as such; exit status 137 is a memory kill.

### What makes the stages identical

* The same source tree (`charmc/`, `std/`) and the same static LLVM.
* A scrubbed environment for stages 2 and 3: `env -i PATH HOME TMPDIR CC LC_ALL=C TZ=UTC`.
* The generic CPU (never `--cpu native`).
* `charmc` itself is deterministic: no hash-order iteration in emitted output, no time stamps, no absolute
  paths in a binary built without `-g`.

### When they differ

`bootstrap/verify.sh` prints the first differing byte and whether the pre-optimization IR (`charmc.ll`, written by
the same run) differs.  If the IR differs, the difference is in the front end or the IR builder: diff the two
`charmc.ll` files and find the first differing function (`tools/bootstrap_diff.py STAGE_A STAGE_B` does it).  If the
IR is identical, it is in code generation or the link.

## Using the compiler

`uv run python tests/charmc/wasm_build.py` links `build/bin/charmi` and `build/bin/charmc` to HEAD's binary (one
program under both names); put the directory on `PATH` once and use the language's name from then on:

```
export PATH=$PWD/build/bin:$PATH
charmi new kv && cd kv && charmi run
charmi test && charmi build -O2
```

The binary finds the standard library through the link (its real path has `std/` above it), so neither `--stdlib`
nor `CHARMI_STDLIB` is needed.

A project that pins its compiler (`charmi toolchain pin`, `toolchain = "HASH"` in its charmi.toml) says which
build it wants by the 12 hex digits `charmi --version` prints after `charmc`.  Today the way to get that build is to
check out the commit of this repository it was built from and run the command above; installing a toolchain by
itself is future work (docs/future.md).

## The rule: a feature lands in two phases

The tests take HEAD's charmc from the wasm seed ("The wasm seed" below): its stage 1 is the seed's commit as a
native compiler, and that builds HEAD.  So `charmc/` and `std/` use only what the wasm seed's commit accepts.  Before
they first use a construct it cannot compile (new syntax, a new builtin, a std API its std lacks), refresh the seed
("Refreshing the seed" below).  The feature lands in two phases:

1. Phase A adds the construct to charmc (and std) without using it in `charmc/` or `std/`.
2. The seed is refreshed on A's commit: `tools/wasm_seed.py` on that commit, the seed pinned and the manifest
   committed on top of it (no change under `charmc/` or `std/`), merged with a merge commit and never squashed, so the
   manifest's commit stays in the history.
3. Phase B uses the construct.

`./ci.sh --bootstrap` fails as soon as the seed's commit cannot build HEAD, and `./x preflight` checks `charmc/` and
`std/` with the seed's stage 1, so a missing refresh is found on the commit that needs it.

## The wasm seed

The only seed: a WebAssembly build of charmc and a small C interpreter, so the path from source to HEAD's charmc
needs nothing but a C compiler, clang and LLVM.

```
sh bootstrap/wasm_bootstrap.sh                      # wasmtime when it is on PATH, else the interpreter
sh bootstrap/wasm_bootstrap.sh --runtime interp     # the C interpreter runs the seed (the trust root)
sh bootstrap/wasm_bootstrap.sh --runtime wasmtime   # wasmtime (a third-party binary)
```

It needs a C compiler (`$CC`, default `cc`), `sh`, `gzip`, `git`, clang (`$CLANG`, default the one beside
llvm-config) and LLVM 22's static libraries (`$LLVM_CONFIG`; `$CHARMI_LLVM_LINK_ARGS` replaces the link words it
computes).  Run it in a memory-capped scope.  The seed's linear memory must stay inside wasm32's 4 GiB while it
compiles itself; `CHARMI_MEM_STATS=1` (`--env` for the interpreter) shows the allocator's peak per stage.

The seed is not in git: it is the asset `charmc.wasm.gz` of a GitHub release `seed-<key>` (`<key>` is the first 12
hex digits of the hash of `charmc/` and `std/` it was built from), pinned (url and sha256) by the `[seed]` entry of
`third_party/deps.toml` like aws-lc.  `./x deps fetch seed` (and `make vendored`, and the bootstrap itself) downloads
it once, checks the sha256 and keeps it in the deps cache (`~/.cache/charmi/deps/seed-<sha256[:12]>/`,
`$CHARMI_DEPS_CACHE`); a mismatch is fatal.  `$CHARMI_SEED_GZ` names another file instead (an offline copy, a seed
just built).  `bootstrap/charmc.wasm.txt`, the manifest, stays in git.

The steps, all under `build/wasm-bootstrap/` (`--out DIR`):

1. Fetch the seed (above), `gzip -dc` it and check its sha256 against `bootstrap/charmc.wasm.txt`.
2. Measure the host's C facts the seed cannot ask a preprocessor for (`errno`, the `addchdir` file action,
   `struct stat`, `free_sized`) with `$CC`, and pass them as `$CHARMI_C_FACTS`.
3. Stage 0: build `bootstrap/wasm.c` (one C99 file, the interpreter) with `$CC`; the seed, under it (or wasmtime),
   compiles its own source (`charmc/` and `std/` at the manifest's `commit`, taken with `git archive`) for the host
   triple to LLVM IR (`--emit-llvm-raw=PATH --stop-after=irbuild`; the seed has no LLVM).
4. Stage 1: clang compiles the IR (`-O1`) and links it with LLVM: the seed's commit as a native charmc.  Stages 0
   and 1 depend only on the seed, the host's C facts and LLVM, so stage 1 is cached under that key in
   `~/.cache/charmi-chain/wasm-stage1/<key>/charmc` (`$CHARMI_WASM_STAGE1_CACHE`; `--no-cache` rebuilds it).
5. Head: stage 1 builds this tree's charmc (`--level`, default -O2, the tests' level).  When `charmc/` and `std/`
   are the seed's commit's, stage 1 already is HEAD's charmc and this step is skipped.
6. Stages 2 and 3: head builds charmc, stage 2 builds it again; they must be byte-identical.  Stage 2 is the same
   file as the tests' HEAD charmc (`tests/charmc/wasm_build.py`) at the same level, unless a change since the seed's
   commit alters the code charmc makes of itself (head is compiled by the seed's codegen, stage 2 by HEAD's): then
   `./ci.sh --bootstrap` prints a NOTE, builds stage 3 and runs the stage-2 corpus, and the next seed refresh
   restores the equality.

Options: `--out DIR`, `--runtime auto|interp|wasmtime` (or `$CHARMI_WASM_RUNTIME`), `--level O0|O2`,
`--stop-after 0|1|head`, `--no-cache`, `--print-stage1` (print the cached stage-1 charmc this tree's seed maps to, and
exit).  `--from-tree` makes stage 0 compile this tree instead of the seed's commit (no cache, no head step): it checks
that the seed can still compile HEAD directly.  Outside a git checkout the script does that by itself.

### The tests' charmc

`uv run python tests/charmc/wasm_build.py` (ci.sh's `charmc-build` stage) runs `bootstrap/wasm_bootstrap.sh
--stop-after head --out build/wasm-head`: the cached stage 1 builds this tree's charmc at -O2 (with charmc's build
cache), and the result is kept in `~/.cache/charmi-chain/wasm-head/<key>/charmc` (`$CHARMI_WASM_HEAD`; the key is
`tools/chain_hash.py`'s `wasm_head_hash`: charmc/, std/, the level and the seed's manifest), shared by every checkout
on the host.  `tests/compiler.py` names the same file; `$CHARMC` overrides it.  Cold (no stage 1 for this seed and
host yet) it takes stage 0 plus stage 1 plus one build; warm, one build of HEAD, or nothing when another checkout
built the same tree.

The seed is `charmc/src/main_wasm.charmi` (the pipeline on the module's own stack: WASI has no threads) built for
`wasm32-wasi` at -O2 and linked in process by charmc's lld against LLVM-libc for wasm32.  `bootstrap/charmc.wasm.txt`
records the commit it was built from, the hash of `charmc/` and `std/`, the sha256 and size of the `.wasm`, the size of
the `.gz`, and the flags.  `uv run python tools/wasm_seed.py` writes the `.gz` (not in git) and the manifest from the
current tree with HEAD's charmc (tests/compiler.py's); it is deterministic (`--twice` builds twice and compares), and
`git checkout COMMIT && uv run python tools/wasm_seed.py --check` rebuilds the recorded seed bit for bit.

### Refreshing the seed

Stage 1 is the seed's commit, so the seed has to compile only its own source; what must keep working is stage 1
building HEAD, which the rule above guarantees.  The seed must fit wasm32's 4 GiB while it compiles itself.  Refresh
it from a clean commit `A` on which the tests pass (phase A's commit, "The rule" above).  `./x seed-step` runs the
steps below (`--no-upload`, `--no-commit` and `--skip-warm` leave out the upload, the commit and the stage-1
warm-up):

```
git checkout -b seed-A A
cc=$(uv run python tests/compiler.py)     # HEAD's charmc: the manifest is part of its key, so name it first
uv run python tools/wasm_seed.py          # writes bootstrap/charmc.wasm.gz and the manifest
CHARMC=$cc uv run python tools/wasm_seed.py --check     # a second cold build: bit for bit
CHARMI_SEED_GZ=bootstrap/charmc.wasm.gz sh bootstrap/wasm_bootstrap.sh --stop-after 0 --no-cache  # stage 0 under wasm.c
gh release create seed-<key> bootstrap/charmc.wasm.gz --target <A>   # the asset deps.toml will name
# third_party/deps.toml [seed]: version = <key>, url (.../download/seed-<key>/charmc.wasm.gz), sha256 of the .gz
git add bootstrap/charmc.wasm.txt third_party/deps.toml && git commit -m "wasm seed: refresh from <A>"
```

Merge the branch with a merge commit (never squash, never rebase the seed commit away from `A`).

The manifest names the commit the seed was built from; it must stay in the history (stage 0 takes that commit's
source with `git archive`), so commit the seed on top of it, with no change under `charmc/` or `std/`.
tests/unit/test_wasm.py's SeedTests check the manifest, that the seed builds and runs a small program and checks its
own commit's charmc, and, while `charmc/` and `std/` are the seed's commit's, that `--check` reproduces it;
`sh bootstrap/wasm_bootstrap.sh` is the full check.

## The frozen bootstrap

The new compiler (`charmi`, charmc2/) is written in Charmi and replaces charmc.  Once the cut-over deletes charmc/,
nothing in HEAD can be built by the seed directly, so the path from nothing goes through one frozen commit:

```
./x bootstrap          # seed -> old compiler (pinned commit) -> its charmc2 -> this tree's charmi, stage 2 == stage 3
./x bootstrap --pin    # the same, then stage 2 becomes this host's pinned stage 0 (below)
./x bootstrap --old    # only the old compiler; prints its path
```

1. **old**: the wasm seed builds stage 1 (above), and stage 1 builds charmc/ and std/ of the **bootstrap commit**,
   `third_party/deps.toml [bootstrap]` (a `fetch = "git"` pin: the last commit with charmc/).  Its sources are taken
   with `git archive` into `~/.cache/charmi-chain/bootstrap/src-<commit>` (fetched from origin when the clone lacks
   the commit); the checkout is never touched.  `sh bootstrap/wasm_bootstrap.sh --stop-after head --head-src DIR`
   is the step itself.
2. **boot**: that old compiler builds the same commit's charmc2/ with the same commit's std/, so a later std/ that
   the old compiler would refuse never stops the chain.
3. **stages 1-3**: boot builds this tree's charmc2 (stage 1, native backend), which builds itself twice; the
   command exits 0 only when stages 2 and 3 are byte-identical (`build/bootstrap/stage{1,2,3}-native`).

Steps 1 and 2 are cached in `~/.cache/charmi-chain/bootstrap/<key>/` (`charmc`, `charmi`, each beside its sha256,
used only when the entry is this user's and the bytes still match), keyed by the commit, the seed's stage 1 (which
names the seed, the host's C facts and LLVM) and the recipe; stages 1-3 always run, with the build cache off (its key is the compiler's bytes, so a cached stage 3 would replay stage 2).

Measured on a 16-core x86-64 Linux host (2026-12-19, shared with other builds), `make vendored` done:

| Step | Time |
|---|---|
| seed stages 0 and 1 (above; cached after the first run) | about 3 min |
| old: stage 1 builds the bootstrap commit's charmc at -O2 (cold) | 23 min |
| boot: the old compiler builds charmc2 (cold) | 2 min |
| stages 1, 2, 3 (each uncached: `CHARMI_NO_CACHE=1`) | 10 + 8 + 7 min |
| `./x bootstrap` from nothing | about 53 min; 26 min with old and boot cached |

**Stage 0 day to day.**  `./x next build` and `./x next selfhost` (and `./x next fmt`, which builds
build/next/charmc first) build charmc2 with stage 0, the first of: the pinned stage 0, `third_party/deps.toml [stage0-HOST]` (`stage0-x86_64-linux`, ...: one gzip'd `charmi`, a release asset fetched and
sha256-checked into the deps cache like the seed, unpacked once into the chain cache); `$CHARMC` (an old compiler);
the chain's old compiler (step 1, built when missing).  A pin that cannot be fetched is said and skipped.
`./x next check` and `./x next test` still use the installed old compiler until the cut-over.

**Refreshing the pin.**  `./x bootstrap --pin` writes `build/bootstrap/charmi-HOST.gz` (gzip with mtime 0), sets
`[stage0-HOST]` (version: HEAD's commit; url: the release asset `stage0-<version>/charmi-HOST.gz`; sha256), adopts
the file into the deps cache (so this host uses it before the asset is published) and prints the `gh release create`
command that publishes it.  Refresh it when charmc2 starts using something the pinned stage 0 refuses: the same two
phases as the seed ("The rule: a feature lands in two phases").  tests/unit/test_xcli_stage0.py covers the cache,
the stage-0 order, the pin round trip and the stage 2 == stage 3 verdict.

## Packagers

The identity check holds only with the pinned static LLVM (the one `make vendored` builds) and the controls above.  A
distribution build against a shared or different LLVM produces a working `charmc` whose bytes differ from the
reference.  Stage 2 == stage 3 still holds within that build, since both stages link the same LLVM.
