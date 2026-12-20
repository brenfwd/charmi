# Effective Charmi: idioms

The definition of idiomatic Charmi: numbered, checkable rules that reviews and rewrites cite ("idioms E2").
`docs/spec/index.md` defines the language and `docs/getting-started.md` the tour (with a Rust mapping);
`docs/style.md` covers layout (the formatter's job) and is not repeated here.  This guide covers what to write: which
construct, which data shape, which std API.

**Sources.**  The "after" side is written natively in Charmi (as in `std/` and `examples/minecraft/`).  The "before"
side shows shapes that carry over from other languages (index loops, `isinstance`-style ladders, positional
constructors, integer tag constants, side tables of ints); some are excerpts from real code, with the surrounding
declarations elided.

**Verified.**  Every "after" sample compiles, and every claim that the compiler rejects a form was checked to fail with
the code given.  Fragments elide the surrounding declarations.

**Lints.**  Most rules are also lints, so a reviewer need not find them by hand: charmc's built-in rules (reported by
`charmi fmt`, `charmi check` and the editor; `charmi fmt --list` names each rule, its group and whether it has a fix).
`correctness`, `style` and `complexity` are on in every package; `pedantic` and `restriction` opt in through
`[fmt] groups` or `[lints]` in `charmi.toml`; `charmi code fix` applies the fixes of every rule that is on.  For std
and charmc, `./x style-lint` checks the naming rules of docs/style.md "Naming in the standard library".  The index
below names each rule's lint; a rule without one is checked in review.

**Stable anchors.**  Every rule has the anchor of its id (`docs/idioms.md#E5`), which does not change when a heading
is reworded; cite rules by it.

**Awkward today.**  Some rules state the best form the language allows now, and that form still has friction.  The
index's *Open* column names the friction in words.  Write today's form anyway; when the friction goes, the rule
changes with it.

**Each rule.**  *Look for* names the pattern a reviewer can grep for.  *Write* is the replacement.  *Why* is the
reason, so that the rule can be judged in a case it does not foresee.

Contents: [1 Errors](#1-errors) · [2 Options and `match`](#2-options-and-match) ·
[3 Ownership, linear values and memory](#3-ownership-linear-values-and-memory) ·
[4 Data modelling](#4-data-modelling) · [5 Iteration and collections](#5-iteration-and-collections) ·
[6 Strings and formatting](#6-strings-and-formatting) ·
[7 Generics, comptime, interfaces, `dyn`](#7-generics-comptime-interfaces-dyn) · [8 Macros](#8-macros) ·
[9 Modules and visibility](#9-modules-and-visibility) · [10 API design](#10-api-design) ·
[11 Arithmetic and proofs](#11-arithmetic-and-proofs) · [12 Testing](#12-testing) ·
[13 Performance habits](#13-performance-habits) · [14 Comments, names and docs](#14-comments-names-and-docs) ·
[Rule index](#rule-index)

## Rule index

Each id links to its rule.  *Lint*: the built-in rule that reports it, with its group and whether
`charmi code fix` can fix it; "none" means review only.  *Open*: friction that remains.

| Rule | One line | Lint | Open |
|---|---|---|---|
| [E1](#E1) | one error enum per API boundary; lower errors as payloads; `OutOfMemory` | `./x style-lint` E1-E8 (std naming) |  |
| [E2](#E2) | `@from` on the variant, then `?`; `.map_err(E.V)?` for the rest | none |  |
| [E3](#E3) | `?`, not `Err(e) => return Err(e)`; no trailing `Ok()` after a statement | `manual-try` (complexity, fix), `needless-ok` (pedantic, fix) |  |
| [E4](#E4) | `@from(None) Internal`; callers `?` on the `?T` lookup | none |  |
| [E5](#E5) | `defer var x = ..` where made; `errdefer var` for values handed on; no implicit release | `option-release` (correctness, fix), `errdefer-discard` (style, fix); none for a repeated release |  |
| [E6](#E6) | never drop an error silently | none (T0905 warns on an unused `E!T`) |  |
| [E7](#E7) | `?T` for absence, `E!T` for failure | none |  |
| [O1](#O1) | `opt ?? default` | `manual-unwrap-or` (complexity, fix) |  |
| [O2](#O2) | `?? return / break / continue`; `let P = e else { return }` for other patterns | `manual-let-else` (pedantic, fix) |  |
| [O3](#O3) | nested patterns, tuple scrutinees, or-patterns | none |  |
| [O4](#O4) | match the real enum; no shadow tag enums, no tag casts; `==` on payload-free enums; `e is PAT` for a yes/no test | `bool-compare` (style, fix), `needless-bool` (complexity, fix); none for tag casts |  |
| [O5](#O5) | `if e is PAT { .. }`, not an empty arm | `single-arm-match` (complexity, fix) |  |
| [L1](#L1) | linear iff it owns something | none |  |
| [L2](#L2) | borrow by default | none |  |
| [L3](#L3) | a pass borrows caller data in a view; no `mem.replace` dance | none |  |
| [L4](#L4) | borrow fields, find-then-mutate, sub-struct | none |  |
| [L5](#L5) | long-lived data holds ids; views are short-lived | none |  |
| [L6](#L6) | the allocator you were given (`xs.init_like()`); no `heap.page()` scratch; arenas for batches | `heap-page` (restriction) |  |
| [L7](#L7) | `@sealed linear` tokens and typestates; consuming transitions | none |  |
| [D1](#D1) | closed set of kinds = enum with payloads | none |  |
| [D2](#D2) | wire codes: an enum with explicit discriminants, `as u8` and `try_from` | none |  |
| [D3](#D3) | struct literals, not positional constructors | none |  |
| [D4](#D4) | `?Id` (a niche id), not `NONE` sentinels; `l.origin == Some(t)` | none |  |
| [D5](#D5) | one niche id type per arena: `TypedArena(T, Id)` | none |  |
| [D6](#D6) | `Range` types carry bounds | none |  |
| [D7](#D7) | methods on small types | none |  |
| [D8](#D8) | pass the narrowest state | none |  |
| [I1](#I1) | iterate the collection, not its indexes | none | a guard on two lists at once proves the index for the first only |
| [I2](#I2) | `for i in a..b` | `manual-range-loop` (complexity, fix) |  |
| [I3](#I3) | `loop { let x = w.pop() ?? break }` | none |  |
| [I4](#I4) | std bulk operations; deterministic order | none |  |
| [I5](#I5) | `sort_by_key`, `sort_with_ctx` | `sort-with` (correctness, fix) |  |
| [I6](#I6) | tuple / struct / enum keys | none |  |
| [S1](#S1) | `fmt` + `format` views, not append chains | none | a format-string mismatch (C0005) is reported at the whole call, not at the string or the argument |
| [S2](#S2) | `b'x'` / `'x'`, never numeric codes | none |  |
| [S3](#S3) | std text functions | none |  |
| [S4](#S4) | `String` owns, `[]u8`/`Str` borrow | none |  |
| [S5](#S5) | decode into a declared type (`json.decode_text`, `decode_const`) | none |  |
| [G1](#G1) | enum, then comptime, then `dyn` | none |  |
| [G2](#G2) | generic only with two users | none |  |
| [G3](#G3) | `@satisfies` at the type | none |  |
| [G4](#G4) | comptime tables | none |  |
| [G5](#G5) | `meta.tag_name`, reflection for tables | none |  |
| [M1](#M1) | function first; macro only for code input | none | a struct or variant set cannot be built from reflection, so generating items from a declaration needs a macro |
| [M2](#M2) | expand to a call | none |  |
| [M3](#M3) | errors at the user's span | none | a `@compile_error` in a called function is reported at that line, with the call site in a note |
| [V1](#V1) | private by default | none |  |
| [V2](#V2) | one module, one job; no forwarders | `too-long-file` (restriction), `[lints] max_file_lines` (X0103) |  |
| [V3](#V3) | import what you use | none |  |
| [A1](#A1) | allocator at `init`, kept in `pub alloc` | none |  |
| [A2](#A2) | `main(env: &Env)`, capabilities below | `lent-env` (style, fix), `process-in-library` (restriction) |  |
| [A3](#A3) | std's names | `naming-verbs` (style), `./x style-lint` |  |
| [A4](#A4) | receivers say ownership | none |  |
| [A5](#A5) | return values; buffers only to save allocations | none |  |
| [A6](#A6) | option structs / enums, not `bool` positions | none |  |
| [A7](#A7) | `pub mut` for shared state, methods for invariants | none |  |
| [A8](#A8) | wire protocol = declared `pipe.Stack`; protocol switch = `upgrade_to` | none |  |
| [N1](#N1) | plain operators; `+%` only where wrapping is meant, `checked_add` on input, `@no_trap` where it must not stop | `compound-assign` (style, fix) |  |
| [N2](#N2) | prove indexes by structure | none |  |
| [T1](#T1) | test blocks with `expect a == b` / `expect_err` | none |  |
| [T2](#T2) | tests take `(alloc: Allocator)` | none |  |
| [T3](#T3) | test the edges | none |  |
| [P1](#P1) | reserve when the size is known | none |  |
| [P2](#P2) | reuse scratch buffers | none |  |
| [P3](#P3) | borrow arena records, do not copy | none |  |
| [P4](#P4) | bounded recursion or a work list | P0202 (compiler) |  |
| [P5](#P5) | free as you go in long runs | none |  |
| [C1](#C1) | `///` on every `pub` item | `missing-docs` (pedantic) |  |
| [C2](#C2) | `//` says why | none |  |
| [C3](#C3) | no provenance / TEMP markers | `todo-owner` (restriction) |  |
| [C4](#C4) | names say what the value is | `throwaway-name` (pedantic) |  |

---

## 1. Errors

<a id="E1"></a>

### E1. One error enum per API boundary; wrap the errors below it as payloads

*Look for:* errors returned as `bool`, an integer code or an out-parameter message; one catch-all variant
(`Internal`) standing for unrelated failures that a caller could act on; an allocating function whose error has no
way to say "out of memory".

*Write:* a named enum per module (or per public API) whose variants are the failures a caller distinguishes.  A
lower layer's error is a payload variant (`Io(IoError)`, `Proto(ProtoError)`), not a re-description, marked `@from`
so that `?` and `Err(e)` wrap it (spec 5.1).  A function that allocates returns `AllocError`, a hand-back error, or an
enum with a variant marked `@from(AllocError)` (spec 5.4).

```charmi
// a connection's error type
pub const ConnError = enum {
    @from Io(IoError),
    /// The client closed the connection.
    Closed,
    @from Proto(ProtoError),
    @from Inflate(InflateError),
    @from Crypto(CryptoError),
    Stopped,
    TimedOut,
    ...
}
```

*Why:* the error type is the documentation of what can go wrong, and `match` on it is checked for exhaustiveness.
A coarse enum such as `Abort { TooManyErrors, CompileError, StackExhausted, @from(AllocError) Internal }` is fine
where the only question is whether a stage stops; a library should not copy that shape.

<a id="E2"></a>

### E2. Let `?` lift errors (`@from`); convert the rest with `.map_err(E.V)?`

*Look for:* `match r { Ok(_) => {}, Err(_) => return Err(X) }`, `Err(e) => return Err(ConnError.Io(e))`, and
per-module adapter functions whose only job is to wrap one error into another (`fn oom(r: AllocError!void)
Abort!void`, `fn proto(e: ProtoError) ConnError { .Proto(e) }`).

*Write:* mark the wrapping variant `@from` (rule E1); then `?` and `Err(e)` lift the lower error, and the adapter
goes.  Where no variant is marked (two variants carry the same type, or the conversion is meant only at some
sites), pass the variant itself as the function: a payload variant is a `fn(P) E` value.

```charmi
// before: an adapter, and a copy of it in every module
pub fn oom(r: mem.AllocError!void) Abort!void {
    match r {
        Ok(_) => Ok(),
        Err(_) => Err(Abort.Internal),
    }
}
    oom(ck.reported_once().push(key))?
    oom(one.push(st))?
// after: `Abort` marks the variant once
pub const Abort = enum { TooManyErrors, CompileError, StackExhausted, @from(mem.AllocError) Internal }
    ck.reported_once().push(key)?
    one.push(st)?

// before
    fn put(self: &mut Self, b: []u8) ParseError!void {
        match self.bytes.extend_from_slice(b) {
            Ok(_) => Ok(),
            Err(_) => Err(ParseError.OutOfMemory),
        }
    }
// after (`@from(mem.AllocError) OutOfMemory` in ParseError)
    fn put(self: &mut Self, b: []u8) ParseError!void {
        self.bytes.extend_from_slice(b)?
    }

// a variant as the conversion function, where no marker applies
    let v = decode(b).map_err(CE.Proto)?
```

*Why:* the conversion is one fact about the error type ("an `IoError` is a `ConnError.Io`"), so it is written once,
on the type, and every call site reads like its success path.  The lift is visible in the signature's enum; hover
on a `?` names it ("lifts `IoError` into `ConnError.Io`").  A hand-back error `(AllocError, T)!R` is never a `@from`
source; `?` on it drops a free `T` and propagates the `AllocError`, but with a linear `T` it is L0004 (it would drop
`T`): handle that with `match`, `if r is Err((e, back))` or `or_dispose()`.  A value that stores the result instead of
returning it (`let r = oom(xs.push(x))`, cleanup after) keeps one shared adapter.

<a id="E3"></a>

### E3. Propagate with `?`

*Look for:* `Err(e) => return Err(e)`; `if r.is_err() { return r }` followed by a second
`match` on `r`.

*Write:* `let v = f()?`.  `try f()` is the same operator; std and the examples use the postfix form.  A body of type
`E!void` that ends in a statement (including a final `x?`) returns `Ok()` by itself: a trailing `Ok()` is the
`needless-ok` lint, and `Ok({})` is `Ok()` (`ok-unit`).

*Why:* `?` is checked like a `return` (a live linear value there is L0001), so it is not less safe than the `match`,
and it keeps the happy path in one column.

<a id="E4"></a>

### E4. Absence that is a bug: mark `Internal` with `@from(None)`, then `?`

*Look for:* `?? return Err(Abort.Internal)` after a `.get(..)`, `*(c.func(fid) ??
return Err(Abort.Internal))`: id lookups that cannot fail unless the program has a bug, each with its own
fallback; arena accessors returning `E!&T` that exist only to hold that fallback.

*Write:* mark the error enum's internal-error variant `@from(None)` once, and write `?` on the `?T` lookup:

```charmi
// before
let f = *(c.func(fid) ?? return Err(Abort.Internal))

// before: an accessor written only to hold the fallback
pub fn node(self: &Self, id: NodeId) Abort!&Node {
    match self.nodes.get(id as usize) {
        Some(n) => Ok(n),
        None => Err(.Internal),
    }
}

// after
const Abort = enum { @from(AllocError, None) Internal, StackExhausted }

const Ast = linear struct {
    nodes: TypedArena(Node, NodeId),   // D5: the arena's `get(id)` is the accessor
}

let f = *c.functions.get(fid)?
match (ast.nodes.get(id)?).kind {
    .Lit(v) => Ok(v),
    .Add(a, b) => Ok(eval(ast, a)? +% eval(ast, b)?),
    .Neg(a) => Ok(0 -% eval(ast, a)?),
}
```

Keep the plain `?T` accessor (`get`): callers whose absence is a normal outcome (a name not in scope) use `??` or
`match` on it, callers for whom absence is a bug use `?`.

*Why:* the decision "missing id means internal error" is made in one place, the error type's declaration; call
sites read as the data access they are.

<a id="E5"></a>

### E5. `defer var x = ..` where `x` is made; `errdefer var` only when success must not release

*Look for:* the same `x.deinit()` written before several `return`s or `continue`s; cleanup cascades where each early
return repeats the previous one's
releases plus one; an `errdefer x.deinit()` paired with a tail `x.deinit()`; a function split into an owner and a
worker only so that the worker can return early.

*Write:* `defer var x = T.init(a)` (`defer let` for a value never mutated; the release is `x`'s `@release` method, else
`deinit`), or `defer x.deinit()` on the line after `x` is made when the binding needs another form.  Nothing releases a
linear value for you: an unreleased one is L0001, so the release is written once, here.  It runs at every exit below
it (the end, `return`,
`break`, `continue`, `?`) where `x` is still live, and is skipped where `x` was handed on (`Ok(x)`, moved into a
struct, consumed by `x.close()?`), so it is also right for a value the function returns.  In a loop body it runs
at each iteration's end.  A `defer` of a call whose `E!void` result would be lost is rejected (L0206), so where a
`close()` error matters,
close explicitly on the success path (`f.close()?` disarms the defer).  A value handed on in one branch only needs its
release in the
other branch (`else { x.deinit() }`): the checker reports the join (L0002), it adds no run-time flag.  Keep `errdefer`
for cleanup that must not run on success (a rollback):

```charmi
// before: `shown` is released on every exit
        if no_arg_call(text, toks, lo +% 3, hi) {
            name.extend_from_slice(tok(text, toks, lo +% 1))?
            shown.deinit()
            return Ok(true)
        }
    } else if hi >= lo +% 3 and ... {
        name.extend_from_slice(tok(text, toks, lo))?
        shown.deinit()
        return Ok(true)
    }
    why.extend_from_slice("`errno` expands to `")?
    ...
    shown.deinit()
    Ok(false)

// after: one release, written where the value is made
fn first_dup(alloc: Allocator, xs: []u32) AllocError!?u32 {
    defer var seen = Set(u32).init(alloc)
    for x in xs {
        if not seen.insert(x)? { return Ok(Some(x)) }
    }
    Ok(None)
}

// a value the function returns: freed on the error paths, handed over by `Ok(out)`
fn with_last(xs: &List(u32), x: u32) AllocError!List(u32) {
    errdefer var out = List(u32).init(xs.alloc)
    out.extend_from_slice(xs.as_slice())?
    out.push(x)?
    Ok(out)
}
```

*Why:* each release written once, next to the acquisition, is a release that cannot be forgotten on a path added
later; the checker proves the rest (L0001, L0002: a `defer` whose values are consumed on some paths to an exit and
not on others is an error, not a silent double release).

<a id="E6"></a>

### E6. Never drop an error silently

*Look for:* `let _ = xs.push(..)` / `let _ = s.extend_from_slice(..)`, for instance before running a command built
from a
possibly truncated argument.

*Write:* `?` it, or handle it.  `_ = e` only where losing the error is correct, with a comment saying why (a
best-effort log line).

*Why:* a dropped `AllocError` turns into wrong output later, far from the cause; the language has no panics so
that every failure is visible at its source.

<a id="E7"></a>

### E7. `?T` for "not there", `E!T` for "went wrong"

*Look for:* a `?T` result whose `None` the caller must explain to the user (it cannot: the reason is gone); an
`E!T` with a single variant meaning "not found".

*Write:* lookups and parsers of optional things return `?T` (`List.get`, `Map.get`, `str.parse_int`); operations
that can fail for reasons return `E!T`.  `??` works only on `?T` (T0901 on `E!T`), which keeps the two apart.
`?` on a `?T` in an `E!T` function is the one bridge, and only through a variant marked `@from(None)` (E4): use it
where absence is a bug, never to give `None` a meaning the caller should see (`?? return Err(.NotFound)` names it).

*Why:* the type tells the caller whether there is anything to report.

---

## 2. Options and `match`

<a id="O1"></a>

### O1. `opt ?? default` instead of a two-arm `match`

*Look for:* `Some(v) => v, None => <value>`.

```charmi
// before
let k = match nkids.last() {
    Some(c) => *c,
    None => 0,
}

// after
let k = *(nkids.last() ?? &0)
```

For an owned `?T` it is just `opt ?? 0`; with `?&T`, borrow the default (`?? &0`) or match.  When absence is an
error, `opt.ok_or(.NotFound)?` turns the option into the function's `E!T`; `r.ok() ?? d` drops a free
error.

*Why:* one line, and `??` evaluates its right side only when needed (so the default may be a call or a
diverging expression).

<a id="O2"></a>

### O2. `?? return`, `?? break`, `?? continue` when absence ends the path

*Look for:* `Some(x) => x, None => return ..` / `break` / `continue`.

```charmi
// before
let r = match m {
    Some(x) => x,
    None => return add(out, "null"),
}

// after
let r = m ?? return add(out, "null")
```

`?? return <expr>` may return any expression of the function's result type, including another call's
`E!T` (`?? return self.add(s)`).

For any other pattern (a variant, a `Result`, a tuple of options) use `let PAT = e else { <leave> }`:
`?? return` stays the spelling for a plain option, `let .. else` replaces the `match` whose other arm leaves.

```charmi
// before
let b = match x.kind {
    HExprKind.Binary(b) => b,
    _ => return Ok(None),
}

// after
let HExprKind.Binary(b) = x.kind else { return Ok(None) }

// before
let start = match login_in(pid, buf)? {
    LoginIn.Start(s) => s,
    _ => return Err(ConnError.Proto(ProtoError.OutOfRange)),
}

// after
let LoginIn.Start(start) = login_in(pid, buf)? else { return Err(ConnError.Proto(ProtoError.OutOfRange)) }
```

On a result, `let v = r else |e| { .. }` binds the error for the block (handle it, wrap it, log it, then leave);
the `manual-let-else` lint writes this form.  The `else` block must leave (`return`, `break`, `continue`; T0205).
On a linear enum whose other variant carries a
linear payload, name it and consume it: `let .Ok(c) = r else |other| { other.close()  return }` (L0005 otherwise);
`other` is narrowed to the non-matching variants (a `match` on it needs no arm for the matched one), so a consuming
method (`close`, `deinit`) is optional.

*Why:* the main path stays unindented; the exit is visible at the end of the line.

<a id="O3"></a>

### O3. Flatten nested matches: patterns nest

*Look for:* a `match` inside a `Some(..)` arm with `None => {}` on both levels.

*Write:* one `match` with a nested pattern, or a tuple scrutinee with or-patterns.  Struct patterns may omit fields.

```charmi
// before
match l {
    Some(x) => match x.span {
        Some(s) => oom(secondary.push(Label { span: s, message: loan_label }))?,
        None => {},
    },
    None => {},
}

// after
match l {
    Some(Loan { span: Some(s) }) => secondary.push(Label { span: s, message: loan_label })?,
    _ => {},
}

// two options at once
match (a, b) {
    (Some(x), Some(y)) => x +% y,
    (Some(x), None) | (None, Some(x)) => x,
    (None, None) => 0,
}
```

*Why:* the shape of the data is stated once, and exhaustiveness is still checked.

<a id="O4"></a>

### O4. Match the enum you have; no shadow tag enums, no tag casts

*Look for:* an enum that mirrors another enum's variants without payloads, filled by a `match`, then compared with
`(a as u32) == (b as u32)`: an `HKind` of 21 variants copied from `HExprKind`, a `hkind_of` function filling it, a
helper `hk(ck, bc, h, HKind.Block)` comparing the tags.  Also
`if c.kind == C_INT {..} if c.kind == C_PTR or ..` chains over integer tags (D1).

*Write:* `match` on the real enum where the decision is made; if the same test is needed in many places, give the
enum a predicate method once.  For a payload-free enum a one-off test is `a == b`: `if o == Op.Add {..}`,
`k == .Int`; an enum with payloads is tested with `is` (below).

```charmi
// before (with a shadow `HKind` and `hkind_of`)
fn hk(ck: &mut Checker, bc: &mut BodyChecker, h: HId, k: HKind) bool {
    (untaken.hkind_of(ck, bc, h) as u32) == (k as u32)
}
if hk(ck, bc, cur, HKind.Block) { .. }

// after (with E4's accessor, `fn expr(&self, h) Abort!&HExpr`)
match ck.hir.expr(cur)?.kind {
    .Block(b) => { .. },
    _ => {},
}
```

*Why:* the shadow enum must be kept in sync by hand, and the cast comparison is not checked for exhaustiveness.

Comparing two payload-free enum values is `a == b`, never `(a as u32) == (b as u32)`:

```charmi
// before                                       // after
(untaken.hkind_of(ck, bc, h) as u32) == (k as u32)   untaken.hkind_of(ck, bc, h) == k
```

A yes/no test is an `is` test, not a `match` that returns `true` / `false`:

```charmi
// before
fn is_int_t(t: &Ty) bool {
    match t {
        Ty.Int(_) => true,
        _ => false,
    }
}
// after
fn is_int_t(t: &Ty) bool { t is Ty.Int(_) }
```

<a id="O5"></a>

### O5. An empty arm is fine when the other arm does work; make it the last arm

*Look for:* `None => {}`.  Many are O2 (`?? continue` at the top
of a loop body, `?? return` at a function's end) or O3 (nesting).  What remains is today's form:

```charmi
match &mut self.dec {
    Some(d) => d.update_in_place(got)?,
    None => {},
}
```

The empty-armed `match` is an `if` with an `is` test; a chain flattens the nesting (O3):

```charmi
// before
match &mut self.dec {
    Some(d) => d.update_in_place(got)?,
    None => {},
}
// after
if &mut self.dec is Some(d) { d.update_in_place(got)? }

// nested matches with an empty arm each, flattened with `and`
if l is Some(x) and x.span is Some(s) { secondary.push(Label { span: s, message: loan_label })? }
```

A binding from an `is` test is in scope in the rest of the `and` chain, so a guard on it needs no second `if`:
`if find(xs, b) is Some(i) and i != at { .. }`; the same works in `while`.

Do not emulate a binding test with `if x.is_some() { let d = x ?? .. }` (two tests of one fact) or a helper per call
site.
The `single-arm-match` lint rewrites a `match` with one real arm and an empty `_` arm to `if .. is`.
Keep `match` when both arms do work or when a variant must be handled explicitly (a linear payload, L0005).

---

## 3. Ownership, linear values and memory

<a id="L1"></a>

### L1. Linear when it owns something; free when it is data

*Look for:* a `linear struct` whose `deinit` only destructures plain fields (a linear type with nothing to release);
a free struct holding a raw handle (`fd: i32`) that must be closed.

*Write:* make a type linear when dropping it would leak or lose something: heap memory (`List`, `Box`), an OS
handle, a lock guard, an unanswered request (`linear struct { id: u32 }`, spec 4.5).  Plain data (ids, spans,
numbers, views) stays free.  A linear type that std containers may destroy declares `pub const DISPOSABLE = true`
with `deinit(self: Self) void` (spec 4.8).  A struct whose linear fields all release without a decision (std
containers, `String`, other such structs) needs no `deinit` at all: the compiler derives one that releases them in
reverse declaration order (spec 4.9).  Write the `deinit` by hand only where releasing decides something; the language
server generates it ("Generate `deinit`"): one `let T { a, b: _, c } = self` (free and `&` fields bound to `_`), then
the linear fields released in reverse declaration order, so a field added later fails to compile until it is released.

*Why:* linearity is a promise to the reader that the value must be handed on or released; on plain data it is
pure ceremony at every use.

<a id="L2"></a>

### L2. Borrow by default; take by value to consume or store

*Look for:* `self: Self` / by-value parameters on functions that only read; copies of large records out of an arena
just to read two fields (`let f = *(c.func(fid) ?? ..)` copies a whole `CFunction`).

*Write:* `&T` to read, `&mut T` to modify, `T` only to consume (release, store, return inside something).
Receivers follow the same rule (A4).  Copy out of an arena only when you must mutate the arena while still using
the value.

*Why:* the signature then documents ownership, and the borrow checker can see that the callee keeps nothing.

*Copying out is fine* when the record is free (no linear fields) and small, about two machine words (16 bytes:
an id pair, a span, a `Coord` triple), and you use most of it: `let n = *(nodes.get(i) ?? return None)` then
reads registers instead of chasing a pointer.  Borrow (`let n = nodes.get(i)?`) when the record is larger, when you
read one or two fields of it, or when it is linear (a copy is not allowed).

<a id="L3"></a>

### L3. A pass over caller-owned data borrows it in a view; no `mem.replace` in-and-out

*Look for:* `mem.replace` swapping arenas into a context struct and back: a pass that moves the diagnostics, the
tree and the type table into a `Checker` and, after the pass, moves each back out with a `mem.replace`.

*Write:* the context struct holds `&mut` references to what it works on.  It is a view (spec 4.4): it lives in the
function that made it, which is all a pass needs.

```charmi
/// The checker borrows the driver's arenas for one pass: a view.
const Checker = struct {
    ds: &mut Diags,
    ts: &mut Types,
    depth: u32,

    fn check(self: &mut Self, x: u32) AllocError!void {
        self.ts.n +%= 1
        if x > 2 { self.ds.report(x)? }
    }
}

fn check_program(ds: &mut Diags, ts: &mut Types, xs: []u32) AllocError!void {
    var ck = Checker { ds, ts, depth: 0 }
    for x in xs { ck.check(x)? }
}
```

*Why:* nothing has to be put back on every exit, so there is no exit on which it is forgotten, and no placeholder
values (`Ast.init(alloc)`) are allocated just to fill the hole.

<a id="L4"></a>

### L4. Borrow two fields, not `self` twice

*Look for:* element-by-element copy loops between two fields of one struct; values copied to a temporary only to
end a borrow of `self`.

*Write:* disjoint fields can be borrowed at the same time when you name the fields.  Only a *method call* on `self`
borrows all of it; then find first with a `&self` helper, mutate after.

```charmi
// before
let m = mark as usize
var k = m
while k < self.scratch.len() {
    let id = *(self.scratch.get(k) ?? return Err(Abort.Internal))
    match self.ids.push(id) {
        Ok(_) => {},
        Err(_) => return Err(Abort.Internal),
    }
    k = k + 1
}

// after
let tail = self.scratch.as_slice().slice(mark, self.scratch.len()) ?? return Err(.Internal)
self.ids.extend_from_slice(tail)?
self.scratch.truncate(mark)

// before: a get, then a get_mut of the same index, inside an index loop
// after: find with &self, then mutate
fn find_time(self: &Self, name: u32) ?usize {
    for (i, s) in self.times.as_slice().enumerate() {
        if mem.eql(u8, self.text(s.name), self.text(name)) { return Some(i) }
    }
    None
}

fn add_time(self: &mut Self, name: u32, secs: f64) Abort!void {
    let i = self.find_time(name) ?? return self.times.push(Slot { name, secs, n: 0 })
    let s = self.times.get_mut(i) ?? return Err(.Internal)
    s.secs += secs
}
```

*Sub-struct pattern (disjoint-field receivers `self: &mut Self.{a, b}` were measured and rejected):* when a
method must hold a borrow of one field (`for p in self.players.as_slice()`) while calling a `&mut self` helper that
touches others, move the fields the helper uses into their own struct and call it through that field.  A method call
on `self.outbox` borrows only `outbox`:

```charmi
// before: a target list just to end the borrow of self.players
var targets = List(ConnId).init(self.alloc)
for p in self.players.as_slice() { if sees(p) { let _ = targets.push(p.id) } }
for t in targets.as_slice() { self.copy_to(t, bytes) }
targets.deinit()

// after: out, stats and alloc live in `Outbox`; push / emit / copy_to are its methods
for p in self.players.as_slice() {
    if sees(p) { self.outbox.copy_to(p.id, bytes) }
}
```

From another module, name the fields (`ck.ds.add(ck.ts.name(t))`): declare the ones other modules write `pub mut`
(A7) instead of adding `&mut` accessor methods, which borrow everything.

<a id="L5"></a>

### L5. Long-lived structs hold ids; views are short-lived

*Look for:* a struct that is stored (in a `List`, a long-lived context) and holds a `[]u8`, a `&T` or a `dyn`; or,
the other way, an id-and-pool indirection for a value used for three lines.

*Write:* data that outlives a function call lives in arenas (`List(T)`) and refers to other data by `u32` ids or
`Text { start, len }` handles.  Views (a struct holding a
reference or slice) are for short-lived helpers: a formatter (`TyName`, S1), an iterator, a parser over a buffer
(`Reader.of(buf.as_slice())`), `Str`.

*Why:* ids survive pushes to their arena and cost four bytes; a view cannot be returned unless it borrows from
one parameter (B0102).  A struct that a `&mut` method receives may hold slices: the compiler summarises each body, so
an argument the method only reads is borrowed for the call only, and through a `dyn` the interface's
`@noescape` promises do the same (`io.Writer.write`, `io.Reader.read`).  Use a view when the data
lives no longer than the struct; ids when it outlives the call that made it.

<a id="L6"></a>

### L6. Allocate with the allocator you were given; never `heap.page()` for scratch

*Look for:* `List(..).init(heap.page())` in library or application code; a `heap.Arena` holding data that is freed
piecemeal.

*Write:* take the allocator from what you already have: a parameter, the context (`ck.alloc`), or the container you
are extending (std containers keep it in a read-only `pub alloc` field; `xs.init_like()` is an empty container of
`xs`'s type on it).  `main` gets it from `env.allocator()` (the platform's malloc, or the checking Gpa under
`--leak-check`).  Use an `Arena` only for a batch of allocations freed together (a per-request or per-function
scratch arena that is `reset`), never as the allocator of a whole long run: an arena keeps every regrown list and
scratch buffer until it is reset, where the process allocator reuses them.

```charmi
// before (out: &mut List(u8))
var name = List(u8).init(out.alloc)
// after
var name = out.init_like()
```

```charmi
/// Copies of `xs` ending in `x`, in a list over the same allocator.
fn with_last(xs: &List(u32), x: u32) AllocError!List(u32) {
    errdefer var out = xs.init_like()
    out.extend_from_slice(xs.as_slice())?
    out.push(x)?
    Ok(out)
}
```

*Why:* `heap.page()` hands out whole pages from the OS per block, bypasses `--leak-check` and makes the function
impossible to run under a test's allocator.

The `heap-page` lint (restriction) reports `heap.page()` outside `main`.

<a id="L7"></a>

### L7. Tokens and typestates: `@sealed linear` types with consuming transitions

*Look for:* a protocol step remembered in a `state: u8` / `phase` field and checked at run time ("not logged in");
a "proof" value (a ticket, a written-epoch receipt, a lock guard) that any module could build with a struct literal.

*Write:* one type per state, `@sealed` so that only its module (or `@sealed(package)`, its package) constructs it,
linear so that it cannot be dropped, with methods that consume `self` and return the next state.  Fields stay `pub`
for reading and a sealed enum stays matchable; nothing is added at run time.

```charmi
pub const Ticket = @sealed linear struct {
    pub id: u32,
    /// Ends the ticket; it cannot be redeemed twice.
    pub fn redeem(self: Self) u32 { let Ticket { id } = self  id }
}
pub fn issue(id: u32) Ticket { Ticket { id } }     // only this module can write the literal (N0102 elsewhere)
```

A dropped value is `L0001`, whose help names the consuming methods (`t.redeem()`); see by-example 18.

*Not when:* the state changes at run time from data (a connection's phase read off the wire) and every state
shares the same operations: an enum field is simpler.

*Why:* the compiler checks the protocol order at every call site, and the token proves a step happened.

---

## 4. Data modelling

<a id="D1"></a>

### D1. A closed set of kinds is an enum with payloads

*Look for:* an integer `kind`/`tag`/`op`/`mode` field with `const X_FOO: u8 = n` constants, fields used only by some
kinds, `if c.kind == A {..} if c.kind == B or ..`
chains, comments listing the codes (`// 0 lt, 1 le, 2 eq, 3 ne`; `leak_check: u8` "0 off, 1 on, 2 all").

```charmi
// before
pub const C_INT: u8 = 0
pub const C_PTR: u8 = 1
...
pub const C_MEM: u8 = 7
pub const CType = struct {
    pub kind: u8,
    pub bits: u32,
    pub count: u32,     // only C_ARRAY / C_HFA
    pub ekind: u8,      // only C_ARRAY / C_HFA
    pub ebits: u32,
}
pub fn ct_size(c: CType) i128 {
    if c.kind == C_INT { return int_alloc_bytes(c.bits as i128) }
    if c.kind == C_PTR or c.kind == C_DOUBLE or c.kind == C_V2FLOAT { return 8 }
    if c.kind == C_FLOAT { return 4 }
    if c.kind == C_ARRAY or c.kind == C_HFA {
        return (c.count as i128) *% scalar_size(elem_of(c))
    }
    0
}

// after
/// A C scalar.
const Scalar = enum { Int(u32), Ptr, Float, Double }
/// An LLVM type in a C signature.
const CType = enum {
    Scalar(Scalar),
    V2Float,
    Array(Scalar, u32),
    Hfa(Scalar, u32),
    Mem,

    /// Allocation size in bytes.
    pub fn size(self: &Self) u64 {
        match *self {
            .Scalar(s) => scalar_size(s),
            .V2Float => 8,
            .Array(s, n) | .Hfa(s, n) => (n as u64) *% scalar_size(s),
            .Mem => 0,
        }
    }
}
```

*Why:* each kind carries exactly its data (no `count` on an `Int`), a new kind is a compile error at every `match`
that forgot it (T0202), and the codes no longer need comments.

A kind read from text is one `match` on the bytes into the enum (`"add" => Op.Add, .., _ => return None`), not a table
of names searched with `mem.eql`.

*Wire codes:* see D2 for kinds that are also wire numbers.

<a id="D2"></a>

### D2. Wire codes: still an enum, plus one pair of conversion functions

*Look for:* `u8` / `u32` constants used as a protocol's or file format's codes, compared all over the code
(`W_VARINT: u32 = 1` .. `W_SLOT`; NBT `TAG_*`).

*Write:* an enum with explicit discriminants (`enum(u8)` sets the tag type); `op as u8` is the wire byte and
`Op.try_from(b)` (an `?Op`) is the inverse; the rest of the program sees only the enum.

```charmi
// before: the numbers live in two hand-written conversion matches
const Op = enum(u8) { Add, Sub, Neg }
fn op_from(b: u8) ?Op {
    match b { 1 => Some(.Add), 2 => Some(.Sub), 7 => Some(.Neg), _ => None }
}
fn to_byte(o: Op) u8 { match o { .Add => 1, .Sub => 2, .Neg => 7 } }

// after: the numbers are on the variants, both directions are built in
const Op = enum(u8) { Add = 1, Sub = 2, Neg = 7 }
let b = Op.Neg as u8                          // 7
if Op.try_from(b) is Some(op) { .. }          // None for a byte no variant has
```

<a id="D3"></a>

### D3. Build records with a struct literal, not a positional constructor function

*Look for:* `pub fn proto(k: ProtoKind, elem: TypeId, ret: TypeId, base: TypeId) Proto { Proto { kind: k, .. } }`,
`mk_arm(p, b, sp)`, `member(name, ty, span)`, `ctype(kind, bits)`: one per type, each only filling the fields in order.

*Write:* `Proto { kind, elem, ret, base }` at the call site (field shorthand when the local has the field's name).
Keep a named constructor only when it computes something or enforces an invariant (`Str.from_utf8`,
`List.init_capacity`), or to give a common value a name (`Point.origin()`).

*Why:* `proto(a, b, c, d)` with four `TypeId`s can be called with two swapped, silently; the literal names every
field.

<a id="D4"></a>

### D4. `?Id` for an absent id, never a sentinel

*Look for:* `const NONE: u32 = 4294967295` sentinels with `== NONE` / `!= NONE` tests, and a doc comment saying
"(`NONE`: none)" on an `origin: u32` field.

*Write:* give the id type a niche (D5) and store `origin: ?LoanId`.  The niche makes `?LoanId` exactly as big as
the sentinel was, so even a large, packed table has no reason to keep one.  The compiler then forces every
reader to handle the absent case.

```charmi
// before
const NONE: u32 = 4294967295
const Loan = struct { id: u32, origin: u32 }   // `NONE`: no origin
fn owned_by(l: &Loan, t: u32) bool { l.origin != NONE and l.origin == t }

// after
const LoanId = distinct(.niche = u32.MAX) u32
const Loan = struct { id: LoanId, origin: ?LoanId }   // 8 bytes, as before
fn owned_by(l: &Loan, t: LoanId) bool { l.origin == Some(t) }
```

*Why:* a forgotten `!= NONE` test is a silent wrong answer (an index of 4294967295 falls through to some
fallback); a forgotten `None` arm is a compile error.

*Not only ids.*  The same holds for any "no value" marker in a number (a position, a slot, an offset): a plain
`?i32` costs a tag and padding (8 bytes), so in a large table give the number a niche the data never uses and keep
`?` free of cost:

```charmi
const Coord = distinct(.niche = i32.MIN) i32   // i32.MIN is never a coordinate
const Patch = struct { x: Coord, top: ?Coord }   // 8 bytes, as with a sentinel
let top: ?Coord = Coord.try_from(-3)             // `None` only for i32.MIN itself
```

Outside large tables a plain `?i32` is fine: the word is cheaper than a sentinel test someone forgets.

<a id="D5"></a>

### D5. Ids name things in arenas; one id type per arena

*Look for:* references or slices stored in long-lived records (L5); one id type used for two arenas.

*Write:* one distinct id type per arena with a niche, and the arena as `std.collections.TypedArena(T, Id)`: `push`
mints the id, `get(id)` needs no `as usize`, and passing a `TypeId` where a `FnId` is expected is a type error.

```charmi
// before
pub const FnId = u32
pub fn func(self: &Self, f: FnId) ?&Function { self.functions.get(f as usize) }
let id = u32.try_from(self.functions.len()) ?? return Err(Abort.Internal)
self.functions.push(f)?

// after
pub const FnId = distinct(.niche = u32.MAX) u32
functions: TypedArena(Function, FnId),
let id = self.functions.push(f)?          // the accessor is gone: `c.functions.get(fid)?`
```

Keep ids comparison-only (a niche type has no arithmetic, T1102); when an id must be computed, compute on
`id.raw()` and come back with `FnId.try_from(x)`.

<a id="D6"></a>

### D6. Carry bounds in `Range` types instead of re-checking

*Look for:* the same bound re-tested in several functions, `?? 0` fallbacks after an index computed elsewhere,
`if n < 36 { out[n] = .. }` guards that are always true.

*Write:* a `Range(T, lo, hi)` parameter, field or result type (`xs.Index` for an array), so the proof travels with
the value (spec 3, `Range(T, lo, hi)`; `fn at(xs: [8]u32, i: xs.Index) u32 { xs[i] }`).

*Why:* range analysis is intraprocedural; a `Range` is how a fact crosses a call or lives in a struct.

<a id="D7"></a>

### D7. Methods on small types; free functions over a shared state are fine

*Look for:* `fn ct_size(c: CType)`, `fn scalar_size(c: CType)`, `fn elem_of(c: CType)` beside the type: free
functions whose first parameter is the type, in the type's own module.

*Write:* methods (`c.size()`), so they are found by completion and read as properties.  A large state that several
modules work on (a compiler's `Checker`) is the exception: methods must be declared in the type's body, so the code that
spans modules is free functions taking `st: &mut State`, and that is idiomatic.

<a id="D8"></a>

### D8. Pass the narrowest state

*Look for:* functions that take the whole context and use one field of it; parameters a function never reads
(`ck: &mut Checker, bc: &mut BodyChecker` where only `ck.ts` is used).

*Write:* take what is used: `ts: &Types`, `ds: &mut Diagnostics`.  A function that needs only reading takes `&`.

*Why:* the signature then says what a function can touch, and narrower borrows conflict less (`&mut Checker` for a
type query blocks every other use of the checker during the call).

---

## 5. Iteration and collections

<a id="I1"></a>

### I1. Iterate the collection, not its indexes

*Look for:* `var i = 0  while i < xs.len() { let x = xs.get(i) ?? ..  ..  i += 1 }` (the `.get(i) ?? ..` inside is a
fallback that is never taken).

*Write:* `for x in xs.iter()` (`&T`), `for x in xs.iter_mut()` (`&mut T`), `for (i, x) in xs.enumerate()`
when the index is needed, `for i in 0..xs.len()` when only the index is needed, `for x in slice` for free elements.
When two neighbours are needed, take the slice once:
`let s = xs.as_slice()` then `for i in 1..s.len { .. s[i] .. s[i - 1] .. }` (both indexes are proven).

*Why:* the loop cannot run off the end, there is no fallback to invent, and the index variable cannot be
mis-incremented.

When the index itself is the point (two lists in step, a neighbour), index the list: `while i < xs.len() { ..
xs[i] .. }` is proven, with no `.get(i) ?? ..`; a guard on two lists at once (`i < a.len() and i < b.len()`) proves
only the first (P0001 on the second): loop over one and test the other (`for i in 0..a.len() { if i < b.len() { .. }
}`).  `Deque.len()`, `Str.len()` / `Str.as_bytes()`,
and `String.len()` / `String.as_bytes()` carry the same length facts.

<a id="I2"></a>

### I2. `for i in a..b` for counted loops

*Look for:* `var i: u32 = 0` + `while i < n` + `i += 1` / `i = i +% 1` at the end (a zero-initialised integer
`var` stepped at the end of the body).

```charmi
// before
let n = block_stmt_count(ck, bc, cur)
var i: u32 = 0
while i < n {
    let st = block_stmt_at(ck, bc, cur, i)
    if stmt_always_diverges(ck, bc, st)? { return Ok(true) }
    i += 1
}

// after
for i in 0..block_stmt_count(ck, bc, cur) {
    if stmt_always_diverges(ck, bc, block_stmt_at(ck, bc, cur, i))? { return Ok(true) }
}
```

`i` has the type of the bounds (`u32` here); with two literal bounds it is a `usize` when the body indexes with it
and an `i32` otherwise (spec 5.3), and a typed bound (`0u8..N`) picks another type.  A `continue` in a `while` counter loop that skips the increment is a classic infinite loop; `for` has no
such failure.

<a id="I3"></a>

### I3. Worklists and draining: `loop` with `?? break`

*Look for:* `while work.len() > 0 { let cur = work.pop() ?? break ..`, `while true`.

*Write:* `loop { let cur = work.pop() ?? break  .. }`.  Any type with `next(&mut self) ?T` works in `for x in it`.
A linear container of linear elements is emptied with `for t in xs.drain() {..}` and `free_empty()` (`List.drain`).

<a id="I4"></a>

### I4. Use the bulk operation std already has

*Look for:* element loops that copy (`extend_from_slice`), search (`mem.index_of`, `Str.find`), compare
(`mem.eql`), cut (`truncate`), or sort; a `List` scanned
linearly as a set or map.

*Write:* `xs.extend_from_slice(s)?`, `xs.push_n(n, v)?` / `xs.resize(n, v)?` (not `extend_from_slice(&[v] ** N)`),
`xs.find(fn |id| (p: &P) bool { p.id == id })` / `xs.position(..)`, `xs.truncate(n)`, `xs.last()`,
`xs.sort()?` (stable) / `sort_unstable()`,
`Set(T)` for membership and deduplication, `Map(K, V)` (`get`, `entry(k, d)`) for lookup.  Output order must not
depend on hashing (`Map` iteration order is unspecified): sort, or use an insertion-ordered container.

<a id="I5"></a>

### I5. Sorting: by a key, or by a comparison with its context

*Look for:* a hand-written sort with a context parameter (`sort_ctx`, copies of `sort_texts`, a `less_bytes`),
or a record type made only so that `sort()` finds a `less`.

*Write:* `sort_by_key` when the order is a key's order (integers, `bool`, `[]u8` bytewise, tuples part by part, or an
`Ordered` type), `sort_with_ctx` when the comparison reads other state (a table the elements index into), and
`sort_with` for a plain comparison.  The closures' parameter types are inferred:

```charmi
recs.sort_by_key(fn (r) { r.id })?                // stable
names.sort_by_key(fn (n) { (n.len, *n) })?        // by length, then bytes
ids.sort_with_ctx(&scores, fn (s, a, b) { s.of(*a) > s.of(*b) })?        // highest score first
ids.sort_unstable_with_ctx(&scores, fn (s, a, b) { s.of(*a) > s.of(*b) })  // no allocation
```

Before (an insertion sort written out because the comparison needs `ds`):

```charmi
var i: usize = 1
while i < xs.len() {
    var j = i
    while j > 0 {
        let a = *(xs.get(j -% 1) ?? break)
        let b = *(xs.get(j) ?? break)
        if not less_bytes(ds.get_text(b), ds.get_text(a)) { break }
        let _ = xs.swap(j -% 1, j)
        j = j -% 1
    }
    i = i +% 1
}
```

After: `xs.sort_unstable_with_ctx(ds, fn (d, a, b) { mem.compare(u8, d.get_text(*a), d.get_text(*b)) == .Less })`.

A closure passed to `sort_with` or `sort_by_key` may capture (`xs.sort_with(fn |by| (a, b) { a.size > by })?`); when the
comparison reads a table of other state, `sort_with_ctx` with a context type and an infallible accessor (`scores.of(i)`)
keeps the closure one comparison.

<a id="I6"></a>

### I6. Composite keys: a tuple, a small struct or an enum

*Look for:* `(a << 32) | b` written at each `Map(u64, ..)` use, or a `hash` / `eql` pair written for
a struct of integers.

*Write:* key by the parts themselves: `Map((u32, u32), V)`, `Set((Dir, u8))`, or a struct whose fields are all `pub`
keys (`const Pos = struct { pub x: i32, pub y: i32 }`; `Map(Pos, V)`), or a payload-free enum.  They hash part by
part, with no code of yours:

```charmi
var memo = Map((u32, u32), Elems).init(alloc)       // was Map(u64, ..) with `(a << 32) | b`
memo.insert((ty, field), e)?
let hit = memo.get(&(ty, field))
```

A struct key needs every field `pub` (std sees only `pub` fields; C0005 says so otherwise), or a tuple.  Floats are
not keys (key by
`x.bit_cast(u64)`); enums with payloads implement `Hashable`.

---

## 6. Strings and formatting

<a id="S1"></a>

### S1. Build text with `fmt(..)` and `format` methods, not append-by-append

*Look for:* sequences of `say(ck, "...")?` / `say_ty(ck, t)?` / `take(ck)?` (fourteen calls for one message);
`push_u64`/`put_int`/`write_num` helpers that format numbers by hand.

*Write:* `out.println("..", a, b)?` to print a line (`io.println(&mut w, ..)` for any writer), `fmt("..", a,
b).append_to(&mut s)?` into a `String`, `.append_to_bytes(&mut out)?` into a `List(u8)`, or
`.write_to(w)?` into a `dyn io.Writer`.  A width known only at run time is `{:>w$}` with a `usize` named `w` in
scope (`fmt("{:<col$}|{}", key, val)`), so columns need no padding loop.  A type
that appears in messages gets a small view with a `format` method, returned by a method of the owner:

```charmi
const Types = struct {
    names: [3][]u8,
    /// `t` as the user wrote it, for messages: `fmt("{}", ts.show(t))`.
    pub fn show(self: &Self, t: u32) TyName { TyName { ts: self, t } }
}

/// A type printed by `{}`.
const TyName = struct {
    ts: &Types,
    t: u32,
    pub fn format(self: &Self, w: dyn io.Writer) IoError!void {
        let n = self.ts.names.get(self.t as usize) ?? return w.write_all("?")
        w.write_all(*n)
    }
}

fn mismatch(msg: &mut String, ts: &Types, want: u32, got: u32) FormatError!void {
    fmt("mismatched types: expected `{}`, found `{}`", ts.show(want), ts.show(got)).append_to(msg)
}
```

*Why:* the message reads as the message; `fmt` checks the placeholders against the arguments at compile time; and
`{:x}`, `{:>8}`, `{:.3}` replace the digit loops.  `[]u8` arguments print as text.

Before (a `push_hex_width`: a digit loop and a padding loop into a `List(u8)`); after:
`fmt("{:0width$x}", v).append_to_bytes(s)?` (`{:0width$X}` for upper case).

<a id="S2"></a>

### S2. Byte and character literals, never numeric codes

*Look for:* `c == 95 or (c >= 65 and c <= 90)`, `.push(48)`, `== 58`, comments translating
codes ("kind 40, 91 or 123"), `split(44)`.

```charmi
// before
if name.len >= 2 and *(name.get(0) ?? return false) == 95 {
    let c = *(name.get(1) ?? return false)
    return c == 95 or (c >= 65 and c <= 90)
}

// after
if mem.starts_with(u8, name, "__wrap_") or name.len < 2 { return false }
let c = name[1]
name[0] == b'_' and (c == b'_' or (c >= b'A' and c <= b'Z'))
```

`b'x'` is a `u8`, `'x'` a `u32` (a Unicode scalar: `Str.split(',')`).  Note also that `name.len < 2` returning
early proves `name[0]` and `name[1]`: no `get(..) ?? return false` is needed.

<a id="S3"></a>

### S3. Use std's text functions

*Look for:* hand-written trims, prefix tests, splits, searches and character classes.
A `strip` and an `sp` helper are `std.str.trim`, byte for byte.

*Write:* `str.trim(b)` on bytes; `mem.starts_with`, `mem.ends_with`, `mem.index_of` on slices, and `==` for equality
(`s == "fn"`; not `mem.eql(u8, s, "fn")`); on
`Str` and `String` (one name each): `trim`, `split_once("=")`, `starts_with("x")`, `strip_prefix`, `find`,
`lines`, `chars`, `parse_int(10)`, `as_bytes()`; literals are `Str` arguments; `str.parse_int` / `parse_uint` on bytes;
`std.ascii.is_digit/is_alpha/is_space` on bytes.

*Why:* fewer lines to review, and the edge cases (empty input, all-whitespace) are tested once, in std.

A keyword or command table is a `match` on the bytes, not an if-chain:

```
// before                                            // after
if mem.eql(u8, s, "fn") { return .Fn }               return match s {
if mem.eql(u8, s, "let") { return .Let }                 "fn" => .Fn,
if mem.eql(u8, s, "match") { return .Match }             "let" => .Let,
.Ident                                                   "match" => .Match,
                                                         _ => .Ident,
                                                     }
```

and a single test of several spellings is `if arg is "-h" | "--help" { .. }`.  Both work on a `Str` too
(`match cmd { "GET" => .., _ => .. }`, `cmd == "SET"`); `==` and `match` work on a `String` too (`match s { "GET" => .. }`, also inside an
option or tuple: spec 2 "String patterns").

<a id="S4"></a>

### S4. Own text as `String`, borrow it as `[]u8` or `Str`

*Look for:* `List(u8)` used for human-readable text that is then formatted into; text copied to pass it to a
function that only reads it.

*Write:* `String` (linear, UTF-8) for text you build, `Str` (free view, UTF-8) or `[]u8` to pass it on, `List(u8)`
for binary data.  Functions that only read take `[]u8` / `Str`; a `Str` parameter takes a literal directly
(`lookup("key")`), so `Str.lit("key")` is only for a comptime value that is not a literal.

<a id="S5"></a>

### S5. Decode structured text into a declared type

*Look for:* a `json.Value` walked by hand (`doc.root().get("name") ?? ..`, a `match` per field kind), or a config
table parsed field by field at start-up.

*Write:* declare the shape as a struct (or enum) and decode into it; the decoder checks every field and names the
one that is wrong.  Data fixed at build time is decoded at compile time into a constant.

```charmi
const Req = struct { pub name: String, pub n: u32 }

defer let req = json.decode_text(Req, alloc, body)?   // a struct owning a `String` gets `deinit` derived
// at compile time: a typed constant, no parsing at run time
const SLOTS: []Slot = json.decode_const([]Slot, @embed_file("slots.json"))
```

`decode_text_strict` also rejects unknown fields.  *Not when:* the document's shape is not known in advance (a
generic JSON tool): walk the `json.Value`.

*Why:* the struct is the schema, written once; hand-walking repeats it at each access and forgets a field's error.

---

## 7. Generics, comptime, interfaces, `dyn`

<a id="G1"></a>

### G1. Choose the cheapest abstraction that fits

*Write,* in this order:

1. **An enum** when the set of cases is closed and known to you (D1).  A `match` is exhaustive and free.
2. **A comptime parameter** (`fn f(comptime W: io.Writer, w: &mut W)`, `fn List(comptime T: type) type`) when the
   set is open but each call site knows its type.  Monomorphized, no indirection; `std.io.BufWriter(W, N)` and the
   collections are the models.
3. **`dyn I`** when the concrete type is chosen at run time or values of different types sit in one collection
   (`dyn io.Writer` passed to `format`, so every `Format` impl is one function rather than one per writer), or to
   **decouple modules**: a lower module declares the small interface it needs (`Lookup { fn block_at(..) }`) and
   takes `dyn Lookup` (or `?dyn Lookup` when it may run without one), so it never imports the large state type
   above it and its tests pass a three-line fake.  That set is open by design; G1's "closed set" test does not
   apply.

*Look for:* `dyn` over a closed set (an enum would do); integer "mode" parameters selecting behaviour (`mode: u8`
1, 2, 3) that should be an enum or separate functions; a generic with exactly
one instantiation.

<a id="G2"></a>

### G2. Generic only when there are two users

*Look for:* `comptime T: type` on a function called with one type; generic helpers whose body is full of `comptime
if` per type.

*Write:* a plain function; generalise when the second caller appears.  A type argument is left out only when a
later argument's type gives it (spec 6.1); otherwise every call passes it, so an unneeded generic can also cost every
caller a type argument.

<a id="G3"></a>

### G3. Declare what a type satisfies

*Write:* `const S = @satisfies(I) struct {..}` for a type written to satisfy an interface (std: `Arena`,
`fs.File`, `fiber.Conn`, `Str`), so a missing or mistyped method is reported at the type, once, not at each
use.

<a id="G4"></a>

### G4. Compute tables at compile time

*Look for:* lookup tables filled at run time in an `init`, or long hand-written literal tables derivable by a rule.

```charmi
fn is_ident_byte(c: u8) bool { c == b'_' or (c >= b'a' and c <= b'z') or (c >= b'A' and c <= b'Z') }

fn build_class() [256]bool {
    var t = [false] ** 256
    for i in 0usize..256 { t[i] = is_ident_byte(i.truncate(u8)) }
    t
}
const IDENT: [256]bool = build_class()
```

A table keyed by strings (names from a data format, command words) is a `match` on the bytes; charmc compiles the
arms into a lookup, and an unknown key is one `_` arm:

```charmi
/// The inventory slot a slot name refers to.
fn slot_of(name: []u8) ?u8 {
    match name {
        "mainhand" => Some(0),
        "offhand" => Some(40),
        "head" => Some(39),
        _ => None,
    }
}
```

A table too large to write as arms, or kept as data, is decoded at compile time from JSON:
`const SLOTS: []Slot = json.decode_const([]Slot, @embed_file("slots.json"))` (a typed constant, no parse at run
time; see S5).

*Not when:* the keys come from the user at run time and the table changes: build a `Map` once at start-up.

<a id="G5"></a>

### G5. Use reflection instead of hand-written per-variant tables

*Look for:* `.Variant => "Variant",` arms (a `proto_name` with one arm per variant).

*Write:* `meta.tag_name(E, &e)`, the variant's declared name (a variant with a payload included):

```charmi
// before: one arm per variant, kept in step with the enum by hand
fn proto_name(e: ProtoError) []u8 {
    match e {
        ProtoError.Truncated => "Truncated",
        ProtoError.VarIntTooLong => "VarIntTooLong",
        ..
        ProtoError.UnknownPacket(_) => "UnknownPacket",
    }
}
// after
fn proto_name(e: ProtoError) []u8 { meta.tag_name(ProtoError, &e) }
```

---

## 8. Macros

<a id="M1"></a>

### M1. A function first; a macro only when the input is code

*Write a macro* (a comptime fn over `Tokens` / `Ast(K)`) only when a function cannot do it: the arguments must not
be evaluated (or are evaluated in a context the macro makes), the arguments are a variable list of different types
(`fmt`), or items must be generated from a declaration (examples/minecraft's packet codec generates encode/decode
because a struct cannot be built by reflection).

*Look for:* a macro that only saves typing a call; a macro whose body is the algorithm.

<a id="M2"></a>

### M2. Expand to a call; keep the work in ordinary code

*Write:* the macro checks and arranges its input and expands to a call of a normal (often comptime) function that
does the work; `std.str.fmt` expands to a tuple, one `comptime if not format.check(..) {
@compile_error(..) }` and `format.Formatted(..).init(args)`.

*Why:* the expansion stays small (it is re-checked at every call site), and the logic can be tested as a function.

<a id="M3"></a>

### M3. Report misuse in the user's terms, at the user's span

*Write:* `@compile_error_at(tok.span, "identifiers only")` pointing at the offending argument, with a message that
names what was written and what is expected (a diagnostic is part of the macro's interface).  Build the message
with `std.meta.text.fmt`, which shows types by name:

```charmi
// before (a private `cat` writing comptime memory in `unsafe`)
@compile_error(
    cat(
        cat(cat("mc.proto.codec: `", v.payload.name).0, "` is not a serverbound packet of the state of `").0,
        cat(E.name, "`").0,
    ).0,
)
// after
@compile_error(text.fmt("mc.proto.codec: `{}` is not a serverbound packet of the state of `{}`", (v.payload, E)))
```

*Look for:* a private `cat` / `concat` over `@comptime_alloc`, `.0` on a string helper, `same(A, B)` / `is(T, .K)`
helpers (write `A == B`, `T.kind_of == .K` in the `comptime if`), and `unsafe { mem.leak(..) }` after
`@compile_error` (it is `never`: nothing after it runs).

---

## 9. Modules and visibility

<a id="V1"></a>

### V1. Private by default

*Look for:* `pub` on items no other module uses.

*Write:* no modifier unless another module needs it; `pub(package)` for what a package's own modules share; `pub`
for the package's API.  Fields likewise (they are private without `pub`, N0102).

*Why:* a private function can be changed or deleted by reading one file.

<a id="V2"></a>

### V2. One module, one job; no forwarders

*Look for:* modules that only forward to others (`pending`, `stub*` files), import lists of 60-100 lines, a module
that imports itself.

*Write:* a module owns a data type and the functions over it, or one stage.  A long import list is a sign that the
module does several jobs; split it along the imports.

<a id="V3"></a>

### V3. Import the names you use

*Write:* `import std.collections.List` for a type used often, `import std.mem` for a module whose several items you
use qualified (`mem.eql`, `mem.Allocator`); `import x as y` only to resolve a clash.  Only imported names are in
scope (N0001), so the import list is the module's dependency list: keep it accurate.

---

## 10. API design

<a id="A1"></a>

### A1. Owners take their allocator at `init` and keep it

*Write* (std convention): a type that allocates takes an `Allocator` in
`init(alloc)` / `init_capacity(alloc, n)` and stores it in a read-only `pub alloc` field; no other method takes
one.  A free function that allocates takes `alloc: Allocator` as a parameter.  Nothing reaches for a global (there
is none) or for `heap.page()` (L6).

<a id="A2"></a>

### A2. `Env` stays at the top; workers get capabilities

*Write:* `main(env: &Env)` (the runtime owns the `Env` and finishes it; the `lent-env` lint rewrites `env: Env`) takes
what is needed from `env` (`env.allocator()`,
`env.stdout()`, `env.fs()`) and passes those to workers as parameters (`alloc: Allocator`, `w: dyn io.Writer`,
`fs: &Fs`).  Library code never makes a process-wide capability itself (`process-in-library`, `heap-page` lints).

*Why:* a function's parameters say what it can do (files? output? memory?), and tests can pass their own.

<a id="A3"></a>

### A3. Names follow std

| Meaning | Name |
|---|---|
| make an empty owner / release it | `init(alloc)` / `deinit(self: Self)`; `init_capacity(alloc, n)`; never `new` (style C1) |
| make from a value, may fail | `from(alloc, x)`, `from_utf8(b)`, `T.try_from(x)` |
| acquire / release an OS resource | `open` / `create` / `connect`; `close(self) E!void` (style C3, D2) |
| take ownership, hand it back on failure | `try_push`, `try_insert`, `Box.try_init` (`(E, T)!R`) |
| look up | `get(k) ?&V`, `get_mut(k) ?&mut V`, `first()`, `last()`, `find(pred) ?&T`, `position(pred) ?usize` |
| convert an option / result | `ok_or(e)`, `ok_or_else(f)`, `ok()`, `err()`, `map(f)`, `map_err(f)` |
| predicate | `is_empty()`, `is_some()`, `starts_with(p)`, `contains(&x)` |
| cheap borrowed view | `as_slice()`, `as_str()`, `as_bytes()` |
| converting, may allocate | `to_string(alloc)`, `to_hex` |
| consuming conversion | `into_list(self: Self)` |
| size | `len()`, `capacity()` |

Functions and fields are `snake_case`, types `PascalCase`, constants `SCREAMING_SNAKE`.  A trailing `_` avoids a
keyword (`mut_`, `struct_`).  docs/style.md "Naming in the standard library" is the full list; the `naming-verbs` lint
and `./x style-lint`
check it.

<a id="A4"></a>

### A4. Receivers say what happens to the value

*Write:* `self: &Self` reads, `self: &mut Self` modifies, `self: Self` consumes (`deinit`, `finish`, `into_list`,
`close`).  A method that consumes and gives a new owner returns it.

<a id="A5"></a>

### A5. Return values; append into a caller's buffer only to avoid an allocation

*Look for:* `out: &mut T` parameters that are always fresh at the call site; `Abort!bool` plus an out-parameter
message (`why: &mut List(u8)`) where an error enum would do.

*Write:* return the value (`AllocError!List(u32)`, E7).  An `append_to(&mut s)` / `write_to(w)` /
`out: &mut List(T)` parameter is right when the caller accumulates many results into one buffer.

An encoder on a hot path (a frame, a packet, a row written per request or per tick) takes `out: &mut List(u8)`
and *appends*: it never clears `out` and never reads what was there, so the caller can reuse one buffer (P2) and
concatenate several encodings.  Name it for what it writes (`encode(&self, out)`, `write_header(out, ..)`).  The
test: if every caller passes a fresh, empty buffer and frees it after one use, return the value instead.

*Not when:* the result has its own lifetime (a decoded record, a parsed tree): return it.

<a id="A6"></a>

### A6. Name your arguments: option structs and enums, not `bool`/`u8` positions

*Look for:* functions with two or more `bool` parameters (`push_hex_width(s, v, width, upper: bool, zero: bool)`) or a
`u8` mode; call sites like `f(x, true, false, 2)`.

*Write:* an enum per choice (`Case.Upper`) or a struct of named options with a constructor for the common case.
A program's own options are such a struct too: `std.cli` reads it from the command line (`cli.parse(Config, env)`,
docs/std/22-command-lines.md) instead of an `if a == "--x"` chain.

<a id="A7"></a>

### A7. Fields of linear types: `pub mut` for shared state, methods for invariants

*Look for:* one-line accessors `pub fn ds(self: &mut Self) &mut Diagnostics { &mut self.ds }`; a write through an
accessor next to a read through the field (`bc.v().dead_foreign = bc.v.dead_foreign +% 1`).

*Write:* fields of a linear struct are read-only outside the module.  When other modules may change a field
freely (a context's `ds: Diagnostics`, a counter, a scratch list), declare it `pub mut` and let them use the field;
keep a method when a change must keep an invariant (`list.push`, `ds.report(..)` rather than
`ds.errors.push(..)`), and keep the field plain `pub` (or private) then.

```charmi
// before: one accessor per field
    pub ds: Diagnostics,
    pub fn ds(self: &mut Self) &mut Diagnostics { &mut self.ds }
    if dead { bc.v().dead_foreign = bc.v.dead_foreign +% 1 }
    ck.ds().add(name)                  // with `ck.ts.name(t)` as the argument: B0002, `ds()` borrows all of `ck`

// after
    pub mut ds: Diagnostics,
    if dead { bc.v.dead_foreign +%= 1 }   // one place, read and write
    ck.ds.add(ck.ts.name(t))           // two disjoint fields
```

*Why:* an accessor borrows all of `self`, so it cannot be used next to any other field of the same value, and it is
a function per field that says nothing a `pub mut` does not.

<a id="A8"></a>

### A8. A wire protocol is a declared `pipe.Stack`; a protocol switch is `upgrade_to`

*Look for:* hand-written read-ahead buffers with `drop_front` copies, `consume_output` shuffles, a `phase` field that
decides which parser reads the buffer, and the same cipher or compression flag checked in three places.

*Write:* declare the layers once (`pipe.Stack(struct { pub cipher: pipe.Switch(C), pub framing: pipe.Framed(P, F),
pub codec: pipe.Codec(P) })`, or `pipe.Lines` / `pipe.Delimited` / `pipe.Datagrams` for text and datagram
protocols), read with `next()` / `read(E)`, write with `write_frame` / `write(P, &p)`.  When a message changes the
protocol, enable the layer (`enable_key`) or, for a new framer, build the next stack and `old.upgrade_to(New, &mut
new)?`:
the unread bytes and the unsent output move over in order.

*Why:* the stack owns the buffers, the bounds and the order of layers (checked at compile time), and the switch is
one call at a frame boundary, instead of every parser re-deriving where the stream stands.

---

## 11. Arithmetic and proofs

<a id="N1"></a>

### N1. The plain operator by default; `+%` only where wrapping is meant

*Look for:* `+%` on values that cannot wrap (`i = i +% 1` under `while i < n`); `+%` on values that *can* overflow
where a wrap would be a wrong answer (sizes and offsets from input).

*Write:* the plain `+ - *`.  Where the compiler proves the result fits, the operator costs nothing; where it cannot,
an overflow stops the program at run time with its location (exit status 101), in every build mode, so a plain
operator never silently produces a wrong value.  Use `+%` `-%` `*%` (and `+%=`) where wrapping is the intended
arithmetic, `checked_add(..)` (a `?T`) where an overflow is a real error to report, `saturating_add(..)` where the
answer is the limit, and `@no_trap` on a function that must not stop: inside it an operator the compiler cannot prove
is a compile error (P0101), so the function states what it needs to be shown.

| The value | Write |
|---|---|
| a hash, checksum, PRNG state, sequence number that wraps by protocol | `h = h *% P +% b`, `seq +%= 1`: wrapping is the meaning |
| a counter or index under a guard the compiler sees (`i < n`, `for`) | `i += 1`: proven, free |
| a sum or product of values that fit by construction | `a + b`: a plain operator, and a trap if the premise breaks |
| a size, offset or count computed from input | `checked_add(..) ?? return Err(.TooLarge)`: a wrap would be a wrong answer |
| code that must never stop (a signal handler, a driver loop) | `@no_trap`; every operator proven, or written `+%` / `checked_add` |

```charmi
fn total(a: u32, b: u32) SizeError!u32 {
    a.checked_add(b).ok_or(.TooLarge)
}

fn next_seq(seq: &mut u32) void { *seq +%= 1 }          // a wire sequence number wraps by design

@no_trap
fn bump(i: u32, n: u32) u32 { if i < n { i + 1 } else { i } }   // proven by the guard
```

The `compound-assign` lint writes `x +%= y` for `x = x +% y`.

*Why:* `+%` says "this wraps, and that is right"; used on values that cannot wrap it hides nothing but adds noise,
and used on values that can, it turns an overflow into a wrong answer the reader cannot tell from an intended wrap.

*Not when:* the plain operator traps and the program must not stop (`@no_trap`), or the value comes from outside and
an overflow is an expected input error: check it with `checked_add` instead of letting it trap.

<a id="N2"></a>

### N2. Prove indexes by structure, not by fallbacks

*Write:* a guard that returns early (`if name.len < 2 { return false }` then `name[1]`), `for (i, x) in xs.enumerate()`,
`for i in 0..xs.len()`, a `Range` or `xs.Index` type (D6).  Use `xs.get(i)` when `i` really may be out of range
(input), and handle `None` as
the case it is.  After `if mem.index_of(u8, s, sep) is Some(k)`, slice directly with `s[0..k]` and `s[k + 1..s.len]`;
after `if x >= 0`, widen signed `x` with `x as usize` (or `x as u64`) instead of `try_from` or `.bit_cast`.

*Look for:* `xs.get(i) ?? return 0` or `*(xs.get(i) ?? &0)` where the line above proved `i < xs.len` or
`i < xs.len()` (the fallback is dead code that a reader must still check), `s.slice(k +% 1, s.len) ?? ""`
after `mem.index_of`, or `usize.try_from(x) ?? ..` after `x >= 0`.  On a `List`, write `xs[i]`
under the test: the length fact holds until something may change the list.

---

## 12. Testing

<a id="T1"></a>

### T1. Test blocks next to the code, with `std.testing`

*Write:* `test "what it checks" { .. }` in the module it tests, and `expect COND` (`import std.testing`) for every
comparison and predicate: `expect got == want`, `expect n < 8 and ok`, `expect xs.is_empty()`.  A comparison prints the
expression and both values on failure (`expect failed: a == 2 (left 1, right 2), line 4`), a literal side takes the
other
side's type, the sides are borrowed (nothing moves), and a failure returns from the test, so there is no `?`.  Strings
and slices print both values too (no diff).  For results and options, `testing.expect_ok(T, E, r)?` and
`testing.expect_err(T, E, r)?` (failure paths) and `testing.expect_some(T, x)?` return the payload to keep checking;
`==` on a result is T0006.  Keep `testing.expect_eq(T, want, got)?` for generic helpers that take the type as a
parameter.

```
// before                                        // after
testing.expect(a == b)?                          expect a == b
testing.expect(r.len > 0 and ok)?                expect r.len > 0 and ok
testing.expect_eq(i32, 2, a)?                    expect a == 2
```

*Look for:* `testing.expect(a == b)?` (no values printed on failure), and `expect_eq` on plain values;
`expect_msg(cond, "v1")` labels instead of distinct expectations.
`expect` is a statement of `test` and `fuzz` bodies only (S0101 in a helper `fn`, which returns
`testing.expect(cond)?`), and takes no message.

<a id="T2"></a>

### T2. Tests that allocate take the test's allocator

*Write:* `test "list" (alloc: Allocator) { .. }`: the runner gives a checking allocator and fails the test on a
leak.

*Look for:* `let alloc = heap.page()` in a test (a test that takes no `(alloc: Allocator)`).  The rewrite is
mechanical: add `(alloc: Allocator)` to the test head and delete the
`let`.  Other fixtures are injected the same way, by type: a type with `pub fn test_fixture(t: &mut
testing.Context) !Self` (std's `Rng`, `fs.TempDir`) is a test parameter like the allocator.

`charmi check --tests` also type-checks the test blocks, without building them.

<a id="T3"></a>

### T3. Test the boundaries the proofs depend on

*Write:* a test per edge the code distinguishes: empty input, one element, the maximum, the error variant.  Name the
test after the behaviour, not the function.

---

## 13. Performance habits

<a id="P1"></a>

### P1. Reserve when the size is known

*Write:* `List(T).init_capacity(alloc, n)?` or `xs.reserve(n)?` before a loop that pushes `n` items;
`fmt(..).to_string(alloc)` measures once and allocates once.

<a id="P2"></a>

### P2. Reuse scratch buffers

*Write:* a scratch `List` made once outside a loop and `clear()`ed per iteration, instead of `init` / `deinit` per
iteration; pass it down as `&mut List(T)`.

<a id="P3"></a>

### P3. Borrow records out of arenas instead of copying them

See L2: `*(c.functions.get(fid) ?? ..)` copies the whole record; `let f = c.functions.get(fid)?` (an `&CFunction`
from a `TypedArena`, D5) does not, as long as `c` is not modified while `f` is in use.

<a id="P4"></a>

### P4. Bound recursion by the data, or use a work list

*Write:* `@recursive(max_depth = N)` with an `N` the input can actually reach and an error for deeper input, or an
explicit work stack.  A large `max_depth` multiplies the frame size into the stack bound (P0202), so a very deep
recursion needs a very large stack: prefer the work list.

<a id="P5"></a>

### P5. Free as you go in long runs

See L6: a run that allocates and frees per unit of work uses the process allocator; arenas are for work
whose allocations all die together.

---

## 14. Comments, names and docs

<a id="C1"></a>

### C1. `///` on every `pub` item, in the user's terms

*Write:* what it is, what it returns, when it fails (which error variant), what it borrows or consumes.  One or two
sentences; the code says how.

*Scope:* the rule binds a package's API, the items another package can name (`pub` types, functions, methods,
constants).  Exempt, because the doc would only repeat the declaration or nobody outside reads it:

- `pub(package)` and `pub(test)` items, and modules or blocks that exist only for tests;
- a field or enum variant whose name and type say it all (`pub len: usize`); document a field with a unit, an
  invariant or a meaning the type hides (`/// Milliseconds since the epoch.`);
- a one-line accessor named after the field it returns (`pub fn len(self: &Self) usize { self.len }`).

The `missing-docs` lint (pedantic: opt in with `[fmt] groups = ["pedantic"]`) reports `pub` items without `///`;
it has no fix, since only a person can write the sentence.

*Not when:* a doc that restates the name (`/// Returns the name.` on `fn name`) is worse than none: write the
case the name does not cover, or nothing.

<a id="C2"></a>

### C2. `//` says why

*Look for:* comments that restate the code; comments that record where code came from.

*Write:* the reason a line is the way it is (a spec section, the case it handles, the bug it avoids).

<a id="C3"></a>

### C3. No provenance or stand-in markers in finished code

*Look for:* `// port: QUALNAME`, `// port-partial: ..`, `// from: ..` markers, `TEMP(..)` stand-ins, `hX_Y`-style
generated names.

*Write:* nothing: history belongs to version control.  A `TEMP` that stays is a tracked item (`TODO(owner)`: the
`todo-owner` lint), not a comment.

<a id="C4"></a>

### C4. Names say what the value is

*Look for:* generated names (`let h8_17 = ..`), one- and two-letter function names outside tiny scopes (`hk`, `al`,
`at`, `z`, `v`), names that encode a step of a conversion.

*Write:* a noun for values (`elem_ty`), a verb phrase for functions (`tuple_elem`, `is_block`); one-letter names
only for loop indexes and the parameters of tiny closures.
