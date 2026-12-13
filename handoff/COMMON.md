# Rules for every lane of the clean-room rewrite

You implement one part of a new Charmi compiler.  The whole design is in the repository: `charmc2/PLAN.md` (read
it completely, first) and one `TODO.md` contract per directory under `charmc2/src/`.  Your task names yours.

1. **Clean room.**  You may read: `docs/spec/` (the language), the rest of `docs/` EXCEPT `docs/internals/`,
   `std/`, `pkg/`, `examples/`, `tests/`, `tools/`, `charmc2/`, `charmc/explain/`, and the repository's rule files
   (`CLAUDE.md`, `.agents/skills/`).  You may run the installed compiler as a black box to observe behaviour:
   `~/source/cp-next/build/bin/charmc` (and `charmi` beside it), always through `./x run -- ...`.
   You may NOT open, search or list anything under `charmc/src/`, `charmc/tests/`, `charmc/testdata/` or
   `docs/internals/`, by any tool, for any reason: not to "check how it is done", not for a name, not for a test.
   Your transcript is audited for it, and work that drew on the old implementation is thrown away.  The
   navigation commands search the old tree by default: ALWAYS give `./x find`, `./x grep`, `./x uses`, `./x map`
   and `./x sym` explicit paths (`charmc2`, `std`, `docs/spec`, `tests`, ...); never run them without paths.  The
   inner-loop and navigation skills mention `charmc/src` because they predate the rewrite: for you their commands
   apply to `charmc2/` only.
2. **The contract is the design.**  Implement what your `TODO.md` says, the way that fits it best inside your
   directory.  Do not change another directory's files or contract, do not add an interface between directories
   that no contract names, do not import from a higher layer (PLAN.md section 4).  When the contract is wrong,
   incomplete or ambiguous, or the specification does not answer something you need: that is a QUESTION.  Send it
   with the SendMessage tool to `main` (the design owner): the directory, the sentence in doubt, the options you
   see and which you would pick.  Keep working on parts the question does not block; do not guess and move on.
   If an answer has not arrived when everything else is done, stop and list the question in your report.
3. **Quality bar** (PLAN.md "Code"): idiomatic Charmi; payload enums with exhaustive `match`; typed ids and
   `?Id`; methods on the owning type; no text as identity; no global mutable state; functions under about 60
   lines; a `///` line on every `pub` item; comments say what or why, never history; deterministic output.
   `docs/llms.md`, `docs/idioms.md` and `docs/style.md` describe the language as users write it: follow them.
   The code must compile with the installed compiler (it is the bootstrap compiler); if a language feature you
   want is not accepted by it, say so in the report instead of working around it silently.
4. **Tests first-class**: unit tests as `test` blocks in the module; stage tests as fixture files under
   `charmc2/src/DIR/fixtures/`.  Write the fixtures for a rule before the code for it.  Your directory is done
   when every item of its "Acceptance" list passes, not before; record measured numbers where the contract asks.
5. **How to build and test**: `./x next check`, `./x next build` (binary at build/next/charmc), `./x next test
   [DIR...]` (the `test` blocks of those source directories), `./x next corpus [-k PATTERN]`, `./x next lint`
   (the dependency-table and clean-room tests); set `CHARMC=~/source/cp-next/build/bin/charmc` (the
   bootstrap compiler).  The allowed imports of your directory are its line in `charmc2/tests/layers.tsv`.  Everything that compiles or
   runs Charmi goes through `./x` (a shared 8 GB memory cap).  Never wait in the foreground: start long runs with
   run_in_background and end your turn; you are woken when they finish.
6. **Repository rules**: read `CLAUDE.md`.  Push only your own lane branch (`jj git push -b <lane>`, or git for a git worktree lane); never `rewrite` or any other branch.  Never touch `charmc/`.  Commit as you go on your branch,
   each message ending with exactly `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` (the project's
   attribution convention; no other trailer).  Before reporting: `./x preflight` passes (it checks formatting,
   lints and the wording of every text file: never write the words the wording check forbids, and never mention
   the project's internal process in code or comments), and `python3 tools/doc_drift.py` prints nothing.
   **jj, not git** (from 2026-12-13 11:00Z; lanes started before keep their git worktree): your checkout is a jj
   workspace (`jj workspace add`, made for you), so load the `jj` skill.  `jj describe -m` at the start, `jj commit -m`
   as you go, `jj bookmark set <lane> -r @-` after each commit, read-only git only.  Behind the trunk: `jj git fetch`
   then `jj rebase -b @ -o rewrite@origin` (conflicts stay in the commit; resolve them, never abandon to dodge one).
   Report the commit id of your tip.
7. **Done** means: acceptance passes, `TODO.md` deleted in your last commit (unless you stopped on a question or
   did only part: then leave it and say exactly which acceptance items pass).  What a later directory needs to
   know goes into your code's doc comments, not into a note.
8. **Report** (at most 25 lines, once): what exists (modules, public surface in a line each), acceptance items
   with their results and measured numbers, questions asked and their state, what is left, anything in the
   contract you would change and why.

## Added 2026-12-15 (applies to every lane started after this date)

- There is no turn or context budget: finish the contract yourself, committing verified work as you go.
- Conventions checked by `./x next lint` (it prints one verdict line: read it): the dependency table
  (`charmc2/tests/layers.tsv`), the clean room, `unsafe` only under `base` and `jobs`, no hand-written source
  file over 1,500 lines.  A directory that needs `unsafe` asks for a primitive in `base` instead.
- `./x next check|build|test` compile against this checkout's `std`; `./x q test std.NAME` needs
  `CHARMI_STDLIB=$PWD/std` when you changed std.
- The clean room covers every way of looking: never open, search, list, count or grep anything under
  `charmc/src`, `charmc/tests`, `charmc/testdata` or `docs/internals`; give every search explicit paths that
  exclude them.  (The parser's corpus test reads `charmc/` as input bytes, with the user's permission; that is
  the only exception.)
- Observable behaviour is probed, not guessed: where the installed compiler can show what it does (a message,
  a label, an accepted flag, a layout, a rendering), run it as a black box and reproduce it; where it cannot,
  say "not producible" and name your choice in the doc comment.  A guess reported as done is a defect.
- Implemented and complete on `rewrite`: `base` (ids, tables, `Store`, hashing, `Ctx`, `decl`), `source`,
  `diag` (with a byte codec), `targets`, `project`, `jobs`, `types` (pool, facts, classify, `Layouts`, text
  with `Defs`, display, mangle), `cir`, `sema/query` (the engine), `syntax`.  Read their module doc comments
  before designing against them; ask the design owner for a surface to grow rather than working around it.
- Language traps earlier lanes met: `package`, `union`, `type`, `linear` are keywords; `.{ .. }` does not exist
  (name the struct in a literal); a line beginning with `.Variant(` continues the statement above; safe code
  may not recurse (use work lists, `@recursive` with a bound, or `job.grow_stack`); `pub(test)` items are
  usable only inside `test` blocks; a `Ctx` is linear; a struct holding `&T` or a slice of job memory beside a
  `Ctx` stays tied to it (pass the big thing as its own parameter; results that outlive the job go into an
  allocator the caller passes); a method named `name` on a type breaks `expect a == b` on it; `is` binds only
  in `if`/`while`; there is no `while let`; methods on primitive integers are limited (write a helper).
- Your worktree is a clean room: the file `.clean-room` at its root (not tracked) lists the forbidden paths,
  and after you merge `rewrite` the `./x` navigation commands skip them in default searches and refuse them
  when named.  That guard does not cover raw shell commands (`grep -r`, `find`, `wc`, `cat`): those are still
  yours to keep away from the old compiler.
- VERIFY WITH THE WHOLE PACKAGE.  `./x next check` is a test build of the whole package that runs nothing
  (about 10 s cold): run it before every commit.  A test build of one file or directory checks only the
  program its tests make, and a call through a `dyn` view takes its borrow summary from the implementations
  in that program, so only the whole package shows every error; generic code is checked only where it is
  instantiated.  Before you report: `./x next check`, `./x next test` (everything, about a minute),
  `./x next lint`, `./x next fmt`, `./x preflight`, each read by its exit status or verdict line.

## Design grounding (user rule, 2026-12-13)
Every design choice is grounded in state-of-the-art compiler work. A design comment or contract names its precedent: rustc (queries, MIR, drop elaboration), salsa / rust-analyzer (incremental), Cranelift (regalloc2, ABI), LLVM, Zig, Swift, Go, stacker, rayon, and so on. A novel part says why it is maintainable and gives the measurement that shows it is fast. A question to main states the precedent behind your default.

## Installed-compiler workarounds (user rule, 2026-12-13): TODO(workaround/<id>)
Code that should compile but doesn't on the installed compiler is marked on the line above with `// TODO(workaround/<id>): <brief explanation>`. That covers a workaround, a less natural form, a skipped or weakened test, a disabled check, an avoided feature, an API shaped around a limit, and a stub left because a construct is refused. Each id has a row in `charmc2/WORKAROUNDS.md` and a probe in `charmc2/tests/workarounds/<id>.charmi` (the natural form, refused today). A new limit adds its row and probe in the same commit. Lint fails on a marker without an id, an unknown id, a row nothing uses, and a probe that now compiles. A lane report lists every marker it added.

## Use what std has (user rule, 2026-12-13)
Before writing a data structure, a lookup table or a helper, search std for one (`./x find NAME`, `./x map std -k WORD`). Fixed key→value tables use `static_map` / `StaticMap`. An enum's own names are derived from `E.variants`, never re-typed. An enum→value table over every variant is an exhaustive `match`. A missing std facility is added to std, or its gap fixed, not written privately. Reviewers flag every hand-rolled copy of a std facility.

## Patterns become lints (user rule, 2026-12-13): no ratchets, ever
A defect pattern found by a review, by main or by you becomes a lint warning, a checker in `./x next lint` now, plus a `charmi lint` rule row in charmc2/src/lint/TODO.md for the new compiler. It lands with zero findings: every existing violation fixed in the same lane. Never a baseline, a counter, an allowlist or a "new code only" mode. A rule is precise enough that every hit is a real fix; if it can't be, narrow it until it is.

## Sweeps wait for owners
A change that edits many directories (a dedup, rename or codemod sweep, a new lint's fixes) touches only directories
no running lane owns; owned ones are swept when their lane lands.  Parallel lanes in separate directories stay cheap;
overlapping ones cost a merge round each.

## Model tiers (normal)
A helper you spawn runs on the tier its work needs: Opus for hard design, deep bugs or long build-and-fix work; Sonnet for well-specified edits, merges, reviewers and tooling; Haiku for searches and log reading. Never Fable.
