# Working in this repository

Charmi is a self-hosting language: the compiler `charmc` (charmc/src) is written in Charmi; `docs/spec.md` is the
source of truth.  Many agents work in parallel, each in its own worktree, and land through a shared gate.

## Skills: load the one that fits before you start

Procedures live in `.agents/skills/<name>/SKILL.md` (`.claude/skills` links there), loaded on demand.  If your
harness does not load skills by itself, read the file.

| Skill | Use it when |
|---|---|
| `charmi-nav` | before reading or grepping anything under charmc/, std/, tests/, docs/; backlog and checklists: `./x doc FILE --items` |
| `charmi-inner-loop` | compiling, checking, formatting, testing; reading a build or test log |
| `charmi-land` | a unit is ready to land; time box or context running out; hand-off and report format |
| `charmi-gate-triage` | a gate, `./ci.sh` or master-ci failed or was refused; test tiers and gate reference |
| `charmi-language-feature` | designing, implementing or reviewing a language feature, diagnostic or std API |
| `charmi-seed` | wasm seed refresh; phase A / phase B; stage 1 cannot compile charmc/ or std/ |
| `charmi-delegate` | before spawning any subagent, worker or reviewer; planning a wave |
| `charmi-coordinator` | coordinating a swarm of lanes (waves, integration, cleanup, quota) |

## Context budget (mandatory)

An agent's cost is turns x context size: every turn re-reads the whole conversation (measured: 97% of input
tokens are re-reads).

**Use `./x`, not raw shell, for each of these** (it handles Charmi, Python, TypeScript, shell and Markdown):

| Instead of | Run |
|---|---|
| `git status`, `git log`, `git branch`, `date`, reading the whole checklist | `./x st; ./x todo <checklist> -k <lane>` (your first call; `-k` matches items and headings; a big checklist without `-k` prints counts per heading) |
| `grep -rn NAME charmc/ std/ tools/` | `./x sym NAME...` (definition + body), `./x sig NAME...` (signature and doc only; several names, then paths), `./x hover\|def FILE:LINE` (types, where a call goes), `./x uses NAME [paths]` (uses + enclosing decl), `./x find NAME... [paths]` (sig + uses in one) |
| `cat FILE`, paging with `sed -n`, `head`, `tail`, `grep -A/-B/-C` | `./x at FILE:LINE` or `FILE:A-B` (a declaration, or up to 200 lines; several targets per call), `./x outline FILE [A-B] [-k PAT]`, `./x map DIR -k PAT`; never a `\| grep` / `\| head` filter on ./x output (use `-k` or paths) |
| reading `docs/spec.md`, `docs/internals.md`, `docs/decisions.md` (2 MB) | `./x doc spec <heading>`, `./x d D-NNNN`, `./x d -k PAT` |
| a build, test or command that can print more than ~40 lines | `./x q check`, `./x q dev`, `./x q test <mods>`, `./x q -- <cmd>` (builds and tests only; no `tail`/`grep` after it); `./x q --last -k PAT` |
| `grep -n REGEX`, `git grep -n -E 'a\|b' -- dirs`, `git diff` of a whole lane, `git show REV:FILE` | `./x grep REGEX [paths] [--at]` (hits with their declaration; `--at`: the first 3 declarations too; `-e A -e B`: one block each), `./x changed [BASE] [paths] [--diff [-k PAT]]` (files, +/-, declarations; the diff by declaration), `./x at FILE@REV:LINE\|A-B` (a file as of a commit); `--rev REF` on `grep`, `outline`, `at`, `d` reads another branch |
| a scratch file plus a hand-written `systemd-run ... charmc run` | `./x try [run\|check\|test] <<'EOF' ... EOF` (a probe goes on stdin; or FILE) |
| one std module's `test` blocks (ci.sh's `std -O0` stage); a charmc file's in-file tests | `./x q test std.NAME [...]` or `std/NAME.charmi` (nested: `std.os.sigcap`); `./x q test charmc/src/NAME.charmi` (links LLVM; a hand-run `charmc test` cannot) |
| `sed -i`, `python3 - <<EOF ... replace` (a miss is silent) | `./x sub FILE OLD NEW [OLD NEW ...]` (literal, checked, one line of output; `-a` for every occurrence; `<<<<<<<`/`=======`/`>>>>>>>` blocks on stdin), the edit tool for a larger rewrite of a block, a script in `tools/codemods/` for many files |
| several edits, a rename, or edit-then-check (a `python3 - <<EOF` script) | `./x py -c <<'EOF' ... EOF`: `sub`, `insert_after_decl`, `rename`, `fix`, `grep`, `sh`, ... as one transaction, nothing written unless the whole script succeeds; `./x py --help` lists them |
| reading a gate log | `./x why <lane>` |

- **The first row is your first call**: half of a typical agent's tool output came before its first edit.
- **One lookup call per task.**  Name everything you need from the checklist item, then ONE call: `./x find a b; ./x at f:120 g:88; ./x grep -e x -e y dir --at`.  An exploration needing 8+ lookups goes to a smallest-tier search agent that returns file:line conclusions.
- **Never re-run a command to see another part of its output**; grep its log.
- **Fewer turns.**  Batch independent commands and lookups into one call; chain dependent steps with `&&`.
- **Small contexts.**  Stay under ~200k tokens of context: generations above that were 68% of all Claude Code
  input.  Do not grow into a 1M window; hand off.
- **Short agents.**  One landable unit, 2 hours of wall time at most, about 100 turns.  Past ~150 tool calls, or
  when the conversation has been summarized: commit, push, write `scratch/STATE.md`, report, end.  A gate failure
  goes to a fresh, short agent with the failure and STATE.md.
- **Short reports**: 25 lines at most, per-checklist-item status with evidence; name log files, do not paste them.

## Memory safety (mandatory)

Run every command that compiles or runs Charmi code through `./x` (`./x help` lists everything).  On Linux it enters
`charmi.slice` (`MemoryMax=8G`, `MemorySwapMax=2G`, `CPUWeight=1000`) idempotently; elsewhere it runs directly.

```sh
./x check                  # ~10s type-check of charmc (no link)
./x dev                    # ~90s -O0 build into build/dev/charmc
./x test [targets...]      # unittest modules or run_tests.py -k NAME (uses build/dev/charmc when present)
./x fmt [--check] [paths]  # format
./x preflight              # ~10s: tracked scratch/*, fmt --check, seed compatibility
./x regen                  # dump goldens, VS Code spec snapshots, decisions
./x rebase                 # onto origin/master, auto-resolving goldens, logs, seed manifests
./x gate [smoke|full] | ./x land [auto|smoke|full] | ./x queue [lanes...] | ./x seed-step | ./x clean-wave
./x run -- <command...>    # anything else inside the 8G scope
```

Anything run without `./x` (`./ci.sh`, `tests/run_tests.py`, `examples/check.py`, `charmc`, `scripts/bootstrap.sh`,
any fuzzer or probe) is wrapped by hand:

```
systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 -- <command>
```

- Why: the session runs in a systemd scope with `OOMPolicy=stop`; one OOM kill inside it ends every agent
  (2026-10-31: a probe grew to 25.8 GB; 2026-11-07: 20 parallel 4-5 GB builds).  The shared slice (24G on this
  30 GiB host) makes overcommit kill one build instead.  Lower `CHARMI_CI_JOBS` rather than raising a cap.
- Direct `-O2` HEAD builds (`tests/charmc/wasm_build.py`) go through `tools/coord/charmc-slot` (at most 3 at once).
- Stress inputs start small (100, 1,000) and extrapolate.  Every command that runs a compiled test binary has a
  `timeout` (`./x q -t SECONDS`).
- A command killed for memory (exit 137; the `charmi-rss-guard` service kills charmi/charmc processes above 8 GiB
  and logs to `~/.local/state/charmi-rss-guard.log`) prints no summary.  Every wait has a timeout; a missing summary
  is a crash to investigate, not "still running".

## Rules for every agent

- **Never wait in the shell**, for any length of time: no `until grep ...; do sleep ...; done`, no `git fetch`
  loops.  Start a long job in the background (an agent that ends its turn is woken when it finishes); watch a
  condition with the Monitor tool.  Meanwhile do independent work or end the turn.  Do not over-correct either: end
  when the work is queued, done, or blocked on someone else, not after every small step.
- **Before the gate, only the cheap checks**: `./x preflight`, `./x regen` if goldens changed, `./x test
  <your tests>`.  Not `./ci.sh --quick` (the smoke gate runs it), not an `-O2` HEAD build per edit.
- **Never amend or edit a worktree whose gate is queued or running.**
- **Kill only processes you started** (record their PIDs).  Never `pkill -f`; never kill a gate you do not own.
- **Always push** after a commit (`git push -u origin <branch>`; retry with backoff on network errors).
- **Bugs are fixed immediately**, in your lane, with a regression test, whenever the fix is reasonable: in charmc,
  std, the tools, the extension, or a lane you merged.  "Recorded in the backlog", "pre-existing" and "another
  lane's" are not outcomes.  Only a pervasive bug needing a large change goes to `tests/backlog/` (minimal repro)
  and `docs/backlog.md`; the coordinator gives it a fresh agent.  A limitation a planned slice owns is not a bug,
  but name the slice.
- **Readable code.**  Never copy a function to make a variant: extract the shared part.  Name magic indices and
  slots.  No throwaway names (`s3`, `z5`); a repeated two-line pattern gets a helper.  Reviewers report an
  unreadable function as a finding.
- **No wall-clock tests.**  No assertions on measured durations, no `sleep` to wait for another process or thread,
  no "finishes within N s".  Synchronize on an event, file, pipe line or process exit; count work; inject a fake
  clock.  A `timeout` that only stops a hung test is fine.  The serial `performance` stage's CPU-time budgets are
  not wall-clock tests; never widen one because it failed under load (check with `tests/run_tests.py --perf` on an
  idle machine).
- **charmc/ and std/ stay in the language the wasm seed's commit accepts** (D-1953) until the seed is refreshed; a
  feature they will use lands in two phases (`charmi-seed`).  New language work, error codes and decisions go to
  charmc; the Python compiler charmi0 is gone (tag `charmi0-seed-1`).
- **Language features and user-facing std APIs must be ergonomic**, not only correct: the slice is not done until
  it passes the gate in `charmi-language-feature` (before/after on real code, diagnostics with `help`, comparison
  with other languages, docs + formatter + language server, an ergonomics review).
- **Checklists.**  Every delegated task names its `- [ ]` checklist (docs/checklists/*.md); items are ticked only
  with evidence.
- **One report, once.**  A subagent's final answer is its report; it is not also messaged, and not repeated when a
  background job wakes it.  Ending the turn to wait for your own background job is not a hand-back.
- **Monitors end with their job** (summary line, crash line, or the PID); stop every monitor before reporting.
- **Python through uv** (`uv sync`, `uv run ...`), never pip or a hand-made venv.
- **Never block on a question.**  Ask in plain text, state the default you are proceeding with, record it in the
  decision, keep working.
- **Times:** US Pacific in chat with the user; UTC in tools, logs, commits, docs and schedules.
- **Status and health checks:** one line when nominal, detail only when abnormal; status requests get a table
  (slice, status, ETA).  While work runs on the Mac (`ssh machost`), include `~/.local/bin/machost-health` (flag
  battery < 20%).  **Unactionable notices get an empty reply.**
- **Estimates:** measure the current agent rate; give the optimistic figure as the estimate, the slow case as the
  risk.
- **LLVM tracks tip of tree** through pinned, sha256-verified main commits and a bump tool, not release versions.

## Waves, models and cleanup (coordinators: details in `charmi-delegate` and `charmi-coordinator`)

- **Waves.**  Lanes work in parallel on their own branches and do not gate one by one.  One integration branch
  merges a wave's lanes (`--no-ff`, one merge commit per lane so master-ci's bisect can name a lane), fixes
  conflicts and failures there, runs ONE full gate, lands on master; then the next wave starts.  An integration
  branch catches up by merging master, never by a rebase.  A migration that needs a seed goes in the wave after its
  feature lands.
- **Models.**  Smallest tier (Haiku; Gemini Flash) for searches and log reading; middle tier (Sonnet; Gemini 4
  Hydrogen) for mechanical or well-specified edits, merges, codemods, seed cuts, clear gate failures and reviewers;
  strongest tier (Opus; Gemini 4 Argon) for designing and implementing a language feature, deep compiler bugs, and
  work a middle-tier attempt failed.  In Antigravity use Gemini models only: its Claude quota is very small.
- **Branch cleanup after every wave (standing approval, user, 2026-11-11).**  Once a wave is on master, delete from
  origin the `wip/*` snapshots and lane branches it made redundant: tip an ancestor of origin/master or of a kept
  branch, or every commit on master by patch id (`git cherry origin/master B` prints no `+` line).  Verify each one
  first; keep anything with a commit found nowhere else.  Record names and tips in a file before deleting, list the
  names explicitly in `git push origin --delete ...`, and clear `refs/wip/<lane>-head` and `-tree` for deleted
  `wip/<lane>` branches (`./x clean-wave` does all of this).
