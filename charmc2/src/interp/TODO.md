# interp/: running CIR at compile time

Layer 5.  Depends on: `base`, `source`, `diag`, `targets`, `types`, `cir`.  Milestone 3 (a first version that
executes integer and control-flow fixtures is needed in milestone 1 as the reference for back-end tests).
The language rules are chapter 6 of the specification.

Compile-time code is ordinary code: it is checked, lowered to CIR and analyzed like any function, and then
executed here.  There is one semantics; this interpreter and the back ends must agree on every program.

## The machine

- **Frames** of typed locals; **memory** as allocations of bytes with a per-byte record of what is initialized
  and which bytes hold a pointer and to what allocation (provenance).  Reading uninitialized memory, a pointer
  outside its allocation, or a use after the allocation was freed stops the evaluation with a diagnostic; it never
  corrupts the compiler.
- **Integers** are executed at their declared width, with the same wrapping, trapping and proven-or-not rules
  as at run time; only the arbitrary-precision compile-time integer type uses big numbers.
- **Target-faithful**: sizes, alignments, field offsets and endianness are the target's (`types.layout`), so a
  compile-time result that depends on layout equals the run-time result.
- **Limits**: a step quota, a memory quota and a call-depth limit (chapter 6); exceeding one is a diagnostic
  that names the evaluation that ran out.
- **What it cannot do** is defined by the specification (no file system except `@embed_file`, no clock, no
  threads, ...): each such intrinsic reports the specified diagnostic.

## The `Host` interface

Compile-time code needs things only the compiler can give: the value of a `type`, reflection over a type's
members, creating a type, instantiating a generic function it calls, the tokens of a quoted fragment.  The
interpreter takes them from a `Host` interface that `sema/consteval` implements and fixtures fake.  The
interpreter never calls into `sema/` directly.

## Results

- `run(ctx, host, function, arguments, quotas) Stop!Outcome`: a frozen value in the pool, or a failed
  evaluation with its diagnostic.  Freezing copies the reachable memory into pool values and statics; a value
  that still points at freed memory, or a linear value left unconsumed, is the diagnostic the specification names.
- The evaluation's **reads** (which declarations' bodies it entered, which files it embedded) for the
  fingerprint of the query that asked.  A failed evaluation reports its reads too: the fingerprint needs them
  whether the query succeeded or not.

## Performance

A direct interpreter over CIR's flat instruction arrays: one dispatch `match` per instruction, locals in a
contiguous frame, no allocation per instruction.  Target: at least 50 million simple instructions per second.
A table of pure standard-library functions that may be executed natively is allowed later, keyed by an
attribute on the declaration and never by name; it must be invisible (same results, same diagnostics).

## Acceptance

- Every CIR fixture with expected results runs to them; trapping fixtures report the trap.
- Differential tests against `backend/lir`'s reference evaluator and, where a host can run it, against native
  code: results, traps and memory effects agree.
- Safety fixtures: each kind of invalid memory use is caught and reported.
- Quota fixtures: an endless loop, deep recursion and a huge allocation each end with their diagnostic.
- The standard library's compile-time-heavy modules (the test inventory lists them) evaluate to the same
  constants the installed compiler produces (compared through program output).

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`charmc2/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "a start-up intrinsic (10.1 rt, start) in the reference interpreter": not handled yet (intrinsic); owner: `interp`.
- "an operating-system intrinsic in the reference interpreter": not handled yet (intrinsic); owner: `interp`.
- "compile-time evaluation for a big-endian target": not handled yet (run); owner: `interp`.
