# Working in this repository

## Memory safety for commands (mandatory)

Run every command that compiles or runs Charmi code — `./ci.sh`, `tests/run_tests.py`,
`examples/check.py`, `uv run charmi0 ...` / `python -m charmi0 ...`, any built `charmc` binary
(`build/charmc/<hash>/charmc`, bootstrap stages), `scripts/bootstrap.sh`, the unit and LSP
test suites, and any probe, fuzzer or stress script — inside a memory-capped scope:

```
systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 -- <command>
```

`--slice=charmi.slice` puts every scope under one shared cap (~/.config/systemd/user/charmi.slice: MemoryMax=24G on
this 30 GiB host). Per-scope caps alone are not enough: on 2026-11-07 about 20 parallel agents each ran a 4-5 GB build
inside its own 8G scope, the host ran out of memory, and the kernel's global OOM killer took out dbus, ssh-agent and
the rss-guard and ended the session. With the shared slice, overcommit kills a build inside the slice instead.

`CPUWeight=1000` (ten times the default) gives the run CPU priority over the user's heavy
unrelated builds on the same host, so time budgets in the tests are not failed by them.

Building charmc with charmi0 (`tests/charmc/build.py`) peaks at about 6.2 GB, so wrap it in `charmc-slot`
(`~/.local/bin/charmc-slot CMD`: at most 3 such builds at once; 8 parallel ones thrashed the slice on
2026-11-07). For compile errors while editing charmc, use the cached `uv run charmi0 check` in `charmc/`
(about 2 GB, no LLVM, no slot) and build only when you need a binary. A charmc built by charmc (bootstrap
stage 2) builds charmc in about 2.4 GB.

`./ci.sh` runs its stages and test shards in parallel. Without the charmc stages it peaks at about 5.5 GB, but
with them the full tier no longer fits 8G (D-1362), so run the full tier as two capped runs, one after the other:
`CHARMI_CI_CHARMC=0 ./ci.sh`, then `./ci.sh --charmc-only`. `./ci.sh --bootstrap` (stage 2 == stage 3 plus the
stage-2 corpus, about 9 minutes) also fits 8G. Lower `CHARMI_CI_JOBS` rather than raising the cap on a smaller
machine.

## Test tiers

Phase 8 (charmc) lanes: a commit whose changes are all under `charmc/`, `tests/charmc/` and `docs/`
(plus tests/unit/test_charmc_harness.py and test_dumps.py) runs `./ci.sh --charmc-only` instead of the full tier:
the charmc stages, the charmc unit tests and `fmt --check`, a few minutes instead of ~22.  The script refuses
(exit 2, listing the files) when anything else changed (charmi0, std, the corpus, tools): those commits run the
full `./ci.sh`.  master gets a full run after charmc pushes, so interactions are still caught.

Inner loop: `./ci.sh --quick` (corpus at -O0, unit tests without the corpus-wide and
performance tests, std at -O0; about a minute) or targeted tests
(`tests/run_tests.py -k NAME`, `python -m unittest tests.unit.test_x`). Full `./ci.sh`
before every commit: it adds the -O2/-Os/-g variants, the corpus-wide and performance
tests, std at -O2 -g, the cross stage (aarch64 Linux under qemu, macOS IR and link), the
examples, the Minecraft server tests and the tooling tests (about 14 minutes). The performance tests
(`@performance`, CPU-time budgets) do not run in the parallel unit stage
(`CHARMI_PERF=skip` skips them there): after every parallel stage has finished, ci.sh
runs them alone in a serial `performance` stage (`tests/run_tests.py --perf`, one process
at a time, about 75 s), which has its own row in the summary table. Run that stage alone
with `uv run python tests/run_tests.py --perf`. Do not widen a budget because it failed
under load; check it with `--perf` on an idle machine first.

Why: the agent session runs in a tmux systemd scope with `OOMPolicy=stop`. If the
kernel OOM killer kills any process inside it, the whole session is stopped and every
running agent dies. On 2026-10-31 a review probe (`charmi0` building a file with 6,000
`test` blocks) grew to 25.8 GB and took the session down. Inside its own capped scope,
a runaway command is killed alone (exit 137) and can be reported as a finding.

Also: never generate stress inputs larger than needed to show a scaling problem (start
small — 100, 1,000 — and extrapolate), and always put a `timeout` on commands that run
compiled test binaries, which may loop forever.

A command killed for memory (by its scope's cap or by the `charmi-rss-guard` service, which
kills any charmi or charmc process above 8 GiB and logs to `~/.local/state/charmi-rss-guard.log`) ends
without printing its summary. So never wait for a summary line with an open-ended
`until grep ...; do sleep N; done`: give every wait loop a timeout, and treat a missing summary
as a crash to investigate (check that log), not as "still running".

## charmi0 is frozen; charmc is the compiler (2026-11-08)

charmc (charmc/src, written in Charmi) is self-hosting: stage 2 == stage 3 at -O0, -O2 and -g (docs/bootstrap.md).
charmi0 is frozen at the tag `charmi0-seed-1` (D-1366): language work, new error codes and new language decisions
go to charmc only. A charmi0 change must be a fix the seed build needs, with a `Seed-fix: REASON` commit trailer;
`charmi0/lsp/` and `charmi0/fmt/` (still on charmi0 until their port lands) take bug fixes with a `Tooling-fix:
REASON` trailer. `tools/check_frozen.py` checks this in every CI tier. A test only charmc passes carries
`// expect-compiler: charmc`. `charmc/` and `std/` stay in the language the seed accepts until a later seed is cut.

## Language features must be ergonomic (user, 2026-11-07)

Every new language feature, and every std API that users write against, must be pleasant to use in real code,
not only correct.  A slice that adds or changes one is not done until:

- **Before/after on real code.**  Its checklist shows the feature applied to existing code (examples/minecraft,
  std, tests/run, charmc), side by side with what it replaces, and the "after" is clearly shorter or clearer.  If
  it is not, change the design, not the example.
- **Common case first.**  The common case needs no ceremony: sensible defaults, inference where it is unambiguous,
  no mandatory annotations that the compiler can work out, no boilerplate a user must repeat at each use.  Safety
  guarantees stay, but their cost is paid by the compiler, not the user (see docs/ergonomics-minecraft.md for the
  patterns to avoid: release ceremony, error re-wrapping, empty match arms, never-taken fallbacks).
- **Diagnostics are part of the feature.**  Each new error says what is wrong in the user's terms (types printed
  as written, e.g. `f64 in m/s`, not internal encodings), points at the right span, and gives a `help` with the
  fix.  Tests check the message text of the main errors.
- **Compared with other languages.**  The design note says how Rust, Swift, Zig, F#/Ada (whichever are
  relevant) spell the same thing, and why Charmi's spelling is at least as easy.
- **Taught.**  docs/llm.md and the spec get a short idiomatic example; the formatter and language server handle
  the new syntax (hover, completion) in the same slice.
- **Reviewed for ergonomics.**  Slice reviews include an ergonomics reviewer who writes a small program with the
  feature from the docs alone and reports friction; friction findings are fixed or recorded in docs/backlog.md
  with a reason.
