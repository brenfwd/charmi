# Borrowing

Spec: 4.4 (borrows and view types), 4.6 (`defer` and borrows).  Checker: `charmc/src/checkers/borrow.charmi` and `borrow_fn.charmi`, on the mid-level
IR, using per-function escape summaries.

## The rule

`&x` is a shared borrow, `&mut x` an exclusive one.  Borrowing never consumes.  A borrow is live from its creation
until its last use (a simplified non-lexical rule).  While a shared borrow is live the place cannot be moved or
borrowed mutably; while a mutable borrow is live it cannot be used at all (`B0001` use, `B0002` move).  A `&mut` is
free but affine: it cannot be copied, and passing it to a call reborrows it, so the variable stays usable.

There are **no lifetime parameters** in v1.  References cannot be stored in a struct that outlives the function,
except in a **view type**: a struct with a reference field.  A function may return a view only if every reference
was derived from parameters; a view may borrow from several parameters, and the call then keeps all of them borrowed
while the result lives.  This covers iterators, slices of buffers and a phase's view of arenas its caller owns.

## Why no lifetime syntax

Charmi compiles whole programs and every body is visible.  Instead of asking the programmer to name relationships
the compiler can compute, the borrow checker computes them:

- **Escape summaries.**  For each function, two bit sets over its parameters: *result* (a reference passed through
  this parameter may be part of the return value) and *stored* (it may be kept beyond the call: written through a
  parameter, a static, an untracked pointer, an extern function or a thread).  A parameter in neither set is
  borrowed for the call only.  A newcomer's first programs hit the opposite rule, where any `&mut` method of a struct
  with a slice was assumed to keep every slice argument; `lexer.skip(seps.as_slice())` followed by `seps.push(..)`
  was an error although `skip` only reads.  Summaries are computed callee-first and only ever filter the older
  type-based rule, so no call is coarser than the signature alone would be.
- **Boundary annotations only where no body is visible.**  `@noescape` on an interface member, a `fn` type or an
  extern pointer parameter is a promise (checked against every implementation, `B0103`); `@escapes` pins a summary
  against later edits.  Calls through `dyn` and `fn` values, and extern calls, use the type-based rule except for
  promised arguments.  Inference is the common case and needs no syntax.
- **Result loans read what the value holds, not the value.**  A method whose result is only read out of `*self` (the
  slice an iterator yields) borrows what `*self` views, not `self`, so yielded pieces outlive the loop.

## Details that exist to avoid false errors

- **Two-phase call borrows.**  A `&mut` argument (the receiver `v.push(..)`, an explicit `&mut x`, a `&mut` place
  passed on) is evaluated left to right but only *reserved* until the call.  Later arguments may read or change the
  place (`v.push(v.len())`).  At the call all borrows activate at once as fresh `&mut`s: `f(&mut s, &mut s)` is
  `B0001`.  The earlier approximation created the receiver borrow last, which evaluated the place in the wrong order.
- **No self-reference.**  Storing a borrow of memory behind `*p` into the value behind the same `*p`
  (`self.data = self.path[0..2]`) is `B0101`: the value's owner can move it, and the reference would dangle.  Rust
  refuses the same.  Storing a position instead is the help.
- **Constant borrows are static.**  `&5` or a borrow of a literal tuple is the address of one read-only static, so it
  may be returned.  `&mut 5`, computed values, linear types and types with interior mutability stay temporaries.
- **Precision of stores.**  A call is modeled as storing only into memory the callee can write (pointees of `&mut`,
  `[]mut`, mutable views, raw pointers), never behind a shared reference.  A write to the only reference field of a
  local replaces its loans instead of adding to them.
- **Exchanges.**  A summary also records `&mut` parameters whose contents a body moves (`mem.swap` casts them to raw
  pointers), so swapping a handle behind a parameter cannot let the caller write a place the handle still borrows.
  This comes from the body, not from a name list or an attribute.
- **Library instances report at the user's code.**  A borrow error inside an instance of std is reported where the
  user made the instance, with the library line as a secondary label.

## Alternatives rejected

- **Rust-style lifetime parameters.**  Powerful but a large part of Rust's learning cost; with whole-program bodies
  the same facts are computed.  The cost of the choice: a signature does not state its lifetimes, so the summary is
  the truth, and a function's callers can be affected by an edit to its body.  `@noescape` and `@escapes` exist to
  pin the contract where that matters.
- **Type-based rules only.**  Cheap and predictable but far too coarse, as the lexer example shows.
- **Whole-program points-to analysis.**  Precise but slow and unpredictable for users; summaries are per function
  and bit-set sized, with a coarse "may hold" dataflow inside each body.
- **Borrow checking before monomorphization.**  Generic code would need bounds on lifetimes and on what `T` holds.
  Checking instances, plus a pre-check of generics for linearity only, is simpler and gives precise messages.
- **Interior mutability through shared references in the core.**  Shared means read-only for the checker; counters
  and mutexes are library types, which keeps range facts and borrow precision simple.

## Consequences

- A function body is part of its contract for callers within a program; changing what a function keeps can change
  errors in its callers.  Summaries stay coarse (no field paths) so this stays easy to predict.
- A view cannot be returned unless its references come from parameters (`B0102`).  A borrow outliving its value is
  `B0101`.
- Linear values and borrows meet at `L0104` (consumed while borrowed).

## What would change the answer

If summary-based errors prove too hard to predict for library authors, explicit lifetime names remain possible as
an opt-in on top of the inferred result; they would constrain the summary rather than replace it.
