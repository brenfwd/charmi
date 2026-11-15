# 8. Strings

A string literal is UTF-8 bytes. `Str` is a checked UTF-8 view; `String` is an owned, growable string.
`String` is linear: free it with `deinit()`.

```charmi
import std.io
import std.str.Str
import std.str.String

fn command(word: []u8) []u8 {
    match word {  // string literals are patterns
        "help" | "-h" => "show help",
        "run" => "run the program",
        _ => "unknown",
    }
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let line: Str = "  name = Charmi  "  // `Str`: a UTF-8 view
    let (k, v) = line.trim().split_once("=") ?? ("", "")
    io.println(&mut out, "key '{}' value '{}'", k.trim(), v.trim())?
    io.println(&mut out, "starts with 'na': {}", k.trim().starts_with("na"))?
    io.println(&mut out, "{} / {}", command("-h"), command("fly"))?

    var s = String.from(env.allocator(), "abc")?  // `String`: owned and growable
    defer s.deinit()
    s.push_str("déf")?
    s.push_char('!')?
    io.println(&mut out, "{} has {} bytes", &s, s.len())?
    var n: u32 = 0
    for _ in s.chars() { n = n +% 1 }
    io.println(&mut out, "and {} characters", n)?
    io.println(&mut out, "equal to \"abcdéf!\": {}", s == "abcdéf!")?
    io.println(
        &mut out,
        "sorts before \"b\": {}, \"app\" < \"apple\": {}",
        s < "b",
        "app" < "apple",
    )?
    let num = Str.from_utf8("42")?.parse_int(10) ?? 0
    io.println(&mut out, "parsed {}", num)?
    Ok()
}
```

```console
$ charmi run 08-strings.charmi
key 'name' value 'Charmi'
starts with 'na': true
show help / unknown
abcdéf! has 8 bytes
and 7 characters
equal to "abcdéf!": true
sorts before "b": true, "app" < "apple": true
parsed 42
```

- `[]u8` is raw bytes; `Str` is bytes known to be UTF-8. A literal becomes either where one is expected.
- `chars()` yields code points, not grapheme clusters.
- `==`, `<`, `<=`, `>` and `>=` compare a `Str`, a `String` and a literal by their bytes (code point order); `a.cmp(b)`
  gives the `mem.Order` for a `sort_by` comparator.
- `match` on a string compares bytes, so commands and keywords need no `if` chains.  A literal also matches a `String`
  inside an option, tuple or struct: `match &arg { Some("-v") => .., Some(other) => .., None => .. }`.
- `Str` and `String` share their methods: `trim`, `split_once`, `starts_with`, `find`, `lines`, `chars`,
  `parse_int`.
- `String.from` allocates, so it can fail: `?` passes the `AllocError` on. `Str.from_utf8(bytes)?` checks bytes
  that came from outside.

Previous: [Arrays and slices](07-arrays-and-slices.md) | [Index](README.md) | Next: [Formatting and printing](09-formatting.md)
