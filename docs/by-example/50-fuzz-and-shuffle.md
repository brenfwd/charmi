# 50. Property tests and test order

Two ways to find what a hand-picked example misses. A `fuzz` block is a test whose parameters are generated, so it
checks a property over many inputs. `charmi test --shuffle` runs the tests in a random order, which finds tests
that depend on one another.

```charmi
import std.testing

/// The clamp of a percentage: anything above 100 becomes 100.
fn percent(n: u32) u32 {
    if n > 100 { 100 } else { n }
}

// A `fuzz` block is a test whose parameters are generated: 256 cases, from a seed derived from its name,
// so every run sees the same inputs.
fuzz "percent never exceeds 100" (n: u32) {
    testing.expect(percent(n) <= 100)?
}

fuzz "percent keeps what is in range" (n: u32) {
    if n <= 100 { testing.expect_eq(u32, n, percent(n))? }
}

fuzz "a prefix exists exactly when it fits" (xs: []u8, n: usize) {
    testing.expect_eq(bool, n <= xs.len, xs.slice(0, n) is Some(_))?
}

fuzz "wrapping addition commutes" (a: u32, b: u32) {
    testing.expect_eq(u32, a +% b, b +% a)?
}

test "an ordinary test" {
    testing.expect_eq(u32, 100, percent(5000))?
}

pub fn main() void {}  // only tests here
```

```console
$ charmi test 50-fuzz-and-shuffle.charmi --shuffle --seed 7
shuffle seed: 7 (repeat the order with --seed 7)
test 50-fuzz-and-shuffle: "an ordinary test" ... ok
test 50-fuzz-and-shuffle: "percent keeps what is in range" ... ok
test 50-fuzz-and-shuffle: "wrapping addition commutes" ... ok
test 50-fuzz-and-shuffle: "percent never exceeds 100" ... ok
test 50-fuzz-and-shuffle: "a prefix exists exactly when it fits" ... ok

test result: ok. 5 passed; 0 failed; 0 filtered out
```

- Each `fuzz` body runs 256 times. The inputs come from the parameter types (integers with 0, 1 and the extremes
  weighted, floats, `bool`, enums, `?T`, `[]T`, structs with `pub` fields) and from a seed derived from the test's
  name, so a run never differs from the last one. `CHARMI_FUZZ_CASES=N` changes the count and
  `CHARMI_FUZZ_SEED=0x..` the seed.
- A failure is shrunk to a small input and printed with the seed that reproduces it. If `percent` returned `0` for
  `1`, the page's second fuzz block would print something like this (the exact input and seed are illustrative):

```text
---- 50-fuzz-and-shuffle: "percent keeps what is in range" ----
fuzz "percent keeps what is in range" failed with n = 1 (reproduce: CHARMI_FUZZ_SEED=0x12AF5B8443D16FD8): expect_eq failed: expected 1, actual 0
```

- A `fuzz` block needs at least one parameter and `import std.testing`. It cannot take an `Allocator`: use
  `heap.page()` inside when it needs one.
- `--shuffle` prints `shuffle seed: N`; `--seed N` repeats that order. Without `--seed` the order is new on every
  run, so a failure in CI is repeated by copying the seed from its log. The page passes `--seed 7` so its output is fixed too. The five tests are the four `fuzz` blocks and one `test`.
- Both combine with `--filter`, `--list` and `--fail-fast`.

Previous: [Audited functions](49-audited.md) | [Index](README.md) | Next: [Build options](51-build-options.md)
