## 1. Overview

Charmi is a compiled systems language with **linear types**, **types as comptime values**, and **no panics in safe code**, compiled through LLVM. The compiler, `charmc`, is written in Charmi and links LLVM through FFI; it also provides the tools (formatter, audit, binding generator, language server). The first compiler, `charmi0`, written in Python, is kept only as its frozen bootstrap seed (8.6).

### Goals

- **Linearity:** a linear value must be explicitly consumed exactly once. The compiler never inserts implicit destruction.
- **Comptime generics:** types are values of type `type`. Generic code is ordinary functions with `comptime` parameters, evaluated and monomorphized at compile time.
- **No panics in safe code:** every runtime failure is a value (`Result`, `Option`) or is statically ruled out. There is no unwinding, ever.
- **Native performance:** LLVM backend, no garbage collector, no runtime beyond a thin libc layer.
- **Real-world capability:** sockets, threads, files, compression, and C interop sufficient to write, for example, a networked server with persistent storage.

### Non-goals (v1)

- Garbage collection, exceptions, inheritance (3.5 interfaces are structural method sets with no subtyping), implicit conversions, operator overloading beyond a fixed trait-free set, macros beyond comptime.
- Full theorem proving. Safety proofs use range types and simple flow facts, not an SMT solver.
- Currying and implicit partial application: write a closure with explicit captures (3.3) or a pipeline (section 2, Pipelines).

### Instructions for the implementing agent

1. Implement in the order given by the **Checkpoint 1** and **Roadmap** checklists. Do not start a phase until the previous phase's tests pass.
2. Every language feature lands with tests: at least one program that must compile and run with expected output, and at least one program that must be **rejected** with a specific error code.
3. Keep the compiler simple and boring (the seed `charmi0` was plain Python 3.12, standard library plus `llvmlite`; `charmc` is plain Charmi on std). No parser generators. Clarity over speed.
4. When this spec is ambiguous, choose the simplest rule that preserves the three core guarantees (linearity, no implicit drops, no panics), write it down in `docs/decisions.md`, and continue.
5. Never weaken a safety guarantee to make a test pass. If something cannot be expressed safely, it goes behind `unsafe`.
6. (History: `charmi0` was written so it could be ported line by line to Charmi, which it was; `charmc` is the compiler that changes now.)

