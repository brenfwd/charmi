# Charmi documentation

Every document, and what it is for.  Each fact has one home: the pages link to each other instead of repeating
one another.

## Learn the language

| | |
|---|---|
| [Getting started](getting-started.md) | Build the toolchain, make a project, test it, add a dependency, build a release; a mapping from Rust. |
| [Charmi by Example](by-example/README.md) | One short, runnable program per feature, each with its real output: from values and control flow to linear types, comptime, fibers, protocols and packaging. |
| [Effective Charmi](idioms.md) | The rules of idiomatic code, each with a before and an after, and the lint that checks it. |
| [Style](style.md) | The one formatting style, the built-in lints, and how names are chosen in the standard library. |
| [Examples](../examples/README.md) | Longer programs: servers, parsers, a Raft key-value store, a Minecraft server. |

## Reference

| | |
|---|---|
| [Language specification](spec/index.md) | The source of truth for the language: grammar, types, linearity and borrowing, the no-panic rules, comptime, unsafe and FFI, modules and packages, the compiler's architecture, and [the contract between the compiler and `std`](spec/10-compiler-and-standard-library.md) (intrinsics, start-up, runners, layouts). |
| [Standard library guide](std/index.md) | `std` module by module; [the module map](std/04-modules.md) lists every module.  `charmi doc` renders the API reference from the `///` comments. |
| First-party packages | [`web`](../pkg/web/README.md), [`image`](../pkg/image/README.md), [`pdf`](../pkg/pdf/README.md), [`linalg`](../pkg/linalg/README.md), [`errors`](../pkg/errors/README.md): libraries that live in `pkg/` and are added with `charmi add`. |
| [Tooling](tooling.md) | The formatter and its plugins, the built-in lints, `charmi code` (semantic queries, fixes, renames), build steps and generators, packaging, profiling. |
| [Debugging](debugging.md) | lldb and gdb with Charmi's pretty-printers. |
| [Language server](lsp.md) | What `charmi lsp` implements, for editor integrations. |
| `charmi explain CODE` | What a diagnostic code means, with an example and the fix (the pages are in `charmc/explain/`). |

## For coding agents

| | |
|---|---|
| [llms.md](llms.md) | A compact reference for writing, reading and debugging Charmi, in which every program is compiled by the test suite.  It is also the skill `charmi`. |
| [AGENTS.md](../AGENTS.md) and [the skills](../.agents/skills/README.md) | The rules and task procedures for agents that work on Charmi itself. |

## How Charmi is built

| | |
|---|---|
| [Design notes](design/README.md) | One document per topic: the rule, why, the alternatives that were rejected, and what would change the answer. |
| [Proposals](proposals/README.md) | Designs of features that are not implemented yet; each says so on its first line. |
| [Compiler internals](internals/index.md) | The stages of `charmc` and their contracts, the diagnostic codes and where they are reported, the driver, the tests. |
| [Bootstrap](bootstrap.md) | The WebAssembly seed, the stages, and how to check that the compiler reproduces itself. |
| [Backlog](backlog.md) and [future features](future.md) | Known bugs and agreed work; directions that are intended but not scheduled. |
| [Contributing](../CONTRIBUTING.md) | The workflow, the test tiers and the project's rules. |
