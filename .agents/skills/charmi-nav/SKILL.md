---
name: charmi-nav
description: >-
  Find code, docs and design decisions in the Charmi repository with small output: `./x map`, `./x outline`,
  `./x sym`, `./x sig`, `./x hover`, `./x def`, `./x uses`, `./x grep`, `./x changed`, `./x doc`, `./x d`, `./x todo`, `./x st`. Use BEFORE reading or grepping any file under charmc/, std/, tests/ or docs/ --
  especially docs/spec.md, docs/internals.md and docs/decisions.md (2 MB), which must never be read whole or paged
  through with sed/cat.
---

# Finding things in Charmi without paging through files

Measured over 885 past agent transcripts: 40% of all shell output was `sed -n` paging and 14% `grep -n`, mostly
over the compiler sources, `docs/spec.md`, `docs/decisions.md` and `docs/internals.md`. Every byte of it is re-read
on every later turn. Ask for the exact thing instead; each command below prints a bounded answer and the line range
to read next.

| You want | Run | Prints |
|---|---|---|
| Which file does X live in | `./x map [DIR] [-k WORD]` (default `charmc/src`; cap output with `-k` filters, not `\| head`) | each file: lines, header summary |
| What is in a file | `./x outline FILE [A-B] [-k PAT]` (narrow with a line range or -k, not a pipe through sed/grep/head) | each declaration with `start-end` lines |
| The declaration around a line (a hit, a diagnostic), or a line range | `./x at FILE:LINE` or `FILE:A-B`, several per call (replaces `sed -n 'A,Bp'` and `grep -A/-B/-C`) | LINE: whole declaration when <= 80 lines, else signature + 25 lines around it; A-B: those lines, max 200, then the outline of the rest and a `read FILE:C-B` pointer; a bad range is one error line; `FILE@REV:LINE` / `FILE@REV:A-B` read it as of a commit (replaces `git show REV:FILE \| sed`); `--rev REF` does the same for `x grep`, `x outline`, `x at` and `x d` (another branch's code or decisions) |
| One function, type or constant | `./x sym NAME... [paths...] [--sigs]` (several names: one block each) | the body (one definition); `--sigs`: and the signature of each function/type it references |
| A function's signature and doc, not its body | `./x sig NAME... [paths...]` | signature, kind, doc comment, `start-end` |
| What the names on a line are | `./x hover FILE:LINE[:WORD]` | type or signature of each local, field, call |
| What a call on a line resolves to | `./x def FILE:LINE[:WORD]` | the same, plus where each is defined |
| Who uses a name | `./x uses NAME... [paths...]` | each use with the declaration it is in |
| A pattern, not a name (also `git grep -n -E 'a\|b' -- dirs`) | `./x grep [-i] [-F] [-w] [-l\|-c] [-m N] [-C N] [--rev REF] [--at [N]] REGEX|-e RE [-e RE...] [paths...]` (a pattern git rejects is retried as basic regex, then fixed string, with a note) | hits grouped by file with the declaration and its range (`[check_attrs 812-861]`; Markdown: the nearest heading), at most 60 (`-m N`: N, the rest as per-file counts); `--at [N]`: then the first N (3) declarations hit, as `./x at` prints them; repeated `-e`: one block per pattern; no match: `closest names: ...` |
| Everything about a few names at once | `./x find NAME... [paths...]` | per name: definition range + signature/doc (declaration text without a compiler) + uses grouped by declaration (max 20) |
| What a lane changed (reviewers) | `./x changed [BASE]` | files since the merge base: +/-, declarations touched; `BASE paths --diff [-k PAT]`: the diff grouped by declaration, capped (replaces `git diff BASE -- files \| head`) |
| One section of a doc | `./x doc spec "error sets"` | that section only (capped, rest named) |
| A doc's table of contents | `./x doc internals` | headings with line ranges |
| A list of items (backlog, checklist) | `./x doc backlog --items` (a heading narrows; `--lead 3`: each heading with 3 lines) | `start-end` and first line per list item, under its heading |
| A decision | `./x d D-1953 2482` | those entries only |
| Many decisions | `./x d D-1760..D-1769` (`-n 200` for more than 40 lines each) | more than 3 ids: title, 3 lines, line range each |
| Decisions about a topic | `./x d -k 'wasm seed'` | matching titles with line ranges |
| What is left in a slice | `./x todo 11c [-k LANE]` (no argument: every checklist with open items; `-k` matches items and headings; over 40 open items and no `-k`: counts per heading) | open items only |
| Where this lane stands | `./x st` | branch, commits, dirty files, compiler, last gate, master-ci |

`./x doc NAME` takes any `docs/NAME.md` (`spec`, `internals`, `std`, `backlog`, `bootstrap`, `idioms`, `lsp`,
`style`) or a path, e.g. `./x doc docs/checklists/phase11c-defer.md`.

`sig`, `hover` and `def` ask the language server (about one second; methods, `Self`, inferred types and imported
names are resolved, which text search cannot do). Prefer `./x sig NAME` to `./x sym NAME` when you need to call
something, not change it: most definitions are read only for their signature. If the tree does not compile or
the compiler is older than the tree they fall back to the declaration's text and say so. Uses of a name across the
package stay with `./x uses` (the server's package-wide references take minutes inside charmc).

## Starting a task (measured: half of an agent's tool output came before its first edit)

One call, then read only what it points at:

```
./x st; ./x todo <checklist> -k <lane>; ./x map charmc/src -k <word>
```

Do not open the whole checklist, `git log`, `git status` and `date` separately, or read a doc "for background".
If `./x st` reports a `scratch/STATE.md`, read that first.

## Rules

1. **Locate, then read the range.** After `outline` or `sym`, read only `start-end` with the file-read tool
   (offset/limit). Do not read a compiler source file from line 1.
2. **Never `cat`/`sed` a whole doc or checklist.** `./x doc FILE` for the headings, then one section.
3. **Search narrowly.** For a name, `./x uses NAME`: it replaces `grep -n` followed by `sed -n` to see where each
   hit is (44% of greps were followed by one). For a pattern, `./x grep REGEX charmc/src/sema`: hits grouped by file,
   each with its declaration, capped at 60 with per-file counts for the rest.  `-l` (names) and `-c` (names with counts) are mutually
   exclusive and list the file with the most hits first.  A reviewer starts with `./x changed`
   (files, +/-, declarations touched), not `git diff`.  `cat -n` of a whole example or source file: `./x outline`,
   then a range.
4. **Do not re-read.** What you read earlier in the conversation is still in context; a file you just edited
   is as you wrote it.
5. **One call per task** (measured: 48% of lane tool calls were read-only lookups, 31% the 2nd+ of a run).  Name
   everything you need from the checklist item first, then one call:
   `./x find a b; ./x at f:120 g:88; ./x grep -e x -e y dir --at`.  An exploration needing 8+ lookups goes to a
   smallest-tier search agent that returns file:line conclusions.
6. **Batch independent lookups in one tool call** (`./x sym a; ./x sym b; ./x d 1479`): each extra turn re-reads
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
