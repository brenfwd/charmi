---
name: charmi-nav
description: >-
  Find code, docs and declarations in the Charmi repository with small, bounded output: `./x find`, `at`, `sym`,
  `sig`, `uses`, `hover`, `def`, `grep`, `outline`, `map`, `doc`, `changed`, `st`.  Use BEFORE reading or searching
  anything under charmc/, std/, tests/ or docs/; never read a whole file of docs/spec/ or docs/internals/ to find
  one fact.
---

# Finding things in Charmi

The compiler and the docs are large: reading files whole wastes most of an agent's context.  Each command below
prints a bounded answer and the line range to read next, so ask for the exact thing.

`outline at map grep find uses sym changed doc q sub` are the commands of the generic `x` core (`tools/xcore`),
taught `.charmi` by the Charmi plugin (`.xcli/config.toml`, `.xcli/plugins/charmi_x.py`, `tools/xcli/`).  `grep`
searches charmc, std, tests, tools, examples and docs; `map` defaults to `charmc/src`; `changed` compares with the
trunk.

**Start of a task, one call:** `./x st; ./x map charmc/src -k <word>`.  Do not read a doc "for background".

**Then one call per question.**  Name everything the step needs and ask for it together:
`./x find a b; ./x at f:120 g:88; ./x grep -e x -e y dir --at`.  An exploration of eight or more lookups is worth
a small search agent that returns `file:line` conclusions.

| You want | Run | Prints |
|---|---|---|
| Everything about a few names | `./x find NAME... [paths]` | per name: definition range, signature and doc, uses by declaration (max 20) |
| A definition's body | `./x sym NAME... [paths] [--sigs]` | the body; `--sigs`: also the signatures of what it calls |
| A signature and doc only | `./x sig NAME...` | signature, doc comment, definition range |
| Who uses a name | `./x uses NAME... [paths]` | each use with its declaration and range |
| The names on a line; where a call goes | `./x hover FILE:LINE[:WORD]`; `./x def FILE:LINE[:WORD]` | types and signatures; `def`: the definition's range, signature, doc and use counts |
| The declaration around a line, or a range | `./x at FILE:LINE` or `FILE:A-B`, several per call | the declaration (up to 80 lines, else its signature and 25 lines around); a range of up to 200 lines |
| What is in a file or a directory | `./x outline FILE [A-B] [-k PAT]`; `./x map [DIR] [-k WORD]` | declarations (or Markdown headings) with `start-end`; files with size and header line |
| A pattern | `./x grep REGEX [paths]`, `-e A -e B`; `-i -F -w -l -c -m N --rev REF --at [N] --include/--exclude GLOB -k PAT` | hits by file with their declaration and range (Markdown: the heading), max 60; `--at`: the first N declarations too; no match: the closest names |
| What a branch changed | `./x changed [BASE] [paths] [--diff [-k PAT]]` | files since the merge base with the trunk, +/-, declarations touched; `--diff`: the diff grouped by declaration, capped |
| A doc section | `./x doc NAME "heading"`; `./x doc NAME [-k PAT]`; `./x doc NAME --items` | the section (capped); the headings with ranges; one line per list item |
| Where this branch stands | `./x st` | branch, commits ahead of the trunk, dirty files, which compiler the tools will use |

- `NAME` in `./x doc` is any `docs/**/NAME.md` or `.agents/**` file, or a path: `./x doc spec "5.2 Integer
  arithmetic"` searches every chapter of docs/spec/, `./x doc idioms "E5"` one rule.
- `sig`, `hover` and `def` ask the language server's engine (`charmi code`: one shot, in process, about a second;
  methods, `Self`, inferred types and imports are resolved).  When the tree does not compile, or the compiler is
  older than the tree, they fall back to the declaration's text and say so.  Prefer `sig` or `find` to `sym` when
  you only need to call something.
- `charmi code` itself has more: `refs TARGET [--in PATH]`, `outline FILE [--pub]`, `symbols QUERY`,
  `members TARGET`, `actions TARGET`, `diag`, and `q` (several queries from stdin); `--json` prints NDJSON.  A
  TARGET is `MODULE.NAME`, `FILE:NAME`, `FILE:LINE:WORD`, `FILE:LINE:'text'` or `FILE:LINE`: every `path` and line
  a command prints is one (docs/tooling.md "`charmi code`").
- Narrow with `-k`, a path or a range, never with `| grep` or `| head`.  A flag a command does not know is answered
  with its flag list.
- Do not read again what is still in your context; a file you just edited is as you wrote it.

A checkout with `.jj/` at its root is a colocated Jujutsu checkout: use `jj` for every change to history; reads
(`./x changed`, `git log`, `git show`) work as in git.  Scripts go through `tools/vcs.py` (docs/tooling.md "Git or
jj").

## Where things are

- `charmc/src/`: the compiler, by stage: `frontend/` (`lexer`, `parser`, `ast`, `resolve`, `macros`), `sema/` (the
  checker, `hir`, `types`, `ct/` the comptime interpreter), `middle/` (`lower/`, `cir`), `checkers/` (`linearity`,
  `borrow`, `ranges`, `callgraph`, `stack`), `backend/` (`codegen`, `llvmir`, `llvm`, `staticlink`), `build/`
  (`driver`, `project`, `deps`, the build cache), `tools/` (`audit`, `bindgen/`, `docgen`, `fix/`, `testrun`, the
  package commands); `fmt/` the formatter and the built-in lints, `lsp/` the language server, `support/`; `main`,
  `cli`, `diagnostics`, `codes` at the root.  `charmc/explain/`: the pages of `charmi explain`.
- `std/`: the standard library.  `pkg/`: the first-party packages (`web`, `image`, `pdf`, `linalg`, `errors`,
  `wasm`).  `examples/`: programs; `examples/minecraft` is the largest.
- `tests/run`, `tests/reject`, `tests/test`: the corpus (a program that runs and prints, one that is rejected with
  given codes, `test` blocks); `tests/unit`: Python unittest modules; `tests/charmc`: goldens and bootstrap builds;
  `tests/lsp`, `tests/fmt`.
- `docs/`: `spec/` (the language, the source of truth), `std/` (the library guide), `by-example/`, `idioms.md`,
  `style.md`, `tooling.md`, `internals/` (the compiler), `design/` (why), `backlog.md`, `future.md`;
  `docs/README.md` is the map.
- `./x`: `tools/xcli/` (Charmi's commands) over `tools/xcore/` (the generic core); `tools/coord/`: the build, regen
  and seed scripts behind it.  `.claude/hooks/`: the Claude Code hooks.  `third_party/deps.toml`: every vendored
  dependency, pinned.
