# 42. Vectors and SIMD

`Vector(N, T)` is a built-in type of `N` lanes that the CPU processes at once. `std.simd` has the common
loops (sum, min, max, find, count, compare) already written with them.

```charmi
import std.io
import std.simd

const V4 = Vector(4, i32)  // `Vector(N, T)` is built in: four i32 lanes

// Adds `k` to every element, four lanes at a time, then the tail with scalars.
fn add_all(xs: []mut i32, k: i32) void {
    var i: usize = 0
    loop {
        let v = V4.load(xs, i) ?? break  // None once fewer than four elements are left
        _ = (v +% V4.splat(k)).store(xs, i)
        i += 4
    }
    while i < xs.len {
        xs[i] = xs[i] +% k
        i += 1
    }
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()

    let a = V4.from_array([1, 2, 3, 4])
    let b = V4.splat(10)
    let c = a *% b  // lane-wise; integer lanes use the wrapping operators
    io.println(&mut out, "lanes: {} {} {} {}", c[0], c[1], c[2], c[3])?
    io.println(&mut out, "sum of lanes: {}", c.reduce_add_wrapping())?
    let big = (c > V4.splat(15))  // a comparison gives a mask
    io.println(&mut out, "lanes above 15: {}, all: {}", big.count(), big.all())?

    var xs: [7]i32 = [1, 2, 3, 4, 5, 6, 7]
    add_all(&mut xs, 100)
    io.print(&mut out, "added:")?
    for x in xs { io.print(&mut out, " {}", x)? }
    io.println(&mut out, "")?

    // `std.simd` has the common loops written already, and they work on any slice length.
    let text = "line one\nline two\nline three"
    io.println(&mut out, "first newline at {}", simd.find(u8, text, b'\n') ?? 0)?
    io.println(&mut out, "letter e appears {} times", simd.count(u8, text, b'e'))?
    io.println(&mut out, "max byte: {}", simd.max(u8, text) ?? 0)?
    let weights: [3]f32 = [0.5, 0.25, 0.125]
    io.println(&mut out, "float sum: {}", simd.sum(f32, &weights))?
    Ok()
}
```

```console
$ charmi run 42-simd.charmi
lanes: 10 20 30 40
sum of lanes: 100
lanes above 15: 3, all: false
added: 101 102 103 104 105 106 107
first newline at 8
letter e appears 6 times
max byte: 119
float sum: 0.875
```

- `V.load(xs, i)` is `None` when fewer than `N` elements are left, so the loop ends with `?? break` and the
  tail is finished with scalars. `v.store(xs, i)` returns `false` rather than write past the end.
- Integer lanes use the wrapping operators (`+%`, `*%`), `saturating_*` or `checked_*`: plain `+` on lanes is
  rejected, as it is for integers whose overflow cannot be ruled out ([no-panic arithmetic](14-no-panic-arithmetic.md)).
- Comparisons give a mask: `count()`, `all()`, `any()` and `select(a, b)`.
- `simd.sum` on floats gives the same result on every CPU and optimization level, so tests can compare it.
- `import std.target` and `@target_features("avx2")` select wider vectors; see [`std.md`](../std.md#vectors-and-simd-phase-53).

Previous: [Compression](41-compression.md) | [Index](README.md) | Next: [Event loop](43-event-loop.md)
