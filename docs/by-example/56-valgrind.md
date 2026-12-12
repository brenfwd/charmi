# 56. Valgrind client requests

A program built with `--valgrind` runs under memcheck with its C allocator tracked.  Memory Charmi code manages
itself, an arena or a pool, is told to memcheck with `std.valgrind`: then `valgrind ./prog` reports a read past an
arena block or a use after `give_back` as it would for `malloc`.

```charmi
import std.io
import std.mem
import std.valgrind

/// The no-access bytes memcheck keeps on each side of a block.
const REDZONE: usize = 8

/// Where a block of an `Arena` lies in its buffer; `arena.bytes(block)` is the block's bytes.
const Block = struct { start: usize, end: usize }

/// A bump arena over a fixed buffer that tells memcheck where each block starts and ends.
const Arena = struct {
    buf: [256]u8,
    used: usize,

    /// The next `n` bytes after a redzone, or `None` when the buffer is full.
    fn take(self: &mut Self, n: usize) ?Block {
        let start = self.used.checked_add(REDZONE)?
        let end = start.checked_add(n)?
        if end.checked_add(REDZONE)? > self.buf.len { return None }
        let block = Block { start: start, end: end }
        valgrind.malloclike(self.view(block)?, REDZONE, false)  // `valgrind ./prog` now sees a heap block here
        self.used = end
        Some(block)
    }

    /// The bytes of `block`, to write through.
    fn bytes(self: &mut Self, block: Block) ?[]mut u8 {
        if block.start > block.end or block.end > self.buf.len { return None }
        let all: []mut u8 = &mut self.buf
        Some(all[block.start..block.end])
    }

    fn view(self: &Self, block: Block) ?[]u8 { self.buf.slice(block.start, block.end) }

    /// Ends `block`'s life: memcheck reports a later read or write of it.
    fn give_back(self: &mut Self, block: Block) void {
        if self.view(block) is Some(bytes) { valgrind.freelike(bytes, REDZONE) }
    }
}

pub fn main(env: &Env) !void {
    var out = env.stdout()
    var arena = Arena { buf: [0u8] ** 256, used: 0 }
    let a = arena.take(16) ?? return Ok({})
    mem.set(u8, arena.bytes(a) ?? return Ok({}), 0xaa)  // the arena stays usable while a block is written
    arena.give_back(a)
    io.println(&mut out, "Valgrind layers: {}", valgrind.layers())?
}
```

```console
$ charmi run 56-valgrind.charmi
Valgrind layers: 0
```

- Without `--valgrind` every request is the constant 0 and compiles to nothing, so a library keeps its requests in.
  With `--valgrind` each is a few instructions that do nothing outside Valgrind; `running()` is false there and true
  under Valgrind (`layers()` counts nested ones).
- They take the bytes as a shared `[]u8`, not an address and a length, borrowed only for the call (a request never
  writes them), so the arena stays usable while a block is alive: `malloclike(block, redzone, zeroed)` /
  `freelike(block, redzone)` mark a block's life; `resize_in_place(block, new_len, redzone)` changes its size;
  `make_noaccess`, `make_undefined` and `make_defined` set what memcheck believes about bytes.
- `valgrind.request(code, a1, a2, a3, a4, a5)` is the raw request of `<valgrind/valgrind.h>` (`unsafe`: some codes run
  a function of the program); `valgrind.Code` names the codes the functions above use (`Code.DoLeakCheck as usize`).  No
  Valgrind header or library is needed, and the executable stays static.

Previous: [Method families](55-method-families.md) | [Index](README.md) | Next: [Compatibility locks](57-compatibility-locks.md)
