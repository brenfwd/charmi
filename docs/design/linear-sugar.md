# Linear and typestate sugar

Spec: section 4 (4.1-4.9) and section 7.3.

## Problem

Charmi enforces true linearity: a `linear` value is never implicitly dropped (`L0001`/`L0002`).  In a large
typestate-heavy program this catches real conservation and protocol bugs (lost item stacks, unclosed save barriers,
forgotten backup holds, dropped window handles).  Three ergonomics gaps showed up across its many linear protocol and
token types:

1. **Forging prevention forced `seal: u8` and getter boilerplate.**  `pub` fields on a linear struct are read-only
   outside the defining module (`pub mut` is required for mutation; spec 7.3).  Yet making every field `pub` lets any
   caller construct `Written { epoch: 99, backed: true }`.  To keep construction private, a type made all fields
   private, added a dummy `seal: u8` field, wrote `seal: 0` in every constructor and `seal: _` in every destructure,
   and wrote a read-only getter per field.  Enums have no way to allow external `match` while preventing external
   construction of `LandOutcome.Landed(...)`.
2. **`L0001`/`L0002` help missed multi-parameter and cross-type consumers.**  Most protocol types consume `self` with
   arguments (`Stack.burn(self, led, why)`, `Ticket.land(self, j)`) or are consumed by another type in the same module
   (`Ledger.init(boot)`).  Help that only knows a zero-argument release method prints generic advice, even suggesting
   destructuring to foreign callers, where destructuring is `L0103`.
3. **Freeing a container that is expected to be empty took a 12-line drain loop.**  The loop drains into a `loop` and
   `match` just to call `free_empty()` when the caller expects zero items.

## Evaluation of candidate directions

| Direction | Verdict | Rationale |
|---|---|---|
| **1. `@sealed` / `@sealed(package)` on `struct` and `enum`** | **Adopted** | Zero new keywords (`sealed` is an ordinary field and local name); removes `seal: u8` fields (0 bytes at run time), `seal: 0`/`seal: _` noise and read-only getters; works uniformly on `struct`, `linear struct`, `enum`, `linear enum` and `std.meta.build`/`build_variant`. |
| **2. Automatic visibility-aware consuming-function help in `L0001`/`L0002`** | **Adopted** | The Charmi-native answer to `#[must_consume]`: no annotation, because every `linear` type is already must-consume.  Names visible consuming methods (with parameter names) and same-module consumers, omits illegal `or destructure it` advice, and omits invalid `defer` advice on linear-returning transitions. |
| **3. Container teardown (`drain_into` + `try_free_empty`)** | **Adopted** | `try_free_empty(self: Self) Self!void` on `List`, `SmallList`, `Deque`, `Slab`, `PriorityQueue`, `Set` and `Map` replaces the remaining drain loops with zero panics and zero drops. |
| **4. Declarative typestate block** | **Not built** | A bespoke `typestate` keyword duplicates struct and method parsing, formatting, LSP and docgen, and fits only finite-state machines, not conserved assets (`Stack`) or cross-type pairs (`Window`/`ClosedByWorld`).  A module-level macro (spec 6.4) over `@sealed` plus the consuming help would give the same view with no new grammar; no such module exists yet. |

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
  `build_variant`) outside the defining module (`@sealed`) or package (`@sealed(package)`) is `N0102`.  Pattern
  matching (`match x { E.V(a) => ... }`, `if x is E.V(a)`) and comptime reflection (`E.variants`) remain allowed
  everywhere so callers handle every arm exhaustively.
- **Generic type constructors**: `T`'s defining module is the module containing the `struct`/`enum` declaration, not the
  instantiating module, so `Token(u32)` cannot be forged by callers.
- **Validation**: malformed arguments (anything other than `@sealed` or `@sealed(package)`) are `I0002`.
- **Diagnostics**: `N0102` on a `@sealed` type never suggests "or declare every field `pub`"; it points to the type
  declaration and advises calling a constructor function of `T`.
- **Formatter & LSP**: `charmi fmt` preserves `@sealed` / `@sealed(package)` in type-attribute position; LSP hover
  surfaces it on the type.

### 2. Automatic consuming-function diagnostics in `L0001` and `L0002`

No `#[must_consume]` attribute exists: every `linear` type in Charmi is already must-consume.  When `L0001` or `L0002`
reports an unconsumed linear value `x` of nominal type `T`:

1. **Fast path (simple disposable/release types):** if `T` has a single 0-extra-arg release method (`@release`,
   `deinit` on a disposable type, or sole `fn m(self: Self)`), `L0001` keeps its crisp message
   (`release \`x\` with \`x.deinit()\` ...; or write \`defer x.deinit()\` ...`).
2. **Multi-parameter and multi-method consumers:** otherwise, the checker scans `T`'s associated functions for every
   method whose first parameter is `self: Self` (by value, including multi-parameter methods and `into_*`), filtered by
   visibility from the error site's module/package/test context (`pub`, `pub(package)` in the same package, private in
   the same module, `pub(test)` in test contexts).  Void-returning consumers sort first, then transitions returning a
   value or result, capped at 4 suggestions (`+ N more`).  Each suggestion renders with the callee's real parameter
   names:
   ```
   error[L0001]: linear value `t` is not consumed on this path
     = help: consume `t` with `t.land(j)` or `t.fail(j)` (or pass it by value or return it) before this point; or write `defer t.land(...)` right after it is created: it runs at every exit where the value is still live
   ```
3. **Cross-type and module-level consumers:** if `T` has no visible `self: Self` consuming methods (such as a proof
   token `LedgerBoot`), the checker scans visible functions and associated methods in `T`'s defining module that take
   a parameter of type `T` by value (e.g. `Ledger.init(boot: LedgerBoot)`), rendering:
   ```
   error[L0001]: linear value `b` is not consumed on this path
     = help: consume `b` with `seal.Led.init(b)` (or pass it by value or return it) before this point
   ```
4. **Accurate destructuring and `defer` advice:**
   - `"or destructure it"` is included only when `T` is destructurable at the error site (same module, or
     `pub destructure`, or `pub(package) destructure` in the same package, or `pub(test) destructure` in a test
     context, or a non-linear-destructure-restricted enum).
   - `defer` advice is offered only when at least one void-returning consumer exists (never suggesting `defer
     t.land(j)` where `land` returns a linear value and would fail `L0206`).
5. **`L0002` path-join help:** when not already covered by a `defer`-specific message, `L0002` appends the top visible
   consumer(s): `consume \`s\` on every path (e.g. \`s.burn(led, why)\`), or on none of them`.

### 3. Linear container teardown: `try_free_empty`

Alongside `drain_into(self, f)` and `Shared.deinit_with(self, f)`, `List`, `SmallList`, `Deque`, `Slab`,
`PriorityQueue`, `Set`, and `Map` have:

```charmi
/// Frees the container if it is empty; otherwise hands it back untouched in `Err(self)`.
pub fn try_free_empty(self: Self) Self!void
```

Because `try_free_empty` returns `Err(self)` whenever `len > 0`, it never panics and never discards a linear element,
and turns every 12-line drain loop into a single expression.

## Before / after

**Before**: a `seal: u8` field, a getter per field, and a generic `L0001`:

```charmi
pub const Barrier = linear struct {
    seal: u8,
    epoch: u64,
    expected: usize,

    pub fn epoch(self: &Self) u64 { self.epoch }
    pub fn seal_for_members(self: Self, j: &Journal) Round {
        let Barrier { seal: _, epoch, expected: _ } = self
        j.seal_barrier_async(epoch)
        Round { seal: 0, epoch: epoch }
    }
}
```

**After**: no dummy field, no getters, and `L0001` names the transitions:

```charmi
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

An empty proof token is a 0-byte `@sealed linear struct {}` instead of a struct holding `seal: u8`.  An enum that
callers must match exhaustively but must not construct is `@sealed pub destructure linear enum { .. }`.  A
teardown that expects an empty list:

```charmi
pub fn free_empty_stacks(xs: List(Stack)) void {
    if xs.try_free_empty() is Err(_) { process.fatal("caller upholds empty-list precondition") }
}
// and a drain that consumes every element is one call:
entities.drain_into(fn (e) { e.burn_stored(door, receipt) })
```

## Comparison with Rust, Swift, and Austral

| Property | Rust | Swift (`~Copyable`) | Austral | Charmi |
|---|---|---|---|---|
| **Drop prevention** | Affine (`Drop` runs implicitly); `#[must_use]` is a warning bypassed by `let _ = x` / `drop(x)` | Affine (`consuming` + implicit `deinit` runs at scope exit); no true linear types | True linear (`Linear` universe); drop is a compile error | True linear (`linear`); drop is `L0001`/`L0002`, sound across `?` and `errdefer` |
| **Sealed construction + readable fields** | Dummy `_private: ()` field (breaks struct-literal ergonomics) or `#[non_exhaustive]` (also breaks exhaustive `match` on enums) | `private init` + `public let` stored properties (clean for structs; enums still constructible if `public`) | Module-opaque types only (no `pub` read-only fields; requires getter functions for every field) | `@sealed` / `@sealed(package)` on `struct` and `enum`: `pub` fields stay read-only (`w.epoch`), enums stay exhaustively matchable, zero runtime bytes |
| **Drop diagnostic naming consumers** | `#[must_use = "manual string"]` (manual text, can drift, warning only) | None (`deinit` runs silently) | Generic "linear variable not consumed" | Automatic, visibility-filtered `L0001`/`L0002` naming real consuming methods and cross-type module functions with parameter names |
| **Linear container teardown** | Implicit `Drop` on `Vec::drop` (cannot forbid accidental drop of elements) | Implicit `deinit` | No closures; manual index loops | `drain_into(fn)`, `Shared.deinit_with(fn)`, and `try_free_empty() Self!void` |
| **Test-only doors** | `#[cfg(test)]` (does not cross crate boundaries without Cargo features) | `@testable import` (exposes all `internal` items at once) | None | `pub(test)` on items, fields, and enum variants |

## Soundness argument

1. **Linearity is never weakened.**  None of `@sealed`, the `L0001`/`L0002` help, or `try_free_empty` alters
   linearity tracking (`compiler/src/analysis/linearity/`).  Every linear value still has exact-once consumption on every
   path, including early exits via `?`, `return`, `break`, and `continue`.
2. **Unforgeability covers every safe construction path.**  `@sealed` / `@sealed(package)` is checked at all three
   construction surfaces in sema:
   - struct literals (`sema/structlit.charmi`),
   - enum variant expressions, constructor function values, and `@from` lifts (`sema/variants.charmi`),
   - comptime reflective construction (`std.meta.build` and `std.meta.build.build_variant`, `sema/build.charmi`).
   Generic type constructors record the declaring module, not the instantiating module, so instantiating `Token(T)`
   from a foreign module never bypasses `@sealed`.  Only `unsafe` (tracked by `charmi audit`, spec 7.1) can fabricate
   raw bits, as with every Charmi invariant.
3. **Destructuring stays orthogonal and safe.**  `@sealed` restricts construction only.  Linear struct destructuring
   remains private to the defining module unless opened with `pub destructure` / `pub(package) destructure` /
   `pub(test) destructure`.  `@sealed` enum pattern matching moves payloads out linearly (each linear payload must still
   be consumed by the arm).
4. **Conservation in `try_free_empty`.**  It inspects `self.len` before touching elements.  Only when `len == 0` does
   it free the backing allocation and return `Ok()`; whenever `len > 0`, it returns `Err(self)` untouched, keeping full
   ownership and linearity of every stored element.
5. **Visibility soundness of diagnostics.**  The consuming-function collector for `L0001`/`L0002` is advisory on an
   already-rejected program and checks visibility against the error site's module, package, and test context, so
   private internals or `pub(test)` doors are never leaked into production diagnostics.
