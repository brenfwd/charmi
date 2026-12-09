---
name: charmi-inner-loop
description: >-
  The edit -> check -> build -> test loop for Charmi (charmc, std, corpus tests, examples): `./x sub`, `./x py`,
  `./x check`, `./x q check|dev|test`, `./x try`. Use whenever you are about to edit, compile, type-check, format
  or test Charmi code, run ci.sh or a test binary, or read a build or test log.
---

# Charmi inner loop

| Step | Command | Time | Notes |
|---|---|---|---|
| Check one file | `./x check FILE.charmi [...]` | ~1 s (sema files ~10 s) | `charmi code diag FILE...` (the language server's engine); **file-local**: it does not see other files' edits. Exit 3 = no answer, not checked |
| Check the compiler | `./x q check` | ~10 s | no link; once per batch of edits, and before committing |
| Build the compiler | `./x q dev` | ~90 s | `-O0` into `build/dev/charmc`; only when you must run it |
| Run tests | `./x q test test_x` / `tests.unit.test_x -k name` / `-k NAME` | varies | a module name, a module with a unittest filter, or a corpus filter; any mix of kinds in one call (std modules, `charmc/src/DIR/X.charmi`, unittest modules, `-k`) runs per kind with one summary line; uses `build/dev/charmc` when built |
| One file's `test` blocks | `./x q test std.NAME` or `std/NAME.charmi`; `./x q test charmc/src/DIR/NAME.charmi`; packages: `./x q test pkg/web/src/oidc.charmi`, `pkg.web.oidc`, `pkg/web` (also valid in `queue add --tests`; the gate's `pkg` stage runs `charmc test pkg/web`) | s; ~1 min | the charmc form links LLVM for you (a hand-run `charmc test` cannot) |
| Where tests run | `./x q test ...` (automatic) | as `q test` | std/unit/corpus targets go to machost (macOS arm64) when it is reachable, charged and less loaded per core than devhost; else local with one dim line, also after a dropped connection.  `--local` / `CHARMI_OFFLOAD=0` force local, `--remote` forces machost (exit 2 if unavailable); charmc in-file, quick-tier, libc/lsp/gate tests and `ci.sh` stay local.  `./x remote q test` is the explicit form; docs/tooling.md "Offloading tests to machost" |
| Machine load | `CHARMC_JOB_SLOTS=N` (default nproc), `CHARMI_CI_JOBS=N` | all worktrees share one flock job budget (tests/slots.py); the gate owns half; `queue add` smoke runs lane tests on machost; docs/tooling.md "Machine-wide job budget" |
| Try a small program | `./x try [run\|check\|test] <<'EOF' ... EOF` (or FILE) | seconds | 60 s limit, output capped; flags after `--` |
| Cross-lane lint | `./x lint` | ~2 s | codes table, check keys, corpus lint, CLI flags; one FAIL line per check naming the fix; `./x preflight` runs it too |
| Format | `./x fmt PATHS` | seconds | what you touched, before committing; Charmi files only |

**`./x q <subcommand>` / `./x q -- <command>`** runs inside the memory cap, writes everything to
`build/q/<time>-<label>.log` (at the repository root) and prints exit status, the log path, the first failure's
block, the distinct failure lines and the last 12 lines.  `./x q --last [-k PATTERN]` shows the newest log again
without running anything.  It is for builds and tests (not for wrapping `grep` or `git`), and it already truncates:
no `| tail`, no re-run to see more.

`./x test` uses the gate's timeout margins (`CHARMI_TIMEOUT_SCALE=3` unless set).

**A probe** goes on stdin of `./x try`, never into a scratch file first.  The first output line names the compiler
(`build/dev/charmc` when newer than `charmc/src`, else the cached HEAD compiler) and says when it is stale.  A probe
that shows a bug becomes a test in `tests/run/` or `tests/reject/`.

```
./x try <<'EOF'
import std.io

pub fn main(env: Env) !void {
    defer env.finish()
    io.println(&mut env.stdout(), "{}", 6 * 7)
}
EOF
```

## Editing

- **One literal edit:** `./x sub FILE OLD NEW [OLD NEW ...]` (the core `x sub`; user skill `x-core`: each OLD once,
  `-a` all, all pairs or nothing, `-f FILE` per file, `<<<<<<<`/`=======`/`>>>>>>>` blocks on stdin).
- **Several edits, a rename, or edit-then-check:** one `./x py` script (stdlib Python plus checked helpers;
  `./x py --help` lists them).  Nothing is written unless the whole script succeeds; `--dry` shows the diff; `-c`
  checks the changed `.charmi` files afterwards.

  ```
  ./x py -c <<'EOF'
  sub("charmc/src/sema/calls.charmi", "check_args(ck, call)", "check_args(ck, call, site)")
  insert_after_decl("charmc/src/sema/calls.charmi", "check_args", NEW_HELPER_TEXT)
  rename("charmc/src/sema/types.charmi", 2114, "is_integer", "is_int")
  EOF
  ```

  `rename` follows references across the package and refuses when the server's answer is partial or the name is
  macro-generated; `replace_lines(p, a, b, text)` splices a range; `fix(p, line, "title")` applies a quick fix;
  `sh(cmd)` sees the files on disk, not the staged text.
- **A larger rewrite of a block:** the harness's edit tool.  **Many files:** a script in `tools/codemods/`.
- Never `sed -i` or an unchecked `python3 - <<EOF ... replace` on a repository file: a miss is silent.

## What the Claude Code hooks refuse

- Shell edits of repository files (`sed -i`, `perl -i`, inline python that writes one).  Scratch, ignored and
  outside files are not covered.
- Foreground waits: a loop that sleeps, a `sleep` of 10 s or more.  Background calls and the Monitor tool pass; a
  pause under 10 s to let a process settle is fine.
- A hand-run `charmc test charmc/src/X.charmi` (it cannot link LLVM): `./x q test charmc/src/X.charmi`.
- Advice only, no refusal: after three lookups in a row, and once for raw `sed -n`, `grep -rn`, `cat` of a doc or
  a hand-run compiler where `./x at`, `./x grep`, `./x doc` or `./x try` does it.

Each refusal names the replacement.  When the tools really cannot do it, add `# x-ok: <reason>` (edits) or
`# wait-ok: <reason>` (waits) to the command and say so in your report: it is logged and becomes a tool fix.
Antigravity has no hooks; the rules are the same.

## Rules

- **Batch.**  All the edits for one idea, then one check; chain dependent steps:
  `./x q check && ./x q dev && ./x q test tests.unit.test_x`.
- **Long jobs** (over ~90 s) run as `./x q -t SECS ...` with the Bash tool's run_in_background; end the turn or do
  other work, then `./x q --last` when woken.  To be woken by something you did not start, `./x wait FILE -k REGEX`
  (or `--pid PID`; Charmi's `--master-ci [SHA]`), also in the background (user skill `x-wait`; exit 124 is "NOT a
  result").  Never an outer `timeout` shorter than `-t`.  Exit 124 = hung, not
  slow; exit 137 = over the memory cap (`~/.local/state/charmi-rss-guard.log`): report both as findings.
- **No `-O2` HEAD build in the loop** (`tests/charmc/wasm_build.py`, `./ci.sh`, `./x gate`), and no
  `./ci.sh --quick` before queueing: both are the gate's job.
- **std or examples-only work** needs no compiler build: `./x q test` picks the cached compiler.
- **Tests you add:** no wall-clock assertions, no `sleep` synchronization, small inputs (100, 1,000).

## Where a test goes

- Must run and print: `tests/run/<name>.charmi` with `// expect-output:`; must be rejected: `tests/reject/`; `test`
  blocks: `tests/test/`.  Run one: `./x q test -k NAME`.
- Needs Python orchestration: `tests/unit/test_*.py`.
- VS Code snapshots or decision numbers changed on purpose: `./x q regen`; a curated charmc dump golden (about 40 cases, `tests/charmc/goldens/dumps/`): `./x run -- uv run python tests/charmc/golden.py --update`; then review `git diff --stat`, not the diff.

When the unit is ready: `charmi-land`.
