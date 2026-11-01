# Working in this repository

## Memory safety for commands (mandatory)

Run every command that compiles or runs Charmi code — `./ci.sh`, `tests/run_tests.py`,
`examples/check.py`, `uv run charmi0 ...` / `python -m charmi0 ...`, the unit and LSP
test suites, and any probe, fuzzer or stress script — inside a memory-capped scope:

```
systemd-run --user --scope -q -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 -- <command>
```

`CPUWeight=1000` (ten times the default) gives the run CPU priority over the user's heavy
unrelated builds on the same host, so time budgets in the tests are not failed by them.

`./ci.sh` runs its stages and test shards in parallel; at its default parallelism on
16 cores it peaks at about 4 GB (cgroup peak, measured 2026-11-01), so 8G is enough for
it too. Lower `CHARMI_CI_JOBS` rather than raising the cap on a smaller machine.

## Test tiers

Inner loop: `./ci.sh --quick` (corpus at -O0, unit tests without the corpus-wide and
performance tests, std at -O0; about a minute) or targeted tests
(`tests/run_tests.py -k NAME`, `python -m unittest tests.unit.test_x`). Full `./ci.sh`
before every commit: it adds the -O2/-Os/-g variants, the corpus-wide and performance
tests, std at -O2 -g, the examples and the tooling tests.

Why: the agent session runs in a tmux systemd scope with `OOMPolicy=stop`. If the
kernel OOM killer kills any process inside it, the whole session is stopped and every
running agent dies. On 2026-10-31 a review probe (`charmi0` building a file with 6,000
`test` blocks) grew to 25.8 GB and took the session down. Inside its own capped scope,
a runaway command is killed alone (exit 137) and can be reported as a finding.

Also: never generate stress inputs larger than needed to show a scaling problem (start
small — 100, 1,000 — and extrapolate), and always put a `timeout` on commands that run
compiled test binaries, which may loop forever.

A command killed for memory (by its scope's cap or by the `charmi-rss-guard` service, which
kills any charmi process above 8 GiB and logs to `~/.local/state/charmi-rss-guard.log`) ends
without printing its summary. So never wait for a summary line with an open-ended
`until grep ...; do sleep N; done`: give every wait loop a timeout, and treat a missing summary
as a crash to investigate (check that log), not as "still running".
