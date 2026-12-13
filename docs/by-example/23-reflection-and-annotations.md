# 23. Reflection and annotations

At compile time a type describes itself: its fields, variants, size and name. `comptime for` unrolls a loop
over them. Annotations attach your own data to fields and types.

```charmi
import std.io
import std.meta
import std.meta.build.build_variant
import std.str.fmt

@annotation
const label = struct { name: ?[]u8, hidden: bool }  // an annotation type is a marked struct

const User = struct {
    @label(name = "user id") pub id: u32,
    pub name: []u8,
    @label(hidden = true) pub password: []u8,
    pub admin: bool,
}

const Color = enum { Red, @label(name = "verdant") Green, Blue }  // a variant takes annotations too

// The variant named `word`: `build_variant(v)` is the variant whose row is `v` (`build_variant(v, x)` with a payload).
fn color_named(word: []u8) ?Color {
    comptime for v in Color.variants {
        if word == v.name { return Some(build_variant(v)) }
    }
    None
}

// Works for any struct: the loop is unrolled at compile time, one step per field.
fn show(comptime T: type, x: &T, out: &mut io.Stdout) io.IoError!void {
    out.println("{} ({} fields, {} bytes):", T.name, T.fields.len, T.size)?
    comptime for f in T.fields {
        const hidden = comptime { match f.annotation(label) { Some(l) => l.hidden, None => false } }
        const key = comptime {
            match f.annotation(label) { Some(l) => l.name ?? f.name, None => f.name }
        }
        comptime if hidden {
            out.println("  {}: ***", key)?
        } else {
            out.println("  {}: {}", key, @field(x, f.name))?
        }
    }
}

pub fn main(env: &Env) !void {
    var out = env.stdout()
    let u = User { id: 7, name: "ada", password: "hunter2", admin: true }
    show(User, &u, &mut out)?
    out.print("Color:")?
    comptime for v in Color.variants {
        const word = comptime {
            match v.annotation(label) { Some(l) => l.name ?? v.name, None => v.name }
        }
        out.print(" {}", word)?
    }
    out.println("")?
    let c = Color.Green
    out.println("{} is variant {}", meta.tag_name(&c), c as u8)?
    if color_named("Blue") is Some(Color.Blue) { out.println("\"Blue\" names Color.Blue")? }
    out.println("u16: {} bits, max {}; User has `admin`: {}", u16.BITS, u16.MAX, User.has("admin"))?
    out.print("{}\n", comptime { if User.linear { "linear" } else { "free" } })?
}
```

```console
$ charmi run 23-reflection-and-annotations.charmi
User (4 fields, 40 bytes):
  user id: 7
  name: ada
  password: ***
  admin: true
Color: Red verdant Blue
Green is variant 1
"Blue" names Color.Blue
u16: 16 bits, max 65535; User has `admin`: true
free
```

- An annotation type is a struct marked `@annotation`. `@label(name = "user id")` is checked like the literal
  `label { name: "user id" }`; a left-out field takes its default (`?T` is `None`, `bool` is `false`). Writing or
  reading an unmarked struct (`@User`, `f.annotation(User)`) is an error that asks you to mark it, so an ordinary
  struct or a typo can never pass for an annotation and read `None` silently.
- Read one with `f.annotation(label)` on a field row (`v.annotation(label)` on a variant row), or
  `annotation.of_field(T, "name", label)` from
  `std.meta.annotation`.
- A library's annotation is named through its module: `@json.field(..)` (see [JSON](32-json.md)),
  `@cli.arg(..)` (see [Command-line arguments](31-command-line.md)).
- `@field(x, "name")` reads a field by a comptime name.
- `build(P, fn (comptime f) { .. })` builds a struct field by field (or a tuple element by element), and
  `build_variant(v, ..)` (both in `std.meta.build`) builds the variant of a `variants` row: the generic code needs
  no macro.
- `std.meta.variant` gives a payload-free enum its text with no table to keep in step: `text_of(Op, op)` is the
  variant's name in snake_case and `from_text(Op, word)` reads it back as an `?Op`; `@variant.rename("sext")`
  before a variant sets a word that an outside format fixes:

  ```
  const Op = enum { Add, BitNot, @variant.rename("sext") SignExtend }
  variant.text_of(Op, Op.BitNot)        // "bit_not"
  variant.from_text(Op, "sext")         // Some(Op.SignExtend)
  ```
- `@call(f, args)` calls `f` with the elements of a tuple; several tuples pass theirs in order, so
  `@call(impl, f.name, (auth,), args)` prepends `auth` to arguments of any number.
- Reflection rows: `fields` (`name`, `ty`, `offset`, `doc`, `owner`, `is_pub`, `param_names`, `annotation(A)`),
  `variants` (`name`, `tag`, `payload`, `has_payload`, `owner`, `annotation(A)`), `decls` (`name`, `is_fn`,
  `is_method`, `ty`, `param_names`).  Parameter names live on the declaration, not the type: a field
  `get: fn(key: []u8) u64` has `f.param_names == ["key"]`, while `f.ty.params` is the unnamed `([]u8,)`.
- `fields` lists only the fields visible where it is written; `T.private_fields` counts the rest, so generic code
  that must see the whole value checks `T.private_fields == 0` (structs and tuples only: test `T.kind_of` first).
- A method or constant named like a member wins: `Channel(u32).send` is the channel's method, not the `bool`
  property. Generic code that asks about any `T` calls `std.meta`'s `send(T)`, `sync(T)`, `size(T)`, `align(T)`
  or `std.meta.text.name(T)`, which no member hides.

Previous: [Interfaces and dyn](22-interfaces-and-dyn.md) | [Index](README.md) | Next: [Macros](24-macros.md)
