# Charmi examples

Small, complete programs that compile with today's `charmi0` (Checkpoint 1 + Phase 2 slices 2a–2e). Each file ends with its exact output in an `// expect-output:` block.

```
uv run python -m charmi0 run examples/03_linear_handle.charmi   # build + run one
uv run python examples/check.py                                 # check them all (also part of ./ci.sh)
```

| File | Shows |
| --- | --- |
| `01_hello.charmi` | hello world; C calls live in `unsafe` blocks |
| `02_structs_methods.charmi` | structs, associated functions, `self` / `&self` / `&mut self`, auto-borrow |
| `03_linear_handle.charmi` | a linear resource the compiler forces every path to close |
| `04_tickets.charmi` | spec 9.2: linear tokens consumed exactly once, in branches and loops |
| `05_shapes.charmi` | algebraic data types: enums with payloads, exhaustive `match`, `enumerate()` |
| `06_no_panic_math.charmi` | spec 9.3: `checked_*`, `try_from`, `xs.get(i)`, `?` on `Option` |
| `07_arrays_slices.charmi` | arrays, slices, `[x] ** N`, `for` over ranges, slices, and `&mut` arrays |
| `08_defer.charmi` | `defer` on normal exit, loop iterations and early `return` |
| `09_calculator.charmi` | byte literals, a checked-arithmetic evaluator, `?` chains |
| `10_errors_linear.charmi` | spec 4.7: error paths hand linear values back inside the error |
| `11_raw_pointers.charmi` | `malloc`/`free` via FFI, `?*mut u8`, pointer writes in `unsafe` |
| `12_closures.charmi` | spec 3.3: `fn` values, closures with `x` / `&x` / `&mut x` captures, a linear closure called once, `map` / `map_err` |

`rejected/` holds programs the compiler must refuse, each with the expected error in its header:

| File | Error |
| --- | --- |
| `rejected/leaked_handle.charmi` | `L001`: a linear handle not closed on the error path |
| `rejected/used_twice.charmi` | `L002`: a linear ticket redeemed twice |
| `rejected/unproven_math.charmi` | `P001` / `P002` / `P005`: overflow, division and indexing not proven safe |
| `rejected/borrow_conflict.charmi` | `B001`: reading a value while it is mutably borrowed |
| `rejected/closure_called_twice.charmi` | `L009`: a linear closure (it owns a ticket) called twice |

Printing goes through C `printf`/`puts` until the standard library (`std.io`, `Env`) arrives in Phase 5. Imports arrived with Phase 2d (see `tests/run/modules_*`); Java-style packages arrive with Phase 2.1.
