# Patterns

Spec: 2 (pattern tests, string patterns).  Checker: `charmc/src/sema` (pattern matrix, exhaustiveness), parser
desugaring of `is`.

## The rule

- **`e is PAT`** is a boolean test and, in an `if` or `while` condition, a binding test.  `is` is an operator only
  when it follows a complete operand on the same line and a pattern start follows; elsewhere it is an identifier
  (`x.is(..)`).  Its precedence is the comparisons' (non-chaining), so `n > 0 and o is Some(_)` reads as written.
  There is no `!is`: write `not (e is P)`.
- Bindings of an `is` conjunct are in scope in later conjuncts and the body, not in the `else`.  As a plain boolean a
  binding is `T0204`.  A scrutinee is borrowed, so a linear value tested by name is not consumed; a test with no
  binding matches in ref mode and consumes nothing.
- When a binding test consumes a linear enum and a variant the pattern does not name carries a linear payload, the
  `else` path would drop it: `L0005`, help "use `match` to handle every variant, or test a reference: `if &r is ..`".
- **`var name`** in a pattern binds a mutable local; a plain name stays a `let`.  It works in every pattern.  The
  alternatives of a `|` pattern share one local, so `var` is in every one or none (`T0201`).  `var (a, b) = ..` is
  `S0001` with the help `let (var a, var b) = ..`.  Matched through a reference it is `T0201`: the binding would be
  a reference.
- **Binding modes are per field.**  A struct pattern matched through `&mut` outside the module of a linear struct binds
  plain-`pub` fields `&` and `pub mut` fields `&mut`.  A write through a read-only binding is `T0601` with a help
  offering `pub mut`.  Bindings of one pattern are disjoint parts, so a `&` and a `&mut` never alias.
- A `let S { a, b } = r` through a reference (`&S`, `&mut S`) is checked as a one-arm `match` and binds `&` / `&mut`
  parts as an arm does.
- **`let .. else |other|`** names the value the pattern did not match, and the checker knows it: a `match other` is
  checked for exhaustiveness as if the `let`'s alternatives were arms before its first one.  An arm only the `let`
  pattern covers is `T0203`; an `else` that can no longer run is `T0203`.  Only a use of the local by name is narrowed,
  and not when `other` is a `&mut`, since a write through it can make it the matched variant again.
- **String-literal patterns** match by byte equality (lengths, then bytes; no normalization, no case folding) a
  `[]u8`, `[]mut u8`, `[N]u8` or `&[N]u8` at any depth, with `|` alternatives, in `match`, `is` and comptime code.  A
  `Str` scrutinee matches the same way.  A `String` part inside another value (`Some("x")` on `?String`) matches
  through a view pattern that calls `as_bytes()` on the part; a bare `String` scrutinee is matched as `as_str()`.
  Strings are an open constructor set, so a final `_` is needed; when it is the only missing pattern, the `T0202` text
  says so.
- Ordering comparisons `<`, `<=`, `>`, `>=` work on `Str`, `String` and slices and arrays of integers.

## Why

- **`is`, from counts.**  charmc had 1,829 `None => {}`, 730 `_ => {}`, 383 `Ok(_) => {}` arms, 893 `=> match`
  nestings and about 330 `match e { P => true, _ => false }`; std and the Minecraft server showed the same shape.
- **The parser desugars `is`; the checker checks existing nodes.**  `lowered` is a `Match` the parser makes, so
  exhaustiveness, move rules, scopes, test-tail typing and comptime handling are the `match`'s.  Rejected
  alternatives: a new HIR node (every pass, lowering and the interpreter would learn it), duplicating the `else` as HIR
  (locals defined twice), a flag variable (types of the branches).
- **`var` follows Swift's `case var x`**, the same keyword as its declarations.  Rust spells it `mut x`, and `mut` resets
  the binding mode, a known trap.  Example: `Err((_, f)) => { var g = f  g() }` became `Err((_, var f)) => f()`.
- **Per-field modes** because binding every field `&mut` under `&mut` made a read-only use of a plain-`pub` field
  `T0602` when the arm only read it.  Rust's default binding modes bind every field `&mut`, with no per-field visibility
  of writes.
- **`else |other|` narrows rather than binds the payload.**  Binding the payload when one variant is left (Zig's
  `catch |e|`) would change what `other` means by the number of variants; `let .Err(e) = other` says it in one line.
  Rust's `let .. else` and Swift's `guard case` cannot name the other value at all; Kotlin and TypeScript narrow by flow typing,
  which this matches for the one place it matters.
- **Strings.**  charmc had 720 `mem.eql(u8, x, "lit")` calls and 45 if-chains of four or more literal compares, which
  `match s { "fn" => .. }` spells directly.  A string constant is a `[5]u8`, so a literal whose length differs from a `[N]u8` scrutinee's `N`
  is not reported: `match MODE { "debug" => .., "release" => .., _ => .. }` stays legal.  `Str` was first matched
  through `s.bytes()` and then directly, on the review's evidence.  Literals are UTF-8 source text: `\x` escapes stop
  at 0x7f, so a raw byte of 0x80 or more is matched with integer patterns on the elements.  There are no `name @ "x"`
  bindings (Charmi has no `@` patterns).

## Alternatives rejected

- **A `@lang("str")` marker on `Str`** so that patterns see through it.  Not taken: `Str` was first matched through
  `s.bytes()`, and is now matched by a `Str` struct pattern over the byte pattern.
- **`!is`.**  One more operator; the parentheses are the price.

## What would change the answer

- A type other than `String` that needs a view pattern would reopen user-written view patterns (only string
  literals make views today).

See also: `ownership-and-linearity.md` (`L0005`, consuming tests), `errors.md`, `borrowing.md`.
