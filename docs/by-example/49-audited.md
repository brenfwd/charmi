# 49. Audited functions

`unsafe` marks what the compiler cannot check. Some promises are not about memory: a comparison must take the
same time whatever the input, a function must be the only reader of a secret. `@audited("reason")` records such
a promise on the function, where `charmi audit` and reviewers can find it. It changes nothing in the program.

```charmi
import std.io

/// Compares two tags without stopping at the first difference.
@audited("constant time: the loop never exits early")
fn tags_equal(a: []u8, b: []u8) bool {
    if a.len != b.len { return false }
    var diff: u8 = 0
    for i in 0..a.len {
        let x = a.get(i) ?? return false
        let y = b.get(i) ?? return false
        diff = diff | (*x ^ *y)
    }
    diff == 0
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    io.println(&mut out, "same: {}", tags_equal("s3cret", "s3cret"))?
    io.println(&mut out, "different: {}", tags_equal("s3cret", "s3creT"))?
    Ok()
}
```

```console
$ charmi run 49-audited.charmi
same: true
different: false
```

`charmi audit` lists it next to the `unsafe` blocks and the FFI surface, with a count in the `audited` column:

```text
49-audited.charmi:5:4: @audited fn tags_equal: constant time: the loop never exits early

group  blocks  fns  macro  unchecked  externs  links  exports  audited  overrides  link_args  no-SAFETY
root        0    0      0          0        0      0        0        1          0          0          0
```

- The compiler does not verify the promise; the annotation makes it visible and reviewable. `charmi audit` takes the file (or a package directory), and the listing above is abbreviated.
- The reason is one non-empty string literal. `@audited` goes on a function with a body, once.
- `charmi audit --deny-audited` fails (error `D021`, exit status 1) for an `@audited` function in a package outside
  `[audit] allow_unsafe` in `charmi.toml` (the default is `["std"]`). The error shows the reason:
  ``49-audited.charmi:5:4: error[D021]: `@audited` fn `tags_equal` in module `49-audited` is outside `[audit] allow_unsafe` (reason: constant time: the loop never exits early)``.
- Use it for the few functions whose correctness is a security property, and run `charmi audit --deny-unsafe
  --deny-audited --require-safety` in CI next to [page 37](37-unsafe.md)'s checks.
- `charmi audit --format=json` gives the same list for scripts.

Previous: [Switching protocols](48-protocol-upgrade.md) | [Index](README.md) | Next: [Property tests and test order](50-fuzz-and-shuffle.md)
