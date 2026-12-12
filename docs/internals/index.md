# Compiler internals

`charmc`, the compiler (`charmc/src`), is written in Charmi and links statically against LLVM.  A compile is a fixed
sequence of stages over arenas addressed by `u32` ids: `project` (the `charmi.toml`, dependencies and source roots),
`parse` (lexer and parser, `frontend/`), `resolve` (the module graph and name binding), `sema` (types, comptime
evaluation, macro expansion, the typed HIR; `sema/`), `lower` (HIR to CIR, `middle/`), the CIR checkers (linearity,
borrow, ranges and the call graph; `checkers/`), and the back end (LLVM IR text, object code, an in-process lld link;
`backend/`).  `build/driver.charmi` runs them and decides when to stop; the first chapter draws the sequence and the
second lists where each error code is reported.  `charmi debug WHAT FILE` prints a stage's output (tokens, AST, module
graph, HIR, CIR, LLVM IR).

The language is defined by the spec (`docs/spec/index.md`); when a chapter and the code disagree, fix one of them in the
same change.  The remaining chapters describe the stages and the tools built on them (the `charmi` command, the
formatter, the package graph, generators, tests, bootstrap).  Test drivers in `tests/*.py` and `examples/check.py` are
Python, run with `uv`.

<!-- split-docs:toc -->
## Chapters

- [Pipeline and module APIs](01-pipeline-and-module-apis.md)
- [Error codes and where they are reported](02-error-codes-and-where-they-are.md)
- [Lexer](03-lexer.md)
- [Parser](04-parser.md)
- [Sema](05-sema.md)
- [Macros](06-macros.md)
- [Lowering](07-lowering.md)
- [CIR checkers](08-cir-checkers.md)
- [Codegen](09-codegen.md)
- [The charmi command](10-the-charmi-command.md)
- [charmi doc and doc examples](11-charmi-doc-and-doc-examples.md)
- [Driver and CLI](12-driver-and-cli.md)
- [Audit](13-audit.md)
- [Standard library](14-standard-library.md)
- [Formatter](15-formatter.md)
- [charmc support](16-charmc-support.md)
- [The package graph](17-the-package-graph.md)
- [Seed tag](18-seed-tag.md)
- [Bootstrap](19-bootstrap.md)
- [Tests](20-tests.md)
- [C sources and system libraries](21-c-sources-and-system-libraries.md)
- [Generators](22-generators.md)
<!-- /split-docs:toc -->
