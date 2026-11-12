# 45. Embedding files

`@embed_file("path")` puts a file's bytes into the program at compile time, and `@embed_dir("path")` does the same
for a directory tree. The program then needs no files at run time: a web server's assets, a default
configuration, a test fixture. The path is relative to the source file that names it. The files of this
package are shown below.

`charmi.toml`
```toml
[package]
name = "embedded"
```

`assets/greeting.txt`
```text
Hello from a file inside the program.
```

`assets/pages/about.html`
```html
<h1>About</h1>
<p>Compiled in.</p>
```

`assets/pages/index.html`
```html
<h1>Home</h1>
```

`src/main.charmi`
```charmi
import std.io

// A file's bytes, read by the compiler: a `[]u8` constant. The path is relative to this source file.
const GREETING = @embed_file("../assets/greeting.txt")

// A directory: a constant `std.embed.Dir` with every file below it, sorted by path.
const PAGES = @embed_dir("../assets/pages")

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    io.print(&mut out, "{}", GREETING)?

    for e in PAGES.entries() {
        let hx = e.hash_hex()  // the sha256 of the file, computed at compile time
        let tag: []u8 = hx[0..8]
        io.println(&mut out, "{}: {} bytes, tag {}", e.path, e.size, tag)?
    }

    // Lookups are safe at run time: a missing path is `None`, never a crash.
    io.println(&mut out, "has about.html: {}", PAGES.contains("about.html"))?
    let home = PAGES.get("index.html") ?? ""
    io.print(&mut out, "{}", home)?
    io.println(&mut out, "missing: {}", PAGES.get("nope.html").is_none())?
    Ok()
}
```

```console
$ charmi run
Hello from a file inside the program.
about.html: 35 bytes, tag f51cde7d
index.html: 14 bytes, tag b5099f09
has about.html: true
<h1>Home</h1>
missing: true
```

- `@embed_file` is a `[]u8` constant; `@embed_dir` is a `std.embed.Dir`: plain data that is `Copy`, with
  `get(path)`, `contains`, `entries()` (sorted by path), `dir("sub")` for a subtree and `len()`.
- Each `Entry` has the file's `path`, `bytes`, `size` and sha256 `hash`, computed by the compiler, which makes
  an ETag free. Entries are sorted bytewise, so the order is the same on every machine.
- A missing file in `@embed_file` is a compile error that names the closest path. At run time, `get` of a
  path that is not there, or that leaves the directory (`..`, a leading `/`), is `None`.
- `@embed_dir` takes `include`, `exclude` and `hidden` options; dot-files are left out by default
  ([`std.md`](../std.md#embedded-directories-stdembed-phase-9a)).

Previous: [Packages and modules](44-packages.md) | [Index](README.md) | Next: [WebAssembly](46-webassembly.md)
