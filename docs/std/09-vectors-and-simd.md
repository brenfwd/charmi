## Vectors and SIMD

`Vector(N, T)` is built in (no import): `const V = Vector(8, u16)`,
`V.splat(x)`, `V.from_array([..])`, `v[i]`, lane-wise operators, comparisons
that give masks (`(a == b).all()`, `m.count()`, `m.select(a, b)`), `shuffle`
/ `swizzle` with constant indices, reductions and the lifted math as methods
(`v.sqrt()`, `v.min(w)`, `v.reduce_add_wrapping()` on integer lanes, `v.reduce_add()` on float lanes).  Integer lanes
use the wrapping
operators `+% -% *%`, `saturating_*` or `checked_*` (`?V`): plain `+` on
integer lanes is `P0101`.  A loop over a slice reads one vector at a time with
`V.load(xs, at) ?? break` (`None` past the end) and finishes the tail with
scalars; `v.store(out, at)` returns `false` rather than writing past the end.

`import std.simd` has the common loops already written: `simd.sum_wrapping(u8,
bytes)`, `simd.sum(f32, xs)` (deterministic: the same result on every CPU
and optimization level), `simd.min` / `simd.max` (`?T`), `simd.find(u8, text,
b'\n')`, `simd.count`, `simd.eql`.

`import std.target` describes the build: `target.arch` (`TargetArch.X86_64`
or `.Aarch64`), `target.os`, `target.cpu` and `target.has_feature("avx2")`,
all constants (`target.is_x86_64()`, `is_aarch64()`, `is_linux()`, `is_macos()`, `is_wasi()` and `is_static()` too), so
`comptime if target.has_feature("avx2") { .. }` picks code
for the CPU named by `--cpu` / `--target-features` (the default, `generic`,
runs on every machine of the architecture; `--cpu native` targets the build
machine).  To pick at run time instead, compile a function with more
features and call it after asking the CPU:

```charmi
import std.arch

fn sum_lanes(comptime N: usize, xs: []i32) i32 {
    const V = Vector(N, i32)
    var acc = V.splat(0)
    var at: usize = 0
    loop {
        let v = V.load(xs, at) ?? break
        acc +%= v
        at += N
    }
    var total = acc.reduce_add_wrapping()
    for i in at..xs.len { total +%= xs[i] }
    total
}

@target_features("avx2")
fn sum_avx2(xs: []i32) i32 { sum_lanes(8, xs) }   // its generic instances get AVX2 too

/// The sum of `xs`, wrapping, with AVX2 when the CPU has it.
pub fn sum(xs: []i32) i32 {
    if arch.cpu_has("avx2") {
        // SAFETY: the CPU reported AVX2
        return unsafe { sum_avx2(xs) }
    }
    sum_lanes(4, xs)
}
```

The call needs `unsafe` because running AVX2 code on a CPU without it is
undefined.  Code for another architecture still type-checks but is never
compiled for this one: `arch.cpu_has("crc")` is a constant `false` on
x86-64, so its branch may call AArch64 functions.  `std.arch.x86` (`pshufb`,
`crc32c_u8` ... `crc32c_u64`, CRC-32C) and `std.arch.aarch64` (`tbl1`,
`crc32b` ... `crc32x`, CRC-32) are the few intrinsics that the lane-wise
operations cannot express; each needs its feature, from `@target_features`
or the build.

`import std.hint` gives `hint.likely(c)` / `hint.unlikely(c)` and
`hint.prefetch(T, xs, at, write, locality)`, which are safe, and the `unsafe`
`hint.assume(c)` and `hint.unreachable()`, which are undefined behavior when
wrong; std itself uses neither.

