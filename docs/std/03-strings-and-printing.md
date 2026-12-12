## Strings and printing

`[]u8` is bytes, `Str` a free view of valid UTF-8, `String` the linear owner.  A string literal (or `@embed_file`)
is a `Str` where one is expected, checked at compile time (T0403); run-time bytes go through `Str.from_utf8(b)?`.
`==` compares a `Str` or `String` by its bytes, also inside tuples, arrays and options (`pair == ("x", 1)`,
`maybe == Some("yes")`); string patterns match a `Str` and a `String` (`match owned { "GET" => .. }`; a binding arm
binds the `Str` view; inside another value, a `String` is compared with `==`).

| Operation | `[]u8` | `Str` | `String` |
|---|---|---|---|
| length | `.len` | `.len` (or `len()`) | `.len` (or `len()`) |
| bytes | itself | `as_bytes()` | `as_bytes()` |
| view | `Str.from_utf8(b)` | `as_str()` | `as_str()` |
| equality | `==` | `==` | `==` |
| trim | `str.trim(b)` (ASCII) | `trim()`, `trim_start()`, `trim_end()` | same |
| prefix / suffix | `mem.starts_with` | `starts_with`, `ends_with`, `strip_prefix`, `strip_suffix` | same |
| find | `mem.index_of` (one element), `mem.index_of_slice` (a run) | `find`, `rfind`, `contains` | same |
| split | — | `split_once("=")`, `split(u32)`, `lines()` | `split_once`, `lines()` |
| parse | `str.parse_int(b, radix)` | `parse_int(radix)` | `parse_int(radix)` |

Printing: `env.stdout().println("{} = {}", k, v)?` and `print(..)` format like `fmt` (checked at
compile time) and write to any writer reference (`&mut out`, `&mut strbuf`).  `env.stdout().println(x)?` (also
`Stderr`) writes bytes (`"done"`), a number or `bool` (`n`), or a formattable value (`fmt("n = {}", n)`, a `Str`) and a
newline;
`fmt(..).write_to(&mut out)?` takes a writer reference or a `dyn io.Writer`.

`fmt` is in the prelude (no import).  To build an owned `String`, pass an allocator to `to_string`; the
`String` is linear, so it is returned, `deinit`ed or moved:

```charmi
fn greet(env: &Env, name: []u8) !void {
    let greeting = fmt("hello, {} ({} bytes)", name, name.len).to_string(env.allocator())?
    defer greeting.deinit()
    env.println("{}", &greeting)
}
```

`fmt(..).append_to(&mut s)?` adds to a `String` you already have.  `{}` of an `?T` is refused; print it with
`{:?}` or unwrap it first (`x ?? default`).

A program's own status lines, where a failed write leaves nothing to do, use `env.println("listening on {}", a)`
(also `print`, and `eprintln` / `eprint` for standard error): the same formatting, but `void`, so no `let _ =`.
Output another program reads keeps `out.println(..)?`.

`{}` of an enum whose variants all have a `///` doc prints the variant's doc (its lines joined by a space): an
error enum's messages are written once, next to the variants (Rust's thiserror `#[error("..")]`).
`meta.tag_name(E, &e)` is the variant's name, `meta.tag_doc(E, &e)` its doc (`import std.meta`).  An
undocumented variant is named by C0005: ``variant `B` has no `///` doc``.

```charmi
import std.mem

/// What ended the net thread badly.
pub const NetError = enum {
    /// accepting connections failed
    @from Accept(IoError),
    /// out of memory
    @from(mem.AllocError) OutOfMemory,
}

fn report(env: &Env, err: NetError) void {
    env.eprintln("error: {}", err)  // error: accepting connections failed
}
```

