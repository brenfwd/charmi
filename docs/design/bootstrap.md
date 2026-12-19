# Bootstrap

Charmi is self-hosting: `charmi` is written in Charmi.  A fresh clone has no `charmi` binary, so something
already built must compile the first one.  This document says what that something is, how often it changes, and
why.

## The rules

- **One frozen seed.**  The seed is the old compiler (`charmc`) compiled for `wasm32-wasi` at `-O2`, with no LLVM
  linked in.  It is a release asset (`charmc.wasm.gz`), not a file in git: `third_party/deps.toml` pins its URL and
  sha256, and it is fetched into `~/.cache/charmi/deps`.  `bootstrap/charmc.wasm.txt` is its manifest: the commit it
  was built from, the sha256 and size of the module, the flags.  The seed never changes: it builds one pinned
  commit's old compiler and nothing else.
- **The seed does one job**: `build --emit-llvm-raw=PATH --stop-after=irbuild`, which writes a program's LLVM IR as
  text.  The IR writer is plain Charmi, so the seed needs no LLVM; the LLVM C API symbols are left undefined and
  become traps that no path reaches.
- **The chain.**  `bootstrap/wasm_bootstrap.sh` is one POSIX sh script.  Stage 0 runs the seed, under a small C
  interpreter (`bootstrap/wasm.c`) or `wasmtime`, to compile the seed's own commit to IR for the host.  Stage 1
  compiles that IR with clang and links LLVM's static libraries.  Stage 1 builds the old compiler of the
  `[bootstrap]` commit pinned in `third_party/deps.toml`; that compiler builds the same commit's new compiler;
  and that builds this tree's `charmi`, which builds itself twice.  `./x bootstrap` succeeds only when the last two
  builds are byte-identical.  It needs `cc`, `sh`, `git`, `gzip`, clang and LLVM's static libraries, and `python3` and
  the network once to fetch the seed.
- **Stage 1 is a function of the seed.**  Because stage 0 compiles the seed's commit rather than the working tree,
  stage 1 depends only on the seed, the host's C facts and LLVM.  It is cached under the seed's hash, so the slow
  interpreted run is paid once per seed and host.
- **Day to day, stage 0 is a pinned native `charmi`.**  `third_party/deps.toml [stage0-HOST]` pins a prebuilt
  `charmi` per host (a release asset, sha256-checked).  `./x build`, `./x check`, `./x test` and `./x selfhost` use it
  to build this tree, so nobody runs the chain for an ordinary change.
- **Reproducible.**  The stage 2 and 3 builds run in a scrubbed environment (`env -i`, `LC_ALL=C`, `TZ=UTC`), so equal
  inputs give equal bytes.
- **Source stays in the pinned stage 0's language.**  `compiler/` and `std/` use only what the pinned stage 0
  accepts.  A construct they need lands in two phases: phase A teaches the compiler the construct and nothing in
  `compiler/` or `std/` uses it; stage 0 is re-pinned on a green commit (`./x bootstrap --pin`); phase B then uses
  it.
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

**Why a frozen commit between the seed and HEAD.**  The seed can always compile its own source; it cannot promise to
compile a newer one.  Compiling its own commit with the seed, then building the pinned bootstrap commit with that
native result, removes the requirement that the seed understand HEAD, and the seed never needs a refresh.  The same
split is Rust's `cfg(bootstrap)`: new features wait until the next re-pin.

**Why a pinned stage 0.**  The full chain takes about an hour from nothing.  A pinned native `charmi` makes the
everyday build minutes, and the chain stays the one route that trusts nothing but the seed.

**Why a fixed point.**  If `charmi` built by itself differs from `charmi` built by that build, the compiler's
output depends on something other than its source (a hash seed, a timestamp, a path).  Requiring stage 2 equal to
stage 3 turns every such leak into a failure the first time it happens.

## Alternatives rejected

- **A Python compiler as the root.**  A second implementation of the whole
  language, with every rule written twice; the parity between the two is a standing cost.
- **A chain of seeds.**  A language change that the compiler wanted to use, or any change to a name or byte it emits
  for its own build, would need a new link built from the previous one, and the chain only grows.  One frozen seed,
  one pinned commit and a re-pinnable stage 0 replace the links.
- **Download the previous release.**  Needs the network and a trusted host at build time, and ties a commit to a
  release that may not exist yet.  Rust does this, with a six-week cadence that Charmi cannot assume.  The pinned
  stage 0 is the same idea for the everyday build only; the chain stays available.

## Consequences

- A change that uses a new language construct inside `compiler/` or `std/` is two landings, with a stage-0 re-pin
  between them.
- The seed is a 5 MB download pinned by hash and never refreshed; the stage-0 pin is a per-host release asset that
  changes when the compiler starts using something the previous pin refuses.
- `charmi` is the only compiler in the tree.  Generated files (code tables, goldens, usage text) are plain sources
  edited by hand or regenerated by a script, since no other implementation exists.

## What would change the answer

- A wasm interpreter too slow for stage 0 (it is minutes at `-O2`; `wasmtime` is the fast path).
- The seed's memory outgrowing wasm32; the answer would be wasm64 or splitting the stage, not a native seed.
- A reproducible-builds requirement for distributions that forbids a checked-in binary: the answer would then be
  a documented source-only route from an older release.
