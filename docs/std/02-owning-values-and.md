## Owning values and `?`: `errdefer`

Leaving a function early while it owns a live `File` or `List` would leak
it (L0001, D-071).  Phase 5.1's `errdefer <call>` (spec 4.6, decisions
D-290) releases a value on the *error exits* of its scope only -- a `?`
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
at the same exit is L0202.  Before Phase 5.1 such code was split into an
*owner*, which created and released the values, and a *worker*, which
borrowed them and used `?`; that still works.

