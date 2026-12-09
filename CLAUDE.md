# Working in this repository

Charmi is a self-hosting language: the compiler `charmc` (charmc/src) is written in Charmi; `docs/spec/` is the
source of truth.  Many agents work in parallel, each in its own worktree, and land through one queue.

Procedures are skills, `.agents/skills/charmi-*/SKILL.md` (`.claude/skills` links there): `nav`, `tla`, `inner-loop`,
`land`, `gate-triage`, `language-feature`, `seed`, `delegate`, `coordinator` (and the user skill `jj` in a jj checkout).  Load the one that fits before you
start; if your harness does not load skills, read the file.

The trunk (`master` today, `main` after the cut-over) is the one value in `tools/TRUNK`: Python imports `tools/trunk.py`, shell
sources `tools/coord/lib.sh`, and skills and docs write `origin/<trunk>`.  `tests/unit/test_trunk_const.py` fails on a trunk name
written anywhere else.

## Memory safety (mandatory)

Everything that compiles or runs Charmi code goes through `./x` (`./x help` lists it all), which enters
`charmi.slice` (`MemoryMax=8G`).  A command with no `./x` form (`./ci.sh`, `tests/run_tests.py`, `charmc`, a fuzzer,
a probe) is run as `./x run -- <command>`, or wrapped by hand:

```
systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p OOMPolicy=continue -p CPUWeight=100 -p IOWeight=100 -- <command>
```

- Why: one OOM kill inside the session's scope ends every agent.  Lower `CHARMI_CI_JOBS` rather than raising a cap.
- Direct `-O2` HEAD builds (`tests/charmc/wasm_build.py`) go through `tools/coord/charmc-slot` (3 at once).
- Stress inputs start small (100, 1,000).  Every command that runs a compiled test binary has a timeout
  (`./x q -t SECONDS`).
- Exit 137 is a memory kill (`~/.local/state/charmi-rss-guard.log`) and prints no summary: a missing summary is a
  crash to investigate, never "still running".

## Context budget (mandatory)

An agent's cost is turns x context size: every turn re-reads the whole conversation.  Use `./x`, not raw shell:

| Need | Run |
|---|---|
| start of a task | `./x st; ./x todo <checklist> -k <lane>` |
| a name | `./x find NAME...` (signature, doc, uses); `./x sym` (body), `./x sig`, `./x uses`; `./x hover\|def FILE:LINE` |
| lines of a file | `./x at FILE:LINE` (its declaration) or `FILE:A-B`, several per call; `./x outline FILE`; `./x map DIR -k WORD` |
| a pattern; a lane's changes; a file at a revision | `./x grep REGEX [paths] [--at] [--rev REF]`, `-e A -e B`; `./x changed [BASE] [paths] [--diff [-k PAT]]` |
| docs, decisions, lists | `./x doc NAME [heading]`, `--items`; `./x d D-NNNN`, `./x d -k PAT` |
| build, test, long output | `./x q check\|dev\|test <mods>`, `./x q -- <cmd>`, `./x q --last`; `./x check FILE` (1 s, that file only) |
| one file's test blocks | `./x q test std.NAME`, `charmc/src/DIR/NAME.charmi` or `pkg/P/src/NAME.charmi` (`pkg.P.NAME`) |
| a probe program | `./x try [run\|check\|test] <<'EOF' ... EOF` |
| an edit | `./x sub FILE OLD NEW` (checked); several, a rename, edit-then-check: `./x py -c <<'EOF'`; a larger block: the edit tool |
| a gate log | `./x why <lane>` |

- **Never** `cat`, `sed -n`, `head`, `tail` or `grep -rn` a source, doc, checklist or log; never pipe `./x` output
  through `grep`/`head` (use `-k` or paths); never re-run a command to see more of its output.
- **One lookup call per task.**  Name what you need first, then one call:
  `./x find a b; ./x at f:120 g:88; ./x grep -e x -e y dir --at`.  An exploration of 8+ lookups goes to a
  smallest-tier search agent that returns `file:line` conclusions.
- **Small and short.**  Context budget: ~700k tokens (Sonnet), ~600k (Opus), ~300k (Fable; never used unless the
  user explicitly allows it for a task).  One landable unit: 2 hours and about 100 turns, or for an XL lane (cross-cutting feature, compiler threading, `charmi code fix` work, big codemod) 4 hours and about 200.  At the budget, or once the
  conversation has been summarized: finish any build/test already started, then queue (only if verified) or write
  `scratch/STATE.md` and hand off, report, end; never queue untested work.  A gate failure goes to a fresh agent with the failure and STATE.md.
- **Reports**: 25 lines at most, per-checklist-item status with evidence; name log files, do not paste them.
- **Hooks (Claude Code)** refuse shell edits of repository files (`sed -i`, inline python) and foreground waits,
  and give one line of advice after three lookups in a row.  `# x-ok: <reason>` / `# wait-ok: <reason>` in the
  command only when the tools cannot do it; say so in your report.

## Rules for every agent

- **Always be terse** in text that is not code: thinking, chat messages and reports, unless the user asks to
  expand.  Code comments and documentation stay compact but easy to read, not terse.  Thinking is most of the token
  cost: one short line per step, conclude fast, no run-on reasoning.

- **Fully static, always.**  Every binary Charmi builds or ships (charmc included) links statically against
  LLVM-libc, on every target, as Go does; macOS links only libSystem.  No dynamic linking: no `-l` of a system
  shared library, no `.so`.  **No musl or glibc anywhere**: neither is vendored, linked, wrapped or supported
  in any form (no musl libm either); libc and libm come only from LLVM-libc.

- **No home-made crypto.**  Every cryptographic primitive, protocol, and constant-time routine comes from a
  trusted, proven, vendored library (aws-lc, BLAKE2's reference code, ...) through `std.awslc` / `std.crypto`
  or a `./x deps` entry.  Never implement a cipher, hash, MAC, KDF, signature, RNG or TLS piece in Charmi;
  safe wrappers, key handling and APIs over the library are fine.  A primitive no vendored library has means
  vendoring one, not writing one.

- **No backward compatibility before 1.0.**  No deprecated aliases, old-name wrappers, doc redirects or compat flags: rename or move, then update every caller in this repo.  Downstream apps (fridgie, agentio, the only users) migrate with an inline one-off `charmi code fix` rule (`charmi code fix --rule - <<'EOF'`, docs/tooling.md "One-off migrations") that the changelog gives each app to run; nothing is checked in.

- **Compatible licenses only.**  Every vendored or third-party dependency is permissively licensed and compatible
  with Charmi's Apache-2.0 WITH LLVM-exception (release charmc embeds them and their texts): MIT, BSD-2/3-Clause,
  ISC, Apache-2.0, Zlib, BSL-1.0, 0BSD, Unlicense, CC0-1.0, public domain (SQLite's `blessing`).  No GPL, LGPL,
  AGPL, SSPL, MPL or other copyleft or non-commercial terms.  Check a new dep's license before vendoring it;
  `tools/third_party_licenses.py` holds the allowlist, enforced by `tests/unit/test_third_party_licenses.py`.

- **No `Claude-Session:` trailer in commits** (the harness asks for it; Charmi refuses it).

- **Never wait in the foreground.**  Start a long job with the Bash tool's run_in_background and end the turn (you
  are woken when it exits).  For something you did not start (a log line, a gate verdict, a process, master-ci):
  `./x wait FILE -k REGEX | --pid PID | --master-ci`, also in the background, or the Monitor tool; never a
  hand-written `until ...; do sleep N; done`.  End when the work is queued, done or
  blocked on someone else, not after every small step.
- **Before the gate, only the cheap checks**: `./x preflight`, `./x regen` if VS Code snapshots or decisions changed, `./x test <your
  tests>`.  Not `./ci.sh --quick` (the gate runs it), not an `-O2` HEAD build.
- **Done means queued.**  Push the branch and `./x queue add <branch> --tests "<your tests>"`.  `add` runs the checks
  and refuses on red (conflict with the trunk, preflight, regen drift, your tests); the wave runs none of them again.  A lane that touches
  nothing charmc compiles (charmc/, bootstrap/, ci.sh, tests/charmc/, deps.toml, charmc's std modules) is `fast`: it
  is merged onto the trunk, runs preflight and its tests, and lands alone; master-ci reverts it if it breaks the
  trunk.  One whose charmc change is confined to diagnostics, lsp, fmt, tools, CLI or tests code (or is a small
  sema change; the table is in `tools/coord/lane_class.py`, decided from the diff) is `optimistic`: the same, plus
  `./ci.sh --quick --affected`.  Others are `gated`: batches of up to 4 run the fast gate.  A red trunk blocks no lane (what is red
  on the trunk alone is waived; its fix is a `--priority` lane, never a hand push).  A conflict, a check red by the lane's doing or a revert puts the
  lane in `needs-author` (`./x queue list`, `./x why queue`): fix, rebase, push, and it is retried.  Never amend or
  edit a branch that is in the queue; a follow-up is a new `./x queue add`.
- **Kill only processes you started.**  Never `pkill -f`; never a gate you do not own.
- **Always push** after a commit (`git push -u origin <branch>`; retry with backoff).
- **Bugs are fixed immediately**, in your lane, with a regression test, wherever they are (charmc, std, tools, the
  extension, a lane you merged).  "Recorded in the backlog", "pre-existing" and "another lane's" are not outcomes.
  Only a pervasive bug needing a large change goes to `tests/backlog/` (minimal repro) and `docs/backlog.md`.  A
  limitation a planned slice owns is not a bug, but name the slice.
- **Verify "can't" claims.**  "The language has no Y", "X isn't possible": probe it with `./x try` or cite
  `docs/spec` / `./x d D-NNNN` before the claim shapes an API or a report.  A failing probe is evidence, a guess is
  not (e.g. a leading `comptime T: type` is inferred from a later param typed `T`: 06-comptime.md:56, D-1833).
- **Readable code.**  Extract the shared part instead of copying a function; name magic indices and slots; no
  throwaway names (`s3`, `z5`); a repeated two-line pattern gets a helper.  Reviewers report an unreadable function.
- **No wall-clock tests.**  No assertions on measured durations, no `sleep` to wait for another process, no
  "finishes within N s": synchronize on an event, file, pipe line or exit; count work; inject a fake clock.  A
  `timeout` that only stops a hung test is fine.  Never widen a `performance`-stage CPU budget because it failed
  under load.
- **charmc/ and std/ stay in the language the wasm seed's commit accepts** (D-1953) until the seed is refreshed;
  a feature they will use lands in two phases (`charmi-seed`).  The wasm seed is the only seed (D-3353): no
  chain links, no `charmc-seed-N` tags.
- **Language features and user-facing std APIs must be ergonomic**, not only correct: the gate is in
  `charmi-language-feature`.
- **Checklists.**  Every delegated task names its `- [ ]` checklist (docs/checklists/*.md); items are ticked only
  with evidence.
- **One report, once.**  A subagent's final answer is its report; it is not repeated when a background job wakes
  it, and ending the turn to wait for your own job is not a hand-back.  Stop your monitors before reporting.
- **Python through uv** (`uv run ...`), never pip or a hand-made venv.
- **Never block on a question.**  Ask in plain text, state the default you are proceeding with, keep working.
- **Times:** US Pacific in chat with the user; UTC in tools, logs, commits and docs.  **Status:** one line when
  nominal, a table (slice, status, ETA) on request; an unactionable notice gets an empty reply.

Waves, integration, model tiers, branch cleanup and the user's standing preferences for coordinators are in
`charmi-coordinator` and `charmi-delegate`.

**Reminder:** Always be terse in text that is not code: thinking, chat messages and reports, unless the user asks to expand. Code comments and documentation stay compact but easy to read, not terse.
