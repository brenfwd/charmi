# 29. Files

File access goes through `env.fs()`. `read_to_string`, `read_file` and `write_file` handle a whole file;
`File` is a linear handle for anything else.  `fs.read_dir` lists a directory: its `next` can fail, so the loop
is `for try e in &mut dir`, which passes an error on as `?` does.

```charmi
import std.fs.File
import std.fs.OpenOptions
import std.io
import std.io.ErrorKind
import std.str.String

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let fs = env.fs()

    fs.write_file("notes.txt", "alpha\nbeta\n")?  // the whole file at once

    var opts = OpenOptions.new()
    opts.append = true
    var f = File.open_with(fs, "notes.txt", opts)?  // a `File` is linear: it must be closed
    defer f.close()  // closes it if a `?` below leaves early
    f.println("gamma {}", 3)?  // a `File` is a writer like stdout
    f.close()?  // close by hand to see the error; this disarms the `defer`

    var text = String.init(env.allocator())
    defer text.deinit()
    let n = fs.read_to_string("notes.txt", &mut text)?
    out.println("read {} bytes, size {}", n, fs.stat("notes.txt")?.size())?
    for line in text.lines() { out.println("> {}", line)? }

    fs.create_dir("notes.d")?
    fs.write_file("notes.d/one.txt", "1")?
    var dir = fs.read_dir("notes.d")?  // a `Dir` is linear too
    defer dir.close()
    for try e in &mut dir { out.println("entry: {}", e.name())? }  // `next` can fail: `try` passes its error on
    dir.close()?
    fs.remove_file("notes.d/one.txt")?
    fs.remove_dir("notes.d")?

    match File.open(fs, "missing.txt") {
        Ok(g) => g.close()?,
        Err(e) => if e.kind().is(ErrorKind.NotFound) {
            out.println("missing.txt: not found")?
        },
    }
    fs.remove_file("notes.txt")?
    Ok()
}
```

```console
$ charmi run 29-files.charmi
read 19 bytes, size 19
> alpha
> beta
> gamma 3
entry: one.txt
missing.txt: not found
```

- `File.open`, `File.create` and `File.open_with(fs, path, opts)` return a `File` that must be closed.
- `defer f.close()` closes it on every path but drops `close()`'s error. Closing by hand with `f.close()?` reports
  the error, and disarms the `defer`.
- Test what went wrong with `e.kind().is(ErrorKind.NotFound)`.
- `io.BufWriter` and `io.BufReader` add buffering; `fs.path` joins and splits paths; `Dir` lists a directory.

Previous: [Fibers](28-fibers.md) | [Index](README.md) | Next: [Arguments, environment and processes](30-processes.md)
