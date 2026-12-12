## UUIDs: `std.uuid`

`std.uuid.Uuid` is a 16-byte big-endian RFC 9562 UUID (`pub bytes: [16]u8`). It is copyable, `==`-comparable,
`Format`table (lowercase hyphenated), `Ordered`, and directly usable as a `Map` or `Set` key.

```charmi
import std.uuid.Uuid

const APP_NS = Uuid.lit("6ba7b810-9dad-11d1-80b4-00c04fd430c8")

pub fn main(env: &Env) !void {
    let fresh = Uuid.v4(env.random())?
    let derived = Uuid.v5(&APP_NS, "example.com")
    env.stdout().println("{} {}", &fresh, &derived)?
    if Uuid.parse("550e8400-e29b-41d4-a716-446655440000") is Some(parsed) {
        env.stdout().println("version {}", parsed.version())?
    }
}
```

* **Parsing and literals.** `Uuid.parse(s)` accepts 36-byte canonical hyphenated (`8-4-4-4-12`) or 32-byte simple
  hexadecimal text in either case, returning `?Uuid`. `Uuid.lit(s)` validates at compile time.
* **Formatting.** `{}` formats as lowercase hyphenated text (`Format`). `to_hyphenated()` (`[36]u8`) and `to_simple()`
  (`[32]u8`) format on the stack with no allocation; `to_string(alloc)` returns an owned `String`.
* **Conversions.** `from_bytes` / `to_bytes` / `as_bytes`, `from_slice`, `from_u128` / `to_u128`, `from_int_array` /
  `to_int_array` (four big-endian `i32`s), `Uuid.NIL` / `Uuid.MAX` (`is_nil()`), `version()`, and `variant()` (a
  `Variant`: `Ncs`, `Rfc9562`, `Microsoft`, `Future`).  The RFC's namespaces are `Uuid.NAMESPACE_DNS`, `NAMESPACE_URL`,
  `NAMESPACE_OID` and `NAMESPACE_X500`.
* **Generation.** `Uuid.v4(env.random())` draws bytes from `std.crypto.random.Random`. `Uuid.v3(&ns, name)` (MD5)
  and `Uuid.v5(&ns, name)` (SHA-1) follow RFC 9562 using `std.crypto.legacy`; `v3_parts(parts)` and `v5_parts(parts)`
  hash concatenated byte slices without a namespace prefix.
