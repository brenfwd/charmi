---
name: charmi-nav
description: >-
  Find code, docs, decisions and checklist items in the Charmi repository with small output (`./x find`, `at`,
  `sym`, `sig`, `uses`, `grep`, `outline`, `map`, `doc`, `d`, `todo`, `st`, `changed`). Use BEFORE reading or
  searching anything under charmc/, std/, tests/ or docs/; never read docs/spec/, docs/internals/ or
  docs/decisions.md (2 MB) whole.
---

# Finding things in Charmi

`outline at map grep find uses sym changed doc q` are the generic `x` core's commands (`tools/xcore`, user skill
`x-core`), taught `.charmi` by the Charmi plugin and configured by `.xcli/config.toml` (`grep` searches charmc std
tests tools examples docs; `map` defaults to charmc/src; `changed` compares with origin/<trunk>).  This skill is the
Charmi-specific part: the language-server commands, decisions, checklists, and where things are.

A checkout with `.jj/` at its root is a colocated jj (Jujutsu) checkout: load the user skill `jj` before any VCS
mutation; reads (`./x changed`, `git log`, `git show`) work as in git.  Scripts go through `tools/vcs.py`
(docs/tooling.md "Git or jj").

Each command prints a bounded answer and the line range to read next.  Everything a later turn does not need is
paid for again on every turn, so ask for the exact thing.

**Start of a task, one call:** `./x st; ./x todo <checklist> -k <lane>; ./x map charmc/src -k <word>`.  If `./x st`
reports a `scratch/STATE.md`, read that first.  Do not read a doc "for background".

**Then one call per question.**  Name everything the checklist item needs, and ask for it together:
`./x find a b; ./x at f:120 g:88; ./x grep -e x -e y dir --at`.  An exploration of 8+ lookups goes to a
smallest-tier search agent that returns `file:line` conclusions (`charmi-delegate`).

| You want | Run | Prints |
|---|---|---|
| Everything about a few names | `./x find NAME... [paths]` | per name: definition range, signature and doc, uses by declaration (max 20) |
| A definition's body | `./x sym NAME... [paths] [--sigs]` | the body; `--sigs`: also the signature of what it references |
| A signature and doc only | `./x sig NAME...` (`charmi code doc`) | signature, doc comment, definition range |
| Who uses a name | `./x uses NAME... [paths]` | each use with its declaration and range |
| The names on a line; where a call goes | `./x hover TARGET`; `./x def TARGET` (`charmi code hover\|find`) | types and signatures; `def`: the definition's range, signature, doc and use counts |
| Typed uses; a file's declarations; who offers what | `charmi code refs TARGET [--in PATH]`; `charmi code outline FILE [-k PAT] [--pub]`; `charmi code symbols QUERY`; `charmi code members TARGET`; `charmi code actions TARGET`; `charmi code q` (several from stdin); `--json` for NDJSON | compact `./x grep`-shaped text; TARGET is `MODULE.NAME`, `FILE:NAME`, `FILE:LINE:WORD[#N]`, `FILE:LINE:'text'`, `FILE:LINE:COL` or `FILE:LINE`: every printed `path` + `LINE` is a TARGET; exit 2 unknown or ambiguous, 5 no semantic answer (docs/tooling.md "charmi code") |
| The declaration around a line, or a range | `./x at FILE:LINE` or `FILE:A-B`, several per call | the declaration (<= 80 lines, else signature + 25 lines around); a range up to 200 lines, then the outline of the rest |
| What is in a file / a directory | `./x outline FILE [A-B] [-k PAT]`; `./x map [DIR] [-k WORD]` | declarations with `start-end`; files with size and header line |
| A pattern | `./x grep REGEX [paths]`, `-e A -e B`; flags `-i -F -w -l -c -m N -C N --rev REF --at [N] --include/--exclude GLOB -k PAT` | hits by file with declaration and range (Markdown: heading), max 60; `--at`: the first N declarations too; no match: closest names |
| What a lane changed | `./x changed [BASE] [paths] [--diff [-k PAT]]` | files since the merge base, +/-, declarations touched; `--diff`: the diff grouped by declaration, capped (replaces `git diff BASE -- files`) |
| A doc section; its contents; its list items | `./x doc NAME "heading"`; `./x doc NAME [-k PAT]`; `./x doc NAME --items` (`--lead N`) | the section (capped); headings with ranges; one line per item |
| Decisions | `./x d D-1953 2482`; `./x d D-1760..D-1769`; `./x d -k 'wasm seed'` (`--full`, `-n N`) | the entries (40 lines each; over 3 ids: title + 3 lines); matching titles |
| What is left in a slice | `./x todo [CHECKLIST] [-k LANE]` | open items (no argument: every checklist's counts; `-k` matches items and headings) |
| Where this lane stands | `./x st` | branch, commits, dirty files, compiler, last gate, master-ci |

- `NAME` in `./x doc` is any `docs/**/NAME.md` or `.agents/**` file, or a path; with no file match it is searched as
  a heading (decisions.md excluded: `./x d -k`).
- `sig`, `hover`, `def` forward to `charmi code` (the language server's engine, one-shot, in process; ~1 s; methods, `Self`, inferred types and imports are
  resolved).  When the tree does not compile, or the compiler is older than the tree, they fall back to the
  declaration's text and say so.  Prefer `sig`/`find` to `sym` when you only need to call something.
- Narrow with `-k`, a path or a range, never with `| grep` or `| head`.  A flag a command does not know is answered
  with its flag list.
- Do not re-read: what you read earlier is still in context, and a file you just edited is as you wrote it.

## Where things are

- `charmc/src/`: the compiler, by stage: `frontend/` (`lexer`, `parser`, `ast`, `resolve`, `macros`), `sema/` (the
  checker, `hir`, `types`, `ct/` the comptime interpreter), `middle/` (`lower/`, `cir`), `checkers/` (`linearity`,
  `borrow`, `ranges`, `callgraph`, `stack`), `backend/` (`codegen`, `llvmir`, `llvm`, `staticlink`), `build/`
  (`driver`, `project`, `deps`, the build cache), `tools/` (`audit`, `bindgen/`, `docgen`, `fix/`, `testrun`, package
  commands); `fmt/` the formatter, `lsp/` the language server, `support/`; `main`, `cli`, `diagnostics`, `codes` at the
  root.
- `std/`: the standard library.  `examples/minecraft`: the largest real program.
- `tests/run`, `tests/reject`, `tests/test`: the corpus (runs, is rejected, test blocks); `tests/unit`: Python
  unittest modules; `tests/charmc`: goldens and bootstrap builds; `tests/lsp`.
- `docs/spec/` (the language), `docs/internals/` (the compiler), `docs/std/` (std; each a directory: `index.md` and a file per chapter, `./x doc spec "heading"` searches them all), `docs/decisions.md` (every `D-NNNN`),
  `docs/checklists/` (one file per slice or wave), `docs/backlog.md`.
- `./x`: `tools/xcli/` (Charmi's commands), registered by `.xcli/plugins/charmi_x.py` with `tools/xcore/` (the
  pinned generic `x` core, user skill `x-plugins`); `tools/coord/`: gate, landing and seed scripts behind it;
  `.claude/hooks/`.
