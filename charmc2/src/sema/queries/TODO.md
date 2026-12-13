# sema/queries/: the query declarations

Layer 5.  Depends on: `sema/query` (the engine), `sema/tt`, and the layers below `sema`.  Milestone 1, written
right after the engine, before any stage.

This directory holds declarations only: one module per query of the closed list in `sema/TODO.md`.  A
declaration is a type with `Key`, `Result`, `NAME`, `SLOT`, `STORE`, `VERSION` and the hooks the engine names
(`fingerprint`, `save_key`, `load_key`, `recover`, and `save`/`load` for results that are stored as values).
No compute function lives here: the stage that owns a query registers it with `engine.provide(Q, f)`.

Why a directory of its own: a stage may need a result that a later stage computes (a signature needs a constant;
a constant needs a body).  Both import the declaration from here, so no stage imports another against the
order in `charmc2/tests/layers.tsv`.

## Surface

- One module per query, named after it (`sema.queries.signature.Signature`), each with a doc comment that says
  what the result means, what it may read, and what its `recover` returns in a cycle.
- `Host`: the shared context every compute function reads through `db.host()` (the pool, the declaration
  table, the module graph, the settings, the symbols).  Read-only for compute functions except through the
  append-only tables.
- `register_all(engine)` is NOT here (it would import every stage); `sema/entry` wires stages to declarations.

## Invariants

- A `Key` is small, copyable and made of stable facts (declaration ids, type and value ids, symbols); its
  `save_key` writes content only (path fingerprints, structural keys), never a session id.
- A `Result` is immutable plain data or ids into session tables; what it points to lives in session memory
  (`db.keep()`).
- `fingerprint` covers everything a user of the result can observe and nothing else (no ids, no addresses, no
  positions unless the result's meaning includes them).
- `STORE` is chosen per query and justified in its doc comment: `.Value` when loading is cheaper than
  recomputing, `.Proof` when only validity matters to a later session, `.Volatile` for inputs.

## Acceptance

- Every query of the closed list has a declaration; a test lists the engine's declared queries against the list
  in `sema/TODO.md`.
- A round-trip test per `.Value` query: `load(save(result))` has the same fingerprint, in a second pool filled
  in a different order.
- A test per declaration that two keys naming the same thing in two sessions have equal stable keys.
