## Collections and formatting conveniences (phase 11s)

Keys hash part by part with no code of yours: tuples (`Map((u32, u32), V)`), payload-free enums, arrays, and structs
whose fields are all `pub` keys and fill the struct (no private field, no padding: order fields widest first, or
use a tuple).  Floats are not keys; the C0005 names the part that is not (`element 1 of (u32, f64)`), and its help
says how to fix that part.  Enums with payloads and structs with private fields implement
`collections.Hashable` (D-1781).

`List` sorts: `sort()` (integers, `bool`, `Range`, `[]u8` bytewise, tuples part by part, `Ordered`), `sort_by(fn (a,
b) { .. })`, `sort_by_key(fn (x) { key })` (stable), and `sort_by_ctx(&ctx, fn (c, a, b) { .. })` when the
comparison reads other state; the `unstable` forms allocate nothing.  `sort_by` and `sort_by_key` take closures that may
capture (D-3031); `sort_by_ctx` passes shared state as the context.

```charmi
recs.sort_by_key(fn (r) { r.id })?
ids.sort_by_ctx(&scores, fn (s, a, b) { s.of(*a) > s.of(*b) })?
var out = List(u8).init(a)
fmt("{:<col$}|{:>8}\n", name, total).append_to_bytes(&mut out)?   // `col: usize` in scope
let shown = meta.tag_name(Shape, &shape)                           // "Circle"
```

`fmt(..).append_to_bytes(&mut list)` appends to a `List(u8)` (one growth; unchanged on `Err`); a width `name$` is a
run-time `usize` variable of the caller (`{:0w$x}`, `{:^w$}`), a non-`usize` one is C0005 with the fix (D-1784,
D-1785).

