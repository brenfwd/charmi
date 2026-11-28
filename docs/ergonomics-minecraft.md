# Charmi ergonomics study: the Minecraft server as a real project

Date: 2026-11-07.  Corpus: `examples/minecraft/` (server `src/`, bots `bot/src/`; 25 modules, about 11,000
non-blank, non-comment lines).  Comparison only: `std/`, `docs/spec/index.md`, `docs/decisions.md`,
`docs/minecraft-writeup.md`.  Read-only study; nothing compiled.

This report deliberately builds on `docs/minecraft-writeup.md` (Phase 6.1's own write-up), which already covers the
*semantic* pain points (B0102 constructors, `@noescape`, `wait_any`, signals, JSON renames, `@concat`).  Those are
referenced, not repeated.  This study focuses on the *line-by-line texture* of the code: what a Rust / Zig / Go /
Swift developer would type, read and resent every day.

---

## 1. Executive summary (ranked)

The headline: **Charmi's guarantees are not the problem; the missing sugar around them is.**  Linearity, no-panic and
explicit errors pay for themselves (the write-up's leak / fuzz / soak numbers are real).  But the code that delivers
them is padded with mechanical ceremony that the compiler already has the information to write.  Roughly 1 line in
8 of the corpus is a release call, an empty `match` arm, an error re-wrap or a never-taken fallback.

| # | Recommendation | Kind | Evidence | Cost | Priority |
|---|---|---|---|---|---|
| 1 | **`defer <call>` for linear values**, with `errdefer`'s existing named-value / disarm rule but on *every* exit | checker (reuses the errdefer machinery, decisions.md:9993-10020) | 299 bare release statements; 143 `errdefer`s most paired with a tail `x.deinit()`; duplicated cleanup cascades (server.charmi:244-279, tick.charmi:1192-1199) | low-medium | **highest** |
| 2 | **Automatic error lifting on `?`** into a variant that wraps the source error (`Io(IoError)`), plus an `OutOfMemory` rule for `AllocError` | checker (typing of `?`) | 19 `Err(e) => return Err(X.Wrap(e))` ladders, 33 `map_err`, 14 hand-written adapter fns (`oom`, `oom_box`, `oom_chunk`, `proto`, `ior`, `nbt_error`...) used 64+ times | low | **very high** |
| 3 | **`let PAT = e else { diverge }`** and **`if PAT = e { }` / `while`** pattern tests (desugar to `match`) | parser + desugar | 62 `None => {}`, 55 `Ok(_) => {}`, 15 `Err(_) => {}`, 8 `_ => return Err(..)` arms; nested Option matches 3-4 deep in tick.charmi | low | **very high** |
| 4 | **`==` on payload-free enums** (and on `[]u8` via `mem.eql` semantics, or at least a lint pointing at `mem.eql`) | checker | `(a as usize) == (b as usize)` idiom; `WIRE: u32` magic tags instead of an enum (types.charmi:43-54); 3 hand-written `mem_eq`/`eq` copies | low | high |
| 5 | **Comptime toolkit in `std.meta`**: string concat/format/eq, `T.is(.Struct)`, a reflective struct constructor, and user field annotations | new comptime builtins + std | codec.charmi and std/json/derive.charmi each re-implement `is`, `same`, `eq`, `cat`, `drop`; `gen_decode` is a macro only because a struct cannot be built by reflection | medium | high |
| 6 | **Flow facts that survive conversions and container lengths** (`if i < xs.len()` proves `xs[i]` on a `List`; `x >= 0` proves `x as usize`) | range analysis | 47 never-taken fallbacks (write-up appendix), 18 `?? &0`, `if n < 36 { out[n] = .. }` guards, `(len as i64).bit_cast(u64) as usize` x6 | medium-high | high |
| 7 | **Partial `self` borrows / disjoint-field method receivers** so a method can hold `&mut self.players[i]` while calling a method that touches only `self.out` | borrow checker + signature syntax | tick.charmi: 26 re-lookups `self.players.get(i)`, 5 "extract a tuple to end the borrow" blocks, `to_viewers` copies targets into a temporary `List` to call `self.copy_to` | high | medium |
| 8 | Small sugar batch: `Ok()` for `Ok({})` (67 sites), discard-hand-back helper, callable closure without `var g = f`, `for (i, x) in xs.enumerate()` | parser / std | see 3.9 | low | medium |

Library-level wins (no language change) are in section 4; the biggest are `Result/Option` combinators that respect
linearity (`as_ref`, `ok_or`, `dispose_err`), a `Mutex.with(|x| ..)` scoped API, and making existing helpers
(`std.str.trim`, `std.mem.eql`, `std.math.to_be_bytes`, `b'x'` literals) discoverable, since the example re-implements
all four.

---

## 2. What already exists (checked against spec.md / llm.md before proposing)

Exists and used: `?` / `try`, `??` with diverging alternatives, `errdefer` (call form, named values disarmed when
consumed, L0202 when mixed), `map_err` / `map` / `is_some`, comptime `for`/`if`, `quote` macros with variadics,
`@field`, `T.fields`, `T.variants`, `Range(T, a, b)`, `.Variant` shorthand, `b'a'` byte literals,
`[x] ** N` repeat, `std.mem.eql`, `std.str.trim`, `std.math.to_be_bytes`, `for i in a..b`, closures with explicit
capture lists.

Does *not* exist (llm.md:31 lists them as absent): `if let`, `while let`, labels / labeled `break`, `undefined`,
`anytype`, `..=`; no `==` on enums/structs/slices (llm.md:103); `defer` may not mention linear values (L0201,
spec 4.6); no implicit error conversion with a named error enum (`?` accepts only `E`, llm.md:281); no struct
construction by reflection (codec.charmi:9-13); no comptime string concatenation without `unsafe` (write-up
proposal 6).

**Discoverability findings** (feature exists, example did not use it):

* `b'"'` etc.: 25+ magic byte comparisons (`c == 34`, `c == 91`, `c == 124`, `c >= 65 and c <= 90`) in
  version.charmi:57-138, types.charmi:119-238, offline.charmi:15, server.charmi:508, codec.charmi:79/96.
* `std.str.trim` (std/str.charmi:314) vs hand-written `trim` twice (main.charmi:224, server.charmi:505).
* `std.mem.eql` vs `mem_eq` in main.charmi:157 and bot/main.charmi:44 (tick.charmi *does* use `mem.eql`).
* `std.math.to_be_bytes` vs `put_be32` / the 5-byte header built by shifts (anvil.charmi:155, 663-669).
* `errdefer` covers `return Err(..)`, yet server.charmi:244-279 releases `l`, `rx`, `key` by hand on four early
  returns (each arm repeats the previous arm's cleanup plus one).
* `.Variant` shorthand: 175 match arms spell `Enum.Variant` in full (formatter or D-075's line-start rule may be
  pushing people there).

---

## 3. Pattern inventory, with proposals

Each subsection: the pattern, citations, numbers, then the proposal (before/after, guarantees, cost, priority).

**Status, audited 2026-11-28.**  The patterns and counts are the 2026-11-07 snapshot of the corpus; each subsection ends
with a *Status* line saying what the language has since done.  Proposals 1-4 and 8 landed (2026-11-10..22) in the
installed charmc e02de03 too; 5 and 6 are partly done, 7 was rejected.  Diagnostic codes were renumbered since the
study (a `defer` whose values are consumed on only some paths is now L0002, not L0202).  Linear values are never
released implicitly: every release is written, now once, by `defer var`.

### 3.1 Release ceremony for linear values

**Pattern (at the study).**  Every linear local is released explicitly on every path.  `defer` was forbidden for linear
values (L0201), so the only tool was `errdefer` (error exits) plus a hand-written release on the success path, and manual repetition
on early `return`s that are not errors.

* 299 bare release statements (`x.deinit()`, `.close()`, `.join()`, `.unlock()`, `.free_empty()`), 143 `errdefer`s.
* `errdefer buf.deinit()` ... `buf.deinit()` pairs: bot/client.charmi:218-231 (`status_ping`), anvil.charmi:550-572
  (`decode_payload`: three errdefers, three tail releases), anvil.charmi:467-505 (`read_section`: `palette.deinit()`
  written three times).
* Early non-error returns duplicate releases: tick.charmi:1170-1245 `visibility_of` writes `show.deinit();
  hide.deinit()` twice; tick.charmi:852-891 `recenter` writes `unload.deinit()` twice; server.charmi:633-636
  `handle` exists only to release `buf` after calling `handshake`.
* Cleanup cascades: server.charmi:244-279

```
    var l = match Listener.from(listener) {
        Ok(l) => l,
        Err((_, back)) => { back.close(); rx.close(); return Err(NetError.Init) },
    }
    let wake = match l.local_addr() {
        Ok(a) => wake_addr(&a),
        Err(_) => { l.close(); rx.close(); return Err(NetError.Init) },
    }
    ... ServerKey.generate ... Err(_) => { l.close(); rx.close(); return Err(NetError.Init) }
    ... Scheduler.init ...      Err(_) => { drop_key(key); l.close(); rx.close(); return Err(NetError.Init) }
```

* Mutex guards: 17 `g.unlock()` (server.charmi:378, 386, 397, 622, 693, 1000 ...).

**Proposal 1: `defer <call>` accepts linear values, with `errdefer`'s rule.**  Allow the call form `defer x.deinit()`
(one call, like `errdefer`).  It names the linear values its call moves.  At *every* scope exit (normal end, `return`,
`break`, `continue`, `?`), if all named values are live it runs; if all were consumed it is disarmed; a mix is
L0202 (now L0002).  This is exactly the machinery decisions.md:9993-10020 already implements for `errdefer`, minus the
"error exits only" filter.

```
// before (bot/client.charmi:216-231)
    var c = BotConn.connect(n, opts.addr, alloc)?
    errdefer c.disconnect()
    var buf = List(u8).init(alloc)
    errdefer buf.deinit()
    ...
    buf.deinit()
    c.disconnect()
    Ok({})

// after
    var c = BotConn.connect(n, opts.addr, alloc)?
    defer c.disconnect()
    var buf = List(u8).init(alloc)
    defer buf.deinit()
    ...
    Ok()
```

```
// before (tick.charmi:1170-1245): two release sites, one per exit
// after
    var show = List(i32).init(self.alloc)
    defer show.deinit()
    var hide = List(i32).init(self.alloc)
    defer hide.deinit()
    let id = match viewer { Some(id) => id, None => return }
```

```
// before (server.charmi:244-279) four cascading arms
// after
    errdefer rx.close()                       // or defer, disarmed when the router closure takes rx
    var l = Listener.from(listener).map_err(|(_, back)| { back.close(); NetError.Init })?
    errdefer l.close()
    let wake = wake_addr(&l.local_addr().map_err(|_| NetError.Init)?)
```

Guarantees: unchanged.  Linearity stays explicit: the consumer is named at the point of creation, every value still
has exactly one consumer on each path, and the checker still reports L0202 when ownership is ambiguous.  No implicit
drop (unlike Rust's `Drop`), so the "the compiler never drops implicitly" principle holds; the user wrote the call.
Interaction with returns: a value returned or moved (`Ok(c)`, `xs.try_push(c)`) is consumed before the defer runs,
so the defer disarms, exactly as `errdefer` already does for `f.close()?`.  Stack bound / P0202: same as errdefer.

Cost: low-medium.  Lowering already copies errdefers per exit and pools temporaries (decisions.md:9983-9992); the
change is to emit the copy at non-error exits too and lift L0201 for the call form only (the block form `defer { }`
can keep L0201).  Priority: **highest**: affects nearly every function that owns a resource, in std as well.

Open design point: should the plain `defer` call form run before or interleaved with errdefers?  Zig's order
(reverse declaration) is already used; keep it.

**Status: landed** (spec 4.6; `defer <call>` 2026-11-10).  `defer x.deinit()` takes linear values and disarms where
`x` was consumed.  Since 2026-11-22 the pair `let x = T.init(a)` + `defer x.deinit()` is one line,
`defer var x = T.init(a)` (`defer let`, `errdefer var` too; the release is the type's `@release` method, else
`deinit`).  The "after" blocks above are today's code with that spelling (`defer var buf = List(u8).init(alloc)`);
`defer { .. }` block form and a hand-written release next to a `defer` (legal, disarms it; L0203/L0204 warn when dead)
follow spec 4.6.  Still no implicit drop.

### 3.2 Error re-wrapping

**Pattern.**  A function returning a named error enum cannot `?` a sub-error; each site re-wraps.

* 19 sites of the form `Err(e) => return Err(ConnError.Io(e))`: conn.charmi:291, 297, 328, 413, 494, 843;
  bot/conn.charmi:153, 216, 243, 297, 316; online.charmi:62; session.charmi:185, 207; anvil.charmi:559 ...
* 14 adapter functions, all the same three lines:
  conn.charmi:129 `proto`, :131 `oom`; anvil.charmi:108 `nbt_error`, :115 `oom`, :246 `poom`, :511 `oom_box`, :541
  `oom_chunk`, :720 `ior`; nbt.charmi:123 `oom`; session.charmi:91 `oom`; bot/conn.charmi:68 `oom`, :75 `proto`;
  bot/client.charmi:235 `proto` (a second copy in the same package).  64 call sites of `oom*` alone.
* `oom_box` and `oom_chunk` exist only because the adapter is monomorphic (`AllocError!void`); a generic version
  would need a type parameter at every call.
* Error-classification ladders that are really a mapping table: server.charmi:875-890 (`AuthError` ->
  `Reason`/`ConnError`), :909-915 (`SessionError` -> ...).

```
// before (conn.charmi:281-299)
        let n = match self.conn.read(buf) {
            Ok(0) => return Err(ConnError.Closed),
            Ok(n) => n,
            Err(IoError.WouldBlock) => { check(w)?; return Ok(false) },
            Err(IoError.Interrupted) => { check(w)?; return Ok(false) },
            Err(e) => return Err(ConnError.Io(e)),
        }
        ...
        match &mut self.dec {
            Some(d) => match d.update_in_place(got) {
                Ok(_) => {},
                Err(e) => return Err(ConnError.Crypto(e)),
            },
            None => {},
        }
        ...
        oom(self.inbound.extend_from_slice(got))?

// after (proposals 2 + 3)
        let n = match self.conn.read(buf) {
            Ok(0) => return Err(.Closed),
            Ok(n) => n,
            Err(.WouldBlock | .Interrupted) => { check(w)?; return Ok(false) },
            Err(e) => return Err(e),          // lifted into ConnError.Io
        }
        if Some(d) = &mut self.dec { d.update_in_place(got)? }   // lifted into ConnError.Crypto
        self.inbound.extend_from_slice(got)?                    // AllocError -> ConnError.OutOfMemory
```

**Proposal 2: lifting on `?` and `return Err(e)`.**  When the function's error type `F` is a named enum and the
operand's error type `E` differs, `?` is accepted if `F` has **exactly one** variant whose single payload type is
`E` (`Io(IoError)`); it wraps into that variant.  Additionally, `AllocError.OutOfMemory` lifts to a payload-free
variant named `OutOfMemory` if `F` has one (spec 5.4 already requires every allocating function's error to have
such a variant, so this rule is already the documented convention).  Optionally make it opt-in per variant
(`Io(IoError) @from`), which keeps the rule local and readable; I recommend the opt-in form to avoid surprising
lifts when two variants could match.

**Status: landed** as opt-in `@from` on the variant (`@from Io(IoError)`, `@from(AllocError) OutOfMemory`,
`@from(AllocError, None) Internal`; 2026-11-10/11), the form recommended below; `.map_err(E.V)?` covers the rest.

Guarantees: none weakened.  Errors are still values, still visible in the signature; no information is dropped
(the source error is the payload).  Hand-back errors `(E, T)!R` must *not* lift silently (the linear `T` would be
lost); they keep needing a match or `errdefer` disarm, which the checker already enforces (L0004).  Cost: low (one
rule in `?` typing, one in `return Err` coercion; the inferred-set widening already does the analogous thing for
`!T`).  Priority: **very high**.

### 3.3 Matching to unwrap: no pattern-test syntax

**Status: landed** (2026-11-10), spelled `let PAT = e else { .. }` and `if e is PAT { .. }` / `while e is PAT`
(`is` binds in `if` / `while` and `and` chains; `if let` / `while let` stay absent).  A linear non-matching variant is
named: `else |other| { other.deinit()  return .. }`, `other` narrowed to the non-matching variants.  The snippets
below are the before-forms and the proposal's spelling.

**Pattern.**  Every Option/Result test is a full two-armed `match`, frequently with an empty arm, frequently
nested.

* 62 `None => {}`, 55 `Ok(_) => {}`, 15 `Err(_) => {}`, 8 `_ => return Err(..)`, 403 `match` keywords in total.
* Nested 3 deep for a one-line effect, tick.charmi:726-736:

```
            PlayIn.KeepAlive(k) => match self.players.get_mut(i) {
                Some(p) => match p.keep_alive {
                    Some(want) => {
                        if want == k {
                            p.keep_alive = None
                        }
                    },
                    None => {},
                },
                None => {},
            },
```

* "Expect one variant or fail", 8 sites: server.charmi:651-654, 776-779, 806-809, 990-993:

```
    let start = match login_in(pid, buf)? {
        LoginIn.Start(s) => s,
        _ => return Err(ConnError.Proto(ProtoError.OutOfRange)),
    }
```

* `movement` (tick.charmi:1125-1157) is 32 lines for "for each ready player, broadcast up to two optional
  packets".
* Helpers that exist only to avoid a match: server.charmi:328 `key_ref` (an `as_ref`), :335 `drop_key`.

**Proposal 3: `let PAT = e else { .. }` and `if PAT = e { .. } [else ..]` / `while PAT = e`.**  (Spelling is open:
Rust's `if let`, Swift's `if case`, or `if e is PAT`.)  Both desugar to `match` and so inherit every check.

```
// after
    let LoginIn.Start(start) = login_in(pid, buf)? else { return Err(.Proto(.OutOfRange)) }

            PlayIn.KeepAlive(k) => if Some(p) = self.players.get_mut(i) {
                if p.keep_alive == Some(k) { p.keep_alive = None }     // needs == on ?i32 (3.4)
            },
```

Linearity: the subtle case is a **linear scrutinee whose non-matching variants carry linear payloads**.  `let-else`
would silently drop them.  Rule: the `else` block is allowed only if every non-matching variant is free (a
`?Profile` whose `None` carries nothing is fine; `LoginIn` is fine), otherwise the user binds it:
`let Ok(x) = r else |other| { other.deinit(); return .. }` or uses `match`.  This is a checker rule (L0001 at the
`else` otherwise), not a weakening.  `if PAT = e` without `else` on a linear scrutinee has the same rule.  Cost: low
(parser plus HIR desugar).  Priority: **very high**; it is also the single most "foreign-feeling" omission for
Rust/Swift users (llm.md lists `if let` among things LLMs get wrong).

### 3.4 No equality on enums and slices; magic numbers

**Status: landed** (2026-11-10): `==` / `!=` work on payload-free enums, `?T`, `[]T`, `Str`, `String` and arrays; use
`enum(u8)` with discriminants (`as u8`, `try_from`) for wire codes (idioms D2) and `b'x'` for byte constants.

* `(self.state as usize) == (ProtoState.Handshake as usize)` conn.charmi:303; `(v.payload.STATE as usize) !=
  (E.STATE as usize)` codec.charmi:472; `(T.kind_of as usize) == (k as usize)` codec.charmi:37 and
  std/json/derive.charmi:51.
* Because enums cannot be compared at comptime easily, wire kinds are `u32` constants (`W_VARINT: u32 = 1` ...
  `W_SLOT: u32 = 12`, types.charmi:43-54) with `WIRE` consts on each type: a hand-rolled enum.
* NBT tags are `u8` constants (`nbt.TAG_INT`, `TAG_STRING` ...), compared with `!=` (anvil.charmi:402).
* Slices: `mem_eq` re-implemented (main.charmi:157, bot/main.charmi:44, codec.charmi:39).
* Byte literals unused (see section 2): `c == 58` for `':'`, `c == 47` for `'/'` (types.charmi:226-238).

**Proposal 4: `==`/`!=` for payload-free enums** (D-078 revisited), including `?E` / `?int` where the payload has
`==`, and for `[]T`/`[N]T` of `==` types (lowered to `mem.eql`).  Guarantees: none affected (free values, no
allocation, cannot panic).  Cost: low.  Priority: high (cheap; removes casts and enables real enums for wire
kinds).  Plus a **lint** (W-code) for comparing a `u8` with an integer literal in the printable ASCII range when a
`b'x'` would do, or simply a formatter/LSP quick fix.

### 3.5 Metaprogramming scaffolding that every derive re-writes

**Status: partly landed.**  `meta.tag_name`, `std.meta.text.fmt` (types shown by name), `A == B` / `T.kind_of == .K`
in `comptime if`, and `@compile_error` typed `never` replace the private `cat` / `same` / `is` / `drop` helpers
(idioms M3, G5).  Still open: a reflective struct constructor (5c), user field annotations (5d), comptime type
construction (docs/backlog.md "Language ergonomics").

The *design* of the codec is excellent: packets are plain structs and encode/decode/dispatch are generated
(login.charmi is 104 lines of pure declarations).  But the generator itself fights the comptime environment:

* Helpers duplicated between codec.charmi:35-120 and std/json/derive.charmi:48-80: `same`, `is`, `eq`, `cat`
  (with `unsafe` raw pointer writes), `seen_has` (a `|`-separated string used as a set, because there is no comptime
  list of types), `drop` (a generic disposer with an `unsafe { mem.leak }` after `@compile_error`).
* Error messages built with 4-level `cat(cat(cat(..).0 ..).0 ..).0` (codec.charmi:474-481), each `cat` returning a
  `([]u8, comptime_int)` tuple for a reason the reader cannot see.
* `decode` is a `quote` macro (`gen_decode`, codec.charmi:303-334) only because reflection can read a struct but not
  build one.
* `put_value` (codec.charmi:153-200) is a 15-arm `comptime if same(F, u8) ... else if same(F, i8)` ladder: a type
  switch.
* Per-packet metadata repeated by hand: `ID` / `STATE` / `SERVERBOUND` on 57 structs (171 lines) plus the parallel
  ids.charmi (133 lines); `WIRE` on each wire type; JSON field names forced to camelCase (server.charmi:685,
  `enforcesSecureChat`).

**Proposal 5 (comptime toolkit).**
(a) `std.meta` gets `concat`, `fmt` (the existing `fmt` macro, usable at comptime returning `[]u8`), `eql`,
    comptime `List`/`Set` of types (so `seen` is a set, not a string).  Write-up proposal 6's `@concat` is the
    minimum.
(b) `T.is(.Struct)` / `T == U` usable directly in `comptime if`, and a **`comptime match` on types**:
    `comptime match F { bool => .., u8 => .., String => .., else => .. }`.
(c) A reflective constructor: `@init(P, |f| expr_for_field(f))` or `meta.build(P, values_tuple)`, so `decode` is an
    ordinary generic function; the macro remains available for genuinely syntactic tasks.
(d) **User field / type annotations readable by reflection**: `@json(name = "enforcesSecureChat") pub enforces:
    bool`, `@wire.packet(id = ids.LOGIN_SB_START, state = .Login, dir = .In)`.  Generalises write-up proposal 4 to all
    derives (JSON, wire, NBT, CLI options).
(e) `@compile_error` typed `never` (write-up proposal 6) so `drop` needs no `unsafe`.

```
// before (codec.charmi:474-481)
                @compile_error(
                    cat(cat(cat("mc.proto.codec: `", v.payload.name).0,
                            "` is not a serverbound packet of the state of `").0,
                        cat(E.name, "`").0).0)
// after
                @compile_error(meta.fmt("mc.proto.codec: `{}` is not a serverbound packet of the state of `{}`",
                                        v.payload.name, E.name))
```

Guarantees: all comptime; generated code is still fully checked (spec 6.4).  Cost: medium (new comptime builtins,
attribute syntax and reflection surface).  Priority: high: derive-style codegen is *the* way Charmi intends users to
avoid serialization boilerplate, and right now each derive author pays the scaffolding cost again.

**Optional (lower priority):** comptime *type construction* (`@Type`-like), which would let `PlayIn` (the owned twin
of `PlayRead`, server.charmi:1340-1400 conversion, msg.charmi) be derived as `Owned(PlayRead)`.  The write-up flags
the view/owned twins as recurring.  Expensive; listed as an open question.

### 3.6 Proof-obligation noise

**Status: partly landed** (idioms N1, N2).  After `x >= 0`, `x as usize` is accepted; `i < xs.len()` proves `xs[i]`
on a `List`, `Deque`, `Str` and `String`; `for (i, x) in xs.enumerate()` and `i += 1` under `i < n` need no fallback.
Range facts through `try_from` / `truncate` and loop-invariant / multi-index list facts remain open (backlog #6).

Quantified by the write-up's appendix: 236 `??`/`.get(`/`checked_` sites, of which 47 are fallbacks the compiler
cannot prove untaken.  Typical shapes:

* `*(s.get(i) ?? &0)` with `i` bounded by the loop: 18 `?? &0` sites (server.charmi:508-509, main.charmi:225-227,
  online.charmi:66, session.charmi:238, conn.charmi:300).
* Write guards that are dead code: `if n < 36 { out[n] = 45 }` (types.charmi:102-110), `if i < 16 { .. }`.
* `let shift: Range(u32, 0, 64) = if sh < 64 { sh } else { 0 }` (anvil.charmi:494) to feed a shift.
* Sign checks not carried into conversions: `if len < 0 { return Err } let n = (len as i64).bit_cast(u64) as usize`
  (conn.charmi:331-332; 6 sites).
* `let slot: Range(u8,0,9) = match u8.try_from(s) { Some(v) => if v <= 8 { v } else { 0 }, None => 0 }` inside an
  `if s >= 0 and s <= 8` (tick.charmi:747-752): the check is written three times.
* `while i < xs.len() { let p = xs.get(i) ?? return None ...; i = i +% 1 }` (19 `while i < ..len` loops, e.g.
  tick.charmi:352-360 `find`) instead of `for`, plus 265 `+%`/`-%` (wrapping chosen to dodge P0101 on counters that
  cannot overflow).

**Proposal 6: stronger flow facts.**
(a) A dominating `x >= 0` (or `x > 0`) makes `x as usize` / `as u64` a legal widening for signed `x` (it is
    lossless on that path).  (b) `i < xs.len()` (method call on a `List`/`String` not mutated in between) proves
    `xs[i]`, as it already does for arrays and slice `.len`.  (c) Range facts survive `try_from` / `truncate` (D-402
    noted their loss).  (d) `for (i, x) in xs.enumerate()` and `for i in xs.indices()` yielding `xs.Index`, so the
    common loops need no proof at all.  (e) A loop counter bounded by a `< len` condition may use `+= 1`
    (the range analysis knows `i < len <= usize.MAX`); this alone removes most of the 265 wrapping ops.

Guarantees: strengthens (fewer fake fallbacks that would hide real logic errors if ever taken).  Cost: medium-high
(range analysis through method calls needs a purity/no-mutation fact for `len()`).  Priority: high: this is the
noise that makes Charmi code look unlike any other language.

### 3.7 Borrow workarounds: index-and-relookup

**Status: proposal 7 rejected** (disjoint-field receivers `self: &mut Self.{a, b}` were measured and dropped).  The
"cheaper interim" below is the rule: the sub-struct pattern, idioms L4.

`Game` (tick.charmi) keeps players in `List(Player)` and every handler takes `i: usize`, because holding `&mut
Player` blocks calling any other `&mut self` method (`emit`, `push`, `to_viewers`):

* 26 `self.players.get(i)` / `get_mut(i)` in tick.charmi; each has a `None` arm for an index that was just found.
* 5 "extract a tuple to end the borrow" blocks: `let (id, pending, px, py, pz) = match self.players.get(i) {..}`
  (tick.charmi:788), `let (id, sync) = ...` (:827), `let (id, moved, cx, cz) = ...` (:854).
* `to_viewers` (tick.charmi:392-406) builds a temporary `List(ConnId)` of targets, then loops again to call
  `self.copy_to`, because `for p in self.players.as_slice()` borrows `self` while `copy_to` needs `&mut self`.  It
  allocates on every broadcast (3.7 million in the soak).
* `visibility_of` (:1170) collects `show`/`hide` lists for the same reason.
* `find` is linear search; with `ConnId` already a `Slab` key elsewhere (msg.charmi), the `usize` index is a second
  identity.

**Proposal 7: disjoint-field receivers.**  Let a method declare which fields it touches:
`fn push(self: &mut Self.{out, stats}, to: ConnId, bytes: List(u8))`.  The checker then allows
`let p = self.players.get_mut(i)?; self.push(p.id, ..)` because `players` and `{out, stats}` are disjoint.  (Rust's
"view types" proposal; Charmi's explicit, whole-program style makes it more tractable.)  A cheaper interim:
the checker already splits borrows of *fields* within one function; recommend in the user docs (docs/getting-started.md) the "pass the
sub-struct" pattern (`Outbox` holding `out`, `stats`, `alloc`, passed as `&mut self.outbox`) and use it in the
example.

Guarantees: sound as long as the field set is part of the signature (checked against the body).  Cost: high (new
receiver form, call-site borrow splitting, LSP/hover).  Priority: medium: frequent in stateful game/server code,
but there is a library/structural workaround.

### 3.8 Hand-backs and discarded results

**Status:** no `or_dispose` / `or_else_back` in std today; a hand-back `(E, T)!R` is still matched, or disarmed with
`errdefer`, and `let _ =` on a plain integer result is not needed (no `T0905`, getting-started 10).

* 43 `Err((_, back)) => back.deinit()` / `.join()` / `m.deinit()` arms (server.charmi:465-468, 571-574, 594-596;
  tick.charmi:364-368; main.charmi:205-209 ...).
* 109 `let _ = ...` (mostly `let _ = self.kicks.push(..)`, `let _ = counter.fetch_add(..)`), and
  `match targets.push(x) { Ok(_) => {}, Err(_) => {} }` (tick.charmi:399-402) for the same thing written longer.
* `match acceptor { Ok(h) => h.join(), Err((_, f)) => { var g = f; g() } }` (server.charmi:303-314): a linear
  closure must be rebound to `var` to be called.

Proposals (mostly library, section 4): `r.or_dispose()` on `(E, T)!R` when `T` is disposable (consumes the
hand-back with its `deinit`), `r.or_else_back(|back| back.join())`; allow calling a linear closure value directly
(`f()` consumes `f`), a checker fix.  Consider making fetch_add's result not T0905-relevant (it is a plain integer,
not `E!T`: so the `let _ =` there is self-imposed style; worth a style-guide line).

### 3.9 Small sugar

**Status:** `Ok()` for `Ok({})` landed (2026-11-10), as did `for (i, x) in xs.enumerate()`; `[N]T` with a `const N`
works (probed 2026-11-28); `@noescape` is the answer to the long parameter lists (idioms L5).

* `Ok({})`: 67 sites.  Accept `Ok()` for `E!void`.  Parser-only.
* `[[0u8] ** 16] ** 12` and parallel arrays in `Roster` (server.charmi:139-178) where `[12]Entry` with a
  `Default`-like zero would be clearer; `Roster` also hardcodes `12` five times although `SAMPLE_MAX = 12` exists
  (server.charmi:132): verify that `[SAMPLE_MAX]T` works and say so in llm.md; if it does not, that is a bug-level
  gap.
* Long repeated parameter lists: `(c: &mut Connection, ctx: Ctx, id: u64, seat: &mut Seat, w: &Wait, buf: &mut
  List(u8))` on 7 functions of server.charmi (636-1000).  A struct would do, but the B0102/D-415 rules about
  `&mut List` inside structs (write-up) push people to loose parameters.  Write-up proposal 1 (`@noescape`) is the
  real fix.
* Option-based CLI parsing (main.charmi:85-150, 11-way `if mem_eq(a, "--x")` chain plus a separate `takes_value`
  list that must be kept in sync): with 3.5(d) annotations this becomes a derived `cli.parse(Config)`.
* Fully qualified enum arms (175): encourage `.Variant` (formatter could normalise when the scrutinee type is
  known).

---

## 4. Library-level items (std; no language change)

1. **Linear-aware Option/Result helpers**: `opt.as_ref()` / `as_mut()` (server.charmi:328 `key_ref`), `opt.consume(|x|
   x.deinit())` / `mem.dispose_opt` (server.charmi:335 `drop_key`), `opt.ok_or(e)` (lazy; write-up lists `opt ??
   Err(e)` as T0001 met in practice), `r.or_dispose()` / `r.or_else_back(f)` for hand-backs, a generic
   `mem.dispose(T, x)` that covers `?T` (codec.charmi:285 `drop`).
2. **Scoped locking**: `mutex.with(|g| ...)` / `fiber.with_lock(m, |x| ...)`, returning the closure's value; removes
   the 17 manual `unlock`s and the risk of holding across a park.  (With proposal 1, `defer g.unlock()` also works.)
3. **`std.meta` comptime helpers** (3.5a-b), shared by std.json and user derives; move codec/json's private `is`,
   `same`, `eq`, `cat` there.
4. **Byte and ASCII helpers**: `ascii.is_alpha/is_digit/is_alnum`, `str.trim_bytes` in an obvious place
   (offline.charmi:15 checks `[A-Za-z0-9_]` with six numeric comparisons), `List.resize(n, v)` / `push_n` instead of
   `extend_from_slice(&[0u8] ** 8192)` (anvil.charmi:632), `List.put_be(at, x)` / `Writer.put_be32`.
5. **Small CLI argument parser** (`std.cli` or a reflective `args.parse(Config)` once annotations exist).
6. **A shared immutable buffer** (`Rc`-free, e.g. an `Arc`-like `Shared(List(u8))` or refcounted slab entry) for
   broadcasts (write-up: 168 million per-player copies in the soak).
7. **A `Packet`-metadata helper**: `pub const META = proto.packet(ids.X, .Login, .In)` instead of three consts,
   and `ids` co-located or generated from the same table.
8. **`std.collections.List.find` / `position(|x| ..)`** and `iter().enumerate()`, so `Game.find` (tick.charmi:352)
   and the 19 manual index loops go away.
9. Documentation: a "Charmi for Rust developers" table in llm.md mapping `if let`, `?` with `From`, `Drop`, `==`
   to their Charmi idioms *as they exist today* (`match`, `map_err`, `errdefer`, `mem.eql`, `b'x'`), since the
   example itself missed four existing helpers.

---

## 5. Keep as-is (genuinely good)

* **Declarative packets + comptime codec.**  login.charmi/configuration.charmi/play.charmi are almost pure data;
  encode is a `comptime for` over fields; dispatch is a generated `match`.  This beats hand-written serde in Go and
  matches Rust's serde for the common case, with no proc-macro crate.  Keep; just make the generator's own code
  cheaper (3.5).
* **`errdefer` with named-value disarm and L0202.**  The best idea in the error-handling design; it is the basis for
  proposal 1, not something to replace.
* **`??` with diverging alternatives** (`?? return Err(..)`, `?? break`, `?? usage(env, "..")`): concise and honest;
  main.charmi's option parsing reads well because of it.
* **Containers store their allocator.**  Only 32 of 484 functions take an allocator parameter; "allocator plumbing
  through every call" (the Zig complaint) is **not** a problem here.  Keep spec 6.2's rule (user decision 2026-10-30).
* **Linear connections + blocking fibers.**  Every connection ends in exactly one `disconnect`; the write-up's
  measurements back it.  The `session()` shape in bot/client.charmi:246+ is idiomatic and pleasant.
* **`Range` types** for proof-carrying indices (`block_index`, `palette_bits`) are elegant where used; the problem
  is only that ordinary loops do not produce them (3.6).
* **Hand-back `try_` APIs**: honest; keep the semantics, add helpers (section 4).
* **T0905 for unused `E!T`**: right default.
* **No implicit `Drop`**: keep; proposal 1 gives the ergonomics without giving up "every consumption is written".

---

## 6. Open questions for the language designer

1. `if let`/`let-else` were left out deliberately (llm.md:31).  Was the reason linearity of non-matching variants?
   Is the "else must bind or all others free" rule (3.3) acceptable?
2. For proposal 1: is there a reason L0201 must cover the *call* form once named-value disarm exists?  The
   decisions log (decisions.md:10020) keeps L0201 "unchanged" without stating a reason.
3. Error lifting (3.2): implicit (unique wrapping variant) or opt-in (`@from` on the variant)?  And should `AllocError
   -> OutOfMemory` be a blanket rule given spec 5.4 already mandates the variant?
4. D-078 (no `==` on enums): what does it protect?  Payload-free enums seem safe; enums with payloads could stay
   excluded.
5. Field/type annotations readable by comptime reflection: is a general attribute syntax acceptable, or should each
   derive keep using marker consts (`WIRE`, `ID`)?
6. Disjoint-field receivers vs. "split your struct" guidance: which does the language want to bless for stateful
   application code (game state, servers, compilers: charmc will hit the same `self.nodes[i]` pattern)?
7. Should range analysis reason through `List.len()` (needs a "no mutation between test and use" fact), or should
   the answer be iterators that yield proven indices?
8. Comptime type construction (deriving owned twins of view types): in scope before self-hosting freezes the design,
   or permanently out?

---

## Appendix: counts (grep over `src/` and `bot/src/`, tests included unless noted)

| Pattern | Count |
| --- | ---: |
| functions | 484 |
| `match` | 403 |
| bare release statements (`.deinit()`, `.close()`, `.join()`, `.unlock()`, `.free_empty()` alone on a line) | 299 |
| `+%` / `-%` / `*%` | 265 |
| `errdefer` | 143 |
| `let _ =` | 109 |
| `Ok({})` | 67 |
| `oom*(` adapter calls | 64 |
| `None => {}` | 62 |
| `[x] ** N` array inits | 59 |
| `Ok(_) => {}` | 55 |
| `Err((_, back))`-style hand-back arms | 43 |
| `map_err` | 33 |
| functions taking an allocator | 32 |
| `w: &Wait` parameters | 27 |
| `self.players.get*` in tick.charmi | 26 |
| `Err(e) => return Err(Wrap(e))` | 19 |
| `while i < xs.len` loops | 19 |
| `?? &0` | 18 |
| `.unlock()` | 17 |
| `Err(_) => {}` | 15 |
| hand-written error adapter functions | 14 |
| `_ => return Err(..)` | 8 |
| non-blank, non-comment lines | 11,031 |
