## Collections and formatting conveniences

Keys hash part by part with no code of yours: tuples (`Map((u32, u32), V)`), payload-free enums, arrays, and structs
whose fields are all `pub` keys (hashed field by field; a private field makes the struct need `Hashable`).  Floats are
not keys; the C0005 names the part that is not (`element 1 of (u32, f64)`), and its help says how to fix that part. 
Enums with payloads and structs with private fields implement `collections.Hashable`.

`List` sorts: `sort()` (integers, `bool`, `Range`, `[]u8` bytewise, tuples part by part, `Ordered`), `sort_with(fn (a,
b) { .. })`, `sort_by_key(fn (x) { key })` (stable), and `sort_with_ctx(&ctx, fn (c, a, b) { .. })` when the
comparison reads other state; the `unstable` forms (`sort_unstable`, `sort_unstable_with`,
`sort_unstable_with_ctx`) allocate nothing.  `sort_with` and `sort_by_key` take closures that may capture;
`sort_with_ctx` passes shared state as the context.

`collections.SmallList(T, N)` keeps up to `N` elements inline and spills to `alloc` past `N` (`is_inline()`), with
the same `List` operations (`push`, `pop`, `as_slice`, `sort`, `dedup`, `drain`, `deinit`).

`List.dedup` / `SmallList.dedup` compare with `Hashable.eql` when declared, else `==` (including floats and `[N]f64`,
not only `Map` keys; for floats, `NaN != NaN` under `==`, so consecutive `NaN`s stay); `dedup_by` and `dedup_by_key`
take custom predicates or keys.  For mutable slices (`[]mut T`), `collections.dedup(T, s)`, `collections.dedup_by(T, s,
fn (a, b) { .. })` and `collections.dedup_by_key` compact in place and return the deduplicated prefix slice.

A key path, `.field`, names a field of the element type where a closure would only read it: `sort_by(.f)` (stable),
`min_by(.f)` / `max_by(.f)` (`?&T`), `index_by(.f)` (`Map(F, &T)`, last of equal keys wins) and `group_by(.f)`
(`Map(F, List(&T))`).  `F` must be ordered (`sort_by`, `min_by`, `max_by`) or hashable (`index_by`, `group_by`) and
copyable, and `pub` (the library reads it from another module); an unknown field or another type is C0005 at the `.f`
token, with the fields listed.  `std.meta.keypath.KeyPath` is the parameter type for your own APIs (`comptime k:
KeyPath`, `ValueAt(T, k)` for the field's type).  A key path names one field: a nested `.address.city` is not accepted.
 The results borrow the list; the closure forms stay for computed keys.

```charmi
recs.sort_by_key(fn (r) { r.id })?       // before
recs.sort_by(.id)?                        // after
let by_id = recs.index_by(.id)?           // Map(u32, &Rec)
let by_city = recs.group_by(.city)?       // Map([]u8, List(&Rec))
let oldest = recs.max_by(.age)            // ?&Rec
ids.sort_with_ctx(&scores, fn (s, a, b) { s.of(*a) > s.of(*b) })?
var out = List(u8).init(a)
fmt("{:<col$}|{:>8}\n", name, total).append_to_bytes(&mut out)?   // `col: usize` in scope
let shown = meta.tag_name(Shape, &shape)                           // "Circle"
```

`fmt(..).append_to_bytes(&mut list)` appends to a `List(u8)` (one growth; unchanged on `Err`).  It, `to_string` and
`append_to` return `FormatError`: `OutOfMemory`, or `InvalidData` when an argument's `format` method writes bytes
that are not UTF-8 (a bug in that method).  A width `name$` is a
run-time `usize` variable of the caller (`{:0w$x}`, `{:^w$}`), a non-`usize` one is C0005 with the fix.

