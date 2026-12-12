## Owning values and `?`: `errdefer`

Leaving a function early while it owns a live `File` or `List` would leak
it (L0001).  `errdefer <call>` (spec 4.6) releases a value on the *error exits* of its scope only -- a `?`
that propagates, `return Err(..)` -- so an owner may use `?`; the normal
path still releases the value explicitly, which disarms its errdefer:

```charmi
import std.fs
import std.fs.File

pub fn main(env: &Env) !void {
    var lines = List(String).init(env.allocator())
    errdefer lines.deinit()
    read_lines(env, &mut lines)?   // an error frees the list
    lines.deinit()
}

fn read_lines(env: &Env, lines: &mut List(String)) !void {
    var text = String.init(env.allocator())
    defer text.deinit()
    let _ = env.fs().read_to_string("notes.txt", &mut text)?
    for line in text.lines() { lines.push(String.from(env.allocator(), line)?)? }
}

fn write_notes(fs: &fs.Fs, path: []u8) IoError!void {
    var f = File.create(fs, path)?
    errdefer f.close()
    f.write_all("notes\n")?        // an error closes the file
    f.close()                      // consumes `f`: its errdefer is disarmed
}
```

Errdefers run innermost scope first and in reverse order of declaration,
together with the `defer`s.  An errdefer whose values were all consumed
before an exit (`f.close()?`, or `xs.try_push(v)?`, which hands `v` back
inside the error) is skipped there; one naming a consumed and a live value
at the same exit is L0202.  Splitting the code into an *owner*, which creates and
releases the values, and a *worker*, which borrows them and uses `?`, also works.


### Linear values in apps

An app that owns a `Dir`, a `File` or a database is itself linear, and nothing releases it for you:

* **Release a field: destructure first.**  A consuming method cannot be called on `a.dir` (L0106); take the owner
  apart, then release the local: `let App { dir, n: _ } = a` and `dir.close()`.
* **A linear struct needs its own `deinit`** (or `close`): it is the one place that destructures the struct and
  releases each linear field.  Without it every user of `App` must do that (L0001 names the field still held).
* **A directory listing is closed with its result used**: `Dir.close` returns `IoError!void`, so
  `defer _ = listing.close()` at the top of the function runs at every exit and discards the error on purpose.

```charmi
import std.fs.Dir
import std.fs.File
import std.fs.Fs

const App = struct {
    pub dir: Dir,
    pub log: File,

    /// Releases the directory and the log.
    pub fn deinit(self: Self) void {
        let App { dir, log } = self
        _ = dir.close()
        _ = log.close()
    }
}

fn count_entries(fs: &Fs) IoError!u32 {
    var listing = Dir.open(fs, ".")?
    defer _ = listing.close()
    var n: u32 = 0
    while listing.next()? is Some(_) { n += 1 }
    Ok(n)
}
```
