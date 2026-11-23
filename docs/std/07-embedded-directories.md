## Embedded directories: `std.embed` (phase 9a)

`@embed_dir("site")` (spec 6.1) is a constant `std.embed.Dir`: every file below the directory, read by the compiler,
sorted bytewise by its `/`-separated path.  `Dir` is plain data (`Copy`, no allocator, nothing to `deinit`); every
lookup is safe at run time and in comptime code.  The call needs no `import`; write `import std.embed` to name the types.

| Item | Meaning |
| --- | --- |
| `Entry { path, bytes, size, hash }` | one file; `hash` is the sha256 of `bytes` (`[32]u8`); `hash_hex()` returns its 64 lowercase hex digits as a `[64]u8` by value (an ETag): bind it and slice, `let hx = e.hash_hex(); let tag: []u8 = hx[0..16]` |
| `d.get(path) ?[]u8` | the bytes of the file at `path` (relative to `d`, `/` separators) |
| `d.entry(path) ?Entry` | the same with size and hash |
| `d.contains(path)` | is there a file at `path` |
| `d.entries()` | an iterator over `Entry` in path order: `for e in site.entries() { .. }` |
| `d.at(i) ?Entry` | entry `i` in path order |
| `d.dir("css") Dir` | the files below `css` as a `Dir` of their own (paths relative to `css`; a trailing `/` is ignored; empty when none, and for `""`) |
| `d.len()` / `d.is_empty()` | the number of files |
| `embed.file(d, "a/b.css") []u8` | the bytes of a literal path, checked at compile time (C0005 names the closest path); comptime parameters, so for the few paths a program names; both arguments must be literals or constants (for a run-time path use `get`) |

The `Content-Type` of an entry is the program's business: `fs.path.extension(e.path)` gives the extension (`?[]u8`, no dot) to look up in a table of its own.  A path with a leading `/`, a `\` or a `..` segment is `None` (there is no traversal and no panic).  The options of the
builtin (`include`, `exclude`, `hidden`) and the limits are in spec 6.1 and decisions D-1900..D-1908.

