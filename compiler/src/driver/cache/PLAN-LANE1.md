# Cache lane 1: byte forms of what is cached

Survey: the query table (`sema/query/saved`: records, edges, blobs, content fingerprint; values by each
query's `save`/`load`, diagnostics by `diag.codec`) and the store (`store`, `table`) existed.  Missing: the
forms of every other entry kind, a shared reader/writer, and corruption coverage of the table.

Done (all forms: versioned `FORMAT` + kind byte, little-endian, canonical, no path/id/time; a decoder
refuses what no encoder writes, never traps):

- `base/bytes`: `put_*`, `Cursor` (checked reads; a count is checked against the bytes left).
- `entry`: frame (`begin`/`open`), diagnostic lists (relative positions only; an absolute one has no form).
- `function`: `Proofs`, `Defers` (bitmap), `Summary` (`Summary.save/load`), diagnostics.
- `outputs`: test verdict, shard (object + frames sorted by symbol), build replay (status, streams, files
  with clean relative paths).
- `code`: emitted function (bytes, relocations, unwind rows, line rows, frame size).
- Table: test that every cut and every flipped byte of a saved table is refused, and equal results save
  equal bytes (`sema/query/reuse_test`).

Lane 2 (driver wiring): key each kind (`cir.hash.fingerprint` + used summaries + settings, etc.); call
`function.encode` after the analyses and `decode` before them; the symbol numbers of `code` relocations are
the function's own symbol table order; a build entry's diagnostics are in its rendered `stderr`.
