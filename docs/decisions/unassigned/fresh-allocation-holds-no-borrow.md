# A block an allocator returns is a fresh object, not memory reached through the allocator

Spec 4.4 counts a parameter written through a raw pointer as kept.  `std.cli` writes the words it parses, beside
an arena's `Allocator`, into a block that arena returns (`cli.hold`), and the borrow checker read that store as
keeping the words in the caller's allocator: a loop that passed `&["run", name]` and its own `alloc` to
`cli.try_parse_from` was `B0101`/`B0002` (charmc2's `cli/args.charmi` tests, `sema/resolve/kit_test.charmi`).

Decision: the block an allocator returns is a fresh object.  Writing a borrow into it does not make the allocator
keep the borrow; whatever the function makes of the pointer holds it (`std.cli`'s result, as `std/cli.charmi`'s
`hold` intends).  A store into the allocator's own state, through the allocator's `&mut`, still keeps the borrow.

In charmc2 the false keep came from the order of a store through a raw pointer
(`analysis.borrow.holds.store`): the stored value's loans were added to the pointer's holder before the
pointer's targets were read, so a value holding the allocator was stored into the allocator itself.  The
targets are now read first.  That exposed a second over-approximation: a result made up from a raw pointer
was tied to every argument, also one passed by value, so `h.join()` of a fiber's `JoinHandle` borrowed the
scheduler.  A result whose type holds no reference now borrows nothing.  By-value arguments still lend a made-up result the borrows they hold: `List.leak`'s slice lies in the list's allocator, and with nothing tied the made-up bit spread to every reference argument of each caller (`Reporter.concat` then borrowed `*self`, 50 false `B0101`/`B0002` in charmc2's self-build), and returning `leak` of a list over a frame buffer was not `B0102`.
`sema/resolve/kit_test.charmi`'s `Answer` type now promises `@noescape buf`: a call through a `fn` value keeps
an unpromised `&mut` argument (4.4), which was the B0001 there.  Precedent: Rust's `Box::new`/`alloc` give a fresh place whose loans are the
box's, never the allocator's (an `Allocator` in Rust borrows nothing it allocates).
