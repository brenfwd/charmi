## Error codes and where they are reported

The registry is `ERROR_CODES` in charmc/src/codes.charmi: the source of truth for every diagnostic code, its
kebab-case name and its one-line summary.  Only a code listed there may be emitted, and `StaticMap` refuses a
duplicate at compile time; tests/unit/test_codes.py checks the tables.  `charmi explain CODE` prints a code's name,
severity and summary (charmc/src/explain.charmi); this chapter does not repeat them.

A code is a letter (the checker that reports it) and four digits: the first two are the **block** (named in
tools/codes/blocks.tsv), the last two the number in it.  A new code takes the next free number of its block.

The **line** of a diagnostic's primary span is part of the test contract (`// expect-error: CODE at line N`, see
[Tests](20-tests.md)), so a stage reports at the span that names the offending thing: the token, the name as
written, the declaration.  A secondary label points at the other half of the story (the first declaration, the
consuming use, the capture).

### Blocks, stages and files

| Blocks | Meaning | Stage | Reported in |
| --- | --- | --- | --- |
| S00-S03 | syntax | lexer, parser | `frontend/lexer.charmi`, `frontend/parser/` |
| N02 | imports, packages, module files | resolve | `frontend/resolve.charmi`, `frontend/resolve/` |
| N00, N01 | lookup, visibility | sema | `sema/visibility.charmi`, `sema/type_eval.charmi`, `sema/pattern.charmi`, `sema/untaken.charmi` |
| T00-T11 | types, calls, patterns, generics, declarations, places, annotations, control flow, errors, vectors, distinct types and units | sema | the `sema/` module named for the construct (`coerce`, `ops`, `calls`, `matching`, `interfaces`, `nominal`, `items`, `control_exit`, `stmts_let`, `vecops`, `distinct`, ...) |
| C00-C02 | compile-time evaluation, reflection, embedding | sema | `sema/ct/`, `sema/embed_*.charmi` |
| M00, M01 | macro expansion and hygiene | sema | `sema/macro_check.charmi`, `sema/macro_body.charmi`, `sema/calls.charmi` |
| X00 | `test` and `fuzz` blocks | sema | `sema/tests.charmi`, `sema/run.charmi` |
| L00-L02 | unreleased, moved and deferred linear values | linearity checker (CIR), plus sema where the rule is syntactic | `checkers/linearity/` (`reports.charmi`, `defers.charmi`), `sema/matching.charmi`, `sema/coerce.charmi` |
| B00-B02 | borrow conflicts, escaping references, threads | borrow checker (CIR) | `checkers/borrow_fn/` |
| P00, P01 | bounds and arithmetic proofs | range checker (CIR) | `checkers/ranges_fn/`; the rules for `/`, `%` and shifts also in `sema/ops_divshift.charmi` |
| P02 | stack depth | stack checker | `checkers/stack.charmi`, `checkers/callgraph.charmi` |
| F00 | `unsafe` and `@audited` audit | `charmc audit` | `charmc/src/tools/audit.charmi`, `charmc/src/tools/audit_model.charmi` |
| F01 | C interop | sema, `charmc bindgen`, driver | `sema/ffi.charmi`, `charmc/src/tools/bindgen.charmi`, `build/driver/` |
| F02 | linking and targets | driver | `build/targets.charmi`, `build/driver/` |
| K00-K03 | manifest, dependencies, lockfile and cache, files and host tools | project, deps, driver | `build/project/`, `build/deps/`, `build/vsel.charmi`, `build/buildstore.charmi`, `build/features.charmi` |
| X01 | formatter and lint plugins | fmt, driver | `fmt/lint.charmi`, `build/driver/file_lints.charmi` |
| X02 | documentation extraction | `charmi doc` | `charmc/src/tools/docgen.charmi` |
| I00, I01 | compiler bugs and gaps, resource limits | any stage | `diagnostics.charmi`, `main.charmi`, `cli.charmi`, `build/driver/report.charmi` |

`./x grep CODE charmc/src -l` finds the reporters of one code; a code that is also named in `lsp/` has a quick fix
there.

### Reporting rules that cut across stages

- **Syntax errors in imported files** (S-codes) are reported at their token, in that file.
- **Untaken `comptime` branches.**  Names in a `comptime if` branch that was not taken (or a `comptime for` body
  with no iteration) are still resolved, so lookup, visibility and type errors in them are reported when sema ends,
  once per (code, place) of the program, without instance or iteration notes.  Nothing is reported there when a
  checked branch already reported an error at the same place, nor after a statement that may be a macro call or in
  a block whose macro call failed to expand.
- **Linearity errors** name the value (``linear value `t` ...``) and carry a secondary label at the local's
  declaration (`created here`); L0101 and L0002 also label a use that consumed it (`consumed here`).  Each
  (code, local, span) is reported once.
- **Audit codes** (F0002-F0004) are listed in the `violations` of the audit report, not as diagnostics on stderr.
- **I0001** is an internal compiler error.  The formatter uses it for its own failures and writes nothing: a token
  or comment not emitted exactly once, or output that does not parse or is not equivalent to the input.
- **I0102** reports the parser's nesting limit (`MAX_NESTING` = 256) at the token that would open the next level.
- **K0001** points at the line of the offending `charmi.toml` key, or the line a TOML syntax error names; the
  dependency codes (K0101, K0201) point at the dependency's key line in the manifest that wrote it.
