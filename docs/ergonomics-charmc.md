# Charmi ergonomics study: charmc, the self-hosted compiler, as a real project

Date: 2026-11-08.  Corpus: `charmc/src/` (146 modules, 200,835 lines, 8,031 functions), compared with `std/` (35,222
lines, 2,845 functions) and the earlier study of `examples/minecraft/` (docs/ergonomics-minecraft.md, "the Minecraft
study" below).  Counts are `grep -E` line counts (scripts in the appendix); every "fresh code still hits it" claim was
checked with a small probe compiled and run by charmc (`build/charmc/3f547944a93f23f2`, 2026-11-08), listed as
`probe pN` (appendix C).

charmc is a line-by-line port of charmi0 (Python), so much of its texture is the port, not the language.  This study
separates the two.  For each candidate pattern the test was: *write the version a Charmi expert would write today,
from scratch; if that version is still awkward, it is language (or std) friction.*  Port artifacts are listed briefly
in appendix A for the cleanup work; the idiomatic replacements are docs/idioms.md's job (written in parallel, and
kept consistent with this study: idioms.md gives today's best form, this file the friction that remains).

---

## 1. Ranked summary

charmc confirms the Minecraft study's ranking and adds one strong new theme: **"cannot fail" plumbing**.  A compiler
is a program of arenas addressed by ids, and Charmi charges for every id lookup (an `?? return Err(Internal)` per
access, an `as usize` per index, a `try_from` per id minted, an `oom(..)` per push).  None of this is a safety
guarantee the user cares about; it is the absence of a way to say "this failure is an internal bug" once.

Ranked by frequency in charmc x pain (how much worse the idiomatic version is than Rust/Swift/Zig), with the backlog
item (docs/backlog.md "Language ergonomics") each maps to.

| Rank | Item (backlog) | charmc evidence | Fresh code still hits it? | Cost |
|---|---|---|---|---|
| 1 | **`defer` for linear values** (#1, unchanged: highest) | 3,539 bare release lines, 1,667 `errdefer`; 265 functions release the same value on 2+ exits (16 on 5+); CONVENTIONS.md prescribes splitting functions to dodge early-return releases | yes (probe p3: `defer { xs.deinit() }` is L0201) | low-medium |
| 2 | **Pattern tests: `let PAT = e else`, `if`/`while` with a pattern** (#3, up from 3) | 1,518 `None => {}`, 641 `_ => {}`, 320 `Ok(_) => {}`; 897 `_ => return` / `None => return` arms (let-else shapes); 778 `=> match` nestings | yes | low |
| 3 | **Error lifting on `?`** (#2) | 2,713 `oom(..)` calls; 43 hand-written adapter fns (`oom`, `oomv`, `oomz`, `oom2`, `al(T, ..)` ...) because `Abort` cannot absorb `AllocError` | yes (one shared adapter + `.map_err(oom)?` is today's best; idioms.md) | low |
| 4 | **NEW `?` on an Option in an `E!T` function** (#9): lifts `None` into a variant marked `@from(None)` | 1,773 `?? return Err(Abort.Internal)` (also `LOWER_ERROR`, `PErr.Internal`) on lookups that cannot fail | partly (an `Abort!&T` accessor per arena moves the fallback into one place; plain `List.get` and `try_from` sites remain) | low |
| 5 | **Equality: `==` on payload-free enums, `?T`, slices** (#4) **+ NEW string-literal patterns** (#11) | 1,036 `mem.eql(u8, ..)`, 720 of them against a literal; 45 if-chains of 4+ literal compares (299 lines); 251 integer tag constants standing in for enums; `kind_is(a, b) { (a as u8) == (b as u8) }` helpers | yes (probe p2: all four are T0006 / I0002 "not supported yet") | low-medium |
| 6 | **NEW write access to `pub` fields of a linear struct from other modules** (#13; the porting-friction item on D-086) | 125 accessor methods `fn ds(self: &mut Self) &mut Diagnostics { &mut self.ds }`; about 2,300 calls (`ck.ds()` 1,170, `ck.hir()` 428, `ck.ts()` 253); the accessors borrow *all* of `self`, which defeats disjoint field borrows | yes (probe m1: T0601 / T0602) | low |
| 7 | **NEW typed ids and arenas** (#12, on top of the `distinct` types slice) | 590 `.get(id as usize)` + 143 `.get_mut(id as usize)`; 278 `u32.try_from(xs.len())` to mint an id; 1,439 `NONE` sentinels (567 `== NONE` tests) where `?Id` would do; D-660 "Charmi has no newtype" | yes | medium (rides on `distinct`) |
| 8 | **NEW `e is PAT` boolean test** (#10) | 334 `match e { P => true, _ => false }` plus small `is_x` helper fns | yes | low (shares #3's pattern machinery) |
| 9 | **`@noescape` parameters** (#6a, up) | CONVENTIONS.md forbids any slice or reference in a struct a `&mut` method receives, so text is `Text { start, len }` ids into a pool (1,873 uses) and argv is `Arg { i, from, to }` | yes (probe p4b: B0002 / L0104 on a temporary passed to `lx.bump(tmp.as_slice())`) | medium |
| 10 | **`Ok()` for `E!void`** (#8a, up) | 2,015 `Ok({})` | yes | trivial |

Next in line: composite map keys (std #9; 87 `(a << 32) | b` packed keys), `&[]` inferred from the parameter (#14;
159 `const NO_X: [0]T = []` and 44 copies of `no_labels()`), allocation plumbing (#8e; 759 scratch containers on
`heap.page()`), `sort_by` with a capturing closure (std #10; 11 hand-written sorts), flow facts through `List.len()`
(#6b; 402 `?? &0`), the variant-name helper (std #11; 260 `.X => "X"` arms) and a small batch (#15).

What did **not** show up as language friction in charmc, despite large counts: wrapping counters (1,967 `+% 1`:
`i += 1` under `while i < xs.len()` is accepted, probe p9), `while` index loops (`for x in xs.iter()` and
`for i in 0..s.len { s[i] }` work, probe p13), message building by 2,415 `say(ck, ..)` calls (`fmt` with a
`ts.show(t)` wrapper compiles, probe p5), and the `mem.replace` move-in/move-out dances around the parser (a view
struct with `&mut` fields works, probe p8).  These are port artifacts (appendix A).

---

## 2. What already exists (checked before proposing)

Exists and works (probes): `?? return/break/continue`; `errdefer` with named-value disarm; `.map_err(f)?` with one
generic adapter (idioms.md); view structs with `&mut` fields (p8); `fmt(..)` with a user `Format` type that carries a
context reference (p5: `fmt("expected `{}`", ts.show(exp)).append_to(&mut s)`); `for x in xs.iter()`, slice
`.enumerate()`; `for i in 0..s.len { s[i] }` on a slice (p13); `i += 1` under a `< len()` loop condition (p9);
comptime reflection over `E.variants` with `@tag_of` (p11); `std.mem.compare`, `std.str.fmt_u64`, `std.str.fmt_int`.

Does not exist (probes): `defer` naming a linear value (L0201, p3; `defer x.deinit()` is S0001); `==` on enums, `?T`,
`[]u8` vs a literal (T0006, p2); string-literal patterns (I0002 "not supported yet", p2); `?` on `?T` in an `E!T`
function (T0001, p6); writes to a linear struct's `pub` fields from another module (T0601 / T0602, m1); `&[]` typed from
the parameter (T0002, p3); a tuple or struct as a `Map` key (C0005, p7); `List` indexing (`xs[i]` is T0006) and a
`< xs.len()` fact reaching `xs.as_slice()[i]` (P0001, p12); a variant constructor as a function value
(`.map_err(CE.Proto)` is T0101, p14); explicit discriminants `enum(u8) { A = 1 }` (S0001, p14).

Discoverability findings (std has it, charmc re-implemented it): `std.mem.compare` vs `less_bytes` (build/project.charmi:1610,
frontend/resolve.charmi); `std.str.fmt_u64` / `fmt_int` vs about 30 hand-written decimal formatters (`put_u32`,
`push_u64`, `push_i128` x2, `put_int` ...; e.g. sema/methods.charmi:85-96); `List.sort_unstable_by` is used 1 time,
`support/sort.charmi` and three `sort_texts` copies exist because `sort_by` cannot take a context (section 3.10).

---

## 3. Pattern inventory, with proposals

### 3.1 Release ceremony (backlog #1)

charmc has the Minecraft study's pattern at 12x the scale: 3,539 bare release lines (`b.deinit()` 117, `out.deinit()`
95, `names.deinit()` 73 ...), 1,667 `errdefer`s, and a per-function histogram of how often one value is released by
hand: 1,120 functions once, 185 twice, 54 three times, 10 four times, 16 five or more (build/deps.charmi:4269 `main` 10
times, backend/llvm.charmi:414 `emit_parsed` 10, sema/generics.charmi:577 `precheck_constructor` 8,
sema/aggregates.charmi:153 `check_array_lit` 8).  CONVENTIONS.md turns the workaround into a rule: *"A helper that
returns early splits into an outer function that owns the value and an inner one that uses it."*

Fresh code still hits it: the idiomatic form today is exactly what charmc does (errdefer + a release per non-error
exit), and `defer { xs.deinit() }` is L0201 (probe p3).

```
// before: sema/generics.charmi:604-660 (excerpt) -- one scratch list, released on 5 exits
                var exempt = List(Text).init(ck.alloc)
                errdefer exempt.deinit()
                oom(exempt.extend_from_slice(base.as_slice()))?
                ...
                    let other = match precheck_type(ck, sym, exempt.as_slice(), &mut made, constrained)? {
                        Some(o) => o,
                        None => {
                            exempt.deinit()
                            continue
                        },
                    }
                    let is_iface = match ck.ts.kind(other.ty) {
                        Ty.Interface(_) => true,
                        _ => false,
                    }
                    if not is_iface {
                        exempt.deinit()
                        continue
                    }
                    let om = ck.ts.member(other.ty, ck.ts.text(mb.name)) ?? {
                        exempt.deinit()
                        continue
                    }
                    let same = match ck.ts.members.get(om as usize) {
                        Some(r) => match r.default_decl {
                            Some(x) => x == md,
                            None => false,
                        },
                        None => false,
                    }
                    if not same {
                        exempt.deinit()
                        continue
                    }
                ...
                exempt.deinit()

// after (#1 defer, #2 lifting, #3 let-else, #10 is, #4 == on ?T)
                var exempt = List(Text).init(ck.alloc)
                defer exempt.deinit()
                exempt.extend_from_slice(base.as_slice())?
                ...
                    let Some(other) = precheck_type(ck, sym, exempt.as_slice(), &mut made, constrained)? else { continue }
                    if not (ck.ts.kind(other.ty) is .Interface(_)) { continue }
                    let om = ck.ts.member(other.ty, ck.ts.text(mb.name)) ?? continue
                    let Some(r) = ck.ts.members.get(om as usize) else { continue }
                    if r.default_decl != Some(md) { continue }
```

```
// before: sema/aggregates.charmi:162-245 -- `out` released on 5 exits, `raw` on 3
    var out = List(u32).init(ck.ds.alloc())
    errdefer out.deinit()
    ...
            if bad {
                out.deinit()
                return expr.err_expr(ck, sp)
            }
            if length != (n as u64) {
                ...
                out.deinit()
                return expr.err_expr(ck, sp)
            }
            let r = mk_array(ck, exp, sp, out.as_slice())
            out.deinit()
            return r
    ...
    if bad {
        raw.deinit()
        out.deinit()
        return expr.err_expr(ck, sp)
    }

// after
    var out = List(u32).init(ck.ds.alloc())
    defer out.deinit()
    ...
            if bad { return expr.err_expr(ck, sp) }
            ...
            return mk_array(ck, exp, sp, out.as_slice())
```

Proposal: unchanged from the Minecraft study (§3.1): the call form `defer x.deinit()` with errdefer's named-value
rule on every exit (`continue` and `break` included).  charmc adds two data points for the design: (a) the most
common exit that repeats a release is **`continue`** in a worklist loop, not `return`, so the defer must be scoped
to the loop body's block, as Zig's is; (b) many released values are builders that are *returned* on success
(`errdefer b.deinit()` ... `Ok(b)`), which the disarm rule already handles.  Rust spells this `Drop`
(implicit), Swift `defer { }` (no linear types), Zig `defer x.deinit()` (exactly the proposal, without the disarm
check).  Priority: highest, unchanged.

### 3.2 Pattern tests (backlog #3) and the `is` test (NEW #10)

| Shape | charmc | std |
|---|---:|---:|
| `None => {}` | 1,518 | 37 |
| `_ => {}` | 641 | 8 |
| `Ok(_) => {}` | 320 | 51 |
| `_ => return ..` / `None => return ..` arm (a let-else) | 897 | 20 |
| `_ => continue/break` / `None => continue/break` | 166 | 3 |
| `=> match` (a match nested in an arm) | 778 | - |
| `let (a, b, ..) = match e { P(..) => (..), _ => return .. }` (extract-to-tuple) | 126 | 1 |
| `match e { P => true, _ => false }` | 334 | ~25 |

```
// before: sema/control.charmi:266-273
    match untaken.node_kind(ck, bc, node) {
        Some(Kind.Block(b)) => {
            match b.tail {
                Some(t) => return expr.node_span(ck, t),
                None => {},
            }
        ...
// after
    if Some(Kind.Block(b)) = untaken.node_kind(ck, bc, node) {
        if Some(t) = b.tail { return expr.node_span(ck, t) }
        ...

// before: middle/lower.charmi:1526-1529 and 6219-6222
    let (elem, bmut) = match ts.kind(bt) {
        Ty.Slice(s) => (s.to, s.mut_),
        _ => return Ok(false),
    }
    let (src_args, dst_args) = match (ts.enum_of(src), ts.enum_of(dst)) {
        (Some(a), Some(b)) => (a.args, b.args),
        _ => return Ok(NONE),
    }
// after
    let Ty.Slice(s) = ts.kind(bt) else { return Ok(false) }
    let (Some(a), Some(b)) = (ts.enum_of(src), ts.enum_of(dst)) else { return Ok(NONE) }

// before: tools/audit.charmi:987, sema/reflect.charmi:1072, sema/methods.charmi:98-103
    let kw = match tok.kind { lexer.Kind.Kw => true, _ => false }
    let is_fn = match s.kind { resolve.SymKind.Fn(_) => true, _ => false }
    fn is_int_t(ck: &mut Checker, bc: &mut BodyChecker, t: TypeId) bool {
        match ck.ts.kind(t) { Ty.Int(_) => true, _ => false }
    }
// after
    let kw = tok.kind is .Kw
    let is_fn = s.kind is .Fn(_)
    // is_int_t disappears: `ck.ts.kind(t) is .Int(_)` at the call
```

Proposal (#3 unchanged; spelling now suggested): **one construct, `e is PAT`**.  As a boolean expression without
bindings it is #10 (Rust's `matches!(e, P)`, C#'s `e is P`, Swift's `if case P = e`, Kotlin's `is`).  In an `if` or
`while` condition it may bind (`if e is Some(x) { .. }`, `while it.next() is Some(x) { .. }`), and `let PAT = e else
{ <diverges> }` covers the guard shape (Rust and Swift `guard case`).  Bindings are in scope only in the branch where
the test succeeded; `e is P and cond` chains (Rust's let-chains, Swift's comma conditions) fall out naturally and
flatten most of the 778 nested matches.  The linearity rule from the Minecraft study holds: if a non-matching variant
of a linear scrutinee carries a linear payload, `else`/the false branch must bind it.  The boolean form on a linear
scrutinee borrows (like `match &e`), so it consumes nothing.  Cost: low (desugars to `match`).  Priority: very high;
the boolean form alone is a few hours of work.

### 3.3 Error lifting (backlog #2) and `?` on an Option (NEW #9)

charmc's error type is one flat enum, `Abort = enum { TooManyErrors, CompileError, StackExhausted, Internal }`
(diagnostics.charmi:26), and CONVENTIONS.md: *"Out of memory is never a crash: an `AllocError` becomes
`Abort.Internal` at the call."*  The result:

* 2,713 `oom(..)` calls through 43 module-private copies of the same adapter (`fn oom(r: mem.AllocError!void)
  Abort!void { match r { Ok(_) => Ok({}), Err(_) => Err(Abort.Internal) } }` in backend/cabi.charmi:387, cli.charmi:1657,
  backend/llvm.charmi:34, checkers/dataflow.charmi:18 ..., plus payload-typed twins `oomz` for `AllocError!Int`, `oomv`, `al(T, ..)`).
  Today's best (idioms.md) is one `fn oom(_: AllocError) Abort { .Internal }` and `.map_err(oom)?`: better, but
  still a suffix on every allocating call.
* 1,629 `?? return Err(Abort.Internal)`, 104 `?? return Err(LOWER_ERROR)`, 40 `?? return Err(PErr.Internal)`:
  644 on `xs.get(i)`, 733 on arena accessors (`res.sym(..)` 28, `c.block` 26, `r.module` 25, `c.func` 25,
  `ast.span` 20 ...), 194 on `u32.try_from(xs.len())`, 41 on `.slice(a, b)`.

```
// before: checkers/linearity.charmi:510-518
    var b: u32 = 0
    while b < f.blocks.len {
        oom(starts.push(u32.try_from(succs.len()) ?? return Err(Abort.Internal)))?
        let bb = c.block(f, b) ?? return Err(Abort.Internal)
        let (n, x, y) = cir.successors(&bb.term)
        if n >= 1 { oom(succs.push(x))? }
        if n >= 2 { oom(succs.push(y))? }
        b = b +% 1
    }
// after (#2 lifting AllocError, #9 None lifting; `for` is available today)
    for b in 0..f.blocks.len {
        starts.push(u32.try_from(succs.len())?)?
        let bb = c.block(f, b)?
        let (n, x, y) = cir.successors(&bb.term)
        if n >= 1 { succs.push(x)? }
        if n >= 2 { succs.push(y)? }
    }
```

Proposal #2 is unchanged (opt-in `@from` on the wrapping variant, `AllocError` lifting into an `OutOfMemory` variant).
charmc adds a case the Minecraft study did not have: a **catch-all variant**.  `Abort` has no `OutOfMemory`; it wants
`AllocError` to become `Internal`.  So the opt-in should name the *source*, not only the payload:
`Internal @from(AllocError, None)`.

Proposal #9: `?` applied to a `?T` inside a function returning `E!U` is accepted when `E` has exactly one variant
marked `@from(None)`; `None` becomes that variant.  Without the marker it stays T0001 (D-071), so a plain error enum
does not silently gain a "missing" case.  `xs.get(i)?`, `u32.try_from(n)?` and `c.func(fid)?` then read like their
success path.  How others spell it: Rust `.ok_or(E::Internal)?` (or anyhow's `.context(..)?`), Swift `guard let x =
o else { throw .internal }`, Zig `o orelse return error.Internal` (today's Charmi spelling, minus 6 characters), F#
`Option.toResult`/`Result.requireSome`.  Charmi's would be the shortest, and stays explicit: the marker is in the error
type's declaration, visible from every signature that returns it.  Guarantees: none weakened; the branch is still
there and still returns an error value.  Cost: low (one more rule in `?` typing; the `@from` attribute is shared with
#2).  Priority: high (1,773 sites, most of charmc's never-taken fallbacks).

Related library item: lazy `opt.ok_or(e)` (std #1) gives Rust's spelling for enums without the marker.

### 3.4 Equality and string patterns (backlog #4; NEW #11)

```
// before: build/deps.charmi:1876-1878
fn kind_is(a: toml.Kind, b: toml.Kind) bool { (a as u8) == (b as u8) }
fn matches_int(k: toml.Kind) bool { kind_is(k, toml.Kind.Int) }
// after (#4)
    k == .Int

// before: build/deps.charmi:1803-1811 (TOML keys; a fresh TOML reader writes the same)
            } else if eq(key, "version") or
                eq(key, "source") or
                eq(key, "rev") or
                ...
                eq(key, "name") {
// before: backend/codegen.charmi:3469-3480
    if mem.eql(u8, op, "fadd") or mem.eql(u8, op, "fsub") or mem.eql(u8, op, "fmul") or mem.eql(u8, op, "fdiv") {
        return g.m.binop(&mut fg.b, op, lhs, rhs, "", "")
    }
    if mem.eql(u8, op, "eq") { return g.m.fcmp_ordered(&mut fg.b, "==", lhs, rhs, "") }
    if mem.eql(u8, op, "ne") { return g.m.fcmp_unordered(&mut fg.b, "!=", lhs, rhs, "") }
    ...
// after (#11)
    match op {
        "fadd" | "fsub" | "fmul" | "fdiv" => g.m.binop(&mut fg.b, op, lhs, rhs, "", ""),
        "eq" => g.m.fcmp_ordered(&mut fg.b, "==", lhs, rhs, ""),
        "ne" => g.m.fcmp_unordered(&mut fg.b, "!=", lhs, rhs, ""),
        ...
        _ => Err(.Internal),
    }
```

(The `op` strings themselves are a port artifact, charmi0's stringly-typed ops; an enum would be the fresh design.
The TOML key chain, CLI flags, keyword and attribute names are not: real programs dispatch on strings.)

Counts: 1,036 `mem.eql(u8, ..)` (std 54), 720 against a literal; 45 chains of 4+ literal comparisons (299 lines;
frontend/parser.charmi:104 has 23, sema/ct/eval.charmi:5687 17, sema/reflect.charmi:1408 15, sema/macros.charmi:3695 14); 251 integer tag
constants (`const X: u32 = 3`), which is what code writes when an enum cannot be compared; 10 `(a as uN) == (b as uN)`
casts.  Probe p2: `o == Op.Add`, `x == Some(3)` and `s == "fn"` are all T0006, and `match s { "fn" => .. }` is I0002
"string literal patterns are not supported yet".

Proposal #4 unchanged (payload-free enums, `?T` where `T` has `==`, slices of `==` element types with `mem.eql`
semantics).  NEW #11: string-literal patterns for `[]u8` (and `Str`) scrutinees, with `|` alternatives; lowered to a
length switch plus `memcmp` (what Rust and Swift do; Zig has no string switch and pays for it with
`std.meta.stringToEnum` or `ComptimeStringMap`, F# matches strings natively).  Exhaustiveness needs a `_` arm.
Cost: low-medium (pattern typing, lowering, the reflected-`match` in macros).  Priority: high together with #4.

### 3.5 Field writes and accessors on linear structs (NEW #13; D-086)

A linear struct's fields are read-only outside its module even when `pub` (D-086; probe m1: `s.count = 3` is T0601,
`s.names.push(1)` is T0602).  Every shared state struct in charmc is linear (it owns `List`s), so every module that
mutates state goes through accessors:

```
// sema/state.charmi:1752-1758 (and sema/body.charmi:344-348): 125 accessors of this shape across charmc
    // Accessors (D-700): `&mut` to each field.
    pub fn v(self: &mut Self) &mut Vars { &mut self.v }
    pub fn ds(self: &mut Self) &mut Diagnostics { &mut self.ds }
    pub fn ts(self: &mut Self) &mut Types { &mut self.ts }
    pub fn hir(self: &mut Self) &mut Hir { &mut self.hir }

// use: sema/control.charmi:259 -- read through the field, write through the accessor
    if dead { bc.v().dead_foreign = bc.v.dead_foreign +% 1 }
// after (#13)
    if dead { bc.v.dead_foreign += 1 }
```

The cost is not only 125 one-line functions and ~2,300 `ck.ds()` / `ck.hir()` / `ck.ts()` calls: an accessor borrows
**all** of `self`, so `ck.ds().add(ck.ts.name())` is B0001 where `ck.ds.add(ck.ts.name())` (two disjoint fields)
compiles (probe p15).  The accessors thus manufacture the "partial self borrow" problem of #7.

Proposal #13: let the defining module grant write access per field: `pub mut ds: Diagnostics` (Swift spells the
opposite default `public private(set)`; Rust's `pub` fields are writable; Zig has no field privacy).  Keep D-086's
default (read-only) so a type's invariants stay protected unless the author opts in; the linear invariant itself is
not at stake (moving a linear field out of a struct still needs the module, L0106).  Cost: low (visibility check).
Priority: high for any multi-module program with shared state.

### 3.6 Typed ids and arenas (NEW #12; builds on the `distinct` slice)

charmc keeps everything in arenas addressed by `u32` ids (CONVENTIONS.md "Memory: arenas and ids").  That design is
right for a compiler in any language (rustc does the same), and it is forced in Charmi anyway, because a struct cannot
hold references into a growing `List` (no lifetimes).  But each id costs ceremony at three places:

* **Minting**: 278 `u32.try_from(xs.len()) ?? return Err(Abort.Internal)` (frontend/ast.charmi:1266, middle/cir.charmi:1100,
  frontend/resolve.charmi:2307 ...).
* **Using**: 590 `.get(id as usize)` and 143 `.get_mut(id as usize)` (middle/cir.charmi:851 `pub fn func(self: &Self, f:
  FnId) ?&Function { self.functions.get(f as usize) }`), each followed by a never-taken fallback (3.3).
* **Absence**: 1,439 `NONE` (`ids.NONE: u32 = 4294967295`, 567 `== NONE` tests) "where an optional would not fit a
  plain-data record" (support/ids.charmi:23), i.e. to keep records 4 bytes per id and comparable with `==` (no `==` on `?T`,
  #4).
* **Confusion**: all ids are the same type (support/ids.charmi:1-27: `TypeId`, `ModId`, `SymId`, `NodeId` are `u32` aliases,
  D-660 "Charmi has no newtype"), so passing a `NodeId` where a `TypeId` is expected type-checks.

Proposal #12 (one design, on top of the user-approved `distinct` types, backlog "Distinct numeric types"):
(a) `const NodeId = distinct u32` gives comparison and hashing (the approved default set), so ids stop mixing;
(b) a std `Arena(T, Id)` (or `List(T).Index`-typed access) whose `push` returns `AllocError!Id` (minting checked once,
inside std), whose `get(id) ?&T` takes the id without `as usize`, and which combines with #9 (`ast.node(id)?`);
(c) a niche for optionals of distinct ints: `distinct(.niche = MAX) u32` makes `?NodeId` 4 bytes with `==`, replacing
`NONE`.  Rust spells (a)-(c) as `struct NodeId(NonMaxU32)` + `IndexVec<NodeId, Node>` (rustc's `newtype_index!`),
Zig as `enum(u32) { _ }` non-exhaustive enums as ids plus `std.MultiArrayList`, Swift as a wrapper struct.
Charmi's would match Rust's with no macro.  Cost: medium, mostly in the `distinct` slice that is already planned.
Priority: medium-high (raise the `distinct` slice's priority; record ids as its first motivating use).

### 3.7 `@noescape` (backlog #6a): why charmc stores no slices

CONVENTIONS.md: *"A struct that a `&mut` method receives holds no slice or reference (the borrow checker would tie
every argument to it): the command line is `Arg { i, from, to }` ids into argv, a diagnostic's code is `[4]u8`."*
Probe p4b shows the reason in eight lines: a `Lexer { src: []u8, pos: usize }` with `fn bump(self: &mut Self, name:
[]u8)` makes `lx.bump(tmp.as_slice())` borrow `tmp` for as long as `lx` lives (B0002 on the next `tmp.push`, L0104 on
`tmp.deinit()`), although `bump` only reads `name.len`.  So charmc interns every string (`Text { start, len }`, 1,873
uses, plus `ds.get_text(..)` to read one back) even where a slice of the source would do.

No new proposal: this is #6a (`@noescape`, D-420), and charmc is its strongest evidence.  Raise it to high: it shapes
the data model of any program with a lexer/parser/state struct.  Rust needs lifetimes for the same thing
(`struct Lexer<'a>`); Zig and Swift do not check it.

### 3.8 `Ok({})` (backlog #8a)

2,015 sites in charmc (199 in std): `Ok()` for `E!void`.  Parser only.  Raise to "do with the next syntax slice".

### 3.9 Empty slice arguments (NEW #14; was the first porting-friction item)

`&[]` is not typed from the parameter it is passed to (T0002, probe p3), so charmc declares empty arrays and helpers:

```
// sema/methods.charmi:58-64 (44 copies of this pair across charmc; 159 `const X: [0]T = []`, 48 `[0..0]`)
const NO_LABELS: [0]Label = []
const NO_NOTES: [0]Text = []
fn no_labels() []Label { NO_LABELS[0..0] }
fn no_notes() []Text { NO_NOTES[0..0] }
    ...
    error_at(ck, code, m, sp, l, no_labels(), no_notes(), help)
// after
    error_at(ck, code, m, sp, l, &[], &[], help)
```

Proposal: an empty array literal takes its element type from the expected type (parameter, annotated `let`, field),
as every other literal already does.  Rust infers `&[]` the same way; Swift `[]`; Zig `&.{}`.  Cost: low.

### 3.10 Library items found in charmc

* **std #9 composite map keys.**  `Map((u32, u32), V)` is C0005 "declare `fn hash(self: &Self) u64` and `fn eql`"
  (probe p7), advice that cannot be followed for a tuple, and the error points into std/collections.charmi.  charmc
  packs keys by hand 87 times (`(holder << 32) | place_ty`, checkers/borrow.charmi:905-919 `TypeMemos`, 77 `Map(u64, ..)`).
  std's `key_kind` already derives hashing for ints, bools, byte slices and arrays by reflection; extend it to tuples,
  plain-data structs and payload-free enums whose parts are keys, and fix the message for types that cannot declare
  methods.  Rust `#[derive(Hash, Eq)]`, Swift synthesized `Hashable`, Zig `AutoHashMap` (structural).
* **std #10 sorting with context.**  `List.sort_by(less: fn(&T, &T) bool)` takes a plain function, so a comparison that
  needs a context (keys in a text pool) cannot use it.  charmc wrote support/sort.charmi `sort_ctx(T, C, xs, ctx,
  less)` plus three copies of an insertion sort `sort_texts` (build/project.charmi:1594, frontend/resolve.charmi:2339,
  build/deps.charmi:748) and a byte compare `less_bytes` that duplicates `std.mem.compare`.  std already takes capturing
  closures elsewhere with an inferred `comptime F: type` (`thread.spawn`, `Scope.spawn`); give `sort_by` and a new
  `sort_by_key` the same signature.  Rust `sort_by_key(|x| ..)`, Swift `sort(by:)`, Zig `std.sort.block(T, xs, ctx,
  lessThan)`.
* **std #11 variant names.**  260 match arms map a variant to its own name (`Ty.Bool => "Bool",`, sema/reflect.charmi:426
  ...; 148 `*_name` functions).  A five-line `meta.tag_name(E, &e)` over `E.variants` and `@tag_of` works today
  (probe p11); put it in `std.meta` (Zig `@tagName`, Rust `strum`/`Debug`, Swift `String(describing:)`).
* **std #12 formatting into bytes.**  `fmt(..)` appends only to `String` (`append_to(&mut String)`) or a `dyn
  io.Writer`; `List(u8)` is neither, and charmc builds all text in `List(u8)`.  Add `append_to_bytes(&mut List(u8))`
  (or make `List(u8)` an `io.Writer`), and runtime widths (`{:>w$}`; idioms.md F9: llvmir's `push_hex_width` pads by
  hand).  The ~30 hand-written decimal formatters in charmc should use `std.str.fmt_u64` / `fmt_int` today.
* **#8e allocation plumbing, with a performance note.**  759 scratch containers in charmc are made on `heap.page()`
  (`var path = List(u8).init(heap.page())`, build/deps.charmi:4073, build/cheaders.charmi:1288 ...): whole OS pages for a few
  bytes, outside the leak checker's view.  395 of the 759 are in functions that receive a context or an allocator
  parameter (`ck`, `ds`, `alloc`, `self`, ...).  It is the visible cost of "no global allocator" (D-224, kept): where reaching the allocator takes more
  than a word, people reach for a global one.  #8e's `List(u8).init_in(ctx)` / `xs.new_like()` sugar gets a real
  motivating count; separately, the cleanup should replace them (appendix A).

### 3.11 Lower-ranked friction confirmed in charmc

* **#6(b) flow facts through `List.len()`**: probe p12, `if i < xs.len() { return xs.as_slice()[i] }` is P0001, and its
  note prints internal bounds (`the index lies in [0, 18446744073709551614]`, `the slice` as a name; diagnostic item).
  402 `?? &0` / `?? 0` remain in charmc, e.g. `*(b.get(lo) ?? &0)` in scanners.  Also `xs[i]` on a `List` is T0006
  (needs `.as_slice()`).  Rank unchanged (high in the Minecraft study; in charmc mostly hidden behind port-style
  loops).
* **#7 partial self borrows**: 1,096 `let x = *(arena.get(id) ?? ..)` copy-outs and 126 extract-to-tuple matches,
  many there to end a borrow before a `&mut ck` call.  Copying plain records is cheap and clear, and #13 removes the
  worst source (whole-`self` accessors), so #7 stays medium.
* **#15 small batch (NEW)**: (a) a variant constructor as a function value, `r.map_err(CE.Proto)?` (T0101 today, probe
  p14; Rust and Swift allow it, F# too); (b) explicit discriminants `enum(u8) { A = 1, B = 2 }` (S0001, p14), so wire
  and table codes become enums instead of the 251 integer constants (Rust, Zig, Swift all have it);
  (c) `if c { "" } else { "s" }` without an expected type is T0001 (`&[0]u8` vs `&[1]u8`; p5): branches of string
  literals should unify to `[]u8`; (d) `List.init(alloc)` vs `String.new(alloc)` (N0004 when guessed wrong): one
  constructor name across std containers.
* **#5 comptime toolkit**: charmc is not derive-heavy (532 `comptime`), so no new evidence; rank unchanged.
* **#8b, #8c**: no charmc evidence (12 closures in 200k lines).

---

## 4. Keep as-is

* **Arenas and ids** as the data model of a compiler (with #12 making them typed).
* **`?? return` / `?? continue` / `?? break`** (2,799 / 610 uses): concise, explicit, Zig-like; #9 only shortens the one
  case where the alternative is always the same internal error.
* **`errdefer` with disarm**: still the basis of #1.
* **Explicit OOM**: charmc reports out of memory as I0001 instead of crashing; #2/#9 keep that, only cheaper to write.
* **No implicit drop, no panics**: no proposal here relaxes either.

## 5. Open questions (in addition to the Minecraft study's section 6)

1. #9: is `@from(None)` on a variant acceptable, or should `None` lifting stay spelled `.ok_or(e)?` (std #1)?
2. #10/#3: spell pattern tests as `e is PAT` (one construct, boolean or binding) or as Rust's `if let`?
3. #13: `pub mut` per field, or relax D-086 to "pub fields of linear types are writable from the same package"?
4. #12: should ids wait for `distinct`, or should std ship `Arena(T)` with a plain `u32` id first?
5. #11: string patterns on `[]u8` only, or also on `Str`/`String` (through `as_bytes`)?

---

## Appendix A: port artifacts (for the cleanup; not language friction)

Fresh code by a Charmi expert would not do these; docs/idioms.md gives the replacements.

| Artifact | Count | Idiomatic replacement |
|---|---:|---|
| `ck: &mut Checker, bc: &mut BodyChecker` threaded everywhere (charmi0's `self`) | 1,226 fns; `bc` unused in 438 | pass the parts a function uses (`&mut Diagnostics`, `&Types`); drop unused `bc` |
| message text built by `say(ck, ..)` / `say_ty` / `take` | 2,415 / 476 / 694 | `fmt("..{}..", ts.show(t))` with a `Format` wrapper (probe p5); std #12 for `List(u8)` |
| `while i < n { .. i = i +% 1 }` index loops | 1,346 `while`, 1,967 `+% 1`, only 30 `for i in 0..` | `for x in xs.iter()`, `for i in 0..n`, `i += 1` (probe p9, p13) |
| `*(xs.get(j) ?? &0)` inside a loop over `xs` | most of 402 | `for h in xs.iter()` / slice `.enumerate()` |
| stringly-typed kinds and ops (charmi0's class names and op strings) | 281 `kind_name(` / `op` compares | enums (`Ty` tag) and `match` |
| `oom` adapter per module, `match r { Ok(_) => Ok({}), Err(_) => Err(Abort.Internal) }` | 43 copies, 143 `Err(e) => Err(e)` | one shared `fn oom(_: AllocError) Abort` + `.map_err(oom)?` |
| `.get(i) ?? return Err(Abort.Internal)` repeated per call site of an arena | 733 | one `Abort!&T` accessor per arena (`ast.node(id)?`) |
| hand-written sorts and byte compares | 11 sort fns, `less_bytes` | `sort_unstable_by` where no context is needed; `mem.compare` |
| hand-written decimal formatting | ~30 fns | `std.str.fmt_u64` / `fmt_int` |
| move-in / move-out `mem.replace` dances around the parser (build/driver.charmi:357-365, sema/macros.charmi:3261-3269) | 55 | a parser view struct holding `&mut Ast`, `&mut Diagnostics` (probe p8) |
| scratch containers on `heap.page()` | 759 | the context's allocator |
| `TEMP(..)` shims and `pending`/`h8_NN` temporaries from the slice-by-slice port | 844 `TEMP(`, 276 `h8_NN` | being removed by phase 8zb |
| Python-dict reproduction (`OrderedMap` / `OrderedSet` keyed by `Text`, insertion order for byte-identical output) | 228 | keep while charmi0 parity is required (CONVENTIONS "Structure") |

## Appendix B: counts (charmc/src vs std)

| Pattern (grep -E) | charmc | std |
| --- | ---: | ---: |
| lines | 200,835 | 35,222 |
| functions | 8,031 | 2,845 |
| `match` | 7,146 | 546 |
| `?` at end of line | 24,761 | 1,250 |
| `??` | 4,525 | 603 |
| `?? return` | 2,799 | 436 |
| `?? return Err(Abort.Internal)` (+ `LOWER_ERROR`, `PErr.Internal`) | 1,773 | 0 |
| bare release statements | 3,539 | 196 |
| `errdefer` | 1,667 | 55 |
| `Ok({})` | 2,015 | 199 |
| `oom(` calls / `fn oom*` | 2,713 / 43 | 0 |
| `None => {}` / `_ => {}` / `Ok(_) => {}` / `Err(_) => {}` | 1,518 / 641 / 320 / 18 | 37 / 8 / 51 / 8 |
| `_ => return` or `None => return` arms | 897 | 20 |
| `=> match` | 778 | - |
| `P => true, _ => false` | 334 | ~25 |
| `mem.eql(u8, ..)` / against a literal | 1,036 / 720 | 54 / 18 |
| integer tag constants `const X: uN = <int>` | 251 | 135 |
| `.get(x as usize)` / `.get_mut(x as usize)` | 590 / 143 | 1 / 0 |
| `u32.try_from(..len..)` | 278 | 0 |
| `NONE` / `== NONE` | 1,439 / 567 | 0 |
| accessor fns `{ &mut self.f }` / `ck.ds()` calls | 125 / 1,170 | - |
| `Text` | 1,873 | 48 |
| `(a << 32) \| b` keys / `Map(u64, ..)` | 87 / 77 | 0 / 2 |
| `const X: [0]T = []` / `[0..0]` | 159 / 48 | 1 / 1 |
| `heap.page()` | 759 | 30 |
| `?? &0` / `?? 0` | 402 | 65 |
| `+% 1` / `while i < ..` / `for i in 0..` | 1,967 / 1,346 / 30 | 331 / 113 / 20 |
| `let _ =` | 721 | 101 |
| `= *(..)` copy-outs | 1,096 | 39 |
| `.Variant => "Variant",` arms | 260 | - |
| `map_err` | 15 | 0 |

Reproduce a row with `cat $(find charmc/src -name '*.charmi') | grep -cE 'PATTERN'` (the per-function release histogram
in 3.1 splits the files at `fn` lines and counts `NAME.deinit()` per name).

## Appendix C: probes (charmc 3f547944, 2026-11-08; `charmc run`)

| Probe | Shows |
|---|---|
| p2 | `==` on an enum, on `?u32`, on `[]u8` vs a literal: T0006; string-literal pattern: I0002 |
| p3 | `defer x.deinit()`: S0001; `defer { xs.deinit() }`: L0201; `takes(&[])`: T0002 |
| p4b | a struct holding `[]u8` + `fn bump(self: &mut Self, name: []u8)`: B0002 / L0104 on the argument's owner |
| p5 | `fmt(".. {} ..", ts.show(exp), n, plural(n)).append_to(&mut s)` with a context-carrying `Format` type compiles; an unannotated `if n == 1 { "" } else { "s" }` is T0001 |
| p6 | `xs.get(i)?` in an `Abort!u32` function: T0001 (D-071) |
| p7 | `Map((u32, u32), bool)`: C0005 with "declare fn hash" advice |
| p8 | a parser view struct with a `&mut List` field: compiles and runs |
| p9 | `while i < xs.len() { .. i += 1 }`: accepted (no P0101) |
| p11 | `tag_name(E, &e)` via `comptime for v in E.variants` + `@tag_of`: runs (exit 3) |
| p12 | `if i < xs.len() { xs.as_slice()[i] }`: P0001 |
| p13 | `let w: []u8 = if ..` with string literals, and `for i in 0..s.len { s[i] }`: run (exit 4) |
| p14 | `r.map_err(CE.Proto)`: T0101; `enum(u8) { A = 1 }`: S0001 |
| p15 | `ck.ds().add(ck.ts.name())` through a `&mut self` accessor: B0001; `ck.ds.add(ck.ts.name())`: compiles |
| m1 | a linear struct's `pub` field written from another module: T0601 / T0602 (D-086) |

---

## After Phase 11 (2026-11-14, slice 11v re-study)

Measured on `a519cdb3` with `uv run python tools/ergo_counts.py` across `charmc/src`, `std`, and `examples/minecraft` (`src/` + `bot/src/`), compared against the `11a` baseline (`D-1601`, `2026-11-08`). Also shown with `+ 11n-phaseb` (`c0480382`, 16 `mem.index_of` `[k + 1..len]` slice migrations in `charmc/src`: `-10` lines, `-16` `??`, `-16` `+% 1`).

Between `11a` and `11v`, Phases 11 (`11b`..`11ab`) and 12 (`12a`..`12n`, LSP, build cache, MVS, generators, doc, watch/bench/fuzz, remote cache, scale) added **+77,215 lines (+38.4%)** to `charmc/src` and **+13,423 lines (+38.1%)** to `std`. Even against nearly 40% more code, the target boilerplate counts fell sharply across the codebase:

### Before / after counts (`charmc/src` and `std`, plus `examples/minecraft` after)

| Pattern (`tools/ergo_counts.py`) | `charmc` 11a | `charmc` 11v (`+11n-b`) | Change | `std` 11a | `std` 11v | `mc` 11v |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `lines` | 200,835 | 278,060 (`278,050`) | +38.4% | 35,222 | 48,645 | 11,138 |
| `functions` | 8,031 | 10,957 | +36.4% | 2,845 | 3,637 | 384 |
| `match` | 7,146 | 6,899 | -3.5% | 546 | 683 | 230 |
| `question` (`?`) | 24,761 | 38,106 | +53.9% | 1,250 | 1,760 | 650 |
| `coalesce` (`??`) | 4,525 | 4,906 (`4,890`) | +8.1% | 603 | 831 | 148 |
| `coalesce-return` (`?? return`) | 2,799 | 1,974 | -29.5% | 436 | 479 | 77 |
| `internal` (`?? return Err(Abort.Internal)`) | 1,773 | 214 | **-87.9%** | 0 | 0 | 0 |
| `release` (bare release statements) | 3,539 | 3,215 | -9.2% | 196 | 232 | 218 |
| `errdefer` | 1,667 | 950 | **-43.0%** | 55 | 54 | 80 |
| `defer-call` (`defer x.deinit()`) | 0 | 2,470 | new idiom | 0 | 52 | 83 |
| `ok-unit` (`Ok({})`) | 2,015 | 6 | **-99.7%** | 199 | 0 | 0 |
| `oom(` / `fn oom` | 2,713 / 43 | 105 / 1 | **-96.1% / -97.7%** | 0 / 0 | 0 / 0 | 0 / 0 |
| `none-empty` (`None => {}`) | 1,518 | 351 | **-76.9%** | 37 | 23 | 12 |
| `wild-empty` (`_ => {}`) | 641 | 424 | -33.9% | 8 | 8 | 1 |
| `ok-empty` (`Ok(_) => {}`) | 320 | 105 | **-67.2%** | 51 | 31 | 8 |
| `err-empty` (`Err(_) => {}`) | 18 | 16 | -11.1% | 8 | 3 | 4 |
| `arm-return` + `arm-continue-break` | 897 | 1,072 + 246 | +46.9% | 20 | 39 + 11 | 15 + 16 |
| `arm-match` (`=> match`) | 778 | 875 | +12.5% | - | 13 | 13 |
| `extract-tuple` | 126 | 86 | -31.7% | - | 70 | 2 |
| `bool-arm` (`P => true, _ => false`) | 334 | 40 | **-88.0%** | ~25 | 20 | 5 |
| `mem.eql(u8` / `mem.eql-literal` | 1,036 / 720 | 46 / 0 | **-95.6% / -100%** | 54 / 18 | 1 / 0 | 0 / 0 |
| `tag-const` (`const X: uN = <int>`) | 251 | 797 | +217.5% | 135 | 212 | 192 |
| `.get(as usize)` / `.get_mut(as usize)` | 590 / 143 | 894 / 228 | +51.5% / +59.4% | 1 / 0 | 2 / 1 | 0 / 0 |
| `u32.try_from(len)` | 278 | 376 | +35.3% | 0 | 0 | 0 |
| `NONE` / `== NONE` | 1,439 / 567 | 1,255 / 395 | -12.8% / -30.3% | 0 / 0 | 0 / 0 | 0 / 0 |
| `accessor fn` / `ck.ds()` | 125 / 1,170 | 0 / 0 | **-100%** | - | 6 / 0 | 0 / 0 |
| `Text` | 1,873 | 2,106 | +12.4% | 48 | 62 | 0 |
| `packed-key` / `Map(u64` | 87 / 77 | 44 / 44 | **-49.4% / -42.9%** | 0 / 2 | 0 / 3 | 1 / 3 |
| `[0]T = []` / `[0..0]` / `no_labels()` | 159 / 48 / 44 | 109 / 5 / 0 | **-31% / -90% / -100%** | 1 / 1 / 0 | 0 / 1 / 0 | 5 / 0 / 0 |
| `heap.page()` | 759 | 731 | -3.7% | 30 | 57 | 0 |
| `coalesce-&0` (`?? &0` / `?? 0`) | 402 | 58 | **-85.6%** | 65 | 23 | 10 |
| `+% 1` / `while i <` / `for i in 0..` | 1,967 / 1,346 / 30 | 3,483 (`3,467`) / 928 / 36 | +76.3% / **-31.0%** / +20% | 331 / 113 / 20 | 471 / 103 / 43 | 104 / 25 / 3 |
| `let _ =` | 721 | 1,139 | +58.0% | 101 | 145 | 119 |
| `copy-out` (`= *(..)`) | 1,096 | 788 | **-28.1%** | 39 | 50 | 8 |
| `name-arm` (`.Variant => "Variant"`) | 260 | 132 | **-49.2%** | - | 22 | 16 |
| `map_err` | 15 | 23 | +53.3% | 0 | 0 | 0 |
| `unlock` | - | 0 | - | - | 15 | 15 |
| `hand-back-arm` | - | 9 | - | - | 19 | 15 |
| `sort-fn` | - | 14 | - | - | 11 | 0 |
| `String.new` | - | 0 | - | - | 2 | 0 |
| `unsafe` | - | 271 | - | - | 993 | 0 |
| `closure-typed-params` | - | 1 | - | - | 8 | 3 |
| `closure-empty-captures` | - | 0 | - | - | 0 | 0 |
| `explicit-comptime-arg` | - | 9 | - | - | 4 | 0 |

### What collapsed and what genuinely remains

**Resolved across the tree:**
- **Error lifting & `?` on options (`11f`, `11g`):** `oom(` calls dropped `2,713 -> 105` (-96.1%, 1 remaining `fn oom`), `?? return Err(Abort.Internal)` fell `1,773 -> 214` (-87.9%), and `Ok({})` dropped `2,015 -> 6` (-99.7%, `11b`).
- **String equality, literal patterns & `pub mut` (`11h`, `11i`, `11j`, `11w`):** `mem.eql` against a literal dropped `720 -> 0` (-100%), `mem.eql(u8` `1,036 -> 46` (-95.6%), and `accessor fn` / `ck.ds()` went `125 / 1,170 -> 0 / 0` (-100%).
- **Pattern tests & `defer` (`11c`, `11d`, `11e`):** `bool-arm` fell `334 -> 40` (-88.0%), `None => {}` `1,518 -> 351` (-76.9%), `Ok(_) => {}` `320 -> 105` (-67.2%), and `errdefer` `1,667 -> 950` (-43.0%) as `defer x.deinit()` reached `2,470` call sites in `charmc`.
- **Flow facts (`11n` + `11n-phaseb`):** `coalesce-&0` (`?? &0` / `?? 0`) dropped `402 -> 58` (-85.6%) and `while i <` dropped `1,346 -> 928` (-31.0%), with `11n-phaseb` eliminating the remaining 16 `mem.index_of` `[k + 1..len]` slice fallbacks.
- **Map keys & `tag_name` (`11s`):** `packed-key` / `Map(u64` nearly halved (`87/77 -> 44/44`), and `.Variant => "Variant"` arms halved (`260 -> 132`).

**Remaining friction and unmigrated sites:**
1. **`charmc/src` list-backed ids vs `Arena` (`11l` migration):** While `charmc/src/support/ids.charmi` defines niche `distinct` ids, much of `charmc` (including Phase 12's new modules) still stores parallel `List`s with `NONE` (`1,255` uses, `395` `== NONE`), `.get(as usize)` (`894`), `.get_mut(as usize)` (`228`), and `u32.try_from(len)` (`376`), plus `788` copy-outs (`= *(..)`). Migrating those tables to `Arena(T, Id)` and `?Id` is mechanical cleanup (`11l` / port artifacts), not missing language support.
2. **Allocator-less helper functions (`heap.page()`):** `11t` migrated ~870 sites where an allocator was in reach, leaving `731` `heap.page()` calls in functions without an allocator parameter (`docs/backlog.md` `#8e` / `D-1793`).
3. **Integer constants in new code (`tag-const` `251 -> 797`, `+% 1` `1,967 -> 3,483`):** Phase 12 codegen/wire/ELF/Mach-O modules added protocol and binary encoding constants (genuine byte/opcode values rather than shadow tag enums) and wrapping counters (`N1`; no `+%=`).
4. **Remaining language & std ergonomics (re-ranked in `docs/backlog.md`, corroborated by the 405-line `tests/run/ergo_log_query.charmi` review, `D-1815`):**
   - Capturing closures in `sort_by` / `sort_by_key` (generic `comptime F: type` lacks an expected `fn` shape for `T0003`, `D-1782`) and `closure-typed-params` (`11x` reviews).
   - `Str` / `[]u8` ordering (`<` / `.cmp()`; `sa.name < sb.name` currently prints `T0006: == does not compare structs`) and `map.get(&"lit")` requiring `let k: Str = "lit"` before `&k` (`&"lit"` hits `T0001`).
   - `for x in list` direct iteration (currently requires `.as_slice()` / `.iter()`), `min(a.len, b.len)` loop-bound flow facts, `let .. else |other|` variant narrowing (`11e` reviews), per-field binding modes in `match &mut` (`11j` reviews), and `+%=` wrapping assignment.
   - Manual `deinit(self: Self)` `L0106` on `self.field.deinit()` (requires destructuring `self`, mitigated by `11aa`'s generated `deinit` / `std.meta.release_fields`).
   - Remaining unmigrated sites in `charmc`, `std`, and `examples/minecraft`: `214` `internal`, `105` `oom(`, `132` `name-arm`, `15` `unlock` in `minecraft` (`with_lock`), and `2` `String.new` in `std`.
