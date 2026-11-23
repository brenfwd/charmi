## Compatibility locks: `std.compat` (decision compat-locks)

A message other programs already speak is marked `@compat.locked`; its shape is compared at compile time with the
table recorded for it in a committed `compat.lock` (TOML, one table per type, one line per field in wire order):

```charmi
@compat.locked(@embed_file("compat.lock"))
pub const Handshake = struct {
    @wire.field(.Varint) pub version: i32,
    @wire.field(.Str, max = 255) pub host: []u8,
    pub port: u16,
}
```

```toml
[wire.Handshake]
version = "i32 Varint"
host = "[]u8 Str max=255"
port = "u16"
```

- **When it is checked.**  Wherever std.wire derives the type's codec (`encode`, `decode`, `read`, dispatch).
- **Compatible:** renaming a field in place (std.wire carries no names); appending a `@wire.since(v)` `?T` field.
- **A compile error at the field** (C0005 with the fix as `help`): retyping a field or changing any of its wire
  annotations (`@wire.field` kind and parameters, `since`, `until`, `present_if`, `bits`, `sized_by`, `counted_by`,
  `tagged_by`), changing a nested struct or enum it holds (their fields, variants, discriminants and `@wire.when`
  tags are part of the shape), moving it, appending a field every message must carry (also a `present_if` one:
  strict on purpose); removing one is reported at the type.  Each `help` gives the compatible alternative and the
  lock line that accepts the break.
- **The first lock.**  Create an empty `compat.lock` beside the source; a locked type with no table is an error
  whose `help` is the table to paste.  A table no type uses is not reported yet (rung 2).
- **`name =`** names the table (`@compat.locked(@embed_file("compat.lock"), name = "mc-handshake")`) when the type's
  own name should stay free to change.  `wire.compat_shape(T)` is the shape the lock records.

Later rungs (decision compat-locks): rpc and db surfaces, `[compat]` in `charmi.toml` locking every wire type of a
package, `charmc compat update`, semver from the public API, and locks of deployed revisions.

