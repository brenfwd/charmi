# Bootstrapping charmi

Charmi's compiler is `charmi` (Charmi, `compiler/`), self-hosted (spec §8.6).  Two prebuilt starting points exist:
the **pinned stage 0**, a native `charmi` that builds the tree day to day, and the **frozen bootstrap**, a chain that
starts from a WebAssembly seed and reaches `charmi` from nothing.  This page says how to get from a clean clone to a
`charmi` that built itself, what that needs, how long it takes, and how to check that the result is a fixed point.

## Why a bootstrap

A compiler written in its own language needs an existing compiler to build its first binary.  The frozen bootstrap
builds `charmi` once from a seed.  From then on `charmi` builds itself: stage 2 is `charmi` built by the first
build of this tree, stage 3 is `charmi` built by stage 2.  If the compiler is deterministic and correct, stage 2 and
stage 3 are byte-identical: the output no longer depends on which compiler produced the compiler.

## Prerequisites

* [uv](https://docs.astral.sh/uv/): it brings Python 3.12 and the pinned cmake and ninja the build tools use.
* An LLVM 22 release with clang and lld, found by `tools/llvm_config.py`: `CHARMI_LLVM_CONFIG`, `llvm-config-22` on
  `PATH`, `~/.local/opt/llvm-22`, or Homebrew's `llvm@22` on macOS.  Without one, `make install` stops at `make deps`
  with "missing: LLVM 22".  The host LLVM supplies only tools: `charmi` links the LLVM that `make vendored` builds.
* A C compiler: `$CC`, else `clang`, else `cc`.
* zig 0.14: LLVM-libc is built with its kernel headers and linker.
* git, and network access once (stage 0, the seed and the pinned sources are downloaded).
* Optional: wasmtime.  It runs the seed in about a minute where the bundled C interpreter (`bootstrap/wasm.c`)
  takes several (the table below).

Every Linux program, `charmi` included, links statically against LLVM-libc; on macOS only libSystem.  Run builds
inside a memory cap (8 GB): `./x` does, through the `charmi.slice` systemd scope (Linux).

## From a clean clone

```
uv sync
make vendored                         # LLVM-libc, libc++, aws-lc, SQLite, ... and a static LLVM
make compiler                         # stage 0 builds this tree: build/bin/charmi
./x bootstrap                         # the same from the seed; stage 2 == stage 3
make install                          # copy the compiler and std; link charmi into ~/.local/bin
```

`make vendored` (`tools/vendored.py`) builds from pinned, sha256-checked sources (`third_party/deps.toml`):
LLVM-libc, libc++ (two profiles), aws-lc, SQLite, zlib, zstd, BLAKE2, wamr, libjpeg-turbo, lz4, and LLVM, clang and
lld as static libraries from a pinned llvm-project commit.  Results are cached under `~/.cache/charmc` and
`~/.cache/charmi/deps`, keyed by recipe hashes, so a second run is a no-op.  `make install` runs it first;
`make` alone only builds the compiler.

`make compiler` (`./x build`) fetches the pinned stage 0 and builds `compiler/` into `build/bin/charmi`.
`./x bootstrap` starts from the seed instead and checks the fixed point ("The frozen bootstrap" below).

`make install` copies the compiler and a snapshot of std to `<prefix>/share/charmi/<build>/` and links
`<prefix>/bin/charmi` to it (default prefix `~/.local`; three builds are kept: `tools/install.py`).

## Checking the fixed point

`./x bootstrap` builds stage 1 from the boot compiler, then stages 2 and 3 into `build/bootstrap/stage{1,2,3}-native`,
and compares stages 2 and 3 with `cmp`.  It exits 0 only when they are identical.  `./x selfhost [--backend
native|llvm]` runs the same check from stage 0, and `./x selfbuild` builds the tree with its own compiler.

Every stage runs inside a memory-capped systemd scope with a `timeout`; set `CHARMI_BOOTSTRAP_SCOPE` to change the
scope command (an empty value runs without one).  A stage that ends without its result was killed (memory cap,
timeout, crash) and is reported as such; exit status 137 is a memory kill.

### What makes the stages identical

* The same source tree (`compiler/`, `std/`) and the same static LLVM.
* A scrubbed environment for the stages: `env -i PATH HOME TMPDIR CC LC_ALL=C TZ=UTC`.
* The generic CPU (never `--cpu native`).
* `charmi` itself is deterministic: no hash-order iteration in emitted output, no time stamps, no absolute
  paths in a binary built without `-g`.

### When they differ

Compare the two stage binaries and the IR they produced; `tools/bootstrap_diff.py STAGE_A STAGE_B` prints the first
differing byte and function.  If the IR differs, the difference is in the front end or the IR builder; if the IR is
identical, it is in code generation or the link.

## Using the compiler

Put `build/bin` on `PATH` once and use the language's name from then on:

```
export PATH=$PWD/build/bin:$PATH
charmi new kv && cd kv && charmi run
charmi test && charmi build -O2
```

The binary finds the standard library through its path (its real path has `std/` above it), so neither `--stdlib`
nor `CHARMI_STDLIB` is needed.

A project that pins its compiler (`charmi toolchain pin`, `toolchain = "HASH"` in its charmi.toml) says which
build it wants by the 12 hex digits `charmi --version` prints.  Today the way to get that build is to
check out the commit of this repository it was built from and run the command above; installing a toolchain by
itself is future work (docs/future.md).

## The rule: a feature lands after a stage-0 re-pin

`./x build`, `./x check`, `./x test` and `./x selfhost` build this tree with the pinned stage 0.  So `compiler/` and
`std/` use only what the pinned stage 0 accepts.  Before they first use a construct it cannot compile (new syntax, a
new builtin, a std API its std lacks), re-pin stage 0 ("Refreshing the pin" below).  The feature lands in two phases:

1. Phase A adds the construct to the compiler (and std) without using it in `compiler/` or `std/`.
2. Stage 0 is re-pinned on A's commit (`./x bootstrap --pin`).
3. Phase B uses the construct.

`./x preflight` and `./x check` fail as soon as stage 0 cannot compile the tree, so a missing re-pin is found on the
commit that needs it.

## The wasm seed

The first link of the frozen bootstrap: a WebAssembly build of the old compiler (`charmc`) and a small C interpreter,
so the path to a native compiler needs nothing but a C compiler, clang and LLVM.  The seed is frozen: it builds only
the pinned bootstrap commit's old compiler.

```
sh bootstrap/wasm_bootstrap.sh                      # wasmtime when it is on PATH, else the interpreter
sh bootstrap/wasm_bootstrap.sh --runtime interp     # the C interpreter runs the seed (the trust root)
sh bootstrap/wasm_bootstrap.sh --runtime wasmtime   # wasmtime (a third-party binary)
```

It needs a C compiler (`$CC`, default `cc`), `sh`, `gzip`, `git`, clang (`$CLANG`, default the one beside
llvm-config) and LLVM 22's static libraries (`$LLVM_CONFIG`; `$CHARMI_LLVM_LINK_ARGS` replaces the link words it
computes).  Run it in a memory-capped scope.  The seed's linear memory must stay inside wasm32's 4 GiB while it
compiles itself; `CHARMI_MEM_STATS=1` (`--env` for the interpreter) shows the allocator's peak per stage.

The seed is not in git: it is the asset `charmc.wasm.gz` of a GitHub release, pinned (url and sha256) by the `[seed]`
entry of `third_party/deps.toml` like aws-lc.  `./x deps fetch seed` (and `make vendored`, and the bootstrap itself)
downloads it once, checks the sha256 and keeps it in the deps cache (`~/.cache/charmi/deps/seed-<sha256[:12]>/`,
`$CHARMI_DEPS_CACHE`); a mismatch is fatal.  `$CHARMI_SEED_GZ` names another file instead (an offline copy).
`bootstrap/charmc.wasm.txt`, the manifest, stays in git: it records the commit the seed was built from, the hash of
that commit's sources, the sha256 and size of the `.wasm`, the size of the `.gz`, and the flags.

The steps, all under `build/wasm-bootstrap/` (`--out DIR`):

1. Fetch the seed (above), `gzip -dc` it and check its sha256 against `bootstrap/charmc.wasm.txt`.
2. Measure the host's C facts the seed cannot ask a preprocessor for (`errno`, the `addchdir` file action,
   `struct stat`, `free_sized`) with `$CC`, and pass them as `$CHARMI_C_FACTS`.
3. Stage 0: build `bootstrap/wasm.c` (one C99 file, the interpreter) with `$CC`; the seed, under it (or wasmtime),
   compiles its own source (the manifest's `commit`, taken with `git archive`) for the host triple to LLVM IR
   (`--emit-llvm-raw=PATH --stop-after=irbuild`; the seed has no LLVM).
4. Stage 1: clang compiles the IR (`-O1`) and links it with LLVM: the seed's commit as a native compiler.  Stages 0
   and 1 depend only on the seed, the host's C facts and LLVM, so stage 1 is cached under that key in
   `~/.cache/charmi-chain/wasm-stage1/<key>/charmc` (`$CHARMI_WASM_STAGE1_CACHE`; `--no-cache` rebuilds it).
5. Head: stage 1 builds the sources named by `--head-src DIR`.

Options: `--out DIR`, `--runtime auto|interp|wasmtime` (or `$CHARMI_WASM_RUNTIME`), `--level O0|O2`,
`--stop-after 0|1|head`, `--no-cache`, `--head-src DIR`, `--print-stage1` (print the cached stage-1 compiler this
seed maps to, and exit).

## The frozen bootstrap

The path from nothing goes through one frozen commit:

```
./x bootstrap          # seed -> old compiler (pinned commit) -> its charmi -> this tree's charmi, stage 2 == stage 3
./x bootstrap --pin    # the same, then an -O2 build by stage 2 becomes this host's pinned stage 0 (below)
./x bootstrap --old    # only the old compiler; prints its path
```

1. **old**: the wasm seed builds stage 1 (above), and stage 1 builds the old compiler and std of the **bootstrap
   commit**, `third_party/deps.toml [bootstrap]` (a `fetch = "git"` pin).  Its sources are taken with `git archive`
   into `~/.cache/charmi-chain/bootstrap/src-<commit>` (fetched from origin when the clone lacks the commit); the
   checkout is never touched.  `sh bootstrap/wasm_bootstrap.sh --stop-after head --head-src DIR` is the step itself.
2. **boot**: that old compiler builds the same commit's new compiler (`charmc2/` there, its `charmi`) with the same
   commit's std/, so a later std/ that the old compiler would refuse never stops the chain.
3. **steps**: `third_party/deps.toml [bootstrap-step-1]`, `[bootstrap-step-2]`, ... are later commits.  The compiler
   before it builds each one's `charmi`, with that commit's std/.  When stage 1 fails because the last compiler of the
   chain refuses this tree, add a step: a commit it still builds and whose `charmi` builds the tree (the commit of the
   pinned stage 0, `[stage0-HOST]`'s version, is one).
4. **stages 1-3**: the last of these builds this tree's `charmi` (stage 1, native backend), which builds itself
   twice; the command exits 0 only when stages 2 and 3 are byte-identical (`build/bootstrap/stage{1,2,3}-native`).

Steps 1 to 3 are cached in `~/.cache/charmi-chain/bootstrap/<key>/` (`charmc`, `charmi`, each beside its sha256,
used only when the entry is this user's and the bytes still match), keyed by the commit, the recipe and what builds
it: the seed's stage 1 (which names the seed, the host's C facts and LLVM), or for a step the compiler before it.
Stages 1-3 always run, with the build cache off (its key is the compiler's bytes, so a cached stage 3 would replay
stage 2).

Measured on a 16-core x86-64 Linux host, `make vendored` done:

| Step | Time |
|---|---|
| `make vendored` (cold; later runs are cached) | 24 min |
| seed stages 0 and 1 (above; cached after the first run) | about 3 min |
| old: stage 1 builds the bootstrap commit's old compiler at -O2 (cold) | 23 min |
| boot: the old compiler builds `charmi` (cold) | 2 min |
| each step (cold) | about 10 min |
| stages 1, 2, 3 (each uncached: `CHARMI_NO_CACHE=1`) | 10 + 8 + 7 min |
| `./x bootstrap` from nothing | about 53 min; 26 min with old and boot cached |
| `make compiler` with a pinned stage 0 | a few minutes |

Without wasmtime, the seed's stage 0 under the bundled C interpreter takes about ten minutes where wasmtime takes
one.

**Stage 0 day to day.**  `./x build`, `./x check`, `./x test`, `./x selfhost` and `./x fmt` (which builds
build/bin/charmi first) use stage 0: the pinned stage 0, `third_party/deps.toml [stage0-HOST]`
(`stage0-x86_64-linux`, ...: one gzip'd `charmi`, a release asset fetched and sha256-checked into the deps cache like
the seed, unpacked once into the chain cache), else the chain's last compiler (step 3, built when missing).  A pin that
cannot be fetched is said and skipped.

### Refreshing the pin

After stage 2 == stage 3, `./x bootstrap --pin` has stage 2 build the tree once more at `-O2`.  That `charmi` is the pin:
it builds the compiler over four times faster than stage 2, which the native back end compiles at `-O0`.  It is pinned
only when the `compiler/` it builds natively is byte-identical to stage 2.  The command writes
`build/bootstrap/charmi-HOST.gz` (gzip with mtime 0), sets `[stage0-HOST]` (version:
HEAD's commit; url: the release asset `stage0-<version>/charmi-HOST.gz`; sha256), adopts the file into the deps cache
(so this host uses it before the asset is published) and prints the `gh release create` command that publishes it.
Refresh it when `compiler/` or `std/` starts using something the pinned stage 0 refuses ("The rule: a feature lands
after a stage-0 re-pin").  After a re-pin, `./x lint` names every workaround whose natural form the new pin accepts
(`compiler/WORKAROUNDS.md`): retire it in the same change.  Once the tree uses something only the new pin accepts, add
the pin's commit as the next `[bootstrap-step-N]`, so that the chain from the seed still reaches the tree.  tests/unit/test_xcli_stage0.py covers the cache, the stage-0 order, the pin round trip and
the stage 2 == stage 3 verdict.

## Packagers

The identity check holds only with the pinned static LLVM (the one `make vendored` builds) and the controls above.  A
distribution build against a shared or different LLVM produces a working `charmi` whose bytes differ from the
reference.  Stage 2 == stage 3 still holds within that build, since both stages link the same LLVM.
