## Owning values and `?`: `errdefer`

Leaving a function early while it owns a live `File` or `List` would leak
it (L0001).  `errdefer <call>` (spec 4.6) releases a value on the *error exits* of its scope only -- a `?`
that propagates, `return Err(..)` -- so an owner may use `?`; the normal
path still releases the value explicitly, which disarms its errdefer:

```
pub fn main(env: Env) !void {
    errdefer env.finish()          // runs only if `run(&env)?` fails
    run(&env)?
    env.finish()
    Ok({})
}

fn run(env: &Env) !void {
    var lines = List(String).init(env.allocator())
    errdefer lines.deinit()
    read_lines(env, &mut lines)?   // an error frees the list
    lines.deinit()
    Ok({})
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
at the same exit is L0202.  Before `errdefer <call>` such code was split into an
*owner*, which created and released the values, and a *worker*, which
borrowed them and used `?`; that still works.


### Linear values in apps

An app that owns a `Dir`, a `File` or a database is itself linear, and nothing releases it for you:

* **Release a field: destructure first.**  A consuming method cannot be called on `a.dir` (L0106); take the owner
  apart, then release the local: `let App { dir, n: _ } = a` and `dir.close()`.
* **A linear struct needs its own `deinit`** (or `close`): it is the one place that destructures the struct and
  releases each linear field.  Without it every user of `App` must do that (L0001 names the field still held).
* **A directory listing is closed with its result used**: `Dir.close` returns `IoError!void`, so
  `defer _ = listing.close()` at the top of the function runs at every exit and discards the error on purpose.

```charmi
const App = struct {
    pub dir: Dir,
    pub log: File,

    pub fn deinit(self: Self) void {
        let App { dir, log } = self
        _ = dir.close()
        _ = log.close()
    }
}

fn list(fs: &Fs) IoError!void {
    var listing = Dir.open(fs, ".")?
    defer _ = listing.close()
    while listing.next()? is Some(e) { /* use e.name */ }
    Ok()
}
```
