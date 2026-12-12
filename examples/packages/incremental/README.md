# incremental

A package of small modules for the build cache: a generic type (`geom/vec.charmi`), a generic function
(`stats/sum.charmi`), a macro (`macros/checks.charmi`), an embedded data file (`text/palette.charmi`), comptime
constants (`config.charmi`, `stats/hist.charmi`), a linear handle (`res/handle.charmi`) and a `test` block
(`util/math.charmi`).

```
cd examples/packages/incremental && charmi run
charmi test                                      # prints test.expected.txt
charmi cache stats
```

Edit one module and run again: only the modules that depend on it are compiled.  Edit `config.charmi`'s `WIDTH` and the
modules that read it rebuild; edit nothing and the build is replayed from the cache.  Read `src/main.charmi` first: its
imports name every module, and each call prints a line from one of them.
