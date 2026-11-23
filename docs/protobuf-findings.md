# Protobuf in Charmi: findings

Date: 2026-11-11.  Source: the protobuf MVP in examples/protobuf (README.md there): a runtime package
(`protobuf.wire`, 1,414 lines with tests), the generator `protoc-gen-charmi` (3,411 lines: parser, checker,
emitter, CLI; since replaced by the comptime `proto.schema` macro, D-2470, and deleted), a demo (808 lines) and 2,348 generated lines from five .proto files, interop-tested against Google's
Python runtime (tests/unit/test_protobuf_example.py).  Written with HEAD's charmc (chain hash 838d66765d82180f).
This file lists every language and std friction met while writing it, with the workaround in the code and, where a
planned slice would remove it, the before/after; it feeds slices 11q (field annotations, `std.wire`), 11y (stream
pipelines), 11m, 11j, 11c, 11f, 11r and the BUILD-TOOL generator design.

Ranked by cost to the user of generated code first, then to the author of the runtime and generator.

## 1. What hurts users of generated code

### F1. `decode(alloc, data)` cannot be written: B0102 (→ 11m `@noescape`)

A decoded message owns copies of everything, but the borrow checker cannot see that: a function returning a view
(every message holds `List`s, which hold an `Allocator`) built from two view parameters is B0102.

```charmi
// wanted
let p = Person.decode(alloc, bytes.as_slice())?
// today: one parameter bundling both (wire.Input)
let p = Person.decode(wire.Input { data: bytes.as_slice(), alloc })?
```

The same rule rules out `encode(self: &Self, alloc) List(u8)`; `encode()` allocates from the message's own
allocator (`self.unknown.alloc`) instead.  With 11m, `pub fn decode(alloc: Allocator, @noescape data: []u8)` is
the natural signature, but only if std's copying functions (`String.push_str`, `List.extend_from_slice`,
`Str.from_utf8` result use) also mark their slice parameters `@noescape`: the callee rule would otherwise see
`set_string(&mut m.name, r.text(key)?)` as storing a loan on `data` into the result (B0103).  Note for 11m: list
those std signatures in its migration.  At call sites the loans are already filtered correctly (the demo frees
`bytes` before using the decoded message, and frees a message before using its encoding, with no error).

### F2. Every field of a message needs a generated setter (→ 11j `pub mut`)

Messages are linear (they own strings and lists), and fields of a linear struct are read-only outside its module
(D-086, T0602 "read-only outside its module").  So the generator writes `set_x` / `clear_x` / `x_mut()` for every
field: 356 of the 2,348 generated lines, and the user's code reads like a Java bean:

```charmi
// today
var p = Person.init(a)
p.set_name(Str.lit("Alice"))?
p.set_id(150)
p.phones_mut().push(phone)?
// with 11j (`pub mut name: String`) and std's String assignment from a literal (F13)
var p = Person.init(a)
p.name.push_str(Str.lit("Alice"))?
p.id = 150
p.phones.push(phone)?
```

`pub mut` must also allow `&mut` method calls on the field (`p.name.clear()`), not only assignment; assigning a
linear field (`p.home = Some(addr)`) still needs the old value released, so a `set_` for message fields stays
useful (or `p.home.replace(Some(addr))` returning the old one).

### F3. No field defaults: a message literal must list every field

Charmi has no field defaults and no `..base` (llm.md §4), so `Person { name: .., id: 1 }` is T0404 unless every
field, `unknown` included, is written.  Users go through `init(alloc)` and setters (F2).  A struct-update form
(`Person { id: 1, ..Person.init(a) }`) or `= default` on fields would give the literal back; not in any planned
slice: proposed for 11q (annotations already put per-field data on fields) or a small 11b-style item.

### F4. Release ceremony around every encode and decode (→ 11c `defer`)

The demo's `main` has 17 `errdefer x.deinit()` lines and as many tail `x.deinit()`s for 300 lines of code; samples
16.  Every decoded message, every encoding, every builder:

```charmi
// today
let bytes = book.encode()?
errdefer bytes.deinit()
let back = AddressBook.decode(wire.Input { data: bytes.as_slice(), alloc: a })?
errdefer back.deinit()
...
back.deinit()
bytes.deinit()
// with 11c
let bytes = book.encode()?
defer bytes.deinit()
let back = AddressBook.decode(wire.Input { data: bytes.as_slice(), alloc: a })?
defer back.deinit()
```

### F5. Two fallible linear temporaries in one call leak the first (L0001)

`m.metadata_mut().insert(String.lit(a, "server")?, String.lit(a, "charmi")?)?` is L0001: if the second `?` exits,
the first `String` is live.  It must be split into `let` + `errdefer` + `let` (samples.charmi `response`).  The
diagnostic is right; the fix is ceremony.  An expression-level rule (temporaries of a call are released when a later
argument's `?` exits, when they are disposable) would remove it; record under 11c.

### F6. Strings: `Str.lit` at every setter, and two constructor names (→ 11r, 11b)

Setters take `Str` (UTF-8 checked), so a literal is `Str.lit("Alice")`; a `String` is `String.lit(a, "x")?`, an
empty one `String.new(a)`, but an empty list is `List(u8).init(a)` (one constructor name across std, 11r).  A
string literal coercing to `Str` where `Str` is expected would make `p.set_name("Alice")` work.

### F7. Errors cannot name the field with a string (B0102), nor be annotated at `?` (→ 11f, 11m)

A `DecodeError` carrying `[]u8` field names is a view, and then `decode` returning it is B0102 (same as F1).  The path
(`tutorial.AddressBook.people.phones.number`) is therefore copied into a fixed 120-byte buffer inside the error.
Adding the name as the error propagates needs `?` with context; today the generated code records it from an
`errdefer` into the reader (`errdefer r.blame(field, Person.field_name(field))`) and the top-level `decode` attaches
it (`r.locate(e, "tutorial.Person")`).  With 11f's error context this is `r.read(K, key).context(..)?` or a lifting
rule; with `'static` string slices (literals) exempt from view rules it would be a `[]u8` field.

## 2. What hurts the runtime and generator author

### F8. The B0001 cascade shapes the whole decoder (→ 11m)

A call passing `&mut reader` (a struct holding the input slice) together with any other `&mut` (the message being
filled) makes the checker assume the callee may store loans of one into the other; the second loop iteration is
then B0001 ("borrowed again here, in a later iteration").  So the natural API is impossible:

```charmi
// wanted (the runtime's first version)
while r.next_key()? is Some(key) {
    match key.field {
        1 => r.string_into(key, &mut m.name)?,
        4 => r.message(Phone, key, &mut m.phones)?,
        ..
    }
}
// today: the reader only returns values (scalars, or views of the input); the loop stores them
        1 => wire.set_string(&mut m.name, r.text(key)?)?,
        4 => m.phones.push(Person.PhoneNumber.decode_from(r, key)?).map_err(wire.oom)?,
```

and merging a repeated singular message field into the existing value (protobuf's rule) cannot pass `&mut existing`
and `r` together either: the second occurrence is decoded on its own and merged with a generated `merge_from`
(worth having anyway: it is MergeFrom).  The generator's parser hit the same rule: a `Parser { src: []u8, s: &mut
Schema }` makes every `&mut self` call (`self.bump()`) keep `*self` borrowed, so the parser state holds no
reference at all, the source text lives in the schema's pool, and every method takes `s: &mut Schema` (parse.charmi
header).  charmc's CONVENTIONS.md rule ("no slices in structs a `&mut` method receives") is the same workaround.

### F9. A borrow-checker false positive: `[]u8` and `[N]u8` in one struct (compiler bug, fixed)

A struct holding both a slice and a byte array made every `u8` its `&mut self` methods return count as a loan on
`*self` (B0001 at the next call); `[N]u64` did not.  The runtime worked around it by storing the error location's path
as `[15]u64` words with shift helpers.  Fixed on master by the bugfix lane (D-1960: calls no longer park the
receiver's own loan in external memory; regression test tests/run/borrow_slice_and_byte_fields.charmi); the
workaround can now become a plain `[N]u8`.

### F10. Recursive linear types cannot be released or merged in safe code

A message that contains itself (`Tree { children: List(Tree), left: ?Box(Tree) }`) has a recursive `deinit` and
`merge_from`.  Safe code may not recurse without `@recursive(max_depth = N)` (P0201), which needs an error-union
result and no linear parameters (T0707); `deinit(self: Self) void` has neither.  The generated code wraps the
releases of recursive messages in `unsafe { }` with a SAFETY comment (alltypes.charmi `Tree`); `charmc audit` lists
them.  `decode` and `write` are fine (`@recursive(max_depth = 128)`, their errors have `StackExhausted`).  Options:
let `@recursive` take a fallback for void functions (a worklist std provides, `mem.dispose_deep`), or let a
destructor's recursion be bounded by the data's construction depth.  Not covered by a planned slice; worth a design
note in 11c (destructors) or 11p.

### F11. Interfaces cannot declare constructors; constrained generics fail on `List(M)` (→ 11p)

The runtime's generic helpers take any generated message `M` (`Msg(M)` map codec, `merge_message(M, ..)`).
`const Message = interface { fn init(alloc: Allocator) Self .. }` is T0301 ("needs a receiver"), and with the
interface minus `init`, `comptime M: Message` then `List(M)` in a signature is C0003 ("a value of an opaque type
parameter cannot be evaluated at compile time": `List`'s own comptime check runs in the generic pre-check).  So the
helpers take `comptime M: type` (duck typed), and the pre-check of an unconstrained `pub` generic treats passing
`r` to `v.merge(r)` as a move (L0006, L0101): it needs an explicit reborrow `v.merge(&mut *r)`.  Both are 11p items:
static members in interfaces, and pre-checks that let a std type constructor run on an interface-constrained
parameter.

### F12. Disposal of composite values (→ 11r)

`mem.dispose` works on a disposable `T` but not on `?T` or on a tuple of disposables (C0005 for `(String, i32)`, from
`Map.try_insert`'s returned pair), so the runtime has `wire.drop(T, ?T)`, `wire.clear`, and unpacks pairs by hand.
11r's "`mem.dispose` on `?T`" covers half; tuples should follow.

### F13. Smaller frictions

* The newline rule bit three times: a tail `.Invalid(p, l)` or `.Plain` after a statement line parses as a method
  call on the previous line's value (T0007 / "no method named `Invalid` on type `void`"); the T0007 help is good, the
  N0004 variant of it is not (says nothing about the newline rule).  Fix: give N0004 the same help when the receiver
  is the previous statement's value.
* `is` cannot bind under `not` or `or` (T0204): `not (f.oneof is Some(x) and x == o)` became a helper `member_of`.
* `["errors.DecodeError", "wire"]` is T0001 without a `[3][]u8` annotation (llm.md §11, known); `for k in &TAKEN`
  yields `[]u8`, not `&[]u8` (a `*k` is T0006).
* Index proofs: `if i == n or text[i] == b'\n'` inside `for i in 0..(n +% 1)` and `j = i +% 1; if j < len { b[j] }`
  patterns are not tracked (11n); `for i in 0u32..n` with a run-time `n` gives `i * 8` P0101, fixed by making `n` a
  `Range(u32, 1, 9)`.
* `testing.fail(..)` is a `TestError`, not an `E!T`: `return Err(testing.fail(..))` (a `testing.fail_now(..)?`
  returning `TestError!never` would read better).
* `io.read_to_end(io.Stdin, &mut sin, &mut input)`: the type argument repeats what `&mut sin` says (no inference,
  T0101).
* `map_err` adapters per error pair: `schema.oom`, `wire.oom`, `eoom`, `decode_failed`, `encode_failed` (11f
  lifting).
* The generator cannot run `charmc fmt` as a library, so generated files end with `// fmt: ignore-file` instead of
  being formatted (BUILD-TOOL.md §6: a generator step could pipe its output through the formatter).

## 3. What a general wire library (std.wire, 11q/11y) needs to replace this runtime

The runtime is deliberately separate from the generator (`runtime/` knows nothing about .proto files; `gen/` only
emits calls to it), so it can be ported piece by piece:

| Piece | Here (protobuf.wire) | std.wire needs |
| --- | --- | --- |
| varint kinds | `Int32` .. `Enum(E)`: `Value`, `WIDTH`, `to_raw`/`from_raw` (the 64 wire bits), `is_zero` | kinds parametrised by max length and overflow rule: unsigned LEB128 to 10 bytes with the 10th-byte check (protobuf), 5-byte signed VarInt and VarLong (Minecraft, mc.proto.reader), sign extension of negative 32-bit values to 64 bits |
| ZigZag | `zigzag32/64`, `unzigzag32/64` | the same, as kinds (`.zigzag`) |
| fixed widths | little-endian 4/8 bytes via `fixed(n)`, floats by bit cast | both byte orders (`.le`, `.be`: Minecraft is big endian), widths 1..8 |
| length-delimited | `Reader.enter`/`leave` (an end stack), `Writer.begin`/`end` (one-byte placeholder, contents moved up when the length needs more) | the same for any length kind (varint, u16 be, ...), plus `.rest` |
| strings and bytes | views of the input (`text` checks UTF-8, `bytes`); copies made by the caller | views for zero-copy decode (Minecraft) and owned copies; a max length per field (`.str(max = 16)`) |
| repeated | `Elements(K)` iterator accepting packed and unpacked runs; `Writer.packed` (length precomputed) and `repeated` | packed runs as a framing kind |
| unknown fields | `skip(key)` returns the raw field (key and value) as a view; messages keep them in `unknown: List(u8)` | skipping by wire type is protobuf-specific; the general part is "skip one value of kind K" |
| limits | `Limits { max_size, max_depth }`; every length checked against the bytes left before allocation; varints bounded | the same, as reader configuration; per-field max lengths from annotations |
| errors | `DecodeError.Invalid(Problem, Location)`: problem, field path, byte offset | a field path built by the derived decoder (needs F7) |
| messages | generated `read`/`write` per message | derived from annotations: `@wire.field(.varint) pub id: i32`, `@proto(field = 3, kind = .sint32)`; decode needs 11q's reflective constructor (`meta.build`) or `pub mut` (F2) to fill a value field by field |
| streams | whole buffers only | 11y: a reader over a byte stream, length-delimited message streams (`writeDelimitedTo`), backpressure |

Language prerequisites for std.wire to be generic code instead of a generator: field annotations and the reflective
constructor (11q), `@noescape` (F1, F8), `pub mut` or `meta.build` (F2), recursive destructors (F10), interface
constructors (F11).  A comptime alternative to the generator, `const pb = proto.Schema(@embed_file("x.proto"))`
generating the types, would also need item-generating macros to emit nested `struct`s with methods; the generator
was the cheaper path and keeps the generated code readable.

## 4. What worked well

* Kinds as structs plus `comptime K: type` gave one varint and one fixed codec for 13 scalar types and generated
  enums; the generated code reads `w.scalar(wire.SInt32, 7, self.f_sint32)?`.
* The decoder needed no fix from fuzzing (300 mutated inputs, 75 random messages: no crash, every rejection with a
  message): bounds come from the types (`Range(u32, 1, 9)` widths, `get`/`slice` returning options), so a
  malformed input can only reach an error return.  The one real bug (an unpacked repeated element kept reading the
  rest of the message) was caught by the Charmi round-trip test, before interop.
* `@recursive(max_depth = 128)` on generated `read`/`write` made the nesting limit a type-checked property, and
  `StackExhausted` the backstop behind the `TooDeep` limit.
* Interop: every sample is byte-identical to Google's encoding, except map entry order (upb's deterministic mode
  sorts integer keys descending, C++ and Go ascending; both are valid).
