# embed_table

A table compiled into the program: `@embed_file` reads `data/blocks.txt` at compile time, ordinary Charmi code parses
it into a constant array, and the program prints it.

```
cd examples/packages/embed_table && charmi run
```

Read `src/main.charmi` from the top: `TEXT` is the embedded file, `parse` turns it into a `Table` with `std.str`
(`lines`, `split_once`, `parse_int`), and a `comptime` block turns a malformed row or a repeated id into a compile error
(C0005).  At run time nothing is parsed and no file is opened.  `@embed_file` reads only files inside the package
directory (the one holding `charmi.toml`); `charmi build --emit-deps app.d` lists the data file as a build input.
