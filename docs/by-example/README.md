# Charmi by Example

Short, complete programs, one feature per page. Each page shows a program, the command that runs it and what it
prints, then a few notes. The programs are the `.charmi` files in this directory; `tests/unit/test_by_example.py`
builds and runs every one and checks that its output still matches the page.

To run one yourself, from this directory: `charmi run 01-hello-world.charmi`. To install `charmi`, see
[Getting started](../getting-started.md).

## Basics

1. [Hello world](01-hello-world.md)
2. [Values and variables](02-values.md)
3. [Control flow](03-control-flow.md)
4. [Functions](04-functions.md)
5. [Structs and methods](05-structs.md)
6. [Enums and match](06-enums-and-match.md)
7. [Arrays and slices](07-arrays-and-slices.md)
8. [Strings](08-strings.md)
9. [Formatting and printing](09-formatting.md)

## Options and errors

10. [Options](10-options.md) (`?`, `??`, `ok_or`)
11. [Errors](11-errors.md)
12. [Error sets and lifting](12-error-sets-and-lifting.md)
13. [Guards and let-else](13-guards-and-let-else.md)
14. [No-panic arithmetic](14-no-panic-arithmetic.md)

## Types and abstraction

15. [Distinct types and units](15-distinct-types-and-units.md)
16. [Generics and comptime](16-generics-and-comptime.md)
17. [Closures](17-closures.md)

## Ownership and memory

18. [Linear types and defer](18-linear-types-and-defer.md)
19. [Borrows and views](19-borrows-and-views.md)
20. [Allocators, Box and Shared](20-allocators.md)
21. [Collections](21-collections.md)

## Interfaces and metaprogramming

22. [Interfaces and dyn](22-interfaces-and-dyn.md)
23. [Reflection and annotations](23-reflection-and-annotations.md)
24. [Macros](24-macros.md)
55. [Method families](55-method-families.md) (`fn [name in S]`, `args: ..P`, `@call`)

## Testing

25. [Testing](25-testing.md)
26. [Benchmarks](26-benchmarks.md)

## Concurrency

27. [Threads, Atomic and Mutex](27-threads.md)
28. [Fibers](28-fibers.md)
54. [Select](54-select.md) (`select`, `closed()` arms, send arms that hand back, `after` / `at`)
61. [Fallible scopes](61-fallible-scopes.md) (`thread.try_scope`, `fiber.try_scope`: the first error cancels the rest)

## The outside world

29. [Files](29-files.md)
30. [Arguments, environment and processes](30-processes.md)
31. [Command-line arguments](31-command-line.md)
32. [JSON](32-json.md)
33. [Binary protocols](33-binary-protocols.md)
34. [Stream pipelines](34-stream-pipelines.md)
35. [Networking](35-networking.md)
36. [Calling C](36-c-interop.md)
37. [Unsafe code and audit](37-unsafe.md)

## More of the standard library

38. [Time and clocks](38-time-and-clocks.md)
39. [Hashing](39-hashing.md)
40. [Cryptography](40-crypto.md)
41. [Compression](41-compression.md)
42. [Vectors and SIMD](42-simd.md)
43. [Event loop](43-event-loop.md)
62. [Following a source with a live channel](62-live-follow.md) (`web.Live(T).follow`, `http.tasks`)

## Protocols

47. [Line and datagram framing](47-line-framing.md) (`pipe.Lines`, `pipe.Delimited`, `pipe.Datagrams`)
48. [Switching protocols](48-protocol-upgrade.md) (`upgrade_to`)
53. [TLS](53-tls.md) (`tls.connect`, `tls.dial`, `Config.with_roots_pem`)
57. [Compatibility locks](57-compatibility-locks.md) (`@compat.locked`, `compat.lock`)

## Auditing and testing tools

49. [Audited functions](49-audited.md) (`@audited`, `charmi audit`)
50. [Property tests and test order](50-fuzz-and-shuffle.md) (`fuzz`, `--shuffle`, `--seed`)
56. [Valgrind client requests](56-valgrind.md) (`std.valgrind`, `--valgrind`, an arena memcheck understands)
58. [Sealed binaries](58-sealed-binaries.md) (`env.seal()`, `--seal-report`, a seccomp allowlist the compiler derives)
59. [Deterministic simulation](59-deterministic-simulation.md) (`--sim`, `--seed`, `std.sim`, a seeded fiber scheduler)

## Packages and targets

44. [Packages and modules](44-packages.md) (a directory with `charmi.toml` and several files)
45. [Embedding files](45-embedding.md) (`@embed_file` and `@embed_dir`)
60. [Build artifacts](60-build-artifacts.md) (`std.build.emit`, `--emit-artifacts`: a man page computed at compile time)
63. [The prelude](63-the-prelude.md) (`List`, `String`, `Allocator`, `testing`, ... with no `import`)
64. [Comptime tables](64-comptime-tables.md) (`std.table`: `columns`, `index`, `ranges` in `.rodata`)
65. [Multi-instance services](65-multi-instance.md) (`@cli.app(instances, service)`, `app.dirs`, `service
    install|uninstall|list`)
46. [WebAssembly](46-webassembly.md) (`--target wasm32-wasi`)
51. [Build options](51-build-options.md) (`[options]` and `--option`)
52. [Workspaces](52-workspaces.md) (`-j N`, `--keep-going`)

## More

- [Getting started](../getting-started.md): install, packages, dependencies, profiles, and a Rust-to-Charmi mapping.
- [docs/idioms.md](../idioms.md): rules for idiomatic Charmi, each with a before and after.
- [docs/std/index.md](../std/index.md): the standard library in detail, including what these pages leave out (RSA,
  ChaCha20-Poly1305, streaming compression, `std.arch` and run-time CPU dispatch, `std.pipe` layers).
- Creating a package, dependencies and profiles are in [Getting started](../getting-started.md).
- [docs/spec/index.md](../spec/index.md): the specification.
- [examples/](../../examples/README.md): longer programs.

## For contributors: adding a page

Write `NN-topic.charmi` and `NN-topic.md` (copy a page: a title, a short introduction, an empty ```` ```charmi ````
block, a ```` ```console ```` block whose first line is `$ charmi run NN-topic.charmi`, then notes), link it
above, and fill in the code and output with
`uv run python -m tests.unit.test_by_example --update NN-topic` (without a name it refreshes every page). The page
must show exactly the program and its real output: the test runs each console block's command on a copy of the
program in a fresh directory. Other commands are `$ charmi test NN-topic.charmi` and
`$ charmi bench NN-topic.charmi --list` (benchmark times vary, so only the list is checked); `-- ARGS` passes
arguments. Run `charmi fmt` and `charmi fmt --check --rule builtin:correctness,style,complexity,pedantic` on the
program first.

A page about a package (several modules, `charmi.toml`, embedded data files) is a directory `NN-topic/` beside
`NN-topic.md`, and its console blocks say `$ charmi run` or `$ charmi test`. The page shows every file of the
package, each in a fenced block under a line holding its path in backticks (see [44](44-packages.md)); the test
checks that the blocks equal the files and that none is missing. A command with `--target wasm32-wasi` is
skipped where the WASI SDK is not installed.
