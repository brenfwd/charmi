# source/: files, bytes and positions

Layer 1.  Depends on: `base`.  Milestone 0.  This is the only directory, with `driver/`, that touches the file
system, and it does so only through a capability it is given.

## Surface

- `FileId`, and `Files`: the session's table of source files.  A file is its path *as given* (for messages), its
  anchored path (below), and its bytes.  `add(path, bytes) FileId`, `bytes(FileId) []u8`, `path(FileId)`.
  Bytes are immutable for the life of the session; a changed file is a new session (or, for the language server,
  a new revision of the file: `Files` is versioned by revision number, and holders of an old revision keep
  reading the old bytes).
- `Span { file: FileId, lo: u32, hi: u32 }`: a half-open byte range.  A source file is at most 4 GiB.
- Line tables, built on first use: `line_col(FileId, offset) LineCol`, `line_text(FileId, line) []u8`,
  `offset(FileId, line, col)`.  Columns come in three units, converted here and nowhere else: bytes, the column
  the terminal rendering shows, and UTF-16 code units (the language server protocol).
- `Loader`: the interface through which files are found and read: `read(path)`, `exists(path)`,
  `list(dir)` (names in byte order), `canonical(path)`.  Three implementations: over the file-system capability;
  over an in-memory map (tests, and the text forms' fixtures); an overlay of unsaved editor buffers on top of
  another loader.
- The **input log**: every question a loader answered during a compile (this file with this content hash; this
  path does not exist; this directory has these entries), in the order asked.  The cache replays it to decide
  whether an earlier result still stands, and `--emit-deps` prints the files in it.
- **Anchored paths**: a path stored relative to one of the compile's anchors (package root, repository root, the
  standard library, the package cache, the vendored-library cache, the home directory), so that a cache entry
  made in one checkout is valid in another.  `anchor(path) AnchoredPath`, `resolve(AnchoredPath) path`.

## Invariants

- No absolute path enters a fingerprint, a cache key or a dump; only anchored paths and content hashes do.
- `Loader.list` returns names in one fixed order on every platform.
- Positions are computed from bytes only; an invalid UTF-8 sequence is one column per byte and never an error
  here (the lexer reports it).

## Open points to settle by observation (record the answer in `docs/spec/`, section 8.5, then implement)

- Which column unit the human rendering prints after `file:line:` and how carets are placed under a line that
  contains tabs or characters wider than one column.

## Acceptance

- Unit tests of line tables on empty files, files without a final newline, CRLF, multi-byte characters, tabs.
- A replay test: a compile's input log, replayed against an unchanged tree, reports no difference; after each
  kind of change (content, deletion, a new file in a listed directory, a new file earlier in a search path) it
  reports that change first.
- A relocation test: the same package in two directories yields equal anchored paths and equal input logs.
