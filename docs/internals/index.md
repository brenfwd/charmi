# Compiler internals: stage contracts (charmi0 and charmc)

> charmi0 (`charmi0/*.py`, `charmi0.X` below) was deleted from HEAD (D-1477); it is at the tag `charmi0-seed-1`.  Sections that
> describe its modules are the contracts charmc ports; the file and function names in them are the Python ones.

This document is the contract between the stages of the bootstrap compiler.
`charmc` (`charmc/src`) ports the same stages and keeps their contracts; where it
differs, its section says so.  `charmi0` was deleted from HEAD (D-1477; the tag
`charmi0-seed-1` keeps it, see "Seed tag" below and docs/bootstrap.md): new stages
and contracts land in `charmc` only.
The language itself is defined by the spec (`docs/spec/index.md`); deviations and
gap-filling rules live in `docs/decisions.md`. When this file and the code
disagree, fix one of them in the same change.

charmi0 was Python 3.12, standard library + `llvmlite` only, written so that its
structure ports line by line to Charmi (it did); charmc is Charmi on std and
LLVM-C (`std.llvm`). The test drivers (tests/*.py, examples/check.py) are Python,
run with **uv** (`uv run python tests/run_tests.py ...`). No parser generators.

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
