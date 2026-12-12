# Working in this repository

Charmi is a self-hosting language: the compiler `charmc` (`charmc/src`) is written in Charmi, and `docs/spec/` is
the source of truth for the language.  The trunk is `main` (scripts read its name from `tools/TRUNK`).  Work
happens on a branch, in its own worktree when several agents work at once; a maintainer lands it.

Procedures are skills, `.agents/skills/<name>/SKILL.md` (`.claude/skills` links there; `.agents/skills/README.md`
is the index): `charmi` (writing, reading and debugging Charmi code; it is `docs/llms.md`), `charmi-nav`,
`charmi-inner-loop`, `charmi-language-feature`, `charmi-docs`, `charmi-seed`, `charmi-tla`.  Load the one that fits
before you start; if your harness does not load skills, read the file.

## Memory safety (mandatory)

Everything that compiles or runs Charmi code goes through `./x` (`./x help` lists it all), which on Linux enters
`charmi.slice`, a systemd scope with `MemoryMax=8G`.  A command with no `./x` form (`./ci.sh`,
`tests/run_tests.py`, `charmc`, a fuzzer, a probe) is run as `./x run -- <command>`, or wrapped by hand:

```
systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p OOMPolicy=continue -p CPUWeight=100 -p IOWeight=100 -- <command>
```

- Why: the compiler builds itself in about 3 GB per step, and one OOM kill inside an agent session's own scope ends
  every agent in it.  Lower `CHARMI_CI_JOBS` rather than raising a cap.
- Direct `-O2` builds of the compiler (`tests/charmc/wasm_build.py`) go through `tools/coord/charmc-slot` (3 at
  once).
- Stress inputs start small (100, 1,000).  Every command that runs a compiled test binary has a timeout
  (`./x q -t SECONDS`).
- Exit 137 is a memory kill and prints no summary: a missing summary is a crash to investigate, never "still
  running".

## Context budget (mandatory)

An agent's cost is turns x context size: every turn re-reads the whole conversation.  Use `./x`, not raw shell:

| Need | Run |
|---|---|
| start of a task | `./x st` |
| a name | `./x find NAME...` (signature, doc, uses); `./x sym` (body), `./x sig`, `./x uses`; `./x hover\|def FILE:LINE` |
| lines of a file | `./x at FILE:LINE` (its declaration) or `FILE:A-B`, several per call; `./x outline FILE`; `./x map DIR -k WORD` |
| a pattern; a branch's changes; a file at a revision | `./x grep REGEX [paths] [--at] [--rev REF]`, `-e A -e B`; `./x changed [BASE] [paths] [--diff [-k PAT]]` |
| a doc section | `./x doc NAME [heading]`, `--items` |
| build, test, long output | `./x q check\|dev\|test <mods>`, `./x q -- <cmd>`, `./x q --last`; `./x check FILE` (1 s, that file only) |
| one file's test blocks | `./x q test std.NAME`, `charmc/src/DIR/NAME.charmi` or `pkg/P/src/NAME.charmi` (`pkg.P.NAME`) |
| a probe program | `./x try [run\|check\|test] <<'EOF' ... EOF` |
| an edit | `./x sub FILE OLD NEW` (checked); several, a rename, edit-then-check: `./x py -c <<'EOF'`; a larger block: the edit tool |

- **Never** `cat`, `sed -n`, `head`, `tail` or `grep -rn` a source, doc or log; never pipe `./x` output through
  `grep`/`head` (use `-k` or paths); never re-run a command to see more of its output.
- **One lookup call per question.**  Name what you need first, then one call:
  `./x find a b; ./x at f:120 g:88; ./x grep -e x -e y dir --at`.  An exploration of 8+ lookups goes to a small,
  cheap search agent that returns `file:line` conclusions.
- **Small and short.**  One unit of work is one reviewable change: about 2 hours and 100 turns, or 4 hours and 200
  for a cross-cutting one.  Stay well inside your model's context window.  At the budget, or once the conversation
  has been summarized: finish any build or test already started, commit and push what is verified, report what is
  left, and end.  Never present untested work as done.
- **Reports**: 25 lines at most, the status of each part of the task with its evidence; name log files, do not
  paste them.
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

- **No backward compatibility before 1.0.**  No deprecated aliases, old-name wrappers, doc redirects or compat
  flags: rename or move, then update every caller in this repository.  A breaking change comes with the one-off
  `charmi code fix` rule that migrates users' code (`charmi code fix --rule - <<'EOF'`, docs/tooling.md "One-off
  migrations"), given in the change's description; nothing is checked in.

- **Compatible licenses only.**  Every vendored or third-party dependency is permissively licensed and compatible
  with Charmi's Apache-2.0 WITH LLVM-exception (a release charmc embeds them and their texts): MIT,
  BSD-2/3-Clause, ISC, Apache-2.0, Zlib, BSL-1.0, 0BSD, Unlicense, CC0-1.0, public domain (SQLite's `blessing`).
  No GPL, LGPL, AGPL, SSPL, MPL or other copyleft or non-commercial terms.  Check a new dependency's license before
  vendoring it; `tools/third_party_licenses.py` holds the allowlist, enforced by
  `tests/unit/test_third_party_licenses.py`.

- **No `Claude-Session:` trailer in commits** (a harness may ask for it; Charmi refuses it:
  `tools/session_trailer.py`).

- **Never wait in the foreground.**  Start a long job in the background and end the turn (you are woken when it
  exits).  For something you did not start (a log line, a process): `./x wait FILE -k REGEX | --pid PID`, also in
  the background, or your harness's monitor; never a hand-written `until ...; do sleep N; done`.  End when the
  work is pushed, done or blocked on someone else, not after every small step.
- **Done means committed and pushed** on a branch, after the cheap checks: `./x preflight`, `./x regen` when the
  spec's examples changed, your own tests (`./x test <your tests>`) and, for a compiler change, `./ci.sh --quick`.
  Not an `-O2` build of the compiler.  A maintainer lands it: contributors open a pull request against `main`.
- **Kill only processes you started.**  Never `pkill -f`.
- **Always push** after a commit (`git push -u origin <branch>`; retry with backoff).
- **Bugs are fixed immediately**, in your change, with a regression test, wherever they are (charmc, std, tools,
  the editor extension).  "Recorded in the backlog", "pre-existing" and "someone else's" are not outcomes.  Only a
  pervasive bug that needs a large change goes to `tests/backlog/` (a minimal repro) and `docs/backlog.md`.  A
  limitation that `docs/backlog.md` or `docs/future.md` already records is not a bug, but name the entry.
- **Docs are part of the change.**  Behaviour, an API name, a flag or a diagnostic that changes takes its docs and
  examples with it, and every statement in a doc is checked against the implementation, not remembered (skill
  `charmi-docs`).  Docs describe what is, in the present tense, for a reader who was not there.
- **Verify "can't" claims.**  "The language has no Y", "X isn't possible": probe it with `./x try` or cite
  `docs/spec` before the claim shapes an API or a report.  A failing probe is evidence, a guess is not (for
  example a leading `comptime T: type` is inferred from a later parameter typed `T`).
- **Readable code.**  Extract the shared part instead of copying a function; name magic indices and slots; no
  throwaway names (`s3`, `z5`); a repeated two-line pattern gets a helper.  Reviewers report an unreadable function.
- **No wall-clock tests.**  No assertions on measured durations, no `sleep` to wait for another process, no
  "finishes within N s": synchronize on an event, file, pipe line or exit; count work; inject a fake clock.  A
  `timeout` that only stops a hung test is fine.  Never widen a `performance`-stage CPU budget because it failed
  under load.
- **charmc/ and std/ stay in the language the bootstrap seed's commit accepts**, until the seed is refreshed; a
  feature they will use lands in two phases (skill `charmi-seed`).  The wasm seed is the only seed.
- **Language features and user-facing std APIs must be ergonomic**, not only correct: the bar is in
  `charmi-language-feature`.
- **A delegated task says what done means** as a short list; an item counts as done only with its evidence.
- **One report, once.**  A subagent's final answer is its report; it is not repeated when a background job wakes
  it, and ending the turn to wait for your own job is not a hand-back.  Stop your monitors before reporting.
- **Python through uv** (`uv run ...`), never pip or a hand-made venv.
- **Never block on a question.**  Ask in plain text, state the default you are proceeding with, keep working.
- **Times** are UTC in tools, logs, commits and docs.

**Reminder:** Always be terse in text that is not code: thinking, chat messages and reports, unless the user asks to expand. Code comments and documentation stay compact but easy to read, not terse.
