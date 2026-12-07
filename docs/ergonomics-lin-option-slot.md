# Ergonomics: Linear `?T` Slot Assignment and `[None] ** N`

Real-code before/after from Tuff's linear item-safety model (`Stack` is a `linear struct` with no
`deinit` by design — only `burn(reason)` — so accidentally dropping an item is a compile error).

## 1. Placing into a known-empty `?Stack` slot (`lin-option-slot-assign`)

### Before

Writing `*slot = Some(s)` right after `if slot is None`, after `mem.take`, or on a freshly
`None`-initialized slot failed with `L0003`. Because `Stack` has no `deinit`, the unreachable
`Some(phantom)` arm of `mem.replace` had to use `unsafe { mem.leak }` or invent a burn reason:

```charmi
fn place(slot: &mut ?Stack, s: Stack) void {
    if slot is None {
        if mem.replace(?Stack, slot, Some(s)) is Some(phantom) {
            // SAFETY: unreachable; `slot` was just checked to be `None`.
            unsafe { mem.leak(Stack, phantom) }
        }
    } else {
        s.burn(0)
    }
}
```

### After

Flow analysis proves the slot holds `None` across `is None`, `is_none()`, `not is_some()`,
`match`, `mem.take`, `mem.replace(..., None)`, and fresh `None` / `[None] ** N` initialization:

```charmi
fn place(slot: &mut ?Stack, s: Stack) void {
    if slot is None { *slot = Some(s) } else { s.burn(0) }
}
```

And for dynamic emptiness (or one-step check-and-insert without a branch), `std.mem.fill` returns
`Stack!void`, handing `s` back on `Err(s)` with no panics and no `unsafe`:

```charmi
fn try_place(slot: &mut ?Stack, s: Stack) Stack!void {
    mem.fill(Stack, slot, s)
}
```

## 2. Fixed-size containers of empty `?Stack` slots (`lin-array-of-none`)

### Before

`[None] ** N` was rejected (`T0001`: `?Stack` cannot be copied), forcing heap-allocated
`List(?Stack)` with `try_push` and an explicit drain loop instead of a zero-cost fixed array:

```charmi
fn init_slots(alloc: mem.Allocator, n: usize) mem.AllocError!List(?Stack) {
    errdefer var cells = List(?Stack).init(alloc)
    for _ in 0..n {
        if cells.try_push(None) is Err((e, empty)) {
            if empty is Some(s) { s.burn(0) }
            return Err(e)
        }
    }
    Ok(cells)
}
```

### After

`[None] ** N` (and structurally empty literals like `[Slot { item: None }] ** N` or
`[[None] ** 4] ** 3`) works directly for any comptime `N` with zero heap allocation:

```charmi
fn Slots(comptime N: usize) type {
    return linear struct {
        cells: [N]?Stack,
        pub fn init() @This() { @This() { cells: [None] ** N } }
    }
}
```
