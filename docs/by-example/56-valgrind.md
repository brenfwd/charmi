# 56. Valgrind client requests

A program built with `--valgrind` runs under memcheck with its C allocator tracked.  Memory Charmi code manages
itself, an arena or a pool, is told to memcheck with `std.valgrind`: then `valgrind ./prog` reports a read past an
arena block or a use after `give_back` as it would for `malloc`.

```charmi
import std.io
import std.valgrind

/// The no-access bytes memcheck keeps on each side of a block.
const REDZONE: usize = 8

/// A bump arena over a fixed buffer that tells memcheck where each block starts and ends.
const Arena = struct {
    buf: [256]u8,
    used: usize,

    fn take(self: &mut Self, n: usize) ?*u8 {
        let start = self.used.checked_add(REDZONE)?
        let end = start.checked_add(n)?
        if end.checked_add(REDZONE)? > self.buf.len { return None }
        if start >= self.buf.len { return None }
        let p = &mut self.buf[start] as *u8
        self.used = end
        valgrind.malloclike(p, n, REDZONE, false)  // `valgrind ./prog` now sees a heap block here
        Some(p)
    }

    fn give_back(self: &mut Self, p: *u8) void { valgrind.freelike(p, REDZONE) }
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    var arena = Arena { buf: [0u8] ** 256, used: 0 }
    let a = arena.take(16) ?? return Ok({})
    arena.give_back(a)
    io.println(&mut out, "Valgrind layers: {}", valgrind.running())?
    Ok({})
}
```

```console
$ charmi run 56-valgrind.charmi
Valgrind layers: 0
```

- Without `--valgrind` every request is the constant 0 and compiles to nothing, so a library keeps its requests in.
  With `--valgrind` each is a few instructions that do nothing outside Valgrind; `running()` is 0 there, 1 under it.
- `malloclike(p, n, redzone, zeroed)` / `freelike(p, redzone)` mark a block's life; `resize_in_place` changes its
  size; `make_noaccess`, `make_undefined` and `make_defined` set what memcheck believes about bytes.
- `valgrind.request(code, a1, a2, a3, a4, a5)` is the raw request of `<valgrind/valgrind.h>` (`unsafe`: some codes run
  a function of the program).  No Valgrind header or library is needed, and the executable stays static.
