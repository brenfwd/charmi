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

pub fn main(env: &Env) !void {
    var out = env.stdout()
    out.println("strlen: {}", c_len("hello"))?
    let d = unsafe { ldiv(1000, 7) }  // every call into C is `unsafe`
    out.println("1000 / 7 = {} rest {}", d.quot, d.rem)?
    var xs = [5i32, -2, 9, 0]
    unsafe { qsort(@bit_cast(*mut u8, xs.ptr), xs.len, i32.size, by_value) }
    out.println("sorted by C: {} {} {} {}", xs[0], xs[1], xs[2], xs[3])?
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
- `charmi bindgen header.h -o bindings.charmi --link sqlite3` generates the declarations and `@repr(c)` types
  from a C header (it needs libclang; `charmi help bindgen` lists the options). Commit the output and write safe
  wrappers by hand.
- `@link("m")` on an `extern` block names a part of the C library (`m`, `pthread`) or a vendored static library
  (`crypto`, `sqlite3`). Any other static library, built for LLVM-libc, is given with `--link-arg PATH` or
  `[build] link_args` in charmi.toml. A C function LLVM-libc lacks (`dlopen`, `zlibVersion` without its library) is
  F0202 at compile time.
- `@export("my_entry") pub fn f(..)` lets C call a Charmi function by name. Defining a C library function itself
  is refused unless you say so: `@export("dlopen", replace_libc) pub fn my_dlopen(file: ?*i8, mode: i32) ?*mut u8`
  replaces it for every caller in the executable (C's included); give it the C header's exact signature.

Previous: [Networking](35-networking.md) | [Index](README.md) | Next: [Unsafe code and audit](37-unsafe.md)
