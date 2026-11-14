---
name: charmi-nav
description: >-
  Find code, docs and design decisions in the Charmi repository with small output: `./x map`, `./x outline`,
  `./x sym`, `./x doc`, `./x d`. Use BEFORE reading or grepping any file under charmc/, std/, tests/ or docs/ --
  especially docs/spec.md, docs/internals.md and docs/decisions.md (2 MB), which must never be read whole or paged
  through with sed/cat.
---

# Finding things in Charmi without paging through files

Measured over 1,000 past agent transcripts: 83 MB of tool output was `sed -n` paging and 30 MB `grep -n`, mostly
over the compiler sources, `docs/spec.md`, `docs/decisions.md` and `docs/internals.md`. Every byte of it is re-read
on every later turn. Ask for the exact thing instead; each command below prints a bounded answer and the line range
to read next.

| You want | Run | Prints |
|---|---|---|
| Which file does X live in | `./x map [DIR] [-k PAT]` (default `charmc/src`) | each file: lines, header summary |
| What is in a file | `./x outline FILE [-k PAT]` | each declaration with `start-end` lines |
| One function, type or constant | `./x sym NAME [paths...]` | the body (one definition) or the locations |
| One section of a doc | `./x doc spec "error sets"` | that section only (capped, rest named) |
| A doc's table of contents | `./x doc internals` | headings with line ranges |
| A decision | `./x d D-1953 2482` | those entries only |
| Decisions about a topic | `./x d -k 'wasm seed'` | matching titles with line ranges |

`./x doc NAME` takes any `docs/NAME.md` (`spec`, `internals`, `std`, `backlog`, `bootstrap`, `idioms`, `lsp`,
`style`) or a path, e.g. `./x doc docs/checklists/phase11c-defer.md`.

## Rules

1. **Locate, then read the range.** After `outline` or `sym`, read only `start-end` with the file-read tool
   (offset/limit). Do not read a compiler source file from line 1.
2. **Never `cat`/`sed` a whole doc or checklist.** `./x doc FILE` for the headings, then one section.
3. **Search narrowly.** `git grep -n PATTERN -- charmc/src/sema` with a directory, and `-l` or `-c` first when a
   pattern may match hundreds of lines. Uses of a symbol: `git grep -nw NAME -- charmc std | head -40`.
4. **Do not re-read.** What you read earlier in the conversation is still in context; a file you just edited
   is as you wrote it.
5. **Batch independent lookups in one tool call** (`./x sym a; ./x sym b; ./x d 1479`): each extra turn re-reads
   the whole conversation.

## Where things are

- `charmc/src/` -- the compiler (Charmi). Pipeline: `lexer` -> `parser` (`ast`) -> `resolve` -> `sema/` (`hir`,
  `types`) -> `lower` (`cir`) -> checkers (`linearity`, `borrow`, `ranges`) -> `codegen` -> `driver`/`cli`.
  `comptime*`, `macros`: compile-time evaluation. `fmt/`: formatter. `lsp/`: language server. `project`, `deps`:
  packages and the build tool. Run `./x map charmc/src -k WORD` rather than trusting this list.
- `std/` -- the standard library. `examples/minecraft` -- the largest real program.
- `tests/run`, `tests/reject`, `tests/test` -- the corpus (programs that run, are rejected, test blocks);
  `tests/unit` -- Python unittest modules; `tests/charmc` -- goldens and the bootstrap builds; `tests/lsp`.
- `docs/spec.md` (the language; source of truth), `docs/internals.md` (how the compiler works),
  `docs/decisions.md` (every `D-NNNN`), `docs/checklists/` (one file per slice), `docs/backlog.md`.
- `tools/coord/` -- gate, landing and seed scripts behind `./x`.
