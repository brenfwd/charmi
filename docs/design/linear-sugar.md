# Declarative linear and typestate sugar

Spec: section 4 (4.1–4.9) and section 7.3.

## Problem

Charmi already enforces true linearity: a `linear` value is never implicitly dropped (`L0001`/`L0002`).  In a large
typestate-heavy application — Tuff (`~/source/tuff/charmi`, 551 modules, ~65 `*-drop-is-refused` / `*-cannot-be-forged`
repros) — this catches real conservation and protocol bugs (lost item stacks, unclosed save barriers, forgotten backup
holds, dropped window handles).

Recent work already eliminated several early workarounds:
- Flow-sensitive assignment into `None`-known `?Linear` slots, `std.mem.fill`, `[None] ** N`, and array/slice
  `take(i)` / `swap(i, j)`.
- `pub(test)` visibility on items, fields, and enum variants (`MintReason.Test`, `BurnReason.Test`).
- `drain_into` across all 9 std containers (`List`, `SmallList`, `Deque`, `Slab`, `PriorityQueue`, `Set`, `Map`,
  `Channel`, `Rx`), `Shared.deinit_with`, container-specific `C0005` help, and `N0004` `deinit` quick fixes.
- `?T` forwarding of zero-extra-argument void release methods (`w.ack()` on `?Written`).

Four concrete ergonomics gaps remain across Tuff's ~30 linear protocol and token types:

1. **Forging prevention forces `seal: u8` and getter boilerplate.**  Charmi's `pub` fields on a linear struct are
   already read-only outside the defining module (`pub mut` is required for mutation; spec 7.3).  Yet making every
   field `pub` lets any caller construct `Written { epoch: 99, backed: true }`.  To keep construction private, Tuff
   makes all fields private, adds a dummy `seal: u8` field (13 types, 56 occurrences across `journal.charmi`,
   `stack.charmi`, `backup.charmi`, `entities.charmi`, `containers.charmi`), writes `seal: 0` in every constructor and
   `seal: _` in every destructure, and writes 25+ boilerplate read-only getters (`pub fn epoch(self: &Self) u64 {
   self.epoch }`).  Enums like `LandOutcome` have no way to allow external `match` while preventing external
   construction of `LandOutcome.Landed(...)`.
2. **`L0001`/`L0002` diagnostics miss multi-parameter and cross-type consumers.**  `release_method` only recognizes
   methods with `params.len == 1` (`fn m(self: Self)` with no extra parameters, skipping `into_*`).  Almost every
   Tuff protocol type consumes `self` with arguments (`Stack.burn(self, led, why)`, `Ticket.land(self, j)`,
   `Round.finish(self, j)`, `Hold.release(self, h)`, `Window.into_shut(self, lights, reply)`) or is consumed by another
   type in the same module (`Ledger.init(boot)`, `Window.closed_by_world(self, proof)`).  Dropping any of them prints
   generic help (`consume x (pass it by value, return it, or destructure it)`) — even falsely suggesting destructuring
   to foreign callers where destructuring is `L0005`!
3. **Asserting/freeing an empty linear container still takes a 12-line drain loop.**  Tuff repeats `free_empty_stacks`,
   `free_empty_list`, `free_empty_map`, and `free_empty_cells` (draining into a `loop`/`match` just to call
   `empty.free_empty()` when the caller expects zero items).
4. **Multi-state protocols repeat the same structural skeleton.**  A 2–7 state protocol like `journal.charmi` repeats
   `pub const State = @sealed linear struct { ... }` and field unpacking across transitions.

## Evaluation of candidate directions

| Direction | Verdict | Rationale |
|---|---|---|
| **1. `@sealed` / `@sealed(package)` on `struct` and `enum`** | **Adopt (first)** | Zero new keywords (`sealed` is an existing field/local name in Tuff and `charmc`); eliminates 100% of `seal: u8` fields (0 bytes runtime), `seal: 0`/`seal: _` noise, and 25+ read-only getters; works uniformly on `struct`, `linear struct`, `enum`, `linear enum`, and `std.meta.build`/`build_variant`. |
| **2. Automatic visibility-aware consuming-function help in `L0001`/`L0002`** | **Adopt (first)** | Charmi's Charmi-native answer to `#[must_consume]`: zero annotation required because every `linear` type is already must-consume. Automatically names visible consuming methods (with parameter names) and same-module consumers (`Ledger.init(b)`, `window.closed_by_world(p)`), omits illegal `or destructure it` advice, and omits invalid `defer` advice on linear-returning transitions. |
| **3. Container teardown (`drain_into` + `try_free_empty`)** | **Complete (first)** | `drain_into` / `deinit_with` already landed. Adding `try_free_empty(self: Self) Self!void` to `List`, `SmallList`, `Deque`, `Slab`, `PriorityQueue`, `Set`, and `Map` eliminates the remaining 12-line `free_empty_*` drain loops with zero panics and zero drops. |
| **4. Declarative typestate block** | **Macro in `std.linear.states` (follow-up)** | Evaluated bespoke `typestate` keyword syntax vs a `std.linear.states` module-level macro (spec 6.4 `MacroItem` + `@sealed`). Bespoke syntax duplicates struct/method parsing, formatting, LSP, and docgen while only fitting finite-state machines (not conserved assets like `Stack` or cross-type pairs like `Window`/`ClosedByWorld`). A `std.linear.states` macro layered on `@sealed` + auto-consuming `L0001` gives the declarative state-machine view with zero new compiler grammar, and lands after `@sealed` enters the wasm seed. |

## Design

### 1. Sealed constructors: `@sealed` and `@sealed(package)`

`@sealed` (module-sealed) and `@sealed(package)` (package-sealed) apply to `struct` and `enum` type expressions (or
the `const` declaration binding one, matching `@repr` and `@linear(manual)`):

```charmi
pub const Written = @sealed linear struct {
    pub epoch: u64,
    pub backed: bool,

    pub fn ack(self: Self) void {
        let Written { .. } = self
    }
}

pub const ClosedByWorld = @sealed linear struct {}

pub const LandOutcome = @sealed pub destructure linear enum {
    Landed(i32, SourceRecord),
    Refused(Departure),
}
```

Rules:
- **Structs**: constructing `T { ... }` outside `T`'s defining module (`@sealed`) or defining package
  (`@sealed(package)`) is `N0102` ("cannot construct `@sealed` type `T` outside its module"), even when every field is
  `pub` or `T` has zero fields.  `std.meta.build(T, ...)` enforces the same boundary.  Reading `pub` fields (`w.epoch`)
  and mutating `pub mut` fields remain allowed as usual (spec 7.3).  Destructuring remains governed independently by
  Charmi's linear destructure rule (private by default unless `pub destructure`).
- **Enums**: constructing any variant (`E.V`, `.V`, `E.V(x)`, constructor function value `E.V`, `@from` lift, or
  `std.meta.build_variant`) outside the defining module (`@sealed`) or package (`@sealed(package)`) is `N0102`.
  Pattern matching (`match x { E.V(a) => ... }`, `if x is E.V(a)`) and comptime reflection (`E.variants`) remain
  allowed everywhere so callers handle every arm exhaustively.
- **Generic type constructors**: `T`'s defining module is the module containing the `struct`/`enum` declaration, not the
  instantiating module, so `Token(u32)` cannot be forged by callers.
- **Validation**: malformed arguments (anything other than `@sealed` or `@sealed(package)`) or placement on non-struct,
  non-enum declarations (e.g. `fn`, `union`, `interface`) is `I0002` with a clear fix.
- **Diagnostics**: `N0102` on a `@sealed` type never suggests "or declare every field `pub`"; it points to the type
  declaration and advises calling a constructor function of `T`.
- **Formatter & LSP**: `charmc fmt` preserves `@sealed` / `@sealed(package)` in type-attribute position; LSP hover
  surfaces `@sealed` / `@sealed(package)` on the type.

### 2. Automatic consuming-function diagnostics in `L0001` and `L0002`

No `#[must_consume]` attribute is added: every `linear` type in Charmi is already must-consume.  Instead, when `L0001`
or `L0002` reports an unconsumed linear value `x` of nominal type `T`:

1. **Fast path (unchanged for simple disposable/release types):** if `T` has a single 0-extra-arg release method
   (`@release`, `deinit` on a disposable type, or sole `fn m(self: Self)`), `L0001` keeps its exact crisp message
   (`release \`x\` with \`x.deinit()\` ...; or write \`defer x.deinit()\` ...`).
2. **Multi-parameter and multi-method consumers:** otherwise, the checker scans `T`'s associated functions for every
   method whose first parameter is `self: Self` (by value, including multi-parameter methods and `into_*`), filtered by
   visibility from the error function's module/package/test context (`pub`, `pub(package)` in same package, private in
   same module, `pub(test)` in test contexts).  Void-returning consumers sort first, then transitions returning a value
   or result, capped at 4 suggestions (`+ N more`).  Each suggestion renders with the callee's real parameter names:
   ```
   error[L0001]: linear value `t` (type `Ticket`) is not consumed on this path
     = help: consume `t` with `t.fail(j)`, `t.land(j)`, or `t.end(j, ok)` (or pass it by value or return it) before this point; or write `defer t.fail(...)` at the top of the body
   ```
3. **Cross-type and module-level consumers:** if `T` has no visible `self: Self` consuming methods (such as proof tokens
   `LedgerBoot` or `ClosedByWorld`), the checker scans visible functions and associated methods in `T`'s defining module
   that take a parameter of type `T` by value (e.g. `Ledger.init(boot: LedgerBoot)` or
   `Window.closed_by_world(self: Self, proof: ClosedByWorld)`), rendering:
   ```
   error[L0001]: linear value `b` (type `LedgerBoot`) is not consumed on this path
     = help: consume `b` with `Ledger.init(b)` (or pass it by value or return it) before this point
   ```
   ```
   error[L0001]: linear value `p` (type `ClosedByWorld`) is not consumed on this path
     = help: consume `p` with `Window.closed_by_world(self, p)` (or pass it by value or return it) before this point
   ```
4. **Accurate destructuring and `defer` advice:**
   - `"or destructure it"` is included **only** when `T` is actually destructurable at the error site (same module, or
     `pub destructure`, or `pub(package) destructure` in same package, or `pub(test) destructure` in test context, or
     a non-linear-destructure-restricted enum).
   - `defer` advice is offered **only** when at least one void-returning consumer exists (never suggesting `defer
     t.land(j)` which returns a linear `Written` and would fail `L0206`).
5. **`L0002` path-join help:** when not already covered by a `defer`-specific message, `L0002` appends the top visible
   consumer(s): `consume \`s\` on every path (e.g. \`s.burn(led, why)\`), or on none of them`.

### 3. Linear container teardown: `try_free_empty`

Alongside `drain_into(self, f)` and `Shared.deinit_with(self, f)`, `List`, `SmallList`, `Deque`, `Slab`,
`PriorityQueue`, `Set`, and `Map` gain:

```charmi
/// Frees the container if it is empty; otherwise hands it back untouched in `Err(self)`.
pub fn try_free_empty(self: Self) Self!void
```

Because `try_free_empty` returns `Err(self)` whenever `len > 0`, it never panics and never discards a linear element,
and turns every 12-line `free_empty_*` drain loop into a single expression.

### 4. Declarative typestate macro (`std.linear.states`, follow-up)

Once `@sealed` enters the wasm seed, `std.linear.states` (a module-level `Tokens` macro, spec 6.4) provides
compact multi-state protocol declarations over `@sealed linear struct`s:

```charmi
linear.states {
    /// Open save barrier; must be sealed into a `Round`.
    pub state Barrier {
        pub epoch: u64,
        pub expected: usize,

        pub fn issue_all(self, j: &Journal, alloc: Allocator) AllocError!(Round, List(RoundTicket)) {
            let tickets = j.issue_barrier_tickets(epoch, alloc)?
            Ok((Round { epoch: epoch }, tickets))
        }
        pub fn seal_for_members(self, j: &Journal) Round {
            j.seal_barrier_async(epoch)
            Round { epoch: epoch }
        }
    }

    /// Sealed save round witness.
    pub state Round {
        pub epoch: u64,

        pub fn finish(self, j: &Journal) RoundStatus {
            j.round_status(epoch)
        }
    }
}
```

Expansion: each `state Name { ... }` expands to `pub const Name = @sealed linear struct { ... }`, and transition
methods taking bare `self` expand to `self: Self` with automatic destructuring of free fields (`let Name { .. } =
self`) when all fields are free (explicit destructure remains required when a state owns linear fields, so linear
field disposal is never hidden).  Expanded items are ordinary `@sealed linear struct` declarations, so LSP hover,
completion, go-to-definition, and `L0001`/`L0002` consuming-method diagnostics work identically with zero special cases.

## Before / after on 5 real Tuff sites

### Site 1: Save journal typestates (`tuff/src/tuff/storage/journal.charmi:72-269`)

**Before (7 structs, 7 `seal: u8` fields, 11 getter methods, 13 `seal: _` destructures, generic `L0001`):**
```charmi
pub const Written = linear struct {
    seal: u8,
    epoch: u64,
    backed: bool,

    pub fn epoch(self: &Self) u64 { self.epoch }
    pub fn is_backed(self: &Self) bool { self.backed }
    pub fn ack(self: Self) void { let Written { seal: _, epoch: _, backed: _ } = self }
    pub fn from_clean(j: &Journal) Written { Written { seal: 0, epoch: j.committed(), backed: true } }
    pub fn unbacked(_: &Env) Written { Written { seal: 0, epoch: 0, backed: false } }
    pub fn ack_opt(w: ?Written) void { if w is Some(r) { r.ack() } }
}

pub const Barrier = linear struct {
    seal: u8,
    epoch: u64,
    expected: usize,

    pub fn epoch(self: &Self) u64 { self.epoch }
    pub fn member_count(self: &Self) usize { self.expected }
    pub fn seal_for_members(self: Self, j: &Journal) Round {
        let Barrier { seal: _, epoch, expected: _ } = self
        j.seal_barrier_async(epoch)
        Round { seal: 0, epoch: epoch }
    }
}
```
Dropping a `Barrier` today prints: `consume b (pass it by value, return it, or destructure it) before this point`.

**After (zero `seal: u8`, zero getter boilerplate, `ack_opt` unneeded via `?T` release forwarding, transition-naming `L0001`):**
```charmi
pub const Written = @sealed linear struct {
    pub epoch: u64,
    pub backed: bool,

    pub fn ack(self: Self) void { let Written { .. } = self }
    pub fn from_clean(j: &Journal) Written { Written { epoch: j.committed(), backed: true } }
    pub fn unbacked(_: &Env) Written { Written { epoch: 0, backed: false } }
}

pub const Barrier = @sealed linear struct {
    pub epoch: u64,
    pub expected: usize,

    pub fn seal_for_members(self: Self, j: &Journal) Round {
        let Barrier { epoch, .. } = self
        j.seal_barrier_async(epoch)
        Round { epoch: epoch }
    }
}
```
Dropping a `Barrier` now prints:
```
= help: consume `b` with `b.issue_all(j, alloc)` or `b.seal_for_members(j)` (or pass it by value or return it) before this point
```

### Site 2: Item capabilities & `Stack` (`tuff/src/tuff/item/stack.charmi:151-226`)

**Before (3 `seal: u8` structs, non-zero size for empty tokens, generic `L0001` on `Stack` & `LedgerBoot`):**
```charmi
pub const CreativeCap = linear struct {
    seal: u8,
    pub fn from_mode(mode: i32) ?CreativeCap {
        if mode == CREATIVE_MODE { Some(CreativeCap { seal: 0 }) } else { None }
    }
    pub fn end(self: Self) void { let CreativeCap { seal: _ } = self }
}

pub const LedgerBoot = linear struct {
    seal: u8,
    pub fn from_env(_: &Env) LedgerBoot { LedgerBoot { seal: 0 } }
}
```

**After (0-byte `@sealed` proof tokens, `pub(test) Test` on `MintReason`/`BurnReason`, cross-type `L0001` naming `Ledger.init(boot)` and `s.burn(led, why)`):**
```charmi
pub const CreativeCap = @sealed linear struct {
    pub fn from_mode(mode: i32) ?CreativeCap {
        if mode == CREATIVE_MODE { Some(CreativeCap {}) } else { None }
    }
    pub fn end(self: Self) void { let CreativeCap {} = self }
}

pub const LedgerBoot = @sealed linear struct {
    pub fn from_env(_: &Env) LedgerBoot { LedgerBoot {} }
}
```
Dropping `boot: LedgerBoot` prints `consume \`boot\` with \`Ledger.init(boot)\``; dropping `s: Stack` prints
`consume \`s\` with \`s.burn(led, why)\`, \`s.burn_stored(door, receipt)\`, \`s.burn_creative(led, cap)\`, ...`.

### Site 3: Online backup hold guard (`tuff/src/tuff/storage/backup.charmi:340-354`)

**Before:**
```charmi
pub const Hold = linear struct {
    seal: u8,
    was: bool,

    pub fn acquire(h: dyn &SaveHold) Hold { Hold { seal: 0, was: h.hold_raw() } }
    pub fn release(self: Self, h: dyn &SaveHold) void {
        let Hold { seal: _, was } = self
        h.resume_raw(was)
    }
}
```

**After:**
```charmi
pub const Hold = @sealed linear struct {
    was: bool,

    pub fn acquire(h: dyn &SaveHold) Hold { Hold { was: h.hold_raw() } }
    pub fn release(self: Self, h: dyn &SaveHold) void {
        let Hold { was } = self
        h.resume_raw(was)
    }
}
```
Dropping `g: Hold` prints:
```
= help: consume `g` with `g.release(h)` (or pass it by value or return it) before this point; or write `defer g.release(...)` right after it is created
```

### Site 4: Two-phase entity transfer (`tuff/src/tuff/entity/entities.charmi:454-500`)

**Before (`seal: u8` + 3 getters on `SourceRecord`; `LandOutcome` forgeable outside `entities.charmi`):**
```charmi
pub const SourceRecord = linear struct {
    seal: u8,
    origin_dim: i32,
    origin_chunk: (i32, i32),
    uuid: u128,

    pub fn origin_dim(self: &Self) i32 { self.origin_dim }
    pub fn origin_chunk(self: &Self) (i32, i32) { self.origin_chunk }
    pub fn uuid(self: &Self) u128 { self.uuid }
    pub fn burn_on(self: Self, source: &mut Entities, receipt: &Written) void { ... }
    fn cancel(self: Self) (i32, (i32, i32), u128) { ... }
}

pub const LandOutcome = pub destructure linear enum {
    Landed(i32, SourceRecord),
    Refused(Departure),
}
```

**After (3 getters and `seal: u8` gone; `LandOutcome` unforgeable outside `entities.charmi` yet exhaustively matchable; `L0001` outside module names `burn_on(source, receipt)` and hides private `cancel`):**
```charmi
pub const SourceRecord = @sealed linear struct {
    pub origin_dim: i32,
    pub origin_chunk: (i32, i32),
    pub uuid: u128,

    pub fn burn_on(self: Self, source: &mut Entities, receipt: &Written) void { ... }
    fn cancel(self: Self) (i32, (i32, i32), u128) { ... }
}

pub const LandOutcome = @sealed pub destructure linear enum {
    Landed(i32, SourceRecord),
    Refused(Departure),
}
```

### Site 5: Container window & empty-list teardown (`tuff/src/tuff/level/containers.charmi:183-266,452-465` and `tuff/src/tuff/world/chunk.charmi:157-170`)

**Before (unit `seal: u8`, 6 getters on `Window`, 14-line drain loops):**
```charmi
pub const ClosedByWorld = linear struct { seal: u8 }

pub const Window = linear struct {
    id: u64, who: i32, dim: u8, slots: usize, title: Title, trapped: bool,
    events: Rx(Event),
    pub fn id(self: &Self) u64 { self.id }
    pub fn who(self: &Self) i32 { self.who }
    pub fn dim(self: &Self) u8 { self.dim }
    pub fn slots(self: &Self) usize { self.slots }
    pub fn title(self: &Self) Title { self.title }
    pub fn trapped(self: &Self) bool { self.trapped }
    pub fn closed_by_world(self: Self, proof: ClosedByWorld) void { ... }
    pub fn into_shut(self: Self, lights: Shared(Channel(LightFrame)), reply: OneshotSender(bool)) ShutReq { ... }
}

pub fn free_empty_stacks(xs: List(Stack)) void {
    var d = xs.drain()
    loop {
        match d.next() {
            StackStep.Item(s, rest) => { process.fatal("caller upholds empty-list precondition") },
            StackStep.Done(e) => { e.free_empty(); return },
        }
    }
}
```

**After (0-byte `ClosedByWorld`, 6 getters deleted, 1-line `try_free_empty` and `drain_into`, `L0001` naming `Window.closed_by_world` and `into_shut`):**
```charmi
pub const ClosedByWorld = @sealed linear struct {}

pub const Window = @sealed linear struct {
    pub id: u64, pub who: i32, pub dim: u8, pub slots: usize, pub title: Title, pub trapped: bool,
    events: Rx(Event),
    pub fn closed_by_world(self: Self, proof: ClosedByWorld) void { ... }
    pub fn into_shut(self: Self, lights: Shared(Channel(LightFrame)), reply: OneshotSender(bool)) ShutReq { ... }
}

pub fn free_empty_stacks(xs: List(Stack)) void {
    if xs.try_free_empty() is Err(_) { process.fatal("caller upholds empty-list precondition") }
}
// and burn_entities_stored (chunk.charmi:157) becomes 1 line via drain_into:
entities.drain_into(fn (e) { e.burn_stored(door, receipt) })
```

## Comparison with Rust, Swift, and Austral

| Property | Rust | Swift (`~Copyable`) | Austral | Charmi |
|---|---|---|---|---|
| **Drop prevention** | Affine (`Drop` runs implicitly); `#[must_use]` is a warning bypassed by `let _ = x` / `drop(x)` | Affine (`consuming` + implicit `deinit` runs at scope exit); no true linear types | True linear (`Linear` universe); drop is a compile error | True linear (`linear`); drop is `L0001`/`L0002`, sound across `?` and `errdefer` |
| **Sealed construction + readable fields** | Dummy `_private: ()` field (breaks struct-literal ergonomics) or `#[non_exhaustive]` (also breaks exhaustive `match` on enums!) | `private init` + `public let` stored properties (clean for structs; enums still constructible if `public`) | Module-opaque types only (no `pub` read-only fields; requires getter functions for every field) | `@sealed` / `@sealed(package)` on `struct` and `enum`: `pub` fields stay read-only (`w.epoch`), enums stay exhaustively matchable, zero runtime bytes |
| **Drop diagnostic naming consumers** | `#[must_use = "manual string"]` (manual text, can drift, warning only) | None (`deinit` runs silently) | Generic "linear variable not consumed" | Automatic, visibility-filtered `L0001`/`L0002` naming real consuming methods & cross-type module functions with parameter names |
| **Linear container teardown** | Implicit `Drop` on `Vec::drop` (cannot forbid accidental drop of elements) | Implicit `deinit` | No closures; manual index loops | `drain_into(fn)`, `Shared.deinit_with(fn)`, and `try_free_empty() Self!void` |
| **Test-only doors** | `#[cfg(test)]` (doesn't cross crate boundaries without leaky Cargo features) | `@testable import` (exposes all `internal` items at once) | None | `pub(test)` on items, fields, and enum variants |

## Soundness argument

1. **Linearity is never weakened.**  None of `@sealed`, enhanced `L0001`/`L0002` help, `try_free_empty`, or the future
   `std.linear.states` macro alters CIR linearity tracking (`charmc/src/checkers/linearity/`).  Every linear value still
   has exact-once consumption on every CFG path, including early exits via `?`, `return`, `break`, and `continue`.
2. **Unforgeability covers every safe construction path.**  `@sealed` / `@sealed(package)` is checked at all three
   construction surfaces in sema:
   - struct literals (`sema/structlit.charmi`),
   - enum variant expressions, constructor function values, and `@from` lifts (`sema/variants.charmi`),
   - comptime reflective construction (`std.meta.build` and `std.meta.build_variant` in `sema/build.charmi`).
   Generic type constructors record the declaring module (`info.module`), not the instantiating module, so instantiating
   `Token(T)` from a foreign module never bypasses `@sealed`.  Only `unsafe` (tracked by `charmc audit`, spec 7.1) can
   fabricate raw bits, as with every Charmi invariant.
3. **Destructuring stays orthogonal and safe.**  `@sealed` restricts construction only.  Linear struct destructuring
   remains private to the defining module unless explicitly opened with `pub destructure` / `pub(package) destructure` /
   `pub(test) destructure`.  `@sealed` enum pattern matching moves payloads out linearly (each linear payload must still
   be consumed by the arm).
4. **Conservation in `try_free_empty`.**  `try_free_empty(self: Self) Self!void` inspects `self.len` before touching
   elements.  Only when `len == 0` (proven zero live `T` values in the buffer) does it free the backing allocation and
   return `Ok()`; whenever `len > 0`, it returns `Err(self)` untouched, keeping full ownership and linearity of every
   stored element.
5. **Visibility soundness of diagnostics.**  The consuming-function collector for `L0001`/`L0002` is purely advisory on
   an already-rejected program and checks visibility against the error site's module, package, and test context so
   private internals (such as `SourceRecord.cancel`) or `pub(test)` doors are never leaked into production diagnostics.
6. **Incremental build cache soundness.**  `SealedKind` (`None`, `Module`, `Package`) is included in `checkkey.charmi`
   for both `StructType` and `EnumType`, so adding or removing `@sealed` invalidates all dependent modules.

## Rollout

- **Part 1 (this lane, compiler + std):**
  1. `@sealed` and `@sealed(package)` on `struct` and `enum` (sema, `std.meta.build`/`build_variant`, checkkey, fmt,
     LSP hover, spec 7.3, `docs/by-example/`).
  2. Automatic visibility-aware consuming-function & cross-type help in `L0001` and `L0002` (accurate destructuring and
     `defer` advice).
  3. `try_free_empty(self: Self) Self!void` on `List`, `SmallList`, `Deque`, `Slab`, `PriorityQueue`, `Set`, `Map`.
  4. Full run/reject/fmt/lsp/std tests + Tuff canary.
- **Part 2 (follow-up after wasm seed refresh):**
  1. `std.linear.states` declarative typestate macro using `@sealed` + `MacroItem`.
  2. Adopt `@sealed`, `pub(test)`, `drain_into`, and `try_free_empty` in Tuff (separate Tuff PR).
