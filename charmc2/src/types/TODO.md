# types/: the intern pool, type kinds and layout

Layer 4.  Depends on: `base`, `source`, `diag`, `targets`.  Milestone 1.  The language rules are chapter 3 of the
specification (and 6.1-6.3 for compile-time values); this contract fixes how types and values are represented.

## The pool

One append-only pool holds every type and every compile-time value of a session.  `TypeId` and `ValueId` are typed
32-bit ids into it.  Two structurally equal keys get the same id, from any worker; an entry never changes after it
is created.  Built on `base.AppendTable`.

- **Structural types** are their key: integers (width, signedness; `usize`/`isize` are their own kinds),
  floats, `bool`, `char`, the unit type, `never`, references (shared or exclusive), raw pointers, slices (with
  mutability), arrays (element, length), tuples, options, error unions, function types (parameter types with
  their `@noescape` promises, result, calling convention), vectors (lanes, element), ranges of integers, `dyn`
  and `linear dyn` views of an interface, the compile-time-only kinds (`type`, the arbitrary-precision integer and
  float, token and syntax values for macros).
- **Nominal types** (structs, enums, interfaces, error sets, distinct types and units, closures' types, opaque
  extern types) are keyed by identity: the declaration's path plus the interned arguments of the type function
  that produced it.  The pool stores that identity and nothing else; fields, variants, methods, layout and
  attributes are answers of `sema/` queries, not pool data.
- **Values**: integers of every width and the arbitrary-precision one, floats, booleans, characters, byte strings,
  aggregates (a type and a run of value ids), enum cases, options and error-union cases, type values (a `TypeId`),
  function references (a declaration or an instance), references and pointers into frozen compile-time memory
  (a static object and an offset), and the zero-sized value.  A value is fully frozen: it holds nothing that can
  change.
- **Instance keys**: `(template declaration, arguments: run of value ids)`, interned like any other key.

## Stable names

- `stable_hash(TypeId) Fingerprint` and `stable_hash(ValueId)`: computed from structure and declaration paths,
  cached per entry.  These, never the ids, go into fingerprints, cache keys, symbol names and anything ordered.
- `display(TypeId)`: the text diagnostics show, as the specification writes types.
- `mangle(...)`: symbol names for functions, instances and statics: readable, unique, deterministic, valid in
  ELF and Mach-O; demangling is provided for tools and debuggers.

## Layout

- `layout(TypeId, Target) Layout`: size, alignment, field offsets in memory order, the declaration-order to
  memory-order map (fields are reordered by alignment unless `@repr(c)`; `@repr(c, packed)` exists and is honoured),
  the tag's type and position for enums, and **niches** (the unused bit patterns of a type that an enclosing
  option or enum may use; the specification requires the null niche for options of references and pointers).
- `abi_class(TypeId, Target)`: what the C ABI and the back ends need: scalar kind, aggregate shape (a homogeneous
  float aggregate, a two-eightbyte struct, ...), zero-sized.
- Layout of a nominal type needs its fields: the function takes a callback that answers "fields of this nominal
  type" (the `sema/` query), so this directory does not depend on `sema/`.  Recursion through a pointer is fine; a
  type that contains itself by value is reported by the caller (the query engine detects the cycle).

## Classification queries that are structural

Whether a type is free or linear, holds a reference (a view type), is zero-sized, is copyable bitwise, can cross
a thread boundary: each is a function of structure plus the declared properties of the nominal types inside, taken
through the same callback.  The rules are the specification's (3.x, 4.5, 4.9, 7.x); list each rule's section in
the function's doc comment.

## Invariants

- Interning from N workers yields the same set of entries as from one, and `stable_hash` of every entry is equal
  across runs and thread counts.
- No function here reports a diagnostic about user code except through the callback's caller; a malformed key is
  a `Bug`.
- Sizes: a type entry at most 16 bytes plus its children run; a value entry at most 16 bytes plus payload.  The
  stable hash (16 bytes) is cached beside each entry, computed on a miss before the insert.

## Acceptance

- Unit tests: hash-consing (equal keys, equal ids; unequal keys, unequal ids), concurrent interning, stable hashes
  equal across two pools filled in different orders.
- Layout tables for every primitive and for struct, enum, option, tuple and array shapes on each target, checked
  against a C compiler for `@repr(c)` types (the test holds the expected numbers and the C declarations they came
  from) and against the specification's statements for the rest.
- Niche tests: `?&T`, `?*T` and nested options have the sizes section 8.3 requires.
- Mangling round-trips through demangling, and two different instances never share a name (property test over
  generated keys).

## Done, and decisions made while building (the rest of this contract is still open)

Done: `base.decl` (declaration paths), `types.key` (ids and keys), `types.pool` (`intern_type(ctx, decls, key)`,
`intern_value`, `intern_instance`, `type_of`, `stable_hash`; `ctx` so a malformed key is a `Bug` with a reason,
`decls` for fingerprints), `types.kit` (the small session tests share).

- There is no `char` type.  `Union` is a nominal kind.  `comptime_float` is binary64; the arbitrary-precision
  integer is a sign and 64-bit limbs.  `Range` bounds are `comptime_int` values; an inferred error set is a
  nominal `ErrorSet`.
- A pointer value is (type, base, byte offset in the session target's layout); the base is a frozen object
  named by the `ValueId` of its content, or a function.  Two frozen objects of equal type and content may have
  the same address.  There is no module-level mutable storage (a module-level `var` is a syntax error); whether
  an `extern` data symbol's address can be a constant is still to be probed.
- `types.facts`: the one callback through which nominal facts arrive (the shape of a struct, enum, union,
  distinct type, closure, interface or error set, and declared properties: linear, send and sync, own
  equality).  Layout, classification, text and display all take it.
- `types.text`: print and parse of types and values (a nominal type is its declaration path and arguments),
  of nominal definition items, and of a function reference (path and instance arguments); the parser builds a
  `Defs` table that answers the facts callback, so fixtures of later directories are self-contained.
  `types.display` is separate: the diagnostic spelling, which reproduces the installed compiler's.
- `types.mangle`: an own scheme: injective, a function of stable facts only, readable, bounded in length (a hash
  suffix replaces long instance arguments), with `demangle`; `charmi.main`, `@export` and `extern` names are
  untouched; any shape the corpus or std pins is kept.
- A product of units is a structural kind (number type, factors with exponents in a canonical order).
- Layout must agree with section 10.4 of the specification.  The field order of structs without `@repr(c)` and
  of tuples is observable through reflection: reproduce the installed compiler's.
