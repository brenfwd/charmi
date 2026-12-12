# std.wire

`std.wire` describes a binary or text protocol as ordinary types and generates the encoder, the decoder, the
packet dispatch and the limit checks at compile time.  It is the reference for how a Charmi library should feel:
the right thing is the easy thing, mistakes are errors at the token, and the boilerplate is generated.

## The rules

- **A message is a struct; the wire is annotations.**  `@wire.field(.CStr, max = 64)`, `@wire.bits(4)`,
  `@wire.packet(id)` and similar on the fields and types.  There is no schema file and no codegen step.
- **Transport-agnostic.**  A codec reads from a slice, a stream, a datagram or a buffer, synchronously or on
  fibers.  Nothing in `std.wire` names a socket.  Framing is an adapter (length-prefixed, fixed size,
  datagram).
- **The container names the protocol.**  `wire.Protocol` states every default (endianness, varint kind, bool
  decoding, length prefix, `max_len`, the unit of string limits); a message meets it through the call that codes it
  (`wire.decode(P, T, ..)`, `wire.encode(P, ..)`, `wire.dispatch(P, E, ..)`).  There is no type-level default.
- **Limits are mandatory.**  Every length prefix has a maximum, per field or from the protocol; a field with
  neither is a compile error at the field.  Decode checks a length against the limit and the remaining input
  before allocating or slicing, so it allocates at most the smaller of the two.  Nesting is bounded.  Encode checks
  the same limits: an over-long string is an error, never a truncation.
- **One error type with a location.**  `wire.Error` (`Truncated`, `TooLong`, `BadUtf8`, `BadBool`, `BadEnum`,
  `UnknownId`, `Invalid`, `TrailingBytes`, `TooDeep`, ...) carries the field path and byte offset, and
  prints as "`EncryptionRequest.public_key`: length 70000 exceeds max 1024".  `?` lifts it into the caller's error
  type through `@from`.
- **Text is validated.**  Decode checks UTF-8 and errors; it never replaces lossily.  The unit of a string limit
  (bytes, scalars, UTF-16 units) is stated at the field.
- **Strict by default.**  Trailing bytes after a message are an error unless the message opts in; a bool decodes
  strictly unless the protocol says otherwise; an unknown enum value is an error.  Varints have a maximum length; a
  negative varint used as a length is an error, never a huge `usize`; encode writes the shortest form, and overlong
  input follows a per-kind policy (accept where the reference implementation does, reject for canonical-only
  protocols).
- **Zero copy by default.**  `[]u8` and `Str` fields borrow the input, which the borrow checker enforces;
  `String` fields are owned (`decode_owned`), for messages that outlive the buffer.
- **Packets and versions are declared.**  `@wire.packet(id)` on a struct; a dispatch enum (one packet struct per
  variant) is decoded by `dispatch` and written by `encode_packet`, and its compile-time checks name both sides of a
  conflict (a duplicate id).  `@wire.since(v)` and `@wire.until(v)` make a field optional outside its range.
- **Linked fields are derived on encode.**  A tag, size or count that is structure rather than meaning
  (`@wire.tagged_by`, `sized_by`, `counted_by`) is computed from the body, so a sender cannot write a header that
  disagrees with its payload; a decoded message re-encodes byte-exact.  A flag that carries meaning beyond presence
  (`present_if`) keeps the caller's value and is checked.
- **Schema errors are at the user's declaration.**  A misdeclared protocol points at the field or packet, with
  the fix in the message, not at library internals.
- **A custom type is a convention, not an interface.**  It defines `wire_encode` and `wire_decode`, found by
  reflection; either alone is legal (a decode-only inbound packet).  It receives the same context as built-ins
  (protocol, version, limits) and fails with the same error type.

## Why

**Why annotations on the struct.**  The struct is already the documentation of the message.  A second
description (an IDL, a generator, a macro language) can disagree with the first, needs its own tooling and error
messages, and is one more thing to learn.  The design was measured against real protocols: Minecraft's login and
play packets, Postgres startup and query messages, DNS headers, RESP, MQTT and WebSocket.  A Postgres backend message
set is seven variant lines and a struct, where a hand-written client library spends hundreds of lines.

**Why limits are not optional.**  Most wire-format vulnerabilities are a length trusted before it is checked.
Making the limit a compile-time requirement, and checking it against the remaining input before any allocation,
makes the unsafe version impossible to write by omission.  The cost is one `max = N` per field, and the compile
error says where.

**Why the container names the protocol.**  A type-level default is convenient but binds a message to one protocol
and gives two ways to say the same thing.  Naming it in the container costs one argument and lets a type serve two
protocols.

**Why a convention for custom types.**  An interface would force dynamic dispatch or a bound onto every
container, and could not express a type that only decodes.  A method found by reflection is how `std.json` finds
`format`, so users already know it.

**Why derive instead of check.**  A count, size or tag is a second copy of something the struct already says.
Checking it leaves "header says 3, list has 2" bugs open and makes the caller do bookkeeping; deriving removes
both.  A flag that means something beyond presence must keep the caller's value, so there the value is checked.

**Why errors carry a path and an offset.**  A protocol parser's errors are read by a person with a hex dump.  A
named field and a byte offset turn "bad packet" into a place to look.

## Alternatives rejected

- **An IDL and a generator (protobuf style).**  Right for schemas you own end to end, wrong for protocols that
  already exist.  Its zigzag varint kind covers protobuf's integers.
- **Hand-written codecs with helpers.**  Verbose, and each codec re-implements limit checks, its
  own error shape, and its own bugs.
- **A `Codec` interface.**  See above.
- **A type-level protocol default.**  See above.
- **Lossy UTF-8 decode.**  Hides corrupt input and breaks round trips.
- **An allocating `decode_alloc` for lists.**  Every decoded list so far is iterated once (`Seq`) or copied by the
  caller; an allocating form would need partial-failure release for linear items and an allocator through every
  codec.  Revisit when a protocol needs random access to a decoded non-byte list.
- **Per-version packet id tables in the codec.**  Ids that change between versions belong to a translation layer
  above it.

## Consequences

- A protocol is a few dozen declarations; its tests are captured byte strings that round-trip exactly.
- Every addition passes the ergonomics bar: a before and after on a real protocol, and each error at the user's
  token.
- Protocols the annotations cannot express (text framing, HTTP) use custom codecs and still get the same limits and
  errors; the friction they report goes to the backlog.
- A published protocol can be locked: an incompatible layout change to a locked type fails the build (renames and
  appended optional fields stay compatible).

## What would change the answer

- A protocol where derived fields are wrong by nature (a deliberately inconsistent test message): the escape is a
  custom codec or an explicit field, not a weaker default.
- A need for random access into large decoded lists, which would justify an allocating decode.
