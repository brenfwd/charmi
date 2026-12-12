# base/: what every other directory stands on

Layer 0.  Depends on: `std` only.  Milestone 0.  Keep it small: a thing belongs here only when two other
directories need it and `std` does not have it.  Prefer `std.collections` (`List`, `Map`, `Set`, `TypedArena`,
`Interner`) and `std.heap` arenas where they fit; probe before writing a replacement, and say in the commit why
the std type did not fit.

## Surface

- **Ids.**  A way to declare a typed 32-bit id (`FileId`, `Sym`, `TypeId`, ...) that cannot be mixed with another
  id or with an integer: construction from a raw value and extraction of it are explicit and used only by the
  table that owns the id.  `?Id` is the absent case and costs no extra space where the language allows a niche;
  otherwise a `Maybe(Id)` wrapper with the same size.  No id has a reserved "none" value in its domain.
- **Runs.**  `Run(Id)`: a contiguous range of ids (`first`, `len`), iterable; the way a parent names its children
  in a flat array.
- **Symbols.**  `Sym`: an interned byte string.  `Symbols`: the session's table; `intern(bytes) Sym`,
  `text(Sym) []u8` (infallible, as `get` above); safe to call from any worker; append-only; lookups of existing
  symbols take no lock.  Well-known symbols are interned at start-up in a fixed order and exposed as constants,
  so that comparing against one is an integer comparison: first every reserved word of chapter 2 of the
  specification (contiguous, so `is_keyword` is one range test), then the primitive type names, then
  `Self self _ Some None Ok Err true false main std`.  A directory that needs another well-known name asks for
  the list to grow.
- **Concurrent append-only tables.**  `AppendTable(K, Id)`: hash-consing of structured keys to ids from any
  worker; a value, once inserted, never moves or changes; readers take no lock.  The intern pool (`types/`) and
  `Symbols` are built on it.  Surface: `get(id) &K` (infallible: a foreign id is a fatal invariant),
  `try_get(id) ?&K` (for ids read from outside, such as a cache file), `find(hash, same) ?Id` (no lock),
  `intern_with(hash, same, make) Stop!Id` (`make` runs once, on a miss), `intern(k) Stop!Id` for hashable free
  keys, `len()`, `bytes()` (memory held, for the session's budget).  Ids are dense from 0, so side arrays indexed
  by id work; their order is not deterministic across runs and nothing may depend on it.
  The tables take no allocator: they map their blocks from the page allocator, which is stateless and safe to
  use from any worker, so a shared reference to a table can be captured by workers.
- **Stable hashing.**  `Fingerprint`: 128 bits.  `Hasher`: feeds integers, symbols by their text, byte slices and
  other fingerprints; the result depends only on the values fed, never on an id, an address or an order of
  insertion into a map.  Built on the BLAKE2b that `std` already vendors (no hash function is written here).
  `ContentKey`: 256 bits, for cache entries that leave the machine.
- **Bit sets.**  `BitSet` (dense, fixed universe), with union, intersection, difference, iteration in increasing
  order, and a `changed` result on in-place union: the dataflow solver's workhorse.
- **Scratch memory.**  `Scratch`: one job's arena.  A linear value: it is created by the job runner, lent to the
  stages, and must be released; nothing allocated from it outlives the job.
- **Stopping.**  `Stop`: an error enum without payloads, one byte, so that a fallible function's result stays
  in registers: `OutOfMemory` (converted from the allocator's error), `Cancelled`, `Bug`, `Unimplemented`.
  `Ctx`: what every stage receives besides its inputs: the scratch arena, the symbols, the cancellation flag
  (`check()`), and the place where the reason for a stop is kept: `ctx.bug(what) Stop` and
  `ctx.unimplemented(what) Stop` record a static description (the first one of a job wins) and return the
  variant; the driver turns the record into the internal-error diagnostic or the not-implemented line.
- **Fatal invariants.**  The few invariants on which memory safety of the tables rests (an id handed to a table
  that did not issue it) are not recoverable: `fatal_bug(what) never` prints the description and how to report
  it, and ends the process.  It is used only inside this directory's tables.
- **Small text helpers** that three or more directories need (decimal and hexadecimal formatting of integers into
  a buffer, escaping for the text forms).  Nothing that `std.str` or `std.io` already does.

## Invariants

- Nothing here reads a file, the clock, the environment or a global.
- Every table is deterministic in content; only id *values* may differ between runs, and nothing above this layer
  may make an observable result depend on them.

## Acceptance

- Unit tests for each item, including a concurrent test of `AppendTable` and `Symbols` (many workers interning
  overlapping keys: every key gets one id; all texts read back equal).
- A test that hashing the same values in two different insertion orders of a `Map` gives the same fingerprint.
- Size tests: an id is 4 bytes; `?Id` or `Maybe(Id)` is 4 bytes; `Run` is 8.
