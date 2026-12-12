# scmjit: a tiny Scheme with an interpreter and an LLVM JIT

A small Scheme with two back ends: a tree-walking interpreter, and a JIT that compiles each top-level form to LLVM IR
and runs it through LLVM's ORC LLJIT (`std.llvm`, linked statically).  The subset: fixnums (`i64`), `#t`/`#f`,
`define` (values and functions), `if`, `let`, `begin`, `+ - * quotient remainder < > <= >= =`, calls and recursion,
`display`, and `define-foreign`, which loads a function from a shared object.  No closures, no GC, no strings.

## Build and run

`build.sh` builds `scmjit` and the test shared object `libscm.so` (from `libscm.c`, with `clang`); it needs the
static LLVM that `tools/llvm_config.py` finds:

```
examples/scmjit/build.sh               # add -O2 for an optimized build
cd examples/scmjit
./scmjit                               # the built-in demo, in both modes
./scmjit --jit foreign.scm             # one mode on a file; --ir also prints the LLVM IR
./scmjit --interp more.scm
```

The demo prints each result with the mode and the time it took, for example `jit     832040    (6.726 ms)`; the
interpreter and the JIT print the same values.  The interpreter recurses on the native stack, so very deep recursion
(millions of calls) overflows it.  Run `foreign.scm` from this directory: it loads `./libscm.so`.

## What to read

- `scmjit.charmi`: the reader, the interpreter (`eval`), the IR generator (`comp`) and the driver (`run`).
- `dl.charmi` and `dl/`: `dlopen` / `dlsym` written in Charmi.  A fully static binary has no dynamic loader, so
  `dl/elf.charmi` (Linux) and `dl/macho.charmi` (macOS) map a shared object, apply its relocations and resolve its
  symbols; `dl/mem.charmi` holds the page and raw-memory helpers.  `scmjit.charmi` exports them as the C library's
  `dl*` functions with `replace_libc`, so LLVM's own calls reach them.

## What it shows about Charmi

C interop through `extern "c"` declarations and raw pointers, calling a large C++ library (LLVM's C API) from a
static binary, replacing a libc function, and a binary loader (ELF, Mach-O) written in Charmi.
