# Bootstrap

Charmi is self-hosting: `charmc` is written in Charmi.  A fresh clone has no `charmc` binary, so something
already built must compile the first one.  This document says what that something is, how often it changes, and
why.

## The rules

- **One seed.**  The seed is `charmc` compiled for `wasm32-wasi` at `-O2`, with no LLVM linked in.
  It is a release asset (`charmc.wasm.gz`), not a file in git: `third_party/deps.toml` pins its URL and sha256, and
  it is fetched into `~/.cache/charmi/deps`.  `bootstrap/charmc.wasm.txt` is its manifest: the commit it was built
  from, the sha256 and size of the module, the flags.  Nothing else seeds a build.
- **The seed does one job**: `build --emit-llvm-raw=PATH --stop-after=irbuild`, which writes a program's LLVM IR as
  text.  The IR writer is plain Charmi, so the seed needs no LLVM; the LLVM C API symbols are left undefined and
  become traps that no path reaches.
- **Stages.**  `bootstrap/wasm_bootstrap.sh` is one POSIX sh script.  Stage 0 runs the seed, under a small C
  interpreter (`bootstrap/wasm.c`) or `wasmtime`, to compile the seed's own commit (`git archive COMMIT charmc std`)
  to IR for the host.  Stage 1 compiles that IR with clang and links LLVM's static libraries.  Stage 1 then builds
  HEAD, and stages 2 and 3 build `charmc` with itself; the script succeeds only when stages 2 and 3 are
  byte-identical.  It needs `cc`, `sh`, `git`, `gzip`, clang and LLVM's static libraries, and `python3` and the network
  once to
  fetch the seed; no chain of earlier compilers.
- **Stage 1 is a function of the seed.**  Because stage 0 compiles the seed's commit rather than the working tree,
  stage 1 depends only on the seed, the host's C facts and LLVM.  It is cached under the seed's hash, so the slow
  interpreted run is paid once per seed and host.
- **The seed's output equals native `charmc`'s.**  Stage 0's IR for `charmc` is byte-identical to HEAD's
  `--emit-llvm-raw` given the same C facts, and a test checks a small program on every run.
- **Reproducible.**  `tools/wasm_seed.py --check` rebuilds the seed from its commit and compares it with the
  manifest bit for bit (same commit, same compiler, pinned WASI SDK), while `charmc/` and `std/` still match the
  seed's commit.  The stage 2 and 3 builds run in a scrubbed environment (`env -i`, `LC_ALL=C`, `TZ=UTC`), so equal
  inputs give equal bytes.
- **Source stays in the seed's language.**  `charmc/` and `std/` use only what the seed's commit accepts.  A
  construct they need lands in two phases: phase A teaches the compiler the construct and nothing in `charmc/` or
  `std/` uses it; the seed is refreshed on a green commit; phase B then uses it.  The manifest's commit stays in the
  trunk's history, which stage 0's `git archive` reads.
- **C facts come from the host.**  Values a native build reads from C headers (`errno` numbers, `struct stat`
  layout, a spawn file action) cannot come from a wasm module.  The script measures them with `$CC` and passes them
  in `CHARMI_C_FACTS`.

## Why

**Why a seed at all.**  A compiler that compiles itself needs a first binary.  Every choice is some trust in a
starting point; the question is how small and checkable it is.

**Why wasm.**  A wasm module runs the same on every host, needs only a small interpreter (a few thousand lines of
C, or any wasm runtime), and cannot depend on the host's libc or LLVM version.  A native binary would be one per
OS and architecture, each a separate artifact to trust and refresh.  Zig keeps a `zig1.wasm` seed for the same
reason.

**Why IR only.**  The seed only has to write IR.  Leaving LLVM out keeps the module small (about 15 MB, 5 MB
compressed) and its memory inside wasm32's 4 GiB.  The comptime evaluator's recursion bound is lower on wasm32
(4096 for value comparison and pattern matching) and the module links with a 448 MiB stack.

**Why stage 0 builds the seed's commit, not HEAD.**  The seed can always compile its own source; it cannot
promise to compile a newer one.  Compiling its own commit with the seed, then using that native result to build
HEAD, removes the requirement that the seed understand HEAD.  The same split is Rust's `cfg(bootstrap)`: new
features wait until the next refresh.

**Why a fixed point.**  If `charmc` built by itself differs from `charmc` built by that build, the compiler's
output depends on something other than its source (a hash seed, a timestamp, a path).  Requiring stage 2 equal to
stage 3 turns every such leak into a failure the first time it happens.

## Alternatives rejected

- **A Python compiler as the root.**  A second implementation of the whole
  language, with every rule written twice; the parity between the two is a standing cost.
- **A chain of seeds.**  A language change that `charmc/` wanted to use, or any change to
  a name or byte `charmc` emits for its own build, would need a new link built from the previous one, and the chain
  only grows.  The wasm seed replaces the links with a refresh: one artifact, replaced when needed.
- **Download the previous release.**  Needs the network and a trusted host at build time, and ties a commit to a
  release that may not exist yet.  Rust does this, with a six-week cadence that Charmi cannot assume.

## Consequences

- A change that uses a new language construct inside `charmc/` or `std/` is two landings, with a seed refresh
  between them.  A refresh requires that nothing in `charmc/` or `std/` changed between the
  seed's commit and the refresh, and the manifest's tree hash must match.
- A codegen change since the seed is a note in the bootstrap run, not a failure: the seed predates it by design.
- The seed is a 5 MB download pinned by hash.  Refreshes are rare enough that this is cheaper than a chain.
- `charmc` is the only compiler.  Generated files (code tables, goldens, usage text) are plain sources edited by
  hand, since no other implementation exists to regenerate them.

## What would change the answer

- A wasm interpreter too slow for stage 0 (it is minutes at `-O2`; `wasmtime` is the fast path).
- The seed's memory outgrowing wasm32; the answer would be wasm64 or splitting the stage, not a native seed.
- A reproducible-builds requirement for distributions that forbids a checked-in binary: the answer would then be
  a documented source-only route from an older release.
