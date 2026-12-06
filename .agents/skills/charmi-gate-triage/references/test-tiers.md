# Test tiers, gates and build costs (reference)

Moved here from CLAUDE.md unchanged; CLAUDE.md keeps the rules, this file the detail.

## Builds

Building HEAD's charmc through the wasm route (`tests/charmc/wasm_build.py`, D-1951, D-2482: the checked-in wasm seed's
stage 1, cached host-wide per seed in `~/.cache/charmi-chain/wasm-stage1`, builds HEAD at -O2 with `lld` when present;
Stage 0 uses `wasmtime` when on `PATH` and falls back to `bootstrap/wasm.c`; the result is cached host-wide in
`~/.cache/charmi-chain/wasm-head`) takes nothing when cached, ~2 min for a new tree, and ~4 min cold with `wasmtime`
(~11-13 min with the C interpreter fallback), 2.7-3.0 GB per step; wrap direct builds in `tools/coord/charmc-slot`
(`~/.local/bin/charmc-slot CMD`: at most 3 at once).  Interpreted Stage 0 (bootstrap/wasm.c) is
audited daily by `tools/master_ci.sh` (`interp-audit`).  For compile errors while editing charmc, run `./x check` (~8-10 s,
1.4 GB, no LLVM link, no slot).

`./ci.sh` runs its stages and test shards in parallel (the cross and charmc stages first; the charmc test compile
holds two job tokens), then the performance stage alone; the full tier fits one `MemoryMax=8G` run (D-1479).
`./ci.sh --bootstrap` (stage 2 == stage 3 plus the stage-2 corpus) also fits 8G. Lower `CHARMI_CI_JOBS` rather than
raising the cap on a smaller machine.

## Test tiers

The pre-push gate (D-1479, D-1480): `gatepush.sh` picks it from the paths (`tools/affected.py --gate`).
`gate.sh smoke` (about five minutes) is the default: the wasm route's build of HEAD's charmc, `./ci.sh --bootstrap
--affected` (stage 2 must equal the wasm route's HEAD charmc: self-hosting is never skipped) and `./ci.sh --smoke
--affected` (the quick tier, `fmt --check`, charmc's goldens, the VS Code snapshots, and the lane's own tests named
in `GATE_TESTS="tests.unit.test_x NAME ..."`).  `gate.sh full` (`./ci.sh --affected` beside `./ci.sh --bootstrap
--affected`) is required for ci.sh, tools/, bootstrap/ (seed links), the test harness and charmc's target,
link and backend files.  `tools/affected.py` maps the changed paths to the stages that can see them (`--explain`
says why; a path it does not know runs everything) and the others print `SKIP (not affected)`; the cross and static
stages are narrowed by the IR-hash oracle (`tools/irhash.py`).  The full tier runs on every new origin/<trunk>
(`charmi-master-ci.timer`, `tools/master_ci.sh`): `~/.cache/charmi-tmp/master-ci/latest` reads `<sha> GREEN|RED
<stages> [culprit <sha>]`, a green run moves the tag `green`, a red one bisects to `master-ci/culprit`, which is
fixed or reverted at once.  Wasm seed refreshes and checkpoint tags only from green commits.  When a
change's reach is unusual, run the full `./ci.sh` by hand before landing it.

Remote stages (D-1481): `./ci.sh --remote=HOST:STAGE,...` (or `CHARMI_CI_REMOTE`; the full tier only) pushes HEAD
over ssh to `HOST:charmi-ci/repo.git` and runs those stages there (`tools/ci_remote.sh`; the host side,
`tools/ci_remote_host.sh`, builds charmc through the chain and runs `./ci.sh --only=...`), beside the local stages;
their logs and rows come back, marked `@HOST`.  A stage the remote does not run (unreachable, on battery, busy,
its chain build failed) runs locally afterwards with a WARN, never a silent skip; a dirty tree runs everything
locally.  Full gates offload `performance,examples,lsp,game_server,game_server_load` to `machost` (the idle M4 Mac),
master-ci only `performance`.  `CHARMI_CI_REMOTE=` turns it off.  Host setup: `~/.config/charmi/ci-remote.env`
there puts uv, zig, bun, `flock` and `timeout` on PATH; LLVM is the static entry `make vendored` builds (no `CHARMI_LLVM_CONFIG`: a Homebrew LLVM is dynamic and has no lld headers).

Phase 8 (charmc) lanes: a commit whose changes are all under `charmc/`, `tests/charmc/` and `docs/` runs
`./ci.sh --charmc-only` instead of the full tier: the charmc stages, the charmc unit tests and `fmt --check`, a few
minutes instead of ~22.  The script refuses (exit 2, listing the files) when anything else changed (std, the corpus,
tools, tests/unit): those commits run the full `./ci.sh`.  trunk gets a full run after charmc pushes, so interactions are still caught.

Inner loop: `./ci.sh --quick` (corpus at -O0, unit tests without the corpus-wide and
performance tests, std at -O0; about a minute) or targeted tests
(`tests/run_tests.py -k NAME`, `python -m unittest tests.unit.test_x`). The full `./ci.sh`
(what `--affected` narrows) adds the -O2/-Os/-g variants, the corpus-wide and performance
tests, std at -O2 -g, the cross stage (aarch64 Linux under qemu, macOS IR and link), the
examples, the Minecraft server tests and the tooling tests (about 14 minutes). The performance tests
(`@performance`, CPU-time budgets) do not run in the parallel unit stage
(`CHARMI_PERF=skip` skips them there): after every parallel stage has finished, ci.sh
runs them alone in a serial `performance` stage (`tests/run_tests.py --perf`, one process
at a time, about 75 s), which has its own row in the summary table. Run that stage alone
with `uv run python tests/run_tests.py --perf`. Do not widen a budget because it failed
under load; check it with `--perf` on an idle machine first.
