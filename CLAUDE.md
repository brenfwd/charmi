# Working in this repository

## Memory safety for commands (mandatory)

Run every command that compiles or runs Charmi code — `./ci.sh`, `tests/run_tests.py`,
`examples/check.py`, `uv run charmi0 ...` / `python -m charmi0 ...`, the unit and LSP
test suites, and any probe, fuzzer or stress script — inside a memory-capped scope:

```
systemd-run --user --scope -q -p MemoryMax=8G -p MemorySwapMax=2G -- <command>
```

Why: the agent session runs in a tmux systemd scope with `OOMPolicy=stop`. If the
kernel OOM killer kills any process inside it, the whole session is stopped and every
running agent dies. On 2026-10-31 a review probe (`charmi0` building a file with 6,000
`test` blocks) grew to 25.8 GB and took the session down. Inside its own capped scope,
a runaway command is killed alone (exit 137) and can be reported as a finding.

Also: never generate stress inputs larger than needed to show a scaling problem (start
small — 100, 1,000 — and extrapolate), and always put a `timeout` on commands that run
compiled test binaries, which may loop forever.
