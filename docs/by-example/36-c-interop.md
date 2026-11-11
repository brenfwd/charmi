# 36. Calling C

`extern "c" { .. }` declares C functions; calling one is `unsafe`. `@repr(c)` gives a struct C's layout, and an
`extern "c" fn` written in Charmi can be passed to C as a callback.

```charmi
import std.io

extern "c" {
    fn strlen(s: *u8) usize
    fn ldiv(num: i64, den: i64) LDiv
    fn qsort(base: *mut u8, n: usize, size: usize, cmp: extern "c" fn(*u8, *u8) i32)
}

const LDiv = @repr(c) struct { quot: i64, rem: i64 }  // C's layout: fields in order, C padding

extern "c" fn by_value(a: *u8, b: *u8) i32 {  // a Charmi function C can call
    let x = unsafe { *@bit_cast(*i32, a) }
    let y = unsafe { *@bit_cast(*i32, b) }
    if x < y { -1 } else if x > y { 1 } else { 0 }
}

// A safe wrapper: callers never write `unsafe`.
fn c_len(s: []u8) usize {
    // SAFETY: string literals end with a NUL byte; a run-time slice would need one appended.
    unsafe { strlen(s.ptr) }
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    io.println(&mut out, "strlen: {}", c_len("hello"))?
    let d = unsafe { ldiv(1000, 7) }  // every call into C is `unsafe`
    io.println(&mut out, "1000 / 7 = {} rest {}", d.quot, d.rem)?
    var xs = [5i32, -2, 9, 0]
    unsafe { qsort(@bit_cast(*mut u8, xs.ptr), xs.len, i32.size, by_value) }
    io.println(&mut out, "sorted by C: {} {} {} {}", xs[0], xs[1], xs[2], xs[3])?
    Ok()
}
```

```console
$ charmi run 36-c-interop.charmi
strlen: 5
1000 / 7 = 142 rest 6
sorted by C: -2 0 5 9
```

- Keep `unsafe` inside small wrappers with a `// SAFETY:` comment, so callers stay safe.
- `*T` and `*mut T` are raw pointers. `"lit".ptr` is a NUL-terminated `*u8`. `@bit_cast(*i32, a)` reinterprets a
  pointer; `i32.size` is a type's size in bytes.
- Items at module level can be used before they are declared (`LDiv` here).
- `charmi bindgen header.h -o bindings.charmi --link z` generates the declarations and `@repr(c)` types from a C
  header (it needs libclang). Commit the output and write safe wrappers by hand; see `examples/bindings`.
- `@link("z")` on an `extern` block, or `[build] link_args` in charmi.toml, links a library.

Previous: [Networking](35-networking.md) | [Index](README.md) | Next: [Unsafe code and audit](37-unsafe.md)
