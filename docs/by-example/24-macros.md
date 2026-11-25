# 24. Macros

A macro is a comptime function that takes or returns code. `Tokens` is raw code, `Ast(.Expr)` (or `.Stmt`,
`.Type`, ..) is parsed code, and `quote { .. }` builds new code, with `$x` splicing values in.

```charmi
import std.meta

// A macro is a comptime function that takes or returns code (`Tokens`, `Ast(K)`).
fn square(comptime e: Ast(.Expr)) Tokens { quote { ($e) *% ($e) } }

// A macro can write items: this one defines a function, with a doc (`@doc` is
// what `///` is sugar for; `meta.lit` makes the text a string literal).
fn constant(comptime name: Tokens, comptime value: Ast(.Expr)) Tokens {
    let d = meta.lit("A constant made by `constant`.")
    quote { @doc($d) fn $name() i32 { $value } }
}
constant({ answer }, { 42 })

// A helper taking a comptime-only value (`TokenTree`, `Span`, a struct holding
// `Tokens` by `&mut`) is ordinary-looking comptime code: it runs at compile
// time, may `return` early, and an input it rejects is an error at the
// caller's token, with a help line.
fn is_word(t: TokenTree) bool {
    match t {
        .Token(tok) => return tok.kind is .Ident,
        .Group(g) => @compile_error_at(
            g.span,
            "`count_words` counts words, not groups",
            "remove the brackets",
        ),
    }
}

// Inspect the tokens and compute something at compile time.
fn count_words(comptime body: Tokens) Tokens {
    var n: i32 = 0
    for t in body {
        if is_word(t) { n += 1 }
    }
    let l = meta.lit(n)  // integers, bools and strings are spliced through `meta.lit`
    quote { $l }
}

// A `type` splices too: `$T` names exactly that type wherever the code lands,
// even one the caller could not name (a slice type, a type local to the macro).
fn as_type(comptime T: type, comptime e: Ast(.Expr)) Tokens {
    quote {
        {
            let v: $T = $e
            v
        }
    }
}
fn as_u8(comptime e: Ast(.Expr)) Tokens { as_type(u8, e) }

// Repetition: `$( ... )*` repeats for each element.
fn sum_all(comptime args: ..Ast(.Expr)) Tokens { quote { 0 $( +% $args )* } }

// A method macro: `comptime self` first, called as `acc.add_all(..)` with the receiver as code.
const Acc = struct {
    total: i32,

    pub fn add(self: &mut Self, x: i32) void { self.total +%= x }

    pub fn add_all(comptime self: Ast(.Expr), comptime args: ..Ast(.Expr)) Tokens {
        quote { ($self).add(0 $( +% $args )*) }
    }

    // `acc.add_words { .. }`: a method macro takes a brace argument without `()`.
    pub fn add_words(comptime self: Ast(.Expr), comptime body: Tokens) Tokens {
        quote { ($self).add(count_words() { $body }) }
    }
}

// In an interface, a method macro works on every type that satisfies it (`Acc`
// here), with the receiver borrowed, `(&mut acc)`: `dyn Adder($self)` takes it.
const Adder = interface {
    fn add(self: &mut Self, x: i32) void

    fn add_twice(comptime self: Ast(.Expr), comptime x: ..Ast(.Expr)) Tokens {
        quote { add_twice_to(dyn Adder($self), $( $x, )*) }
    }
}

fn add_twice_to(a: dyn Adder, x: i32) void {
    a.add(x)
    a.add(x)
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let x: i32 = 7
    out.println("square(x + 1) = {}", square({ x + 1 }))?
    out.println("answer() = {}", answer())?
    out.println("words: {}", count_words() { alpha beta gamma })?
    out.println("sum: {}", sum_all(1, 2, x))?
    out.println("as u8: {}", as_u8({ 200 }))?
    var acc = Acc { total: 0 }
    acc.add_all(1, 2, x)
    out.println("acc: {}", acc.total)?
    acc.add_words { one two three }
    out.println("words added: {}", acc.total)?
    acc.add_twice(5)
    out.println("twice: {}", acc.total)?
    Ok()
}
```

```console
$ charmi run 24-macros.charmi
square(x + 1) = 64
answer() = 42
words: 3
sum: 10
as u8: 200
acc: 10
words added: 13
twice: 23
```

- A call expands where it is written: as an expression, statements, items (`constant(..)` above defines a
  function) or a type.
- A `{..}` argument is passed as code, unevaluated. `count_words() { .. }` passes a trailing block; a method macro
  takes it without `()`: `acc.add_words { .. }` (a `{` on the same line after `x.m`; in an `if` / `while` head it
  is the block unless the condition goes on after its `}`: `if db.exec { DELETE .. }? == 0 {`).  The receiver may
  be any expression, its type inferred: `g.get_mut().first_as(Row, { .. })`.
- A function with a parameter of a comptime-only type (`t: TokenTree`, `at: Span`, `p: &mut Parser` holding
  `Tokens`) runs only at compile time, so a translator is ordinary code: helpers and methods that take state by
  `&mut` and `return` early. A `return` in a `comptime` block returns from the function.
- `@compile_error_at(span, msg, help)` rejects the input at the caller's token with a help line; from a library,
  the error shows that token and one note, not the chain of comptime calls.
- In a type's own methods, its members are `Self.name` (an unqualified one is an error whose fix writes `Self.`).
- A macro in a type whose first parameter is `comptime self: Ast(.Expr)` is a method macro: `acc.add_all(..)`
  passes the receiver as code (`($self).add(..)` calls a method on it; decisions D-3060).
- A method macro in an interface (`Adder.add_twice`) works on every type that satisfies it, a `dyn` and a
  constrained `T` too; the receiver arrives borrowed, so `dyn Adder($self)` takes any of them (decisions D-3062).
- Integers, booleans and strings are spliced through `meta.lit(v)`.
- Emitted items get docs with `@doc($d)`, the attribute `///` is sugar for; a computed text goes through
  `let d = meta.lit(text)` first (decisions D-2610).
- Names in `quote` are hygienic. `meta.ident("n")` names something on purpose.
- Prefer a generic function when one works. Macros are for new syntax and generated items.

Previous: [Reflection and annotations](23-reflection-and-annotations.md) | [Index](README.md) | Next: [Testing](25-testing.md)
