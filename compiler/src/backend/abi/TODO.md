# backend/abi/: calling conventions

Layer 7.  Depends on: `base`, `targets`, `types`.  Milestone 1 (System V x86-64), 4 (WebAssembly C ABI, through
LLVM), 5 (AAPCS64 and Apple's arm64 variant).  Shared by both back ends, so that a native-built function and an
LLVM-built function, or C code, can call each other.

## Surface

- `classify(signature, pool, target) CallShape`: for each parameter and for the result, a list of **parts**:
  `IntReg(k)` (the k-th integer argument register), `FloatReg(k)`, `Stack(offset, size, align)`,
  `Indirect(part)` (passed as a pointer to a copy), `ResultPointer` (the hidden pointer for a result returned in
  memory), `Ignore` (zero-sized).  Plus the stack space the call needs and its alignment.
- Two conventions per target: the platform's C convention (for `extern "c"` and exported functions, exactly as
  the platform document specifies, including variadic calls) and Charmi's own convention for everything else.
  Charmi's convention is the C convention's register assignment with these documented differences only: slices
  and other two-word values in two registers; small aggregates by the same splitting rule on every target.  Keep
  the list of differences in the module's doc comment; an undocumented difference is a bug.
- Register *numbers* are abstract here: "integer argument register 3".  The target directories and the LLVM
  back end map them.
- The callee-saved and caller-saved classes, the stack alignment at a call, the red zone, the variadic save
  area, as abstract sets and sizes.

## Invariants

- Pure functions of types and target.  No register names, no encodings.
- For `extern "c"` signatures the classification equals what a C compiler does: this is tested, not assumed.

## Acceptance

- For a table of C signatures covering every class of the platform documents (integers of each width, floats,
  small and large structs, homogeneous float aggregates, mixed structs, unions' sizes, variadics), the parts
  equal what the platform's C compiler produces.  The expected parts are in the test with the C declaration; a
  helper script regenerates them from a C compiler when one is present, and the test fails on any difference.
- A round-trip run test per target: Charmi calls C and C calls Charmi with every signature of that table and the
  values arrive intact (built with each back end).

## Done, and what is still open

Done (the rest of this file stays until the run test passes):

- `backend.abi.classify.classify(ctx, layouts, signature) CallShape` for both conventions on the four targets;
  `backend.abi.shape` (`Signature`, `CallShape`, `Piece`, its text form), `backend.abi.registers.Registers`
  (argument, result and callee-saved registers as counts, stack alignment, red zone, variadic save area).
  `CallShape` is the rich form; each `Piece.part` is a `backend.abi.parts.Part` and `CallShape.info()` the
  `CallInfo` a LIR call keeps.  Charmi's convention and its differences from C are listed in `backend.abi.own`.
- Acceptance 1 passes: `fixtures/c_calls.tsv` (64 C signatures: integers of each width, `bool`, `i128`,
  `size_t`, pointers, floats, small, large, mixed and misaligned structs, float aggregates, unions, register
  exhaustion, variadic calls) on x86-64, AAPCS64, Apple arm64 and wasm32 equals what clang 21 does;
  `fixtures/c_calls.py` regenerates it from clang's assembly.  `fixtures/charmi_calls.tsv` holds Charmi's
  convention, written from its rules.
- `Signature.fixed` (the count of named parameters of a variadic call) is this directory's own input until
  the function type key carries C's variadic flag; then the caller fills it from the key and the call's
  argument count.

Open:

- Acceptance 2, the round-trip run test per target (Charmi calls C and C calls Charmi with every signature of
  the table, built with each back end): it needs a back end that emits calls.

Decided (each tested in `classify` or `place`):

- A vector in a C signature is a `Bug` (`place.VECTOR_IN_C`): vectors have no C ABI (spec 3.6) and `sema`
  refuses them in `extern "c"` and `@export` signatures (F0102).
- A value larger than 16 bytes that travels by the address of a copy may be of any size; the stack argument area
  holds a value of less than 4 GiB (`Builder.bytes_of`, `Exhausted`): only System V's class MEMORY copies a
  large C aggregate into it, and x86-64 addresses a stack slot with a 32-bit displacement.
- A part's register number is at most 255 (`Exhausted` past it): only wasm32 numbers that many, one per
  parameter of the WebAssembly function; C promises 127 parameters and WebAssembly engines take 1,000.
