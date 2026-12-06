# Charmi at a glance

**What it is:** an ahead-of-time compiled systems language (LLVM backend) that reads like Zig, has Rust-like
semantics, and adds: **no panics** (arithmetic, indexing and recursion proven safe or handled explicitly), **linear
types** (files, sockets, locks consumed exactly once; leaks are compile errors), **no lifetime annotations** (a
returned reference comes from a parameter), checked units via `distinct` types, ranges, and all I/O through one
linear `Env` value. The compiler `charmc` is written in Charmi and is self-hosting (stage 2 == stage 3 at -O0/-O2/-g).
The user-facing CLI is `charmi` (build, check, test, run, fuzz, vendor, tree, target, cache ...).

## Repo map
- `charmc/src/` — the compiler (~234 files) by stage: `frontend/` (lexer, parser, resolve), `sema/` (incl. `ct/`
  comptime), `middle/` (cir, lower), `checkers/` (linearity, borrow, ranges), `backend/` (codegen, llvmir),
  `build/` (driver, packages, build cache, `deps`, `mvs`, `workspace`, `affected`), `tools/` (audit, bindgen, docgen,
  fix, package commands), `lsp/`, `fmt/`, `support/`, `codes.charmi` (error-code table).
- `std/` — standard library (io, collections, json, crypto, compress, pipe, testing, build ...).
- `bootstrap/` — the trust root: `charmc.wasm.gz` seed + `charmc.wasm.txt` manifest (seed commit), `wasm.c`
  interpreter.  The only seed (D-3353); the old `charmi0-seed-1` / `charmc-seed-N` tags are history.
- `tests/` — `run/`, `reject/`, `test/` corpus (`tests/run_tests.py`), `unit/`, `charmc/` (goldens in
  `tests/charmc/goldens/dumps/`), `lsp/`, `minecraft/`, `backlog/` (repros).
- `examples/` — numbered teaching programs, plus larger ones: `minecraft/` (a server: the main real-code testbed for
  ergonomics), `protobuf/` (goal: all translation inside a macro, fully DRY), network demos.
- `editors/vscode/` — extension; the LSP also runs as WASI wasm (`bundle_server.py`, web build).
- `docs/` — `spec/` (chapter 11 = phase/slice tracker), `decisions.md` (D-NNNN log, ~24k lines), `backlog.md`, `std/`,
  `internals/`, `idioms.md`, `bootstrap.md`, `lsp.md`, `checklists/` (~150 slice checklists), ergonomics write-ups.
- `tools/` — `affected.py` (path → CI stages, `--gate`), `irhash.py` (IR-hash oracle for cross/static),
  `wasm_seed.py`, `master_ci.sh`, `ci_remote*.sh`, `llvm_config.py`, and `coord/` (`./x` helpers: `gate.sh`,
  `gatepush.sh`, `merge_queue.py`, `clean_wave.py`, `seed_step.py`, `rebase_auto.sh`, `regen.sh`, `decisions.py`,
  `publish_o2.sh`, `charmc-slot`).

## Build and bootstrap
- D-1951/1953: the checked-in wasm seed's stage 1 (cached per seed in `~/.cache/charmi-chain/wasm-stage1`) builds
  HEAD at -O2 (`tests/charmc/wasm_build.py`, cached by tree hash in `wasm-head`). So `charmc/` and `std/` may use only
  what the seed's commit accepts. A new feature lands in two phases: **A** adds it, the seed is refreshed on A's trunk
  commit, **B** uses it.
- Inner loop: `./x check` (type-check `charmc/src/main.charmi`), `./x dev` (`-O0` dev build into `build/dev/charmc` via
  `tools/coord/devbuild.sh`), `./x test` (uses `build/dev/charmc` when present), `./x preflight`.
- LLVM tracks tip of tree via pinned sha256-verified commits (`~/.local/opt/llvm-22`).

## Tests and CI
- Tiers: `./ci.sh --quick` (~1 min) · `--smoke --affected` · full `./ci.sh` (~14 min: -O2/-Os/-g variants, cross
  aarch64/qemu + macOS IR, static, examples, game_server, lsp, vscode, `--cache-twice`) · serial `performance` stage
  (CPU-time budgets) · `--bootstrap`.
- Gates: `./x gate [smoke|full]` (`tools/coord/gate.sh`); `./x land [auto|smoke|full]` (`tools/coord/gatepush.sh`);
  `./x queue add|edit|list|stats|run|rm|restart|status` (the hybrid landing queue, `tools/coord/queue_runner.py`). master-ci (`charmi-master-ci.timer`) runs the full tier on
  every new trunk, bisects a red one to `master-ci/culprit`, and moves the `green` tag on a green one.
- Remote: `machost` (M4 Mac) can take stages via `--remote=` (check `machost-health`).

## Phases
- **Phase 11 — ergonomics** (`docs/checklists/phase11-ergonomics.md`, slices 11a–11ab): language and std features
  that must be pleasant in real code (before/after on minecraft/std/charmc, diagnostics, LSP, docs, ergonomics review).
- **Phase 12 — build tool** (`phase12-build-tool.md`, slices 12a–12n): packages/MVS/git tags (12g), generators (12h),
  bench/watch (12i), fuzz/cross (12j), remote cache (12l), workspace scale/affected (12m).
- **Tooling:** `tooling-vscode-wasm.md` (wasm LSP in VS Code).
