## 1. Overview

Charmi is a compiled systems language with **linear types**, **types as comptime values**, and **no panics in safe code**, compiled through LLVM. The compiler, `charmi`, is written in Charmi and links LLVM through FFI; it also provides the tools (build tool, formatter, audit, binding generator, language server). It is bootstrapped from a checked-in WebAssembly build of an earlier `charmi` (8.6).

### Goals

- **Linearity:** a linear value must be explicitly consumed exactly once. The compiler never inserts implicit destruction.
- **Comptime generics:** types are values of type `type`. Generic code is ordinary functions with `comptime` parameters, evaluated and monomorphized at compile time.
- **No panics in safe code:** every runtime failure is a value (`Result`, `Option`) or is statically ruled out. There is no unwinding, ever.
- **Native performance:** LLVM backend, no garbage collector, no runtime beyond a thin libc layer.
- **Real-world capability:** sockets, threads, files, compression, and C interop sufficient to write, for example, a networked server with persistent storage.

### Non-goals (v1)

- Garbage collection, exceptions, inheritance (3.5 interfaces are structural method sets with no subtyping), implicit conversions, operator overloading (operators apply to the built-in types, to a `distinct` type through the operator set it declares, and as the derived `==` of structs and enums (3), nowhere else: `+` on a struct is T0006 even when it has an `add` method), macros beyond comptime.
- Full theorem proving. Safety proofs use range types and simple flow facts, not an SMT solver.
- Currying and implicit partial application: write a closure with explicit captures (3.3) or a pipeline (section 2, Pipelines).

### Design rules

1. Every language feature comes with tests: at least one program that must compile and run with expected output, and at least one program that must be **rejected** with a specific error code.
2. The compiler stays simple and boring: plain Charmi on std, no parser generators, clarity over speed.
3. Where this spec is ambiguous, the simplest rule that preserves the three core guarantees (linearity, no implicit drops, no panics) applies.
4. No safety guarantee is weakened to make a program compile. What cannot be expressed safely goes behind `unsafe` (7.1).
