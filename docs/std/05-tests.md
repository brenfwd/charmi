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

### Fixtures

Any other parameter is a fixture: the runner builds it before the body with its
type's `test_fixture` and releases it (`deinit`, when the type is linear)
afterwards, also when the test fails.  `env: &Env` borrows the test's `Env`,
which the runner finishes.

```
test "saves" (env: &Env, alloc: mem.Allocator, dir: fs.TempDir) {
    defer let path = dir.join(alloc, "app.toml")?
    env.fs().write_file(path.as_slice(), "port = 80")?
}
test "shuffles" (rng: testing.Rng) { ... rng.below(52) ... }
```

| Fixture | What it is |
|---|---|
| `testing.Rng` (`rand.Rng`) | a generator seeded from the test's name: the same draws on every run |
| `fs.TempDir` | a fresh directory under `/tmp`, removed with its contents afterwards |
| your type | `pub fn test_fixture(t: &mut testing.Context) !Self`; `t.name()`, `t.seed()` |

A parameter whose type has no `test_fixture` is an error at the parameter.

