# deps_app

A package with a path dependency: `util` lives in `deps/util/` and has its own `charmi.toml`.

```
cd examples/packages/deps_app && charmi run
```

`charmi.toml` lists `util = { path = "deps/util", version = "1.2" }`; `src/main.charmi` imports `util.stats`, a module of
the dependency.  Inside `deps/util/src`, the dependency imports its own modules without a prefix (`import text`).  A git
dependency (`{ git = "URL", tag = "v1" }`) is locked into `charmi.lock` by `charmi fetch`.
