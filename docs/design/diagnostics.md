# Diagnostics

Code: `charmc/src/codes.charmi` (the registry of codes), the renderer, `charmi explain`.

## The rule

- A diagnostic has a code (`T0001`, `B0101`, ...), a span, a message, optional secondary labels, a `help` and, where one
  exists, a fix (`fixes.md`).  A diagnostic names its code; `charmi explain CODE` holds the long form.
- **A diagnostic that names a problem also names the fix** where one is obvious: a `help` that says what to write.
  Examples: `let a: u8 = 300` gets "use a wider type, such as `u16`"; `if a` with `a: i32` gets "an integer is not a
  condition: compare it, as in `n != 0`"; a lossless widening gets "widen it with `as`", a narrowing "`u8.try_from(x)`
  converts it with a range check and returns `?u8`"; arithmetic on an optional gets the `??` and `?` forms; a missing
  std import is "add `import std.str.String`"; a misspelled field or method gets a did-you-mean.
- **Places are named as written**: `p.x` through a reference, `(*p).x` through a raw pointer; the help matches the reason
  (a parameter cannot be `var`; behind `&T` needs `&mut T`; a `let` needs `var`).
- **A consuming use gets a secondary label** ("`t` consumed here") on the path reaching a linearity error.
- **C habits get a pointer at the Charmi form**: `&&` / `||` is `S0001` ("use `and` / `or`") and parsing continues;
  `!x` is `N0006` ("write `not x`"); a stray `;` says Charmi does not use semicolons and parsing continues; a struct
  literal in an `if` / `while` / `match` / `for` head is `S0001` with the parenthesized fix.
- **Recovery before cascade**: after one of these the parser continues as if the user had written the correct form, so
  no errors follow.  One `S0201` is reported per comparison chain and one `T0002` per const cycle.
- **The renderer** expands tabs to 4 columns and counts wide characters as 2 so carets line up.  A diagnostic inside a
  doc example shows the line as written and a note naming the example's test; `charmi doc` warnings are diagnostics with
  codes, spans and excerpts (`X0201` an intra-doc link naming no item, `X0202` an unclosed fenced block).
- A borrow error inside an instance of std is reported where the user made the instance, with the library line as a
  secondary label.

## Why

- **A message with no way forward costs a newcomer's time.**  The helps above were added because each named the problem
  but not the fix.  Compared: Rust says the same in a note for a literal that does not fit but suggests no type; Zig
  gives the range only; Swift's "type 'Int' cannot be used as a boolean; test for '!= 0' instead" and its optional
  fix-its are the model for the condition and optional helps.
- **Doc examples show the text as written** because the test runner rewrites them with blanks; spans stay the
  rewritten file's, which are the written ones.
- **Help text stays when a fix exists**, so the editor, the terminal and the JSON output say the same thing.

## Alternatives rejected

- A wrong help is worse than none: for `o + 1` the comparison help ("an optional is compared with another optional")
  was shown for arithmetic and was replaced by the arithmetic help; comparisons keep theirs.

## What would change the answer

- Speculative: none identified.

See also: `fixes.md`, `lints.md`, `patterns.md` (`T0201`-`T0204`, `L0005`), `borrowing.md` (`B`-codes).
