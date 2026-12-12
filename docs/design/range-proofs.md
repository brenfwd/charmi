# Range proofs

Spec: section 5 (5.1 to 5.3), section 3's primitive types table (`Range`).  Checker:
`charmc/src/checkers/ranges.charmi` and `ranges_fn.charmi`, a forward dataflow on the mid-level IR, per function.

## The rule

Safe code cannot panic or invoke undefined behavior.  Every operation that could fail at run time either returns a
value describing the failure or needs a **static proof**, with one exception: plain `+ - *` and unary `-` need no
proof.  The proof is found by *range analysis*:

- `a + b`, `a - b`, `a * b`, unary `-`: always allowed.  Where the exact result interval lies in the type the
  operation costs nothing; otherwise it traps when it overflows (a message with the location on stderr, exit status
  101, in every build mode).  In a function marked `@no_trap` an unproven one is `P0101` instead.  The wrapping forms
  `+% -% *%`, `checked_*` and `saturating_*` are always allowed.
- `a / b`, `a % b`: the divisor's interval excludes 0 (`P0102`); signed also needs the dividend to exclude `MIN` or
  the divisor to exclude -1 (`P0103`).
- `a << b`, `a >> b`: the amount lies in `[0, bits)` (`P0104`), or use `shl_wrapping`.
- `x as U`: only lossless widening, or signed to unsigned when `x >= 0` is proven (`P0002` otherwise); narrowing is
  `try_from` or `truncate`.
- `xs[i]`: `0 <= i < xs.len` (`P0001`); slicing needs `a <= b <= xs.len`.  Placing a proof is the user's job and the
  diagnostic says which test to write: it shows the intervals found ("the operands lie in [0, 200] and [0, 255], so
  the result lies in [0, 455], but `u8` holds [0, 255]").

## Why a proof and not a run-time check

A run-time check needs a failure path, and in a language with no unwinding the only recoverable failure path is a
value.  Forcing `Option` through every index, division and shift is unusable, and a trap is a panic by another name.
A proof makes the *common* code, a guarded index or a bounded loop, free of both checks and failure paths, and moves
the rare unproven case to the source where the programmer picks the semantics (wrap, saturate, check).  It also
removes the bounds checks from the generated code and lets the backend attach `!range` metadata.

Plain `+ - *` are the one exception.  Proving every addition would make ordinary code unwritable, and a silent wrap
would hide bugs, so an unproven overflow is a deterministic trap that never wraps and is never undefined.  Code that
must not trap says so with `@no_trap`, which turns each unproven operation into `P0101`.

## Why simple intervals

The analysis is deliberately modest: **simple flow facts, not an SMT solver**.  Properties that make that the right
trade:

- **Predictable.**  A programmer can reproduce the analysis in their head: one interval per integer place, narrowed
  by the comparisons that dominate the use.  A user must be able to tell which test will fix an error.
- **Fast and bounded.**  A worklist in reverse postorder; a loop head widens to the type bounds once it has been
  updated twice through a back edge, then at most two descending sweeps narrow it (so `while i < 10 { i += 1 }`
  ends at exactly 10).  Each block is checked once, from its final entry state.
- **Sound without trusting the user.**  Assigning a place forgets its facts.  A `&mut` borrow forgets them too, since
  the borrow checker forbids use of the place while the loan lives.  Places whose raw address is taken are never
  tracked.  Every transfer function is checked against all concrete values of small intervals in unit tests.
- **Unreachable code has no obligations**, so `if a < 10 { if a > 20 { .. } }` is accepted.

Facts tracked: intervals of integers, `bool`s and enum discriminants over places (locals with field, constant-index
and variant projections, and dereferences of references but never raw pointers).  Sources are literals, declared
types, comparisons (both operands narrowed on both edges, through `not`, `and`, `or`), `match` on literals, loop
counters, `min`, `max`, `clamp`, `%` by a positive constant, masks, widening casts, and the payloads of `checked_*`,
`try_from` and `mem.index_of`.

**Relational facts.**  Beyond one interval per place, the analysis keeps *difference facts* between two places, the
interval of `t - p`, so `i < xs.len` proves `xs[i]` and `if a < b { b - a }` proves no underflow.  A shift by a
constant moves the fact (`i -= 1` after `while i > 0` keeps `i < len`); copies of a value are linked; a kill removes
a fact, but it first moves to a surviving copy (`let n = xs.len; if i < n { xs[i] }`).  Differences of *expressions*
are not tracked (`xs[i + 1]` under `i + 1 < len` needs `let j = i + 1`): a deliberate limit, with the help text
saying so.

**Accessors.**  A function of one block with no call and no write through a reference that returns an integer field
of a reference parameter (or a slice of a raw pointer with such a length) is an accessor.  A call of one gives its
result the field's facts, so `i < xs.len()` proves `xs[i]` for `List`, `Deque`, `Slab` and a user's struct alike.
No attribute: the body is read, so it cannot be wrong about what the method does and std carries no analysis hints.

## `Range(T, lo, hi)` types

The analysis is intraprocedural, so facts do not cross calls.  `Range(T, lo, hi)` is how a user (or std) carries a
fact across: a free, copyable type laid out as `T`, whose values are the `T` in `[lo, hi)`.

- A `Range` coerces to `T` and to a wider `Range` for free.  An integer constant coerces to a range containing it.
  A `T` or a narrower or overlapping `Range` coerces **with a proof**: the analysis must find the value inside the
  bounds, else `P0002` with the interval found and the test to write.
- Operations see the integer: arithmetic on a `Range` is plain `T` arithmetic whose interval the analysis computes.
  `let x = r` keeps the `Range`; `var x = r` holds a `T`, because a `var` is meant to change.
- Bounds are comptime integers, so comptime code can compute them.  A range of at most 256 values is exhaustive
  under its literal patterns.
- A `Range` is never FFI-safe and is not plain data for `@bit_cast`: every value comes from a constant, a proven
  coercion or a loop counter, which is what makes the `!range` metadata sound.  Unsafe code that writes other bits
  breaks a rule it must uphold.

## Alternatives rejected

- **Arithmetic only on constants.**  Fine for a demo, unusable for real loops.
- **Run-time checks that panic** for indexing, division and shifts, or checked arithmetic everywhere: see above.
- **Refinement types with an SMT solver** (Dafny, SPARK, Liquid Haskell).  Complete for more programs but slow,
  fragile under small edits, and requires contracts; the guard `if i < xs.len()` is the whole proof here.
- **A `@len_of` attribute for container accessors.**  Reading the body needs no annotation and keeps std free of
  hints; the attribute stays possible for a method whose body does not fit the narrow accessor shape.
- **Whole-program range propagation.**  Edits anywhere would change errors everywhere.  Parameters and results use
  their declared types; `Range` makes the contract explicit and local.
- **Tracking slice elements and arbitrary expressions.**  Elements are not tracked, and chains of boolean facts and
  per-value fact counts are bounded, to keep the analysis linear.

## Consequences

- Errors read like instructions: the note shows intervals, the help names the wrapping, checked or testing form.
- The no-panic rule extends past arithmetic: no recursion in safe code, stack bounds per thread, no null, no
  uninitialized memory, data races only through `Send`-kinded values (spec 5.5 to 5.7).
- Std containers are written so their guards prove their own accesses (`len < cap <= isize.MAX` makes `len += 1`
  provable).  Writing a container is where the analysis shows its limits first.

## What would change the answer

A recurring, common pattern the intervals cannot prove, such as two differences through a temporary, would justify
extending the relational facts.  A need to prove properties across calls without
`Range` types would justify summaries of integer facts, computed like the borrow summaries.
