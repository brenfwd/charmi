---
name: charmi-docs
description: >-
  Keep Charmi's documentation and examples true: which test guards which doc, how to refresh a page after its
  program changes, and the rules every doc follows (checked claims, the present tense, nothing project-internal).
  Use when you edit anything under docs/, README.md, examples/, an `explain` page or a `///` comment in std or
  pkg, and whenever you change behaviour, an API name, a flag or a diagnostic that a doc or an example shows.
---

# Docs and examples that stay true

The implementation is the truth, and the docs are checked against it.  A change to behaviour is not done until
the pages that describe it are right; a change to a page is not done until its claims were compiled, run or read
in the source.

## What guards what

| Doc | Kept true by | After changing it |
|---|---|---|
| `docs/by-example/NN-topic.md` and its program | `tests.unit.test_by_example`: the page shows the program; it compiles, runs and prints the page's console block | edit the `.charmi`, then `./x run -- uv run python -m tests.unit.test_by_example --update NN-topic` and read the diff |
| `skills/charmi/` (the skill `charmi`) | `tests.unit.test_skill_charmi`: every `charmi` block builds and runs (or passes `charmi test`), console blocks match, `references/errors.md` quotes the repros in `tests/unit/data/skill_charmi/reject` | `./x run -- uv run python -m tests.unit.test_skill_charmi --update` |
| whole programs in `README.md`, `docs/getting-started.md` | `tests.unit.test_doc_programs` (`charmi check`) | run the test |
| links between docs, `docs/NAME/FILE.md "Heading"` mentions | `tests.unit.test_doc_links` | run the test |
| `examples/` | `examples/check.py` (ci.sh's `examples` stage): each program prints its `// expect-output:` block at `-O0`, `-O2`, `-Os` and `-g`; `examples/rejected/` fails with its `// expect-error:` codes | `./x run -- uv run python examples/check.py --only examples/NAME` |
| `///` examples in `std/` and `pkg/` | they are tests: `./x q test std.NAME`, `./x q test pkg/NAME` | run them |
| `charmc/explain/CODE.md` | its README's format; the example is rejected with that code, the fix compiles | `charmi explain CODE` |
| the spec's examples in the VS Code grammar tests | snapshots in `editors/vscode/test/grammar/spec` | `./x regen` |
| diagnostic wording quoted in docs | `tests/unit/test_diagnostic_messages.py`, `tests/reject/` | search the docs for the old wording |

Formatting and lints for the programs: `./x fmt PATHS`; for an example outside a package, the lints run with
`charmc fmt --check --rule builtin:correctness,style,complexity,pedantic FILE...`.

## Rules for every page

1. **Checked, not remembered.**  Compile every sample (a fragment inside a probe: `./x try`), run every command,
   read the declaration of every API (`./x sig NAME`), ask `charmi explain CODE` for every code.  A sample that
   must be rejected is checked to fail with the code the page names.
2. **Complete.**  A feature, flag or module that exists is documented where a reader would look for it:
   the spec for the language, `docs/std/` for the library, `docs/tooling.md` and `docs/getting-started.md` for the
   commands, a by-example page for anything a newcomer needs to see run.  A page never describes what does not
   exist: plans live in `docs/future.md` and `docs/backlog.md`.
3. **The present tense.**  Describe what is.  No history ("used to", "was renamed", "since last month"), no dates,
   no commit hashes, no counts that go stale.  Git has the history.
4. **Nothing project-internal.**  No names of branches, tasks or planning documents, no private applications as
   the reason for a feature (give the technical reason), no notes to other contributors.  A stranger reads this.
5. **Idiomatic samples.**  `docs/idioms.md` and `docs/style.md` are the standard: the current forms (`pub fn
   main(env: &Env) !void`, `defer var x = ..`, the plain operator unless wrapping is meant), `charmc fmt` clean,
   lint-clean.
6. **One home per fact.**  Link to the page that owns a fact instead of repeating it; `docs/README.md` is the map
   and lists every document.
7. Markdown: lines up to 120 columns, relative links, ```` ```charmi ```` for Charmi code (`rs` in the top-level
   README, which GitHub highlights).

## Where a new fact goes

- New syntax or semantics: `docs/spec/` (the rule), a by-example page (seen running), `skills/charmi/` (if an agent
  writing Charmi must know it), `docs/idioms.md` (if it changes what good code looks like).
- A new std module or API: its `///` comments (they are `charmi doc` and the editor's hover), `docs/std/04-modules.md`
  (the module map lists every module) and a chapter or section of `docs/std/`.
- A new command or flag: `charmi help CMD` (in `charmc/src/cli.charmi`), `docs/tooling.md` or
  `docs/getting-started.md`.
- A new diagnostic code: the registry `charmc/src/codes.charmi`, a `tests/reject/` case, and an `explain` page when
  the message alone is not enough.
- A design decision with reasons and rejected alternatives: one file in `docs/design/`, edited in place when the
  rule changes.
