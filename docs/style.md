# Charmi style

This is the one canonical layout of Charmi source, the layout `charmc fmt`
writes. There are no options and no
configuration files: every Charmi file in the one style is easier to read,
review and diff than a dozen house styles, and nobody has to agree on
settings. The formatter is syntax only (lexer and parser): it never changes
what a program means, keeps every comment, and refuses a file that does not
parse.

The examples below are `charmc fmt` output:
each block marked "before" formats to the block that follows it, and every
other block is already formatted.

## Running it

```
charmc fmt FILE...           # format in place (an unchanged file is not touched)
charmc fmt DIR               # every .charmi file below DIR
charmc fmt                   # the package around the current directory: [source] roots and tests/
charmc fmt -                 # stdin to stdout
charmc fmt --check DIR       # write nothing; print a diff per file that would change; exit 1 if any
```

`--error-format=human|short` renders the syntax errors of a file that does not
parse; such a file is reported and left untouched. Exit status: 0 formatted,
1 `--check` found unformatted files or a file does not parse, 2 usage, I/O or
internal errors. Editors: the language server answers
`textDocument/formatting` and `rangeFormatting`, and the VS Code extension
formats on save by default (`editors/vscode/README.md`).

A file whose first line, or last non-empty line, is exactly
`// fmt: ignore-file` is left alone (for tests whose layout is their
subject). There is no per-statement escape: it would fragment the one style.

## Indentation, lines and blank lines

Four spaces per level, no tabs and no column alignment. Lines are at most 100
code points wide. Files are UTF-8 with LF line endings, no byte order mark,
no trailing whitespace and exactly one final newline. Every statement is on
its own line. Runs of blank lines collapse to one; blank lines right after
`{` and right before `}` are removed; a blank line is never added, and
nothing is reordered except imports.

```charmi before
fn total(xs: []u32) u32 {

	var t: u32 = 0  let n = xs.len


	for x in xs { t = t +% x }
  t

}
```

```charmi
fn total(xs: []u32) u32 {
    var t: u32 = 0
    let n = xs.len

    for x in xs { t = t +% x }
    t
}
```

## Braces and one-line bodies

A `{` stays on the line of its head (`fn`, `if`, `while`, `for`, `match`,
`struct`, `enum`, `comptime`, `unsafe`, ...), and `} else {` is one line. A
block stays on one line only when the source had no line break right after
its `{`, it holds at most one statement, has no comment and fits; otherwise
it is expanded. An `if` / `else` chain is laid out as one unit: all on one
line, or every block expanded. An empty block is `{}`.

```charmi before
fn pick(c: bool) u8
{
    if c { 1 } else
    {
        2
    }
}
fn ok() bool { true }
fn either(c: bool) u8 { if c { 1 } else { 2 } }
```

```charmi
fn pick(c: bool) u8 {
    if c {
        1
    } else {
        2
    }
}
fn ok() bool { true }
fn either(c: bool) u8 { if c { 1 } else { 2 } }
```

Struct literals, `match` bodies and field-only `struct` / `enum` / `union`
bodies are comma lists: on one line when they fit, one member per line
otherwise -- and expanded when the source has a line break after the `{`. A
type body with a method or a comment, and an interface with more than one
member, are always expanded; interface members are one per line without
commas.

```charmi before
const Color = enum {Red,Green,Blue}
const Point = struct {
    x: i32, y: i32 }
const Shape = interface { fn area(self: &Self) u32, fn name(self: &Self) []u8 }
```

```charmi
const Color = enum { Red, Green, Blue }
const Point = struct {
    x: i32,
    y: i32,
}
const Shape = interface {
    fn area(self: &Self) u32
    fn name(self: &Self) []u8
}
```

## Spacing

Binary operators take one space on each side, except `..`, which takes none
(`0..n`). Prefix operators stick to their operand (`-x`, `*p`, `&x`, `~x`,
`?T`, `!T`); keywords take a space (`not x`, `try x`, `&mut x`, `*mut T`,
`[]mut T`). There are no spaces inside `( )` and `[ ]`, one space inside the
braces of a one-line struct literal or block, one after `,` and `:`, and none
in `f(x)`, `[N]T`, `E!T`, `t.0.1` or an import path (`import ./a/b`).

```charmi before
fn f( a : u32,b:u32 ) u32 {
    let r = 0 .. a
    let p = Point{ x : 1, y : - 2 }
    let q = & mut  r
    a+%b
}
```

```charmi
fn f(a: u32, b: u32) u32 {
    let r = 0..a
    let p = Point { x: 1, y: -2 }
    let q = &mut r
    a +% b
}
```

## Breaking long lines

Every comma list -- arguments, parameters, array literals, tuples, struct
literal fields, `match` bodies, patterns -- fits on one line, or breaks to
one element per line at +4 with its closing bracket on its own line. A
broken list ends with a trailing comma; a one-line list has none. A function
signature breaks its parameters and keeps `) Ret {` on the closing line.

```charmi before
pub fn resize(self: &mut Self, alloc: Allocator, old_len: usize, new_cap: usize, zeroed: bool) bool {
    copy_bytes(self.data_pointer, new_data_pointer, old_len_in_bytes, new_capacity_in_bytes, true,)
}
```

```charmi
pub fn resize(
    self: &mut Self,
    alloc: Allocator,
    old_len: usize,
    new_cap: usize,
    zeroed: bool,
) bool {
    copy_bytes(self.data_pointer, new_data_pointer, old_len_in_bytes, new_capacity_in_bytes, true)
}
```

The trailing comma has exceptions where it would change the code or is not
allowed: a one-element tuple keeps its comma on one line too (`(a,)`,
`A(u8,)`), no comma is ever added after a single enum payload, variant
pattern or parenthesized expression (`A(u8,)` would be a tuple), and none
follows an `extern` variadic `...`, a struct pattern's `..` or a `\\` raw
string line. A struct literal (`P { x: 1 }`, `Wrap(u8) { v: 10 }`) keeps
its source trailing comma in both layouts -- one written stays, none is
added -- because the same braces may be a `comptime Tokens` macro's
argument (`ntoks { a: 1, }`), which counts the comma: write the comma in a
broken literal.

A closure, block, struct or array literal, or raw brace group as the last
argument keeps its opening bracket on the call's line when the other
arguments fit there (the last-argument hug):

```charmi before
fn f() void {
    st.write(GpaState { free: [0usize] ** 8, slabs: 0, live: 0, live_allocations: 0, live_bytes: 0, })
}
```

```charmi
fn f() void {
    st.write(GpaState {
        free: [0usize] ** 8,
        slabs: 0,
        live: 0,
        live_allocations: 0,
        live_bytes: 0,
    })
}
```

## Operators, pipelines and method chains

A long binary expression breaks *after* each operator, continuing at +4:
spec 2's newline rule makes `-`, `*`, `**` and `&` at the start of a
line begin a new statement, so a break before them would change the program.
`|>` and `??` are the exception: they break *before* the operator (a leading
`|>` / `??` continues the expression), every stage on its own
line once the chain breaks. A chain that fits stays on one line.

```charmi before
fn f() void {
    let total = first_value_with_a_long_name + second_value_with_a_long_name + third_value_long_name_x
    let avg = Report.open() |> _.add(first) |> _.add(second) |> _.add(third) |> _.add(fourth) |> _.close()
    let a = "42" |> score(_) |> show("42".ptr, _)
}
```

```charmi
fn f() void {
    let total = first_value_with_a_long_name +
        second_value_with_a_long_name +
        third_value_long_name_x
    let avg = Report.open()
        |> _.add(first)
        |> _.add(second)
        |> _.add(third)
        |> _.add(fourth)
        |> _.close()
    let a = "42" |> score(_) |> show("42".ptr, _)
}
```

A method chain with two or more calls breaks before each `.name(`, all or
nothing; field accesses and tuple indexes stay on their receiver (`t.0.1`,
`a.b.c.method()`).

```charmi before
fn f() void {
    let x = builder.first_method(argument_one).second_method(argument_two).third_method(argument_three)
}
```

```charmi
fn f() void {
    let x = builder
        .first_method(argument_one)
        .second_method(argument_two)
        .third_method(argument_three)
}
```

The right-hand side of `=` breaks inside its own groups first; a break right
after `=` is the last resort, for an atom such as a long string. A `return`
or `break` operand always starts on the keyword's line. A long `if` /
`while` / `match` / `for` head breaks inside its condition and keeps `{` at
the end of its last line. Parentheses are never added or removed, and
literals keep their spelling (`3_000_000`, `0xFF`, `b' '`).

## Comments

Every comment is kept byte for byte (trailing blanks dropped) and never
re-wrapped. An own-line comment stays on its own line above the code it
precedes, at that code's indentation. A trailing comment stays after its
code on the same line, at its column when that is at least two spaces past
the code and within the line width, else two spaces after it; it does not
count toward the width. A trailing comment before an operator that starts
the next line stays on its operand's line: after the operator (`y +  // c`,
an or-pattern's `1 |  // c`), or before a `|>` / `??` break or a method
chain's `.name` (`q  // c` / `.inc()`). A comment inside a list breaks the list. `///` docs
stay directly above their item, field, variant or method; `// SAFETY:` stays
above its `unsafe`.

```charmi before
fn f(a: u8, // the first
    b: u8) void {
    g(a)                 // aligned comments keep their column
    h(b) // a close one gets two spaces
}
```

```charmi
fn f(
    a: u8,  // the first
    b: u8,
) void {
    g(a)                 // aligned comments keep their column
    h(b)  // a close one gets two spaces
}
```

## Verbatim regions

Raw brace-group arguments of macros (`csv() { .. }`, `f({ .. })`, a
paren-less `name { .. }` that is no struct literal) and `quote { .. }` bodies
are printed byte for byte, inner layout and comments included: the formatter
cannot know how a macro reads them. A struct literal is ordinary code and is
formatted, also after a call (`Wrap(u8) { v: 10 }`). The lines of a `\\` raw
string are re-indented before each `\\`, their content unchanged.

## Imports

Each run of consecutive imports (no blank line or other item between them)
is sorted by path, segment by segment in ASCII order, with a glob `*` after
its siblings and relative imports (`../` before `./`) after the absolute
ones; `pub` does not count, aliases stay. An import's own comments, `///`
docs and attributes move with it. Runs are never merged or split, and a run
in which two imports bind the same name keeps its order. Sorting is safe: a
module's meaning never depends on its import order (spec 7.6's conflict
rules, N0203 / N0204).

```charmi before
import std.io
import std.collections.List
import greet.*
import greet.french as fr
pub import greet.english
```

```charmi
pub import greet.english
import greet.french as fr
import greet.*
import std.collections.List
import std.io
```

## Attributes and items

Item attributes go one per line above their item (`@audited("why")`, `@recursive(max_depth =
16)`); attributes of a type expression stay inline (`@repr(c) struct {`).
`package a.b` is the first line.

```charmi before
@audited("depth is bounded") @recursive(max_depth=16) fn walk(n: u32) !u32 { Ok(n) }
const U = @repr(c) union { a: u32, b: f32 }
```

```charmi
@audited("depth is bounded")
@recursive(max_depth = 16)
fn walk(n: u32) !u32 { Ok(n) }
const U = @repr(c) union { a: u32, b: f32 }
```

## Why there are no options

Options turn one style into many, and every project then argues about them
and diffs become noisy across codebases; `gofmt` showed the value of one
fixed style. The only author-controlled bits are the ones the formatter
cannot decide well from the code alone and that are read only from the
source (so formatting is idempotent): blank lines between statements,
whether a one-statement block or a struct literal starts with a line break,
and where own-line comments are.

## Lints

Layout is the formatter's; the rest of the style is lints, never docs alone.  charmc's built-in rules
(`charmc fmt --list` lists them) are reported by `charmc fmt`, `charmc check` (warning X0102, error X0101 under
`forbid`) and the editor, in every package (a directory with a `charmi.toml`); code outside a package is not linted.
Groups as clippy's: `correctness`, `style` and `complexity` are on, `pedantic` and `restriction` opt in
(`[fmt] groups = ["pedantic"]`, or a group or a rule by name in `[lints]`: `needless-return = "allow"`,
`heap-page = "forbid"`, `compound-assign = "fix"`).  `charmi code fix` (and the editor's quick fix) applies every
rule marked "fix"; a rule set to `"fix"` is applied by every `charmc fmt`.  The manifest's `[lints] max_file_lines`
(X0103) and `[audit] deny_unsafe` are checked on every compile; docs/tooling.md "Lint levels" has the settings.

| Rule | Group | Fix | Rule it enforces |
|---|---|---|---|
| `self-assign`, `option-release`, `sort-with` | correctness | fix | idioms E5, I5 |
| `compound-assign`, `bool-compare`, `needless-return`, `collapsible-else-if`, `empty-else`, `unused-import`, `needless-parens`, `explicit-array-length`, `let-and-return`, `ok-unit`, `errdefer-discard`, `abort-for-fatal`, `lent-env` | style | fix | idioms N1, A2, E5 |
| `unformatted` | style | -- (`charmc fmt` rewrites the file) | this page |
| `naming-verbs` | style | -- | C1-C3, D1-D2 below |
| `needless-bool`, `manual-unwrap-or`, `single-arm-match`, `manual-try`, `manual-range-loop` | complexity | fix | idioms O1, O5, E3, I2 |
| `too-long-fn` (60 lines), `cognitive-complexity` (25) | complexity | -- | split into helpers |
| `manual-let-else`, `if-not-else`, `needless-ok` | pedantic | fix | idioms O2, E3 |
| `missing-docs`, `throwaway-name` | pedantic | -- | idioms C1, C4 |
| `allocator-first` | pedantic | -- | P1 below (a receiver or state handle, `comptime` parameters and `&Env` / `&Fs` / `&Net` may precede the allocator) |
| `undocumented-unsafe-deref` | restriction | fix | `// SAFETY:` above `unsafe` |
| `too-long-file`, `heap-page`, `todo-owner`, `process-in-library` | restriction | -- | Modules below; idioms L6, A2 |

A rule with no fix needs a person's decision (a name, a sentence, a split); its help says what to write.

## Naming in the standard library

`charmc fmt` fixes the layout; these rules fix the names, so that an API can
be guessed before it is looked up.  They bind `std/` and are the default for
packages.  The rules are numbered (C1, A2, ...): `tools/std-renames.tsv` and
the style lint (`./x style-lint`: `tools/lint-plugin/rules.charmi` and `tools/style_lint.py`) cite them.
Most rules have a lint there (`c1-new`, `c1-new-prefix`, `c2-with-init`, `c3-create`, `d1-deinit-void`,
`d1-release-verb`, `d2-close-error`, `a1-len-is-empty`, `a2-count-operand`, `a4-add-operand`, `a4-add-str`,
`a6-copy`, `p1-allocator-order`, `e1-invalid-word`, `e2-end-of-input`, `e3-too-word`, `e6-out-of-memory`,
`e7-io-words`, `e8-bare-error`; the rest, A3, A5, E4 and E5, are checked in review); renames are fixed automatically
(`./x style-lint --fix-script`), signature changes are report-only.  Existing offenders are listed in
`tools/style-lint-baseline.tsv`: a new one fails, and the list only shrinks.  The lint also reports `m3-testdata`
(test data under `tests/`, not `std/`) and the readable-code rules `n1-throwaway-name`, `n2-magic-index` (an integer
literal as an index: name the slot) and `h1-copy-paste` (two functions with the same body), and measures
`too-long-fn` and `cognitive-complexity`.  In packages the built-in `naming-verbs` rule covers C1-C3.

**Constructors**

| Rule | Spelling | Example |
|---|---|---|
| C1 | `init(...)` is the primary constructor, fallible (`CryptoError!Handle`) or not; there is no `new` | `List(u8).init(a)`, `Ipv4Addr.init(127, 0, 0, 1)` |
| C2 | variants are `init_<what>`, conversions `from` / `from_<source>`, other named constructors a plain noun or adjective, never `new_*`; `with_*` is a method that takes `self` and returns a modified copy (`dt.with_time(t)`), never a constructor | `init_capacity(a, n)`, `other.init_like()`, `String.from_utf8(a, b)`, `Roots.system()`, `Rng.seeded(s)` |
| C3 | `open` acquires an existing named resource; `create` makes a new file; `connect` / `bind` / `listen` for sockets | `fs.open(path)`, `fs.create(path)`, `sqlite.Conn.open(a, target)` |

**Release**

| Rule | Spelling | Example |
|---|---|---|
| D1 | `deinit(self) void` frees memory and cannot fail (`mem.Deinit`); `mem.dispose(T, x)` is the generic form; a linear value is never released implicitly: write `defer var x = T.init(a)` (it calls `@release`, else `deinit`) | `list.deinit()` |
| D2 | `close(self) E!void` releases a resource whose release can report failure (a descriptor, a connection, a stream whose last write can fail, a SQL statement's `finalize`) and returns that error (`io.Closer`) | `file.close()?`, `sock.close()?` |

A channel end's `close` is the one `void` close: it ends no OS resource.
`seal` / `open` are AEAD verbs; `release` is a SQL savepoint verb and half of a `retain` / `release` refcount
pair (`tls.types.release(handle)` decrements, it does not free); none is a destructor.

**Accessors and verbs**

| Rule | Spelling | Example |
|---|---|---|
| A1 | every sized type has `len()` and `is_empty()` | `chain.len()`, `chain.is_empty()` |
| A2 | `count(x)` counts occurrences of `x`; a tally is `<noun>_count()` | `s.count("ab")`, `hist.sample_count()` |
| A3 | `get(k)` looks up by key or index and answers `?T` / `?&T`; `get()` with no argument lends a wrapper's value; `at(i)` is a position on a type whose `get` takes a key, or the place attached to an error | `map.get(&k)`, `boxed.get()`, `json.at(2)`, `e.at(Op.Open, path)` |
| A4 | `push` adds at an end, `insert` by key or index, `append(&mut other)` moves another collection in, `extend_from_slice` copies; `add` is arithmetic only; text is `push_str` | `xs.push(x)?`, `set.insert(x)?`, `counter.add(1)` |
| A5 | `as_slice()` / `as_bytes()` / `as_str()` lend a view; `to_*` returns a copy; `into_*` consumes; `iter()` walks elements, `entries()` key/value pairs | `out.as_slice()`, `nonce.to_bytes()`, `s.into_list()` |
| A6 | a deep copy is `clone()` | `cert.clone()?` |

**Parameters**

| Rule | Spelling |
|---|---|
| P1 | order: `self` or a leading state handle (`app: &App`), then `comptime` type parameters (they precede capabilities), then capabilities (`&Fs`, `&Net`, `&Env`), then the allocator (a parameter whose type name ends in `Allocator`), then the rest: `resolve(net, a, host, port)`, `try_parse(T, a, argv)` |

**Errors**

| Rule | Spelling | Instead of |
|---|---|---|
| E1 | `Invalid<What>` for input that breaks a rule; bare `Invalid` when the type says what | `Bad*`, `Malformed`, `Not<What>`, `WrongKind` (exceptions: `NotFound`, `NotConnected`, `NotDirectory`, `NotAtBoundary`: state or kind words) |
| E2 | `EndOfInput` when input ends too early | `EndOfStream`, `UnexpectedEnd`, `Truncated`, `StreamEnd` |
| E3 | `Too<Adjective>` for a limit (`TooLarge`, `TooLong`, `TooDeep`, `TooMany<What>`) | `LimitExceeded`, `NestingTooDeep` |
| E4 | `<What>Mismatch` for a value that differs from the expected one | `WrongKind` |
| E5 | a variant wrapping another error is named for its source: `Io(IoError)`, `Crypto(CryptoError)` | `TransportError`, `AppError` |
| E6 | `OutOfMemory` for every allocation failure (`@from(AllocError)`) | `Alloc` |
| E7 | `NotFound`, `AlreadyExists`, `PermissionDenied`, `TimedOut`, `Closed`, `WouldBlock`: `io.ErrorKind`'s words | `Timeout` |
| E8 | an error type is `<Domain>Error` (`IoError`, `WireError`): it is imported and used unqualified; a long one is shortened where wanted with `import std.io.IoError as Err` | a bare `Error` (a few std modules still have one; they are in the baseline) |

**Modules**: one type family per file, under 1,500 lines (`tools/ratchet.py` counts the files over; a split lowers
it), re-exported by the parent module (`std/collections/*.charmi` by `std.collections`); test data lives under
`tests/`, not `std/`; one module per job (no second `ct`).

**Compared with Rust, Zig and Go.**  Zig spells constructors `init` / `initCapacity` and destructors `deinit`
with the allocator first, as here; Rust uses `new` / `with_capacity` and `Drop`, Go `NewX` and `Close() error`.
Charmi has linear types instead of `Drop`, so release is an explicit call and its name says what it does:
`deinit` cannot fail, `close` can (Go's rule).  Rust's `len` / `is_empty`, `get -> Option`, `as_` / `to_` /
`into_` and `clone` are kept unchanged.  Rust's `io::ErrorKind` and gRPC's status names are the error words.
