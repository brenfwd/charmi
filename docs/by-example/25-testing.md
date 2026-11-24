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
/// testing.expect_eq(u32, 7, digit(b'7')?)?
/// ```
pub fn digit(c: u8) ParseError!u32 {  // the block above is a doc example: `charmi test` runs it
    if c < b'0' or c > b'9' { return Err(.BadDigit) }
    Ok((c - b'0') as u32)
}

test "digit accepts 0-9" {
    testing.expect_eq(0, digit(b'0')?)?
    testing.expect_eq(9, digit(b'9')?)?
}

test "digit rejects letters" {
    let e = testing.expect_err(u32, ParseError, digit(b'x'))?
    testing.expect_eq(.BadDigit, e)?
}

test "a test can take an allocator" (alloc: Allocator) {  // leaks fail the test
    defer var xs = List(u32).init(alloc)
    xs.push(3)?
    testing.expect(xs.len() == 1)?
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
test 25-testing: "a test can take an allocator" ... ok
test 25-testing: "fixtures are parameters" ... ok

test result: ok. 5 passed; 0 failed; 0 filtered out
```

- A test body returns `!void`: `?` fails the test with the error.
- `std.testing` has `expect`, `expect_eq(T, expected, actual)`, `expect_some`, `expect_ok`, `expect_err` and
  more. Each returns an error to `?`.
- A test may take `(alloc: Allocator)` and/or `(env: Env)` (or `env: &Env`). Leaks of the allocator fail the test.
- Any other parameter is a fixture: `testing.Rng` (seeded from the test's name), `fs.TempDir` (removed
  afterwards), or your type with `pub fn test_fixture(t: &mut testing.Context) !Self` and, if linear, `deinit`.
- `charmi test --filter digit` runs the tests whose name contains `digit`; `--list` lists them.

Previous: [Macros](24-macros.md) | [Index](README.md) | Next: [Benchmarks](26-benchmarks.md)
