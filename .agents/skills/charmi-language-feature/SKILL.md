---
name: charmi-language-feature
description: >-
  Definition of done for a new or changed Charmi language feature, diagnostic, lint or user-facing std API: the
  ergonomics bar (before and after on real code, diagnostics with help, a comparison with Rust, Swift and Zig,
  docs, formatter, language server, an ergonomics review) and the places in the compiler that must change together.  Use
  when designing, implementing or reviewing syntax, semantics, error codes, or std APIs that users write against.
---

# A language feature is done when it is pleasant to use

Correct is not enough.  The bar is **MAGICAL**, and `std.wire` is the reference for it:

- **M**inimal ceremony: the common case is one line.
- **A**ccurate errors: at the user's token, with the fix as `help`.
- **G**enerated boilerplate: comptime writes it, not the user.
- **I**nescapable safety: misuse does not compile.
- **C**omposable: the same API serves a hobby project and a very large one (progressive disclosure, seams).
- **A**utocompleted: the language server knows every generated name and signature.
- **L**ean output: a program pays only for what it uses (binary size, no unused libraries).

The change (its pull request, and the design note when it has one) shows each of:

1. **Before and after on real code.**  The feature applied to existing code (`examples/minecraft`, `std`,
   `tests/run`, `charmi`) beside what it replaces; the "after" is clearly shorter or clearer.  If it is not, change
   the design, not the example.
2. **Common case first.**  No ceremony for the common case: defaults, inference where it is unambiguous, no
   annotation the compiler can work out, no boilerplate repeated at each use.  Safety stays; the compiler pays for
   it.  docs/idioms.md lists the patterns users should not have to write (release ceremony, error re-wrapping,
   empty match arms, fallbacks that are never taken).
3. **Diagnostics are part of the feature.**  Each new error says what is wrong in the user's terms (types as
   written: `f64 in m/s`), points at the right span, and has a `help` with the fix.  Tests assert the message text
   of the main errors (`tests/reject/`, `tests/unit/test_diagnostic_messages.py`).  A code that deserves a page
   gets one in `compiler/explain/`.  A lint or fmt rule ships an automatic fix (the editor and `charmi code fix`
   apply it) unless a fix makes no sense (a name, a doc comment, a length limit); then its `help` says exactly
   what to do (docs/tooling.md "Writing rules").  A style the feature wants is a lint, never docs only: the compiler's
   built-in rules (`compiler/src/lint/rules.charmi`; groups `correctness`, `style`, `complexity` on by default,
   `pedantic` and `restriction` opt-in; `charmi fmt --list`) get a `RULES` entry, a fixture in
   `compiler/src/lint/fixtures/` and a row in docs/tooling.md "Built-in rules".
4. **Compared with other languages.**  The design note (docs/design/) says how Rust, Swift, Zig, and F# or Ada
   where relevant, spell it, and why Charmi's spelling is at least as easy.
5. **Taught.**  The rule in `docs/spec/`, a short idiomatic example in `docs/by-example/`, a line in
   `skills/charmi/` when agents must know it, and the std guide (`docs/std/`) for a library API; the formatter and
   the language server (hover, completion) handle new syntax in the same change.  Skill `charmi-docs` has the
   tests that keep these true.
6. **Reviewed for ergonomics.**  A reviewer writes a small program with the feature from the docs alone and
   reports friction; each finding is fixed, or recorded in `docs/backlog.md` with a reason.

## What changes together (find each with `./x map compiler/src -k WORD`, then `./x outline`)

| Layer | Where |
|---|---|
| Syntax | `compiler/src/syntax/` (`lexer`, `expr`, `decl`); the formatter `compiler/src/fmt/`; `tests/fmt/`; the VS Code grammar in `editors/vscode/` |
| Meaning | `sema/`, `types/`; lowering in `cir/`; the checkers in `analysis/` |
| Errors | a new code is an entry of the registry `compiler/data/codes.tsv`, with a `tests/reject/` case and, when it explains itself, a page in `compiler/explain/` |
| Editor | `compiler/src/lsp/` (hover, completion, actions), `tests/lsp/`, the VS Code snapshots (`./x regen`) |
| Docs | `docs/spec/`, `docs/by-example/`, `docs/std/`, `skills/charmi/`; a design note in `docs/design/` for a rule worth its reasons |
| Tests | `tests/run/` (it works), `tests/reject/` (its diagnostics), `tests/test/`; snapshots with `./x regen` |

## Using the feature inside compiler/ or std/: after a re-pin

`compiler/` and `std/` must stay in the language that the pinned stage 0 accepts, because stage 0 builds them.  The
change that adds the feature lands without using it there; the stage-0 pin is then refreshed (`./x bootstrap --pin`,
docs/bootstrap.md "Refreshing the pin"), and a later change uses the feature in `compiler/` or `std/`.  Tests,
examples and docs may use it at once.  `./x preflight` catches a change that uses its own feature too early.
