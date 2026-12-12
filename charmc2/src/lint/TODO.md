# lint/: lints and their fixes

Layer 10.  Depends on: `syntax`, `diag`, `api` (for typed rules), `fmt` (for the `unformatted` rule).
Milestone 7 (the syntactic rules that the formatter corpus exercises are needed with `fmt/` in milestone 0).
Behaviour: the lint tables of `docs/style.md` and `docs/tooling.md`, the built-in lint suite's fixtures
(`tests/fmt_builtin`), and the `[lints]` settings.

## Design

- A **rule** is a value: its name, group, default level, documentation, and one of two shapes:
  - *syntactic*: a function of one file's tokens and tree; runs with nothing but `syntax/`;
  - *typed*: a function called once per checked body with the typed facts of that body (through the body hook
    of `sema/`) or once per declaration with `api/` queries.
- Rules report `diag.Diagnostic`s with **fixes** as edits.  `charmi code fix` and the language server apply
  them; a fix must leave the file parsing and must be idempotent.
- Rules run as jobs beside checking, cached per file or per body by fingerprint, and never slow the path from
  source to executable: `build` and `run` do not wait for lints unless a rule is set to `forbid`.
- Levels come from `charmi.toml` (`[lints]`), with `// fmt-allow: rule reason` comments as local exceptions,
  exactly as documented.
- User-defined rules (the plug-in mechanism the documentation describes) are loaded by the driver and receive
  the same two shapes.

## Rules

Every built-in rule in the documentation's tables, in its group.  The list and each rule's examples are in
`docs/`; a rule that the fixtures show firing where the documentation's wording says it should not (or the
reverse) is a question for the design owner, not a judgement call.
`unused-import` suppresses itself for an import that already has a resolution error.

## Acceptance

- The built-in lint suite (`tests/fmt_builtin` and the lint cases the test inventory lists) passes: findings and
  fixed outputs.
- Each rule has a fixture with a finding, a non-finding and its fix; applying all fixes to the repository's
  tree changes nothing (the tree is clean today).
- Lint time for the compiler's own sources on 16 cores under 1 s, and zero added time to `build`.
