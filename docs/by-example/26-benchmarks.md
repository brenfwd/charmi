# 26. Benchmarks

`bench "name" { .. }` blocks time code. The code before `measure { .. }` is setup and runs once; the runner
decides how many times the `measure` block runs.

```charmi
import std.bench
import std.collections.List
import std.mem.Allocator
import std.testing

fn sum(xs: []u64) u64 {
    var t: u64 = 0
    for x in xs { t = t +% x }
    t
}

test "sum" { testing.expect_eq(u64, 6, sum(&[1u64, 2, 3]))? }

bench "sum 1000" (alloc: Allocator) {
    var xs = List(u64).init(alloc)  // setup: runs once, not timed
    defer xs.deinit()
    for i in 0u64..1000 { xs.push(i)? }
    measure { _ = bench.keep(sum(xs.as_slice())) }  // timed; `keep` stops the optimizer deleting the work
}

pub fn main() void {}
```

```console
$ charmi bench 26-benchmarks.charmi --list
26-benchmarks: "sum 1000"

1 benchmark
```

- `charmi bench` builds with the release profile and runs each benchmark in its own process. A real run prints
  a line like
  `bench 26-benchmarks: "sum 1000" ... 95.3 ns/iter (+- 4.8%, min 90.3 ns, wall 95.3 ns, 0 allocs, 25 samples)`.
  The numbers depend on the machine.
- `bench.keep(x)` stops the optimizer from deleting the work.
- `charmi bench --save base` stores the results; a later `--compare base` reports what got faster or slower.
- `charmi test` skips `bench` blocks and `charmi bench` skips `test` blocks.

Previous: [Testing](25-testing.md) | [Index](README.md) | Next: [Threads, Atomic and Mutex](27-threads.md)
