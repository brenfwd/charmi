# Protocol Buffers for Charmi

A protobuf runtime and comptime `.proto` schema macro, `protobuf.proto.schema`, written in Charmi; the `.proto` file
(embedded with `@embed_file`) is the single source of truth that generates both the Charmi types (`linear struct`
messages, open `enum`s, oneofs, nested declarations) and their wire codecs at compile time.

```
examples/protobuf/
  runtime/   package `protobuf`: the wire format (`protobuf.wire`, `protobuf.errors`) and the comptime
             `.proto` schema compiler and macro (`protobuf.proto`, `protobuf.schema`, `protobuf.parse`,
             `protobuf.check`, `protobuf.emit`); a library other packages depend on by path
  demo/      package `protobuf_demo`: an address book and a key-value RPC message set; `proto/` holds the
             `.proto` files, `src/pb/` invokes `proto.schema(@embed_file(...))`, `src/main.charmi` runs the demo
```

## Using it

1. Write the `.proto` files (proto3; proto2 too, see below).
2. Depend on the runtime in `charmi.toml`: `protobuf = { path = "../runtime" }`.
3. In each schema module (for example `src/pb/timestamp.charmi`), invoke `proto.schema` on the embedded `.proto` file:

   ```charmi
   import protobuf.proto

   proto.schema(@embed_file("../../proto/timestamp.proto"))
   ```

   When a `.proto` file imports another `.proto` file, import the sibling Charmi module and pass the imported
   `[path, content]` pairs to `proto.schema_with`:

   ```charmi
   import pb.timestamp
   import protobuf.proto

   proto.schema_with(
       @embed_file("../../proto/addressbook.proto"),
       &[["timestamp.proto", @embed_file("../../proto/timestamp.proto")]],
   )
   ```

   Schema errors are reported at compile time via `@compile_error` as `file:line:col: error: ...` (`C0005`).
4. Use the generated types and wire codecs directly:

   ```charmi
   import pb.addressbook.Person
   import protobuf.wire

   var p = Person.init(alloc)
   errdefer p.deinit()
   p.set_name("Alice")?
   p.set_id(150)
   p.phones_mut().push(phone)?
   let bytes = p.encode()?                 // List(u8), allocated like the message
   p.deinit()
   let q = Person.decode(wire.Input { data: bytes.as_slice(), alloc })?
   // q.name.as_bytes(), q.id, q.phones.iter(), ...; an error prints as
   // "tutorial.AddressBook.people.phones.number: invalid UTF-8 in a string field at byte 10"
   ```

Run the demo with `cd examples/protobuf/demo && charmi run`; its expected output is at the end of
`src/main.charmi`.

## What `proto.schema` generates

| .proto | Charmi field | notes |
| --- | --- | --- |
| `int32` `sint32` `sfixed32` / `int64` `sint64` `sfixed64` | `i32` / `i64` | encoding chosen by the kind (`wire.SInt32`, ...) |
| `uint32` `fixed32` / `uint64` `fixed64` | `u32` / `u64` | |
| `float` / `double` / `bool` | `f32` / `f64` / `bool` | |
| `string` / `bytes` | `String` / `List(u8)` | owned; strings are checked to be UTF-8 |
| enum `E` | `E`: one variant per value, plus `Unrecognized(i32)` | `from_i32`, `to_i32`, `proto_name`; `PHONE_TYPE_MOBILE` in `PhoneType` is `.Mobile` |
| message `M` field | `?M` | `?Box(M)` when `M` contains the message holding the field |
| `optional T` (and proto2 `optional`) | `?T` | |
| `repeated T` | `List(T)` | numbers packed in proto3 unless `[packed = false]` |
| `map<K, V>` | `Map(K, V)` | encoded in ascending key order |
| `oneof c { .. }` | `c: ?M.C` with `const C = enum { A(..), B(..) }` | |
| nested `message` / `enum` | a declaration inside the message: `Person.PhoneNumber` | |

Each message is a `linear struct` with `pub` fields (readable everywhere) and: `init(alloc)`, `deinit()`, a setter
per field (`set_x`, `clear_x`, `x_mut()` for lists and maps; fields of a linear struct are read-only outside its
module), `decode(wire.Input)`, `decode_from(r, key)`, `encode()`, `write(w)`, `merge_from(other)` (protobuf's
MergeFrom) and `field_name(n)`.  `unknown: List(u8)` keeps the fields the schema does not declare, written back by
`encode`.

## The runtime

`protobuf.wire` layers protobuf wire framing on `std.wire` (a `std.wire.Protocol` with little-endian fixed widths and
lenient LEB128 varints, `std.wire.VarKind.LEB_LENIENT`; `std.wire.zigzag` / `std.wire.unzigzag`): varints of up to
10 bytes (longer is `VarintTooLong`, a 10th byte above 1 is `VarintOverflow`), ZigZag, little-endian fixed widths, length-delimited fields, keys, packed and unpacked repeated
numbers, unknown fields skipped and kept, groups rejected (`Group`).  The scalar types are *kinds*, small structs
saying how a value maps to its 64 wire bits (`Int32`, `SInt64`, `Double`, `Enum(E)`), so `Reader.read(K, key)` and
`Writer.put(K, field, v)` are one generic function each.  Decoding never panics, never allocates more than a constant
times the input, and always advances: every length is checked against the bytes left before anything is allocated,
inputs over `Limits.max_size` (64 MiB) are `TooLarge`, nesting past `Limits.max_depth` (100) is `TooDeep`.  A
`DecodeError` names the field path and the byte offset.

## Not supported

Groups, extensions, editions and services are rejected or skipped with a message.  Simplifications: proto2 enums are
treated as open (an unknown value is kept as `Unrecognized(n)` instead of going to the unknown fields); proto2
`[default = ..]` values are ignored (fields start at zero); a oneof's message member that occurs twice is replaced,
not merged; `json_name` and other options are parsed and ignored.

## Tests

* `charmi test` in `runtime/` (wire format: the guide's examples, varint limits, ZigZag, errors; schema checker and
  macro: names, resolution, recursion, error positions, `proto.schema` round trip) and `demo/` (golden encodings,
  round trips of every field shape, merging, unknown fields and values, malformed input, the depth limit);
  `examples/check.py` runs both and checks the demo's output at every optimisation level.
* `tests/unit/test_protobuf_example.py`: verifies `demo/src/pb/*.charmi` are thin `proto.schema` macro invocations with
  zero duplicate struct/enum/fn definitions, verifies compile-time `C0005` diagnostics for invalid `.proto` inputs, and
  checks interop with Google's Python runtime (`protobuf-interop` dependency group; `protoc` from `grpcio-tools`):
  the demo's samples parse in Python, Python's messages (fixed and random) survive a Charmi decode and encode byte for
  byte (by value when they hold maps), unknown fields survive, deep nesting is refused, and 300 mutated encodings are
  each rejected with an error or accepted as the same message Python decodes.
