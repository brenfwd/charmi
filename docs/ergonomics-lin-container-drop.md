# Ergonomics: Draining Containers of Non-Disposable Linear Values

Real-code before/after from Tuff's linear item-safety model (`Stack` is a `linear struct` with
`burn(self)` and intentionally **no `deinit`**, so accidentally dropping an item is a compile
error, while containers and shared channels holding `Stack`s must be easy to drain).

## 1. Draining a `List`, `Map`, `Slab`, or `Rx` in one call

### Before

`deinit()` failed with a generic `C0005` help, `drain_each(f)` could not capture local state and
still required `.free_empty()`, and `Rx`/`Channel` had no `drain_into` at all:

```charmi
let le = for s in slots.drain() { s.burn() }
le.free_empty()

var burned: u32 = 0
let me = for (_, s) in bag.drain() {
    burned +%= s.n
    s.burn()
}
me.free_empty()

let re = for s in rx.drain() { s.burn() }
re.free_empty()
```

### After

`drain_into(f)` drains every element into `f` (accepting method values or capturing closures) and
frees the container in one call, and `C0005` shows the exact call and `drain()` loop:

```charmi
slots.drain_into(Stack.burn)

var burned: u32 = 0
bag.drain_into(fn |&mut burned| (_, s) {
    burned +%= s.n
    s.burn()
})

defer rx.drain_into(Stack.burn)
```

## 2. Releasing `Shared(Channel(linear T))` across threads

### Before

Because `Shared(Channel(Stack))` is not disposable, `defer ch.deinit()` failed (`C0005`) and `defer`
cannot hold an `if` block (`L0201`), forcing `if ch.into_inner() is Some(c) { ... }` at every exit:

```charmi
let ch = sync.Shared(sync.Channel(Stack)).try_init(alloc, sync.Channel(Stack).init(alloc, 8)?)?
// Cannot write `defer ch.deinit()` or `defer { if ch.into_inner() ... }`
if ch.into_inner() is Some(c) {
    let e = for s in c.drain() { s.burn() }
    e.free_empty()
}
```

### After

`Shared(T).deinit_with(f)` runs `f` on the last handle, keeping single-call `defer`:

```charmi
let ch = sync.Shared(sync.Channel(Stack)).try_init(alloc, sync.Channel(Stack).init(alloc, 8)?)?
defer ch.deinit_with(fn (c) { c.drain_into(Stack.burn) })
```

## 3. Structs holding non-disposable containers (`N0004`)

### Before

Calling `inv.deinit()` on `struct { slots: List(Stack), bag: Map(u32, Stack) }` produced a generic
`N0004` help ("write `pub fn deinit(self: Self) void` that destructures...") and no quick fix on
the `N0004` diagnostic.

### After

`N0004` stays an error (so `Stack` is never dropped silently), its `= help:` prints the exact
destructure and `drain_into` calls, and the language server offers a one-click `QuickFix` on
`inv.deinit()` that inserts:

```charmi
pub fn deinit(self: Self) void {
    let Inv { slots, bag } = self
    bag.drain_into(fn (_, v) { v.burn() })
    slots.drain_into(Stack.burn)
}
```
