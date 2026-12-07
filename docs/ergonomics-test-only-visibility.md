# Ergonomics: Test-Only Visibility (`pub(test)`)

Real-code before/after from Tuff's linear item-safety model (`Stack` is a `linear struct` minted and
burned through a `Ledger` with explicit reasons; tests in separate packages need `MintReason.Test`,
`BurnReason.Test`, and a test-ledger constructor that production code cannot forge).

## 1. Test-only enum variants and constructors across packages

### Before

Because Charmi only had private, `pub(package)`, and `pub`, any enum variant or constructor used by
cross-package tests had to be `pub`. Production code holding `&Ledger` compiled cleanly when passing
`MintReason.Test` or `BurnReason.Test` (repro: `ledger-test-only-visibility.charmi`), and test-only
constructors could be called anywhere:

```charmi
pub const MintReason = enum(u8) {
    Loot,
    Crafting,
    Test,        // production code can pass MintReason.Test!
}

pub const Ledger = struct {
    cell: Shared(Mutex(Tally)),
    pub fn init_for_test() Ledger { ... }  // production code can call this!
}
```

### After

`pub(test)` marks test-only enum variants, constructors, functions, types, and fields directly in
the existing visibility slot. Production code (even in the same module) gets `N0103` with a `help`
pointing at the allowed test contexts, while exhaustive `match` arms and `T.variants` reflection in
production code continue to work:

```charmi
pub const MintReason = enum(u8) {
    Loot,
    Crafting,
    pub(test) Test,
}

pub const Ledger = struct {
    cell: Shared(Mutex(Tally)),
    pub(test) mint_count: u64,

    pub(test) fn init_for_test() Ledger { ... }
}
```

- In `tests/ledger_test.charmi`, any `*_test.charmi` file, any `test`/`bench`/`fuzz` block, or any
  `pub(test)` helper: `Ledger.init_for_test()`, `MintReason.Test`, and `led.mint_count` work across
  modules and packages.
- In production code (including `src/tuff/item/stack.charmi` itself): constructing `MintReason.Test`
  or calling `Ledger.init_for_test()` fails at compile time with `N0103`, and LSP completion hides
  `pub(test)` items outside test contexts.
- In `std.testing` (Phase B, after a wasm seed refresh): `Context.init` becomes `pub(test) fn init`
  so production code cannot forge a `testing.Context`.
