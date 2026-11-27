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

fn verb(line: Str) []u8 {
    let Some(cmd) = parse(line) else { return "?" }
    let .Move(_, _) = cmd else |other| {
        // `other` is never a `.Move`: the arms list only what is left
        return match other { .Say(_) => "say", .Quit => "quit" }
    }
    "move"
}

fn as_text(bytes: []u8) Str {
    let s = Str.from_utf8(bytes) else { return "<not UTF-8>" }  // one name over a result: `s` is the `Ok` value
    s
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let lines: [_]Str = ["move 3,4", "say hi there", "move x", "quit"]
    for l in lines {
        out.println("{:?} -> distance {}, verb {}", l, distance(l), verb(l))?
        if parse(l) is Some(.Say(text)) { out.println("  says {:?}", text)? }
    }
    out.println("{:?} {:?}", as_text("hi"), as_text(&[0xff]))?
    Ok()
}
```

```console
$ charmi run 13-guards-and-let-else.charmi
"move 3,4" -> distance 7, verb move
"say hi there" -> distance -1, verb say
  says "hi there"
"move x" -> distance -1, verb ?
"quit" -> distance -1, verb quit
"hi" "<not UTF-8>"
```

- `let x = opt ?? return ..` for options.
- `let v = r?` for errors.
- `let x = r else |e| { .. }` for a result you handle in place: `x` is the value, `e` the error (Zig's
  `catch |e|`), and `return Err(e)` lifts it as `?` would.  `var x = ..` makes `x` mutable; on an option it is
  `let x = opt else { .. }`.
- `let PATTERN = value else { .. }` for any other pattern. The `else` block must leave (`return`, `break`,
  `continue`); the names bound by the pattern are in scope after the statement.
- `else |other| { .. }` names the value that did not match. It is never one the pattern matched, so a `match other`
  lists only the other variants, and `let .V(x) = other` needs no `else` when `.V` is the one left.
- `if x is P { .. }` when you only want to act on a match.

Previous: [Error sets and lifting](12-error-sets-and-lifting.md) | [Index](README.md) | Next: [No-panic arithmetic](14-no-panic-arithmetic.md)
