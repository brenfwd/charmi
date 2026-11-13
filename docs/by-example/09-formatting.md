# 9. Formatting and printing

`io.println(&mut w, "..", args..)` writes a formatted line to any writer. `fmt(..)` builds the same formatted
value without writing it; you can write it, measure it or turn it into a `String`. The format string is checked
at compile time.

```charmi
import std.io
import std.str.fmt

const Money = struct {
    cents: u64,
    pub fn format(self: &Self, w: dyn io.Writer) io.IoError!void {  // makes `{}` work
        fmt("${}.{:02}", self.cents / 100, self.cents % 100).write_to(w)
    }
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    io.println(&mut out, "[{:>6}] [{:<6}] [{:^6}]", "r", "l", "c")?
    io.println(&mut out, "{:08.3} {:x} {:b} {:+}", 3.14159, 255, 5, 7)?
    let width: usize = 10
    io.println(&mut out, "[{:<width$}]", "dynamic")?  // a run-time width
    io.println(&mut out, "{:?} {{braces}}", "debug")?
    io.println(&mut out, "price: {}", Money { cents: 1234 })?

    let s = fmt("{}-{}", 1, 2).to_string(env.allocator())?  // format into a String; linear values print as `&s`
    defer s.deinit()
    io.println(&mut out, "built '{}' ({} bytes)", &s, s.len())?
    out.print("no formatting here\n")?
    Ok()
}
```

```console
$ charmi run 09-formatting.charmi
[     r] [l     ] [  c   ]
0003.142 ff 101 +7
[dynamic   ]
"debug" {braces}
price: $12.34
built '1-2' (3 bytes)
no formatting here
```

- Specs: `{:>6}` right-aligns, `{:<6}` left, `{:^6}` centers, `{:08.3}` pads with zeros, `{:x}` `{:b}` `{:o}`
  are hex, binary and octal, `{:c}` prints a code point, `{:?}` the debug form, `{{` a brace.
- `{:<width$}` takes its width from a `usize` variable in scope, in both `io.println` and `fmt`.
- A type prints with `{}` when it has a `format(self: &Self, w: dyn io.Writer) io.IoError!void` method.
- Pass linear values such as `String` by reference: `&s`.

Previous: [Strings](08-strings.md) | [Index](README.md) | Next: [Options](10-options.md)
