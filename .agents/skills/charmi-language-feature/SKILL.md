---
name: charmi-language-feature
description: >-
  Definition of done for a new or changed Charmi language feature, diagnostic, or user-facing std API: the ergonomics
  gate (before/after on real code, diagnostics with help, comparison with Rust/Swift/Zig, docs, formatter, language
  server, ergonomics review) and the places in charmc that must change together. Use when designing, implementing or
  reviewing syntax, semantics, error codes, or std APIs that users write against.
---

# A language feature is done when it is pleasant to use

Correct is not enough (user, 2026-11-07). The bar is **MAGICAL** (user, 2026-11-16; std.wire is the reference):

- **M**inimal ceremony: the common case is one line.
- **A**ccurate errors: at the user's token, with the fix as `help`.
- **G**enerated boilerplate: comptime writes it, not the user.
- **I**nescapable safety: misuse does not compile.
- **C**omposable: hobby to Google scale through the same API (progressive disclosure, seams).
- **A**utocompleted: the language server knows every generated name and signature.
- **L**ean output: pay only for what is used (binary size, no unused libraries).

The slice's checklist (`docs/checklists/<slice>.md`) must show each of:

1. **Before/after on real code.** The feature applied to existing code (`examples/minecraft`, `std`, `tests/run`,
   `charmc`) beside what it replaces; the "after" is clearly shorter or clearer. If it is not, change the design,
   not the example.
2. **Common case first.** No ceremony for the common case: defaults, inference where unambiguous, no annotation the
   compiler can work out, no boilerplate repeated at each use. Safety stays; the compiler pays for it. Patterns to
   avoid are in `./x doc ergonomics-minecraft` (release ceremony, error re-wrapping, empty match arms, never-taken
   fallbacks).
3. **Diagnostics are part of the feature.** Each new error says what is wrong in the user's terms (types as written:
   `f64 in m/s`), points at the right span, and has a `help` with the fix. Tests assert the message text of the
   main errors (`tests/reject/`).  A lint or fmt rule (built-in or a plugin's) ships an automatic fix (a
   replacement the editor and `charmi code fix` apply) unless a fix makes no sense (a name, a doc comment, a
   function-length limit); then its `help` says exactly what to do (docs/tooling.md "Writing rules").  A style a
   feature wants is a lint, never docs only: charmc's built-in rules (`charmc/src/fmt/builtin.charmi`, clippy's
   groups: `correctness`, `style`, `complexity` on by default, `pedantic`, `restriction` opt-in; `charmc fmt
   --list`) get a `RULES` entry, a fixture in `tests/fmt_builtin/` and a row in docs/tooling.md "Built-in rules".
4. **Compared with other languages.** The decision note says how Rust, Swift, Zig, F#/Ada (those relevant) spell it
   and why Charmi's spelling is at least as easy.
5. **Taught.** A short idiomatic example in `docs/by-example/` and `docs/spec/`; the formatter and the language
   server (hover, completion) handle the new syntax in the same slice.
6. **Reviewed for ergonomics.** A reviewer writes a small program with the feature from the docs alone and reports
   friction; each finding is fixed or recorded in `docs/backlog.md` with a reason.

## What changes together (find each with `./x map charmc/src -k WORD`, then `./x outline`)

| Layer | Where |
|---|---|
| Syntax | `charmc/src/frontend/` (`lexer`, `parser`, `ast`); formatter `charmc/src/fmt/`; `tests/fmt/` |
| Meaning | `frontend/resolve`, `sema/` (`hir`, `types`); lowering `middle/`; checkers `checkers/` (`linearity`, `borrow`, `ranges`) |
| Errors | a new code needs its entry in the error-code tables (`./x doc internals "Error codes"`) and a `tests/reject/` case |
| Editor | `charmc/src/lsp/` (hover, completion, actions), `tests/lsp/`, VS Code snapshots (`./x regen`) |
| Docs | `docs/spec/`, `docs/by-example/`, a decision (`./x decision new <slug> "Title"`) |
| Tests | `tests/run/` (works), `tests/reject/` (diagnostics), `tests/test/`, curated charmc dump goldens via `golden.py --update`, snapshots via `./x regen` |

## Using the feature inside charmc or std: two phases

`charmc/` and `std/` must stay in the language the wasm seed's commit accepts (D-1953). **Phase A** adds the feature
to charmc without using it there and lands. The seed is refreshed on A's trunk commit. **Phase B** (a later branch)
uses it in `charmc/` or `std/`. Tests, examples and docs may use it in phase A. Details: skill `charmi-seed`.
`./x preflight` catches a phase-A lane that uses its own feature.
