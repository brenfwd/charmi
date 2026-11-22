# W22 magic audit: where user code is still not MAGICAL

Lane `magic-audit` (wave 22, 2026-11-22).  The bar is `charmi-language-feature`'s MAGICAL (std.wire is the
reference).  Two surveys counted line hits of each pattern with `./x grep` over `tests/run`, `std` and
`examples` (approximate: line regexes, not distinct sites).  Items owned by running lanes are left out: method
format macros (backlog #12/#17), user-span `@compile_error` (#6), tail `Ok(x?)` (#13), closure ergonomics (#15),
IoError context (lane std-error-context), and diagnostics helps (lane diag-helps).

Ranked by occurrences (tests/run / std / examples).  Cost: S < 1 h, M is one lane, L is a language slice.

| # | Ceremony | Hits | Fix | Cost | Status |
|---|---|---|---|---|---|
| 1 | `var x = T.init(a)` then `defer x.deinit()` on the next line | 1044 / 537 / 499 | scoped binding: `let x = defer T.init(a)` (release named by the type's `deinit`) | L | needs lane |
| 2 | `x.as_slice()` to pass a `List(T)` / `String` where `[]T` is expected | 356 / 289 / 402 | coerce `&List(T)` to `[]T` at a call argument (as `&String` to `Str`) | M | needs lane |
| 3 | `dyn io.Writer(&mut out)` at every call taking a `dyn I` | 354 / 26 / 38 | coerce `&mut T` to `dyn I` when the parameter is `dyn I` (`T` satisfies `I`) | M | needs lane (backlog #28) |
| 4 | `x = x +% 1` where `x +%= 1` exists | 238 / 260 / 116 | rewrite; then a `charmc fmt`/lint quick fix | S | **fixed in examples + by-example (272 sites)**; lint: lane |
| 5 | `var buf: [256]u8 = [0u8] ** 256`: the length twice | 140 / 322 / 84 | `[0u8] ** _` takes the length from the declared type: a new rule, reversing D-2650's exclusion of `_` with a non-literal initializer | M | needs lane |
| 6 | `errdefer x.release()` + a manual release on the normal path, where the release cannot fail (`errdefer env.finish()` alone: 158 lines in 122 files) | 884 errdefer in charmc / 66 std | `defer x.release()`; codemod tests/run | S | **fixed** in `charmi new` template, getting-started, examples/29; tests/run codemod: lane (S, Sonnet) |
| 7 | Fallible close: `errdefer f.close()` ... `f.close()?`, and a helper function split out only so the close can propagate (examples/29: 4 such pairs) | ~150 `errdefer *.close()` | `defer? f.close()`: a deferred fallible release whose error becomes the function's when no other error is in flight; or `fs.with_file(path, \|f\| ..)` scoped handles | M/L | needs lane |
| 8 | Never-taken fallbacks `s.slice(a, b) ?? ""` after `a`, `b` came from `find` on `s` | 106 / 254 / 154 | flow facts from `find`/`index_of` prove `s[a..b]` in bounds; meanwhile rewrite onto `split_at` / `split_once` (exist) | M | needs lane |
| 9 | Explicit literal length `let argv: [2][]u8 = ["sleep", "30"]` | 196 / 115 / 73 | `[_]T` already infers the length (D-2650: rewrite, S); new: an array literal coerces to a `[]T` parameter (`spawn(&["sleep", "30"])`) | M | needs lane |
| 10 | `match o { Some(v) => .., None => {} }` / `Err(e) => return Err(V(e))` arms | 80 / 44 / 22 and 16 / 77 / 22 | rewrite to `if o is Some(v)` and `.map_err(V)?` (both exist); then a lint | S | needs lane (S codemod, Sonnet) |

Also found and fixed here:

- **Counting a byte or substring by hand** (`for b in s.as_bytes() { if b == b'\n' { n = n +% 1 } }`; three private
  `count_byte` helpers): `Str.count(needle)` / `String.count(needle)`, non-overlapping, empty needle counts 0
  (Rust: `s.matches(p).count()`; Swift: `s.filter { $0 == "\n" }.count`; Zig: `std.mem.count`).  Byte form `str.count(b, needle)` for `[]u8` (a plain literal is `[N]u8`, not `Str`).  Tests in std/str.

Smaller, not ranked (all S rewrites onto helpers that exist): hand-built lists of `push(..)?` (`List.from_slice`),
private `parse_int` in examples/protobuf (`str.parse_int`), `(code >> 8).truncate(u8)` pairs (`List.push_be`,
`math.to_be_bytes`), nested comptime `text.concat` (`text.fmt`), `testing.expect(a == b)` (`expect_eq`).
A `WouldBlock`/`Interrupted` retry helper (`io.retry`) waits on closure ergonomics (#15).

## Before / after (examples/29_env_io.charmi)

```charmi
// before                                   // after
let dir = fmt(..).to_string(a)?             let dir = fmt(..).to_string(a)?
errdefer dir.deinit()                       defer dir.deinit()
var lines = List(String).init(a)            var lines = List(String).init(a)
errdefer lines.deinit()                     defer lines.deinit()
work(env, .., &mut lines)?                  work(env, .., &mut lines)?
lines.deinit()
dir.deinit()

var newlines: usize = 0                     w.print("{} newlines", s.count("\n"))
for b in s.as_bytes() {
    if b == b'\n' { newlines = newlines +% 1 }
}
w.print("{} newlines", newlines)?
```

With item 1 the first block becomes `let dir = defer fmt(..).to_string(a)?`; with item 7, `write_notes` /
`buffered` and the other close-only helper pairs fold into one function each.
