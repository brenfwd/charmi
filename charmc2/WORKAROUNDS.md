# Workarounds for the installed compiler

Code of `charmc2/` (and std code written for it) that takes a less natural form because the installed compiler
(the bootstrap) refuses or mishandles the natural one.  Each limit has a row here, a marker
`// TODO(workaround/<id>): <what the code does instead>` at every instance, and, once reproduced, a probe
`charmc2/tests/workarounds/<id>.charmi`: the natural form, whose first line `// refused: CODE` names the code the
installed compiler gives today.  `./x next lint` (`charmc2/tests/workarounds.py`) compiles every probe and fails
when one is accepted ("limit <id> is gone: remove its workarounds"), when a marker names a row that does not exist,
and when a row has no marker or (status `confirmed`) no probe.  Once charmc2 is installed, delete the rows, the
markers and the probes together.

Status `confirmed`: a probe is refused today.  `unconfirmed`: the limit was met in the real code, a small probe did
not reproduce it (the cause may be a combination of types); try to reproduce it when removing the marker.

| id | limit of the installed compiler | probe | worked around in | removal condition | status |
|---|---|---|---|---|---|
| noescape-vouch | Unsafe code cannot vouch `@noescape` for a safe function's parameter (B0103 when the body hands it to code that keeps it). | noescape-vouch | jobs/job.charmi: `Job.grow_stack_sized`, `image_of` (byte copy through `memcpy`) | The installed compiler has a way for unsafe code to vouch `@noescape`. | confirmed |
| site-by-value | A `&Site` (an `ItemSyntax` value inside) made the borrow checker keep the site in the diagnostics buffer (B0101), so the site is passed by value. | - | sema/tyexpr/site.charmi: `Site.syntax` and its by-value uses | `Site` passes by reference and `./x next check` accepts it. | unconfirmed |
| hasher-array-field | A borrow false positive on `writer.hasher.finish()` once `Hasher` holds an array. | - | cir/hash.charmi: `content` destructures `Writer` | `Ok(writer.hasher.finish())` compiles. | unconfirmed |
| ctx-beside-struct | A `Ctx` (or what holds one) read out of a struct that also holds a `&mut` keeps that borrow alive; `ctx.bug` through `Lx` keeps its `Emit`. | - | backend/native/alloc.charmi: `BlockWalk`; backend/x86_64/isel.charmi: `Lx`; backend/x86_64/lower.charmi: `lower_inst` | `Ctx` is a field of `BlockWalk` and `Lx` and `ctx.bug` is called from them. | unconfirmed |
| scope-beside-pass | A `Scope` of read-only tables inside `Pass` ties `&mut Pass` to the tables, so it is a separate parameter. | - | analysis/borrow/check.charmi: `Pass`, `check_before`, `check_after` | `Scope` is a field of `Pass`. | unconfirmed |
| finish-copy-out | `Cx.finish` copies the diagnostics and the result out of the check; returning them in place gives B0101/B0102. | - | sema/ctx/cx.charmi: `Cx.finish` | `finish` hands back the check's own buffers. | unconfirmed |
| dyn-alloc-recursion | The recursion check sees `Allocator` dynamic dispatch as reaching `Store.alloc_bytes` again, so the page allocator's call sits in an `unsafe` block. | - | base/store.charmi: `Chunks.map_chunk` | The call needs no `unsafe` block. | unconfirmed |

## Ruled out

- "the installed compiler" in comments across `charmc2/src` (messages, labels, layouts, spellings probed from it): behaviour
  the new compiler reproduces on purpose, listed in `charmc2/tests/differences.tsv`; not a limit of the installed compiler.
- `sema/builtin/method_rows.charmi` edges quoting I0002 on integer methods: the table records what the installed compiler says.
- `types/display.charmi` `Display.write_type`: no workaround found in this tree (only a wrapper over `write`).
- std/sync (`Tx`, `Rx`, `FirstError`) borrow-checker notes, std/thread attribute docs: older than the rewrite, designs rather than limits.
