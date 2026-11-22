# 37. Unsafe code and audit

`unsafe { .. }` allows what the compiler cannot check: dereferencing raw pointers, calling C, freeing raw
memory, `@bit_cast`. Linearity and borrow checks still apply inside it.

```charmi
import std.io

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let alloc = env.allocator()

    // Raw memory: allocating is safe; writing through a raw pointer and freeing are `unsafe`.
    let p = alloc.alloc(u32, 4)?  // a `*mut u32` to 4 elements
    var i: usize = 0
    while i < 4 {
        // SAFETY: i < 4, the number of elements allocated.
        unsafe { *p.add(i) = i.truncate(u32) *% 10 }
        i += 1
    }
    let third = unsafe { *p.add(2) }
    out.println("third: {}", third)?
    // SAFETY: `p` came from this allocator with this length and is not used again.
    unsafe { alloc.free(u32, p, 4) }

    // Reinterpreting bits: the method form is checked (same size) and safe.
    let f: f32 = 1.0
    out.println("bits of 1.0: {:x}", f.bit_cast(u32))?
    let back = unsafe { @bit_cast(f32, 0x40490fdb_u32) }  // the builtin needs `unsafe`
    out.println("back: {}", back)?
    Ok()
}
```

```console
$ charmi run 37-unsafe.charmi
third: 20
bits of 1.0: 3f800000
back: 3.1415927
```

- Raw pointers are `*T`, `*mut T` and `?*T`. `p.add(i)` moves one.
- A raw pointer holds no borrow: `&x as *T` is safe and may outlive `x`. The compiler checks only the
  dereference, so every `unsafe { *p }` (or `&*p`) promises the pointee is still alive. A safe function that
  dereferences a raw pointer any caller can set is the bug: keep the field private, or make the function `unsafe fn`.
- `x.bit_cast(U)` between types of the same size is safe; the `@bit_cast` builtin is not.
- `charmi audit` lists every `unsafe` block and the FFI surface, per package. Its first lines for this file:

```text
37-unsafe.charmi:13:9: unsafe block in main
37-unsafe.charmi:16:17: unsafe block in main [no SAFETY comment]
37-unsafe.charmi:19:5: unsafe block in main
37-unsafe.charmi:24:16: unsafe block in main [no SAFETY comment]
```

- [Audited functions](49-audited.md) shows `@audited("reason")`, which records a promise that is not about memory.
- In CI, `charmi audit --deny-unsafe --require-safety` fails on `unsafe` outside allowed packages or without a
  `// SAFETY:` comment.

Previous: [Calling C](36-c-interop.md) | [Index](README.md) | Next: [Time and clocks](38-time-and-clocks.md)
