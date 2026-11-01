# Backlog

Deferred diagnostic-quality and minor findings, one per line: slice, title, repro.

- 5f: `BufWriter(W, N)` costs about 5×N of stack (init temp, local, by-value `close` argument, `var me` copy); at -O0 a 2 MiB buffer is P007 while -O2 builds — tests/backlog/5f_bufwriter_stack_copies.charmi
- 5f (pre-existing, 5d/5e): `List(linear dyn I).drain()` fails the borrow check inside std/collections (`DrainOf.next`: L008 on `c2`, B004), because a `linear dyn` element owns raw memory and so is assumed to borrow the list — tests/backlog/5f_list_linear_dyn_drain.charmi, tests/backlog/5f_list_linear_dyn_drain_min.charmi
- 5f: a user Writer that keeps its `buf` gets B003 errors located inside std (io.charmi `write_u8`, str/format.charmi), whose notes never name the user type as the cause — tests/backlog/5f_writer_store_std_errors.charmi
- 5f: after N001 in one match arm, a sibling arm's `Ok(...)` reports a cascading T018 "cannot infer the type of Ok(...)" (seen in the 5f review; no saved repro)
- 5g: import std.math + std.hash costs ~2.0 s CPU (3.3 s cold or loaded) in `check` of a hello program, near the 3 s budget; profile is flat (lexer/sema/linearity/borrow over ~2400 std lines), so needs lazy checking of unused std functions — repro tests/backlog/5g_p25_import.charmi (plain: 5g_p25_plain.charmi)
