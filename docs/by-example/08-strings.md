# 8. Strings

A string literal is UTF-8 bytes. `Str` is a checked UTF-8 view; `String` is an owned, growable string.
`String` is linear: free it with `deinit()`.

```charmi
import std.io
import std.str
import std.str.Str
import std.str.String

fn command(word: []u8) []u8 {
    match word {  // string literals are patterns
        "help" | "-h" => "show help",
        "run" => "run the program",
        _ => "unknown",
    }
}

pub fn main(env: &Env) !void {
    var out = env.stdout()
    let line: Str = "  name = Charmi  "  // `Str`: a UTF-8 view
    let (k, v) = line.trim().split_once("=") ?? ("", "")
    out.println("key '{}' value '{}'", k.trim(), v.trim())?
    out.println("starts with 'na': {}", k.trim().starts_with("na"))?
    out.println("{} / {}", command("-h"), command("fly"))?

    defer var s = String.from(env.allocator(), "abc")?  // `String`: owned and growable
    s.push_str("déf")?
    s.push_char('!')?
    out.println("{} has {} bytes", &s, s.len())?
    var n: u32 = 0
    for _ in s.chars() { n += 1 }
    out.println("and {} characters", n)?
    out.println("equal to \"abcdéf!\": {}", s == "abcdéf!")?
    out.println("sorts before \"b\": {}, \"app\" < \"apple\": {}", s < "b", "app" < "apple")?
    let num = Str.from_utf8("42")?.parse_int(10) ?? 0
    out.println("parsed {}", num)?
    let magic = x"7f 45 4c 46"  // hex bytes: two digits per byte, spaces between
    out.println("ELF magic: {} bytes, {}", magic.len, magic == "\x7fELF")?
    let csv: []u8 = "id,name,,\r\n 7,ada,x \r\n"  // raw bytes: `str.lines`, `str.split`, `str.trim`
    for row in str.lines(csv) {
        var cells: u32 = 0
        for _ in str.split(row, b',') { cells += 1 }
        out.println("{} cells in '{}'", cells, str.trim(row))?
    }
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
ELF magic: 4 bytes, true
4 cells in 'id,name,,'
3 cells in '7,ada,x'
```

- `[]u8` is raw bytes; `Str` is bytes known to be UTF-8. A literal becomes either where one is expected.
- `chars()` yields code points, not grapheme clusters.
- `==`, `<`, `<=`, `>` and `>=` compare a `Str`, a `String` and a literal by their bytes (code point
  order); `Str`'s `a.cmp(b)` gives the `mem.Order` (`a.cmp(b) == .Less` is `a < b`). A `sort_with` comparator returns
  a `bool`: "a sorts first".
- `match` on a string compares bytes, so commands and keywords need no `if` chains.  A literal also matches a `String`
  inside an option, tuple or struct: `match &arg { Some("-v") => .., Some(other) => .., None => .. }`.
- `Str` and `String` share their methods: `trim`, `split_once`, `starts_with`, `find`, `lines`, `chars`,
  `parse_int`.
- Bytes that need not be UTF-8 (command output, file formats) have the same family as free functions of `std.str`:
  `str.lines(b)`, `str.split(b, b',')`, `str.split_terminator(b, 0)` iterate `[]u8` pieces (views of `b`), and
  `str.trim` / `trim_start` / `trim_end` drop ASCII whitespace.  `mem.last_index_of(path, b'/')` and
  `mem.skip_while(s, ascii.is_space)` work on any slice.
- `x"7f 45 4c 46"` writes bytes in hex, two digits per byte, with spaces or newlines between bytes: a string literal
  for test fixtures and binary constants.
- `String.from` allocates, so it can fail: `?` passes the `AllocError` on. `Str.from_utf8(bytes)?` checks bytes
  that came from outside.

Previous: [Arrays and slices](07-arrays-and-slices.md) | [Index](README.md) | Next: [Formatting and printing](09-formatting.md)
