## Tests

A `test` may take the process's capabilities:

```
test "reads a file" (env: Env) { ... env.finish() ... }
test "allocates" (alloc: mem.Allocator) { ... }
test "both" (env: Env, alloc: mem.Allocator) { ... }
```

Each test runs in its own process with a fresh `Env`; a test that returns
`Ok` with allocations still live fails with `leaked N allocations (B
bytes)`.

### Snapshots

`testing.expect_snapshot("name", text)?` compares `text` (a `[]u8`) with a file checked in beside
the test: for a test in `src/site.charmi`, `src/snapshots/site/name.snap`, holding exactly `text`.

```
test "home page renders" (alloc: Allocator) {
    defer let html = render_home(alloc)?
    testing.expect_snapshot("home page", html.as_slice())?
}
```

- A missing snapshot fails with ``snapshot `home page` is not recorded yet``; a different one with
  its first differing line, ``differs at line 2: expected `..`, actual `..` ``.  Both say to run
  `charmi test --update-snapshots`, which writes the files (printing `updated PATH`); review them as
  any other diff.
- The name is the file's name: letters, digits, ` `, `_`, `-` and `.`, not starting with `.`;
  anything else is a compile error at the call.
- The test's process reads and writes no file: it sends the text to `charmi test`, which compares
  it after the test ends (so one run reports every snapshot) and writes it only under
  `--update-snapshots`.  Keep paths, times and addresses out of the text.
