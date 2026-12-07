# Ergonomics: Runtime-Indexed `take(i)` and `swap(i, j)` on Linear Arrays and Slices

Real-code before/after from Tuff's linear item-safety model (`Stack` is a `linear struct` with no
`deinit` — only `burn(reason)` — so accidentally dropping an item is a compile error).

## 1. Taking a runtime-indexed `?Stack` out of a fixed array (`xs.take(i)`)

### Before

`let x = self.slots[i]` fails with `I0002` (moving out of an array element chosen at run time).
Because `self.slots[i]` also requires a range proof (`P0001`), taking a slot required an explicit
bounds guard and a two-argument `std.mem.take` call:

```charmi
import std.mem

const Inv = struct {
    slots: [4]?Stack,

    fn take(self: &mut Inv, i: usize) ?Stack {
        if i < 4 { mem.take(Stack, &mut self.slots[i]) } else { None }
    }
}
```

### After

`xs.take(i)` on `[N]?T` or unique `[]mut ?T` checks the range, replaces slot `i` with `None`, and
returns the old `?T` (or `None` when `i >= xs.len`), with no `import std.mem`, no `P0001`, and no
implicit mutation on `self.slots[i]`:

```charmi
const Inv = struct {
    slots: [4]?Stack,

    fn take(self: &mut Inv, i: usize) ?Stack { self.slots.take(i) }
}
```

Attempting `let x = self.slots[i]` directly still rejects with `I0002`, now with a `help` that
names `self.slots.take(i)`, `mem.take(Stack, &mut self.slots[i])`, and
`mem.replace(&mut self.slots[i], replacement)`.

## 2. Swapping two runtime-indexed slots of one array or slice (`xs.swap(i, j)`)

### Before

`mem.swap(?Stack, &mut self.slots[i], &mut self.slots[j])` fails with `B0001` (two simultaneous
`&mut` borrows of `self.slots`) and requires manual range checks (`P0001`). Even `split_at_mut`
requires ordering `i` and `j`, adjusting the second index, and handling both `None` branches:

```charmi
fn swap(self: &mut Inv, i: usize, j: usize) void {
    if i < 4 and j < 4 and i != j {
        // B0001: cannot mutably borrow `self.slots` while it is mutably borrowed
        mem.swap(?Stack, &mut self.slots[i], &mut self.slots[j])
    }
}
```

### After

`xs.swap(i, j)` on `[N]T` or unique `[]mut T` (matching `List.swap(i, j) ?void`) checks both
indices at run time, works for linear `T` with no `deinit`, and runs under one `&mut` borrow:

```charmi
const Inv = struct {
    slots: [4]?Stack,

    fn swap(self: &mut Inv, i: usize, j: usize) ?void { self.slots.swap(i, j) }
}
```

Or in a `void` wrapper that ignores out-of-range indices:

```charmi
fn swap(self: &mut Inv, i: usize, j: usize) void { _ = self.slots.swap(i, j) }
```
