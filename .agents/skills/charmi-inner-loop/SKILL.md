---
name: charmi-inner-loop
description: >-
  The edit -> check -> build -> test loop for work on Charmi itself (the compiler charmc, std, the test corpus,
  examples): `./x sub`, `./x py`, `./x check`, `./x q check|dev|test`, `./x try`.  Use whenever you are about to
  edit, compile, type-check, format or test code in this repository, run ci.sh or a test binary, or read a build
  or test log.
---

# The inner loop

| Step | Command | Time | Notes |
|---|---|---|---|
| Check one file | `./x check FILE.charmi [...]` | ~1 s (files of the checker ~10 s) | the language server's diagnostics (`charmi code diag`); **file-local**: it does not see other files' edits.  Exit 3: no answer, not checked |
| Check the compiler | `./x q check` | ~10 s | no link; once per batch of edits, and before committing |
| Build the compiler | `./x q dev` | ~90 s | `-O0` into `build/dev/charmc`; only when you must run it |
| Run tests | `./x q test tests.unit.test_x [-k name]`, `./x q test -k NAME` | varies | a unittest module (with a filter), or corpus cases by name; any mix of kinds in one call, one summary line.  Uses `build/dev/charmc` when it is newer than `charmc/src`, else the cached HEAD compiler; `CHARMC=PATH` names another |
| One file's `test` blocks | `./x q test std.NAME` or `std/NAME.charmi`; `./x q test charmc/src/DIR/NAME.charmi`; `./x q test pkg/web/src/oidc.charmi`, `pkg.web.oidc`, `pkg/web` | seconds to a minute | the charmc form links LLVM for you (a hand-run `charmi test` cannot) |
| Try a small program | `./x try [run\|check\|test] <<'EOF' ... EOF` (or FILE) | seconds | 60 s limit, capped output; flags after `--` |
| Output oracle | `./x golden [--fast] [-k PAT]` | fast set ~10 s, all ~1-4 min | after any change that must not change what charmc produces (a refactor of sema, lower, resolve): hashes of the HIR and CIR of every corpus program, example, std module and charmc against `tests/charmc/goldens/ir.tsv`; needs `./x dev` (or the HEAD build) of this tree.  A DIFF names the inputs; `./x golden -k NAME --dump DIR` writes both dumps (run it on both sides, `diff -r`).  A step that means to change output says so in its commit message and runs `./x golden --update` in the same commit |
| Fast lints | `./x lint` | ~2 s | the diagnostic-code table, check keys, corpus rules, CLI flags; one FAIL line per check, naming the fix; `./x preflight` runs it too |
| Format | `./x fmt PATHS` | seconds | what you touched, before committing; Charmi files only |
| Before a push | `./x preflight` | ~10 s | no tracked scratch files, `./x lint`, `fmt --check`, and the seed's stage 1 still compiles `charmc/` and `std/` |

**`./x q <subcommand>`** (or `./x q -- <command>`) runs inside the memory cap, writes everything to
`build/q/<time>-<label>.log` and prints the exit status, the log's path, the first failure's block, the distinct
failure lines and the last 12 lines.  `./x q --last [-k PATTERN]` shows the newest log again without running
anything.  It is for builds and tests, and it already truncates: no `| tail`, no second run to see more.

**A probe** goes on the standard input of `./x try`, not into a scratch file first.  Its first output line names
the compiler it used and says when that one is older than `charmc/src`.  A probe that shows a bug becomes a test in
`tests/run/` or `tests/reject/`.

```
./x try <<'EOF'
pub fn main(env: &Env) !void {
    env.stdout().println("{}", 6 * 7)?
}
EOF
```

Machine load: `CHARMI_CI_JOBS=N` lowers the job count (docs/tooling.md "Job budget").  `./x test` uses wide timeout margins
(`CHARMI_TIMEOUT_SCALE=3` unless set).

## Editing

- **One literal edit:** `./x sub FILE OLD NEW [OLD NEW ...]`: each OLD must occur exactly once (`-a`: every
  occurrence); all pairs match or nothing is written; `-f FILE` starts another file; long texts go on stdin as
  `<<<<<<<` / `=======` / `>>>>>>>` blocks.
- **Several edits, a rename, or edit-then-check:** one `./x py` script (Python with checked helpers; `./x py
  --help` lists them).  Nothing is written unless the whole script succeeds; `--dry` shows the diff; `-c` checks
  the changed `.charmi` files afterwards.

  ```
  ./x py -c <<'EOF'
  sub("charmc/src/sema/calls.charmi", "check_args(ck, call)", "check_args(ck, call, site)")
  insert_after_decl("charmc/src/sema/calls.charmi", "check_args", NEW_HELPER_TEXT)
  rename("charmc/src/sema/types.charmi", 2114, "is_integer", "is_int")
  EOF
  ```

  `rename` follows references across the package and refuses when the language server's answer is partial or the
  name is macro-generated; `replace_lines(p, a, b, text)` splices a range; `fix(p, line, "title")` applies a quick
  fix; `sh(cmd)` sees the files on disk, not the staged text.
- **A larger rewrite of a block:** your harness's edit tool.  **Many files:** a `charmi code fix` rule or a script.
- Never `sed -i` or an unchecked inline `python` replace on a repository file: a miss is silent.

## What the Claude Code hooks refuse

`.claude/settings.json` installs four hooks (`.claude/hooks/`) for every Claude Code session in this repository:

- Shell edits of repository files (`sed -i`, `perl -i`, inline python that writes one).  Scratch, ignored and
  outside files are not covered.
- Foreground waits: a loop that sleeps, a `sleep` of 10 s or more.  Background commands pass.
- A hand-run `charmi test charmc/src/X.charmi` (it cannot link LLVM): use `./x q test charmc/src/X.charmi`.
- Advice only, no refusal: after three lookups in a row, and for a raw `sed -n`, `grep -rn`, `cat` of a doc or a
  hand-run compiler where `./x at`, `./x grep`, `./x doc` or `./x try` does it.

Each refusal names the replacement.  When the tools really cannot do it, add `# x-ok: <reason>` (edits) or
`# wait-ok: <reason>` (waits) to the command and say so in your report.  Other agents have no hooks; the rules are
the same.

## Rules

- **Batch.**  All the edits for one idea, then one check; chain dependent steps:
  `./x q check && ./x q dev && ./x q test tests.unit.test_x`.
- **Long jobs** (over about 90 s) run as `./x q -t SECS ...` in the background (your harness's background mode);
  do other work, then `./x q --last` when it has finished.  To be woken by something you did not start, `./x wait
  FILE -k REGEX` (or `--pid PID`), also in the background (exit 124 means "timed out", not a result).  Never wrap
  it in an outer `timeout` shorter than `-t`.  Exit 124 from a test is a hang, not slowness; exit 137 is a kill by
  the memory cap: report both as findings.
- **No `-O2` build of the compiler in the loop** (`tests/charmc/wasm_build.py`, the full `./ci.sh`); `./ci.sh
  --quick` once, before pushing a compiler change.
- **Work on std or examples only** needs no compiler build: `./x q test` picks the cached compiler.
- **Tests you add:** no wall-clock assertions, no `sleep` to synchronize, small inputs (100, 1,000).

## Where a test goes

- Must run and print: `tests/run/<name>.charmi` with an `// expect-output:` block; must be rejected:
  `tests/reject/<name>.charmi` with its `// expect-error: CODE at line N` lines; `test` blocks: `tests/test/`.  Run
  one with `./x q test -k NAME`.
- Needs Python around it (several processes, a server, a build): `tests/unit/test_*.py`.
- Generated files changed on purpose: `./x q regen` for the VS Code grammar snapshots of the spec's examples; a
  compiler dump golden (`tests/charmc/goldens/dumps/`) with `./x run -- uv run python tests/charmc/golden.py
  --update`; then review `git diff --stat`.

When the change is ready: `./x preflight`, `./x regen` when needed, your tests, then commit and push (AGENTS.md
"Done means committed and pushed").
