# Debugging

A Charmi program built with debug information runs under lldb or gdb: breakpoints by function or `file:line`,
stepping, backtraces and locals all work.  `charmi lldb` and `charmi gdb` start the debugger with Charmi's
pretty-printers loaded, so values print as Charmi values.

```text
$ charmi build -g app.charmi          # -g: DWARF 5 (dev profile builds of a package too)
$ charmi lldb ./app                   # or: charmi gdb ./app
(lldb) b work
(lldb) run
(lldb) v
(i32) n = 42
([]i32) xs = len=4 {
  [0] = 10
  ...
}
([]u8) name = "name"
(?i32) opt = Some(7)
(Shape) sh = Rect({x = 3, y = 4})
(Bad!i32) r = Err(Range)
(std.str.String *) s = 0x00007ffff7fa3a28 "héllo"
```

Every argument after `lldb` / `gdb` goes to the debugger (`charmi gdb -batch -ex 'break work' -ex run ./app`).
The debugger itself comes from PATH: on macOS, Xcode's `lldb`; on Linux, your distribution's `lldb` or `gdb`.

## What the printers show

| Charmi value | Shown as | Reach inside (lldb) | Reach inside (gdb) |
| --- | --- | --- | --- |
| `[]T`, `[]mut T`, `List(T)` | `len=N` and the elements | `v xs[3]`, `v list[1]` | `p xs.ptr[3]`, `p list.buf.ptr[1]` |
| `[]u8`, `String` | `"text"` (UTF-8) | `v name.ptr[1]` | `p name.ptr[1]` |
| `?T` | `None`, `Some(7)` | `v opt.Some` | `p opt.payload.Some` |
| `E!T` | `Ok(5)`, `Err(Range)` | `v r.Ok`, `v r.Err` | `p r.payload.Ok` |
| enum | `Green`, `Rect({x = 3, y = 4})` | `v sh.Rect.x` | `p sh.payload.Rect.x` |
| `Map(K, V)` | `len=N` and `[key] = value` | `v map` | `p map` |
| tuple | `(3, true)` | `v t.0` | `p t.0` does not parse: `p t` |

Structs, integers, floats, `bool` and references print as they are.  An optional reference `?&T` is a pointer
(`0x0` is `None`).  lldb names Charmi integer types by their C equivalent (`int` for `i32`).

## Expressions

- **lldb**: use `v` (`frame variable`) for paths into values: it understands `.`, `->`, `[]` and `*`, and goes
  through the printers, so `v xs[3]`, `v opt.Some` and `v sh.Rect.x` use Charmi names.  `p` (`dwim-print`)
  takes the same path for plain `a.b.c` names; anything else (`p xs[3]` on a slice, arithmetic, calls) goes to
  lldb's C expression parser, which sees the raw C layout (`p xs.ptr[3]`).
- **gdb** parses C: field access, `*`, `&`, arithmetic and casts work on the raw layout (`p xs.ptr[3]`,
  `p sh.payload.Rect`), and the printers format the results.
- Functions are named as in the source (`break work`, `b work`); a std function by its path in quotes in gdb
  (`break 'std.env.Env.stdout'`), as it is in lldb (`b std.env.Env.stdout`).

## In an editor

`charmi lldb --print-init` prints the one command that loads the printers (`command script import
.../charmi_lldb.py`); put it in `~/.lldbinit` or in the `initCommands` of a CodeLLDB or lldb-dap launch
configuration.  `charmi gdb --print-init` prints the `source .../charmi_gdb.py` line for `~/.gdbinit`.  The
scripts are written to `~/.cache/charmi/debugger/` (`$XDG_CACHE_HOME/charmi/debugger/`) by the charmc that prints
the line; run it again after upgrading charmc.

## macOS

`charmi build -g` on macOS runs `dsymutil`, which writes `app.dSYM` next to the program; lldb finds it
there.  Use Xcode's lldb (`charmi lldb ./app`); gdb does not run on Apple Silicon.

## Limits

- Optimized builds (`-O2 -g`) show line tables and backtraces, but locals may be `<optimized out>`.
- A local is listed from the start of its function, before the line that binds it.
- Decisions: [debugger printers](decisions.md) (`./x d -k 'pretty-printers'`), [expressions and the DWARF
  language](decisions.md) (`./x d -k 'Debugger expressions'`).
