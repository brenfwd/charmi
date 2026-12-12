## Tests

A `test` may take the process's capabilities:

```charmi
import std.mem
import std.testing

test "reads a file" (env: Env) { env.finish() }
test "allocates" (alloc: mem.Allocator) { }
test "both" (env: Env, alloc: mem.Allocator) { env.finish() }
```

Each test runs in its own process with a fresh `Env`; a test that returns
`Ok` with allocations still live fails with `leaked N allocations (B
bytes)`.

A test runs in its package's root, whichever directory `charmi test` was started in, so a file that is part of
the package opens by its path from there: `env.fs().read_file(alloc, "fixtures/photo.jpg")?`.  This holds for
`charmi test` on a package and on a file inside one.  A file outside any package runs in a private scratch
directory.

### Skipping

`testing.skip("reason")?` ends the test as skipped; `testing.skip_unless(cond, "reason")?` skips when `cond` is
false.  Use it for an optional input, such as a gitignored fixture:

```charmi
test "decodes the large photo" (env: &Env) {
    testing.skip_unless(env.fs().exists("fixtures/big.jpg"), "no fixtures/big.jpg")?
    // the rest runs only when the fixture exists
}
```

`charmi test` prints `test main: "decodes the large photo" ... SKIPPED (no fixtures/big.jpg)`, lists the skips
(each with its reason) before the summary, and counts them apart: `test result: ok. 3 passed; 0 failed; 1 skipped;
0 filtered out`.  A skip is not a pass and does not fail the run; the count is left out when it is 0.  With `--json` the
test event has `"result":"skipped"` and `"reason"`.

### Fixtures

Any other parameter is a fixture: the runner builds it before the body with its
type's `test_fixture` and releases it (`deinit`, when the type is linear)
afterwards, also when the test fails.  `env: &Env` borrows the test's `Env`,
which the runner finishes.

```charmi
import std.fs
import std.mem
import std.testing

test "saves" (env: &Env, alloc: mem.Allocator, dir: fs.TempDir) {
    defer let path = dir.join(alloc, "app.toml")?
    env.fs().write_file(path.as_slice(), "port = 80")?
}
test "shuffles" (rng: testing.Rng) { testing.expect(rng.below(52) < 52)? }
```

| Fixture | What it is |
|---|---|
| `testing.Rng` (`rand.Rng`) | a generator seeded from the test's name: the same draws on every run |
| `fs.TempDir` | a fresh directory under `/tmp`, removed with its contents afterwards |
| your type | `pub fn test_fixture(t: &mut testing.Context) !Self`; `t.name()`, `t.seed()` |

A parameter whose type has no `test_fixture` is an error at the parameter.

### Snapshots

`testing.expect_snapshot("name", text)?` compares `text` (a `[]u8`) with a file checked in beside
the test: for a test in `src/site.charmi`, `src/snapshots/site/name.snap`, holding exactly `text`.

```charmi
fn render_home(alloc: Allocator) AllocError!String {
    String.from(alloc, "<h1>Home</h1>")
}

test "home page renders" (alloc: Allocator) {
    defer let html = render_home(alloc)?
    testing.expect_snapshot("home page", html.as_bytes())?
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

### Multi-instance services: `std.testing.service`

`testing.package_binary()` returns the path to the current package's built entry binary
(`src/main.charmi`), which `charmc test` compiles once per test session (using the build cache)
when a test references it.  When unavailable (a standalone file outside a package, a library
package with no entry binary, or a manual test run), `testing.package_binary()?` reports `SKIPPED`
rather than passing silently.

`std.testing.service.ServiceCluster` starts N instances of a compiled Charmi binary under one
isolated temporary root (separate `STATE_DIRECTORY`, `LOGS_DIRECTORY`, `CACHE_DIRECTORY`,
`HOME`, and `XDG_CONFIG_HOME` config directory, fresh loopback ports substituted for `{PORT}`,
and a per-instance `$NOTIFY_SOCKET`), waits for `READY=1` with no `sleep`, and stops every
instance gracefully via `SIGTERM`:

```charmi
import std.testing
import std.testing.service
import std.time.Duration

test "two instances are isolated" (env: &Env) {
    let bin_path = testing.package_binary()?
    defer var cluster = service.ServiceCluster.init(env, "my-app", bin_path)?
    cluster.write_shared_config("shared = true\n")?
    let a = cluster.start_instance("alpha", "listen = \"127.0.0.1:{PORT}\"\n", Duration.from_secs(10))?
    let b = cluster.start_instance("beta", "listen = \"127.0.0.1:{PORT}\"\n", Duration.from_secs(10))?
    // ... connect to cluster.instance(a) and cluster.instance(b) ...
    testing.expect(cluster.stop_all_clean(Duration.from_secs(10))?)?
}
```
