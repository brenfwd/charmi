# backend/: from CIR to an executable

Layer 7.  Depends on: `base`, `source`, `diag`, `targets`, `types`, `cir`.  Milestones 1 (native x86-64), 4 (LLVM),
5 (arm64, Mach-O, debug information).  This file is the contract between the back ends and the rest of the
compiler; each subdirectory has its own.

## One interface, two implementations

```
pub const Backend = interface {
    /// Code for one function: bytes or bitcode, relocations, line rows, frame size.  Called from body jobs, on
    /// any worker, in any order.
    fn emit_function(self: &Self, ctx: &Ctx, f: &cir.Function, tables: &cir.Tables) Stop!Emitted
    /// Statics, virtual tables and the program's entry glue.
    fn emit_data(self: &Self, ctx: &Ctx, p: &cir.Program) Stop!Emitted
    /// Everything emitted so far into relocatable objects, in a deterministic order.
    fn finish(self: &Self, ctx: &Ctx) Stop!List(Object)
}
```

- `native` implements it with `lir`, `native`, a target directory, `obj` and `dwarf`: an object per shard,
  written directly.
- `llvm` implements it by writing bitcode per shard and running LLVM over each.
- `link` turns the objects, the C libraries and the start-up entry into the executable.

Which back end a build uses is the profile's choice: the development profile uses `native` where the target
supports it, every other profile and every target without a native encoder uses `llvm`.  `--backend=native|llvm`
overrides.  The result of a program must not depend on the choice.

## Rules for both

- Emission of one function depends only on that function, its tables, the target and the options: no shared
  mutable state, so functions are emitted in parallel and cached by fingerprint.
- Shards (the unit that becomes one object) are chosen by the driver from stable identities; a function's shard
  never depends on thread scheduling.
- Symbols are emitted in sorted order; nothing in an object depends on time, paths outside the anchors, or ids.
- All functions are `nounwind`; there are no landing pads and no drop flags (specification 8.3).
- The frame size of every function is reported, because the stack-bound check (specification 5.5) needs it.

## Acceptance (for the directory as a whole)

- The run corpus passes under `--backend=native` and `--backend=llvm`, at every profile the suites use, and
  the two agree on output and exit status for every case.
- Two builds of the same program on different thread counts produce identical objects and executables.
- Self-compilation with either back end building the other reaches a fixed point.

## Gaps tests/unit skips

What tests/unit tests and this directory does not do yet: each row is skipped by `@gap` on the tests
that need it (tests/unit/gaps.py).  A row goes, with its decorators, when the work lands.
- gap: fiber stack frames on a recursive path
