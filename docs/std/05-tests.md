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

