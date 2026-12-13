# cir/: the mid-level IR

Layer 4.  Depends on: `base`, `source`, `diag`, `targets`, `types`.  Milestone 1.  **Its surface is frozen first**:
the analyses, the interpreter and both back ends are written and tested against CIR text before `sema/` can
produce any.  A change here after freezing goes through the design owner.

CIR is what a function body *means*, with nothing left implicit: every evaluation step, move, copy, borrow,
projection, conversion, call and exit is an instruction or an edge.  It is not SSA: values live in typed locals,
as the language's own places do, which is what linearity and borrow checking reason about and what a debug build
stores on the stack.

## Shape

- **Program**: functions, statics (frozen compile-time data and mutable statics), virtual tables, the symbols
  each defines or needs.  Everything is named by stable identity (`types.mangle`), not by index, across files.
- **Function**: a signature (parameters are the first locals; the result has its own local), attributes (`cold`,
  no-trap, recursion bound, target features, calling convention, export name, inlining hints), `locals`,
  `places`, `blocks`, instruction arrays, constants used, and source positions.
- **Local**: type, kind (parameter, named variable, temporary, result), mutability, the declaring name and
  position for debuggers.  A local whose address is never taken and that is not an aggregate is marked so.
- **Place**: a local plus a path of projections: field, enum case payload, tuple element, constant index, index
  by a local, sub-slice, dereference.  Places are interned per function (`PlaceId`); a prefix relation is
  available (`is_prefix(a, b)`), since borrows conflict on prefixes.
- **Operand**: `Copy(place)`, `Move(place)` or `Const(ValueId)`.  The tag is semantic, not an optimization hint:
  `Move` of a free type is not allowed and `Copy` of a linear type is not allowed.
- **Instruction**: one record of 16 bytes (an opcode and three 32-bit slots); wider payloads (call arguments,
  aggregate fields, switch tables) are runs in side arrays.  Kinds:
  - `Assign(place, operand)`;
  - `Ref(place, of: place, Shared | Exclusive | Reserved)` (a reserved borrow is the two-phase argument borrow of
    4.4, activated by the call that uses it); `RawAddr`;
  - `Unary`, `Binary` with a typed operator enum.  An operation that can fail at run time carries an
    **obligation**: overflow of `+ - *` and negation (traps unless proven), division and remainder by zero and
    `MIN / -1`, shift amounts, conversions that must fit (these must be proven);
  - `Cast` with a kind enum (widen, truncate, integer to float and back, pointer casts, reference to raw, unit and
    distinct conversions, function to function pointer);
  - `Aggregate` (struct, tuple, array, enum case, closure) and `Repeat`;
  - `Len`, `Discriminant`; indexing and slicing are projections, each with a bounds obligation;
  - `Call` (a function or instance, a function value, an interface method through a view, an intrinsic), with
    operands and an optional result place.  Calls are instructions, not block ends: nothing unwinds;
  - `MakeView` (a `dyn` or `linear dyn` view of a value) and the instructions that read one;
  - `Intrinsic` with an enum of the built-in operations (atomics, memory copy and fill, bit operations,
    floating-point functions, vector operations, the stack check of bounded recursion, trap);
  - `StorageLive` / `StorageDead` for locals with a scope smaller than the function;
  - `Deferred(id)`: at an exit of a scope with a pending `defer` or `errdefer`, the place where its call runs *if
    the linearity analysis finds it armed there* (4.6).  It holds the complete call; `analysis/` decides, per
    occurrence, run or skip.
- **Terminator**: `Goto`, `Branch(operand, then, else)`, `SwitchInt`, `SwitchCase` (on an enum's or option's
  case), `Return`, `Unreachable`.  A call that never returns is followed by `Unreachable`.
- **Positions**: each instruction has a source position stored relative to its declaration.

## What is not in CIR

- No instruction is ever rewritten after lowering.  What the analyses learn goes into **side tables** beside the
  function: `Proofs` (for each obligation: proven, traps at run time, or reported as an error) and `Defers` (for
  each `Deferred`: run or skip).  Back ends and the interpreter read the function together with its tables.
- No implicit destruction, no drop flags, no landing pads.
- No generic code: every function is an instance with concrete types.

## Surface

- `Builder`: the only way to make a function: declare locals, intern places, open blocks, append instructions,
  end blocks.  It checks cheap rules as it goes and returns the function as a linear value owned by its job.
- Reader views per instruction kind (as in `syntax/`): nobody outside this directory decodes the slots.
- `verify(function, pool) List(Violation)`: types of every operand and result agree; operand tags agree with the
  linearity class; every block ends once; every local is storage-live where used; every obligation that the
  specification requires is present.  Run after lowering in debug builds and on every fixture.
- **Text form**: `print(program)` and `parse(text)` that round-trip exactly.  One instruction per line, places
  written as paths, types as the language writes them, obligations and positions as trailing annotations that a
  fixture may omit.  The grammar is documented at the top of the text module with a complete example function,
  because other directories' fixtures depend on it.
- `fingerprint(function)`: over the function's content with stable names, positions excluded; a second one with
  positions included for debug information.
- `merge_key(function)`: equal for two instances whose CIR is identical up to their own names, so that identical
  instances are compiled once.

## Acceptance

- Round trip of print and parse on every fixture; a fuzz target for the parser and the verifier (arbitrary text
  never crashes either).
- A fixture set written from chapters 3-5 and 8.2 of the specification: at least one function per instruction
  kind and per obligation kind, each verified.
- Size test: an instruction record is 16 bytes; a place is at most 8 plus its projection run.
- The verifier rejects each of a list of hand-broken functions with the expected violation.
