# 13. Guards and let-else

Guards keep the main path of a function unindented: deal with the bad case on one line and carry on.

```charmi
import std.io
import std.str.Str

const Cmd = enum { Move(i32, i32), Say(Str), Quit }

fn parse(line: Str) ?Cmd {
    let (verb, rest) = line.split_once(" ") ?? (line, "")
    match verb {
        "say" => Some(Cmd.Say(rest)),
        "quit" => Some(Cmd.Quit),
        "move" => {
            let (a, b) = rest.split_once(",") ?? return None  // `?? return` keeps the main path flat
            let x = a.parse_int(10) ?? return None
            let y = b.parse_int(10) ?? return None
            Some(Cmd.Move(i32.try_from(x) ?? return None, i32.try_from(y) ?? return None))
        },
        _ => None,
    }
}

fn distance(line: Str) i32 {
    let Some(Cmd.Move(x, y)) = parse(line) else { return -1 }  // any pattern, `else` must leave
    x +% y
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let lines: [4]Str = ["move 3,4", "say hi there", "move x", "quit"]
    for l in lines {
        io.println(&mut out, "{:?} -> distance {}", l, distance(l))?
        if parse(l) is Some(.Say(text)) { io.println(&mut out, "  says {:?}", text)? }
    }
    Ok()
}
```

```console
$ charmi run 13-guards-and-let-else.charmi
"move 3,4" -> distance 7
"say hi there" -> distance -1
  says "hi there"
"move x" -> distance -1
"quit" -> distance -1
```

- `let x = opt ?? return ..` for options.
- `let v = r?` for errors.
- `let PATTERN = value else { .. }` for any other pattern. The `else` block must leave (`return`, `break`,
  `continue`); the names bound by the pattern are in scope after the statement.
- `if x is P { .. }` when you only want to act on a match.

Previous: [Error sets and lifting](12-error-sets-and-lifting.md) | [Index](README.md) | Next: [No-panic arithmetic](14-no-panic-arithmetic.md)
