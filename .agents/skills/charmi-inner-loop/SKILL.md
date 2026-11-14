---
name: charmi-inner-loop
description: >-
  The edit -> check -> build -> test loop for Charmi work (charmc compiler, std, corpus tests, examples) and how to
  run it cheaply: `./x q check`, `./x q dev`, `./x q test ...`, `./x try` for a small program. Use whenever you are about to compile, type-check,
  format or test Charmi code, run ci.sh or a test binary, or read a build or test log.
---

# Charmi inner loop

Cost of an agent = turns x context size. Keep both down: quiet commands, few round trips.

## The loop

| Step | Command | Time | Notes |
|---|---|---|---|
| Compile errors in charmc | `./x q check` | ~10 s | no link; run after every batch of edits |
| Check one file | `./x check FILE.charmi [...]` | ~1 s | language server, `path:line code message`, exit 1 if any; **file-local**: it does not see edits in other files, so `./x q check` before committing |
| Build the compiler | `./x q dev` | ~90 s | `-O0` into `build/dev/charmc`; only when you must run it |
| Run tests | `./x q test tests.unit.test_x` / `./x q test -k NAME` | varies | uses `build/dev/charmc` when built |
| One std module's `test` blocks | `./x q test std.NAME [...]` or `std/NAME.charmi` | seconds | nested: `std.os.sigcap`; what ci.sh's `std -O0` stage runs per file; unknown name: closest names |
| One charmc file's in-file `test` blocks | `./x q test charmc/src/NAME.charmi [...]` | ~1 min | links LLVM for you; never `charmc test charmc/src/...` by hand (it fails to link) |
| Try a small program | `./x try [run\|check\|test] [FILE]` | seconds | FILE or stdin; 60 s limit, output capped |
| Format | `./x fmt PATHS` | seconds | format what you touched before committing |

`./x q <subcommand...>` (or `./x q -- <any command>`) runs the command inside the memory-capped `charmi.slice`,
writes the full output to `build/q/<time>-<label>.log`, and prints only: exit status, line count, the log path,
the distinct failure lines (with line numbers) and the last 12 lines. Output of 40 lines or fewer is printed whole.
On a failure it also prints the first failure's block (~25 lines: the traceback after the first `ERROR:`/`FAIL:`, or
the first `error[...]` diagnostic). Logs always go to the repository root's `build/q`, from any directory.
`./x q --last [-k PATTERN]` shows the newest log (or the block at its first line matching PATTERN) without running
anything. `./x q` is for builds and tests, not for wrapping `grep`, `git` or `sh`; it already truncates and prints the
log path, so never pipe it through `tail` or `grep`. Read more of a log with the read tool (offset/limit). Never
re-run a command to see another part of its output.
Tests: `./x q test test_foo` finds `tests/*/test_foo.py` (an error when none or several match); with `-k` a module
goes to unittest (`./x q test tests.charmc.test_x -k name`), `-k` alone filters the corpus.

A probe program goes on stdin (`./x try [run|check|test] <<'EOF' ... EOF`), never a heredoc into a scratch .charmi file and then a run. It is one call, with no scratch directory, `systemd-run` or `timeout` to spell out:

```
./x try <<'EOF'
import std.io

pub fn main(env: Env) !void {
    defer env.finish()
    io.println(&mut env.stdout(), "{}", 6 * 7)
}
EOF
```

It uses `build/dev/charmc` when that is newer than `charmc/src` (else the cached HEAD compiler; the first line of
output names the compiler and says when it is stale) and `--stdlib ./std`; extra compiler flags go after `--`. A probe that shows a bug becomes a test in `tests/run/` or `tests/reject/`.

## Editing

A small literal edit is `./x sub FILE OLD NEW [OLD NEW ...]`: each OLD must occur exactly once (`-a`: every
occurrence), nothing is written unless every pair matched, and the output is one line per pair (a miss prints the
closest line). Several files: repeat `-f FILE` before its pairs; a multi-line pair is `./x sub FILE <<'EOF'` with
`<<<<<<<` old `=======` new `>>>>>>>` blocks. A larger rewrite of a block: the harness's edit tool. Never `sed -i`
or an unchecked `python3 - <<EOF ... s.replace(...)`: 43% of such scripts never checked the text was found, so a
miss is silent. The reason is checked application, not size. A codemod over many files is a script in
`tools/codemods/`, run once.

Several edits, a rename, or edit-then-check are one script, `./x py` (stdlib Python plus checked helpers; `--help`
lists them). Files are written only when the whole script succeeds, reads see the staged text, an exception prints one
line (the script line and the message) and writes nothing; `--dry` shows the diff, `-c` checks the changed `.charmi`
files with the language server afterwards.

```
./x py -c <<'EOF'
sub("charmc/src/sema/calls.charmi", "check_args(ck, call)", "check_args(ck, call, site)")
insert_after_decl("charmc/src/sema/calls.charmi", "check_args", NEW_HELPER_TEXT)
rename("charmc/src/types.charmi", 2114, "is_integer", "is_int")
for p, line, text in grep(r"check_args\(", "charmc/src"):
    print(p, line)
EOF
```

`rename` follows references across the package and refuses (nothing written) when the server reports a partial
result or the name is macro-generated; `fix(p, line, "title")` applies a quick fix; `sh(cmd)` runs inside `charmi.slice`
and sees the files on disk, not the staged text.

## What the harness refuses (Claude Code hooks)

- **Shell edits of repository files** (`sed -i`, `perl -i`, inline python that writes one): use `./x sub`, `./x py`
  or the edit tool. Scratch files, ignored files and files outside the worktree are not covered.
- **Waiting in the foreground** (an `until`/`while`/`for` loop that sleeps, a `sleep` of 10 s or more): start the
  job with the Bash tool's run_in_background and end the turn (you are woken when it exits), or watch a condition
  with the Monitor tool. A pause under 10 s to let a process settle is fine.
- After three lookups in a row you get one line of advice to put the rest in one call; it does not block.

Each refusal names the replacement. When the tools really cannot do it, add `# x-ok: <reason>` (edits) or
`# wait-ok: <reason>` (waits) to the command and say so in your report: the reason is logged and becomes a tool
fix. Antigravity has no such hooks; the rules are the same.

## Rules

- **Everything that compiles or runs Charmi code goes through `./x`** (memory cap; see CLAUDE.md). A command killed
  with exit 137 was over the cap: report it as a finding, check `~/.local/state/charmi-rss-guard.log`.
- **No `-O2` HEAD build in the loop** (`tests/charmc/wasm_build.py`, `./ci.sh`, `./x gate`): that is the gate's job.
  Do not run `./ci.sh --quick` before queueing either; the smoke gate runs it.
- **Batch.** Make all the edits for one idea, then `./x q check` once. Chain dependent steps in one call:
  `./x q check && ./x q dev && ./x q test tests.unit.test_x`.
- **Long jobs** (anything over ~90 s: `dev`, big test modules) run in the background as `./x q -t SECS ...` (the shell
  tool's background option); do other work or end the turn, then `./x q --last` when woken. Never wrap it in an outer
  `timeout` shorter than -t (an integ19 run died with exit 143) and never an `until grep ...; do sleep` wait loop on
  a log. `-t` bounds compiled test binaries too (exit 124 means hung, not slow).
- **std or examples-only work** needs no compiler build: `./x q test` picks the cached compiler.
- **Tests you add:** no wall-clock assertions and no `sleep` synchronization; small inputs (100, 1,000) that show a
  scaling problem, never huge ones.
- **A bug you find is fixed now**, with a regression test, unless it needs a redesign (then `tests/backlog/` +
  `docs/backlog.md`).

## Where a test goes

- Program that must run and print: `tests/run/NAME.charmi` (+ expected output); must be rejected with a diagnostic:
  `tests/reject/`; `test` blocks: `tests/test/`. Run one: `./x q test -k NAME`.
- Compiler behaviour needing Python orchestration: `tests/unit/test_*.py` (`./x q test tests.unit.test_x`).
- Dump goldens and VS Code snapshots changed on purpose: `./x q regen`, then review `git diff --stat`, not the diff.

When the unit is ready, use the `charmi-land` skill.
