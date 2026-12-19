---
name: charmi-inner-loop
description: >-
  The edit -> check -> build -> test loop for work on Charmi itself (the compiler, std, the test corpus,
  examples): `./x sub`, `./x py`, `./x check`, `./x check`, `./x build`, `./x test`, `./x try`.  Use whenever you are about to
  edit, compile, type-check, format or test code in this repository, run a test binary, or read a build
  or test log.
---

# The inner loop

| Step | Command | Time | Notes |
|---|---|---|---|
| Check one file | `./x check FILE.charmi [...]` | ~1 s (files of the checker ~10 s) | the language server's diagnostics (`charmi code diag`); **file-local**: it does not see other files' edits.  Exit 3: no answer, not checked |
| Check the compiler | `./x check` | ~10 s | `charmi check` of the compiler package by stage 0; no link; once per batch of edits, and before committing |
| Build the compiler | `./x build` | minutes | stage 0 (the pinned prebuilt `charmi`) builds `compiler/` into `build/bin/charmi`; only when you must run it |
| Run tests | `./x test [DIR\|FILE\|UNITTEST...]`, `./x test --affected [REV]`, `./x corpus [-k PAT]` | varies | `charmi test` by stage 0: the whole package, a compiler source dir (`sema`), any `.charmi` file or directory, or a `tests/unit` module (`tests.unit.test_x`); `corpus` runs the run/reject cases with `build/bin/charmi` |
| One file's `test` blocks | `./x test std.NAME` or `std/NAME.charmi`; `./x test compiler/src/DIR/NAME.charmi`; `./x test pkg/web/src/oidc.charmi`, `pkg.web.oidc`, `pkg/web` | seconds to a minute | |
| Try a small program | `./x try [run\|check\|test] <<'EOF' ... EOF` (or FILE) | seconds | 60 s limit, capped output; flags after `--` |
| Fast lints | `./x lint` | ~2 s | the compiler's lints and `tools/lint.py` (diagnostic-code table, check keys, corpus rules, CLI flags); one FAIL line per check, naming the fix; `./x preflight` runs it too |
| Format | `./x fmt [--write]` | seconds | `compiler/src` by `build/bin/charmi`; before committing |
| Before a push | `./x preflight` | ~10 s | no tracked scratch files, `./x lint`, `fmt --check` of std, examples and tests with `build/bin/charmi` (skipped when it is not built) |

**`./x q -- <command>`** (and the `./x check`, `./x build`, `./x test` forms) runs inside the memory cap, writes everything to
`build/q/<time>-<label>.log` and prints the exit status, the log's path, the first failure's block, the distinct
failure lines and the last 12 lines.  `./x q --last [-k PATTERN]` shows the newest log again without running
anything.  It is for builds and tests, and it already truncates: no `| tail`, no second run to see more.

**A probe** goes on the standard input of `./x try`, not into a scratch file first.  Its first output line names
the compiler it used and says when that one is older than `compiler/src`.  A probe that shows a bug becomes a test in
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
  sub("compiler/src/sema/body/access.charmi", "check_args(ck, call)", "check_args(ck, call, site)")
  insert_after_decl("compiler/src/sema/body/access.charmi", "check_args", NEW_HELPER_TEXT)
  rename("compiler/src/types/display.charmi", 2114, "is_integer", "is_int")
  EOF
  ```

  `rename` follows references across the package and refuses when the language server's answer is partial or the
  name is macro-generated; `replace_lines(p, a, b, text)` splices a range; `fix(p, line, "title")` applies a quick
  fix; `sh(cmd)` sees the files on disk, not the staged text.
- **A larger rewrite of a block:** your harness's edit tool.  **Many files:** a `charmi code fix` rule or a script.
- Never `sed -i` or an unchecked inline `python` replace on a repository file: a miss is silent.

## What the Claude Code hooks refuse

`.claude/settings.json` installs hooks (`.claude/hooks/`) for every Claude Code session in this repository:

- Shell edits of repository files (`sed -i`, `perl -i`, inline python that writes one).  Scratch, ignored and
  outside files are not covered.
- Foreground waits: a loop that sleeps, a `sleep` of 10 s or more.  Background commands pass.
- Advice only, no refusal: after three lookups in a row, and for a raw `sed -n`, `grep -rn`, `cat` of a doc or a
  hand-run compiler where `./x at`, `./x grep`, `./x doc` or `./x try` does it.

Each refusal names the replacement.  When the tools really cannot do it, add `# x-ok: <reason>` (edits) or
`# wait-ok: <reason>` (waits) to the command and say so in your report.  Other agents have no hooks; the rules are
the same.

## Rules

- **Batch.**  All the edits for one idea, then one check; chain dependent steps:
  `./x check && ./x build && ./x test tests.unit.test_x`.
- **Long jobs** (over about 90 s) run as `./x q -t SECS ...` in the background (your harness's background mode);
  do other work, then `./x q --last` when it has finished.  To be woken by something you did not start, `./x wait
  FILE -k REGEX` (or `--pid PID`), also in the background (exit 124 means "timed out", not a result).  Never wrap
  it in an outer `timeout` shorter than `-t`.  Exit 124 from a test is a hang, not slowness; exit 137 is a kill by
  the memory cap: report both as findings.
- **Before pushing a compiler change:** `./x check`, `./x lint`, `./x fmt`, `./x test --affected`; `./x gate` is the full run.
- **Work on std or examples only** needs no compiler build: `./x test` runs under stage 0.
- **Tests you add:** no wall-clock assertions, no `sleep` to synchronize, small inputs (100, 1,000).

## Where a test goes

- Must run and print: `tests/run/<name>.charmi` with an `// expect-output:` block; must be rejected:
  `tests/reject/<name>.charmi` with its `// expect-error: CODE at line N` lines; `test` blocks: `tests/test/`.  Run
  one with `./x corpus -k NAME`.
- Needs Python around it (several processes, a server, a build): `tests/unit/test_*.py`.
- Generated files changed on purpose: `./x regen` for the VS Code grammar snapshots of the spec's examples; then review `git diff --stat`.

When the change is ready: `./x preflight`, `./x regen` when needed, your tests, then commit and push (AGENTS.md
"Done means committed and pushed").
