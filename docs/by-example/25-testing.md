# 25. Testing

`test "name" { .. }` blocks sit beside the code. `charmi test` runs each in its own process with a leak check.
A ```` ``` ```` example in a `///` doc comment is a test too.

````charmi
import std.collections.List
import std.fs
import std.mem.Allocator
import std.testing

const ParseError = enum { BadDigit }

/// Parses one decimal digit.
///
/// ```
/// expect digit(b'7')? == 7
/// ```
pub fn digit(c: u8) ParseError!u32 {  // the block above is a doc example: `charmi test` runs it
    if c < b'0' or c > b'9' { return Err(.BadDigit) }
    Ok((c - b'0') as u32)
}

test "digit accepts 0-9" {
    expect digit(b'0')? == 0
    expect digit(b'9')? == 9
}

test "digit rejects letters" {
    let e = testing.expect_err(u32, ParseError, digit(b'x'))?
    expect e == .BadDigit
}

test "a failure says what it saw" {
    for c in "0123456789" {
        let d = digit(c)?
        if d > 9 { return Err(testing.failf("digit({}) is {}", c, d)) }  // formatted like `fmt`
    }
}

test "a test can take an allocator" (alloc: Allocator) {  // leaks fail the test
    defer var xs = List(u32).init(alloc)
    xs.push(3)?
    expect xs.len() == 1
}

test "fixtures are parameters" (rng: testing.Rng, dir: fs.TempDir) {  // built before, released after
    testing.expect(rng.below(6) < 6 and dir.path().len > 0)?  // the same draws on every run
}

pub fn main() void {}
````

```console
$ charmi test 25-testing.charmi
test 25-testing: "doc: digit (line 10)" ... ok
test 25-testing: "digit accepts 0-9" ... ok
test 25-testing: "digit rejects letters" ... ok
test 25-testing: "a failure says what it saw" ... ok
test 25-testing: "a test can take an allocator" ... ok
test 25-testing: "fixtures are parameters" ... ok

test result: ok. 6 passed; 0 failed; 0 filtered out
```

- `expect COND` checks a condition. A failing comparison prints what you wrote and both values:
  `expect failed: digit(b'9')? == 8 (left 9, right 8), line 25`. Each side runs once and is borrowed; a literal
  side (`3`, `.BadDigit`, `None`, `Some(2)`) takes the other side's type. `expect` needs `import std.testing`.
- A test body returns `!void`: `?` fails the test with the error.
- `std.testing` has `expect`, `expect_eq(T, expected, actual)`, `expect_some`, `expect_ok`, `expect_err` and
  more. Each returns an error to `?`.  `expect_eq` of two long texts shows both whole and where they first differ.
- `testing.fail("why")` and `testing.failf("format {}", x)` are failures of your own: `return Err(..)` them.
- A test may take `(alloc: Allocator)` and/or `(env: Env)` (or `env: &Env`: the runner finishes it; with `env: Env` the
  test does). Leaks of the allocator fail the test.
- Any other parameter is a fixture: `testing.Rng` (seeded from the test's name), `fs.TempDir` (removed
  afterwards), or your type with `pub fn test_fixture(t: &mut testing.Context) !Self` and, if linear, `deinit`.
- `testing.expect_snapshot("home page", html)?` compares text with `snapshots/<file>/home page.snap` beside the
  test; `charmi test --update-snapshots` writes the files ([std: Snapshots](../std/05-tests.md)).
- A test runs in the package root, so `env.fs().read_file(alloc, "fixtures/x.jpg")?` finds the package's files.
- `testing.skip("reason")?` or `testing.skip_unless(cond, "reason")?` ends a test as `SKIPPED (reason)`: counted apart
  from passes, never a failure ([std: Skipping](../std/05-tests.md)).
- `pub(test)` restricts a function, constant, type, struct field (`pub(test) mut` when writable), or enum variant
  to test contexts (`test`/`bench`/`fuzz` blocks, `*_test.charmi` files, modules under `tests/`, and `pub(test)`
  declarations), across modules and packages; non-test uses fail with `N0103`.
- `charmi test --filter digit` runs the tests whose name contains `digit`; `--list` lists them.

Previous: [Macros](24-macros.md) | [Index](README.md) | Next: [Benchmarks](26-benchmarks.md)
