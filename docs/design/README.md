# Design notes

One note per topic: the rule, why, the alternatives rejected, what would change the answer.  A note is edited in place
when a rule changes; it is not appended to.  Notes describe what is built; designs of what is not live in
[docs/proposals](../proposals/README.md).

## Language

| Topic | Note | What it decides |
|---|---|---|
| Ownership and linearity | [ownership-and-linearity.md](ownership-and-linearity.md) | Values have one owner; `linear` values are never dropped implicitly. |
| Borrowing | [borrowing.md](borrowing.md) | Borrows and view types, checked on the mid-level IR with per-function escape summaries. |
| Range proofs | [range-proofs.md](range-proofs.md) | Division, shifts and indexing must be proven in range; where arithmetic is proven it costs nothing. |
| Comptime | [comptime.md](comptime.md) | Types are values; generics are functions with `comptime` parameters, run by an interpreter in the compiler. |
| Macros | [macros.md](macros.md) | No macro language: a macro is a comptime function over `Tokens` or `Ast(K)`. |
| Errors | [errors.md](errors.md) | Safe code cannot panic; failure is a value or needs a proof. |
| Interfaces | [interfaces.md](interfaces.md) | Interfaces, constraints and `dyn`. |
| Patterns | [patterns.md](patterns.md) | Pattern matrices, exhaustiveness, `is` tests. |
| Declarative linear sugar | [linear-sugar.md](linear-sugar.md) | Typestate and linear-handle declarations on top of true linearity. |
| Allocators | [allocators.md](allocators.md) | `RawAllocator` and `Allocator`, the heap, arena and fixed-buffer allocators. |
| Channels and select | [channels-and-select.md](channels-and-select.md) | `std.sync` channels and the `select` statement. |
| Fibers | [fibers.md](fibers.md) | Fibers, threads and the stack switch as the only compiler piece. |
| Testing | [testing.md](testing.md) | `charmi test`, `std.testing`, simulated time. |
| C interoperability | [c-interop.md](c-interop.md) | `@c_import`, the `[c]` sidecar and linear handles. |

## Tooling and build

| Topic | Note | What it decides |
|---|---|---|
| Modules and packages | [modules-and-packages.md](modules-and-packages.md) | One file is one module; the layout of packages and imports. |
| Build cache | [build-cache.md](build-cache.md) | The cache is an optimisation only: same output with and without it. |
| Bootstrap | [bootstrap.md](bootstrap.md) | How the first `charmc` is built from a seed, and how seldom the seed changes. |
| Static linking | [static-linking.md](static-linking.md) | Every binary links statically against LLVM-libc; no dynamic linking. |
| Diagnostics | [diagnostics.md](diagnostics.md) | Codes, spans, labels and help; `charmi explain`. |
| Formatter | [formatter.md](formatter.md) | One canonical style; fmt plugins. |
| Lints and fmt plugins | [lints.md](lints.md) | Built-in and plugin lint rules. |
| Fixes and `charmi fix` | [fixes.md](fixes.md) | Compiler fixes and typed rewrites that are verified before they are written. |
| Language server | [language-server.md](language-server.md) | The editor protocol server and its extension. |
| `charmi code` | [agent-lsp-cli.md](agent-lsp-cli.md) | Semantic queries and verified edits from the command line. |
| App packager | [app-packager.md](app-packager.md) | `charmi package`: reproducible archives, man pages, units, deb, rpm, OCI, signatures. |
| Multi-instance daemons | [multi-instance.md](multi-instance.md) | `@cli.app(instances)`: one binary, many configured copies. |
| The SQL compiler | [sql-compiler.md](sql-compiler.md) | `db.query { .. }` is parsed, resolved and typed against the dialect's own grammar and tables. |

## Libraries

| Topic | Note | What it decides |
|---|---|---|
| Crypto | [crypto.md](crypto.md) | No home-made cryptography: vendored aws-lc behind `std.crypto`. |
| Wire | [wire.md](wire.md) | Protocols as annotated structs; limits, errors with a path, derived linked fields. |
| RPC | [rpc.md](rpc.md) | A service is a struct of function types; mTLS by default; deadlines and cancellation. |
| HTTP | [std-http.md](std-http.md) | A fiber-per-connection HTTP/1.1 server and client over comptime routes. |
| Web front ends | [std-web.md](std-web.md) | One static binary with its SPA, live channel, TypeScript types and PWA files. |
| Web Push | [std-web-push.md](std-web-push.md) | `std.web.push`: VAPID and aes128gcm over aws-lc. |
| Web auth | [web-auth.md](web-auth.md) | One auth mechanism for routes, sockets and operator surfaces; deny by default. |
