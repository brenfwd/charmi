# doc/: documentation from source

Layer 10.  Depends on: `api`, `syntax`.  Milestone 7.
Behaviour: the `charmi doc` section of `docs/tooling.md` and its suite; the doc-comment rules of chapter 2 of
the specification (Markdown, examples that run as tests, links to items).

## Owns

- `charmi doc`: for a package or the standard library, the documentation of every public item: signature as
  written, the doc comment rendered, members, the items a type function returns, examples.  Output forms as
  documented (text for the terminal and for agents; the site form if documented).
- **Links** in doc comments to other items, resolved through `api/`; the warnings for a link that names nothing
  and for an unclosed code block.
- **Examples**: extraction of the code blocks that `driver/test` runs as doc tests.
- `charmi explain CODE` (the text comes from `diag.explain`).

## Invariants

- What is documented is what `api/` says is public; no separate notion of visibility.
- Output order is by declaration path; the same sources give the same bytes.

## Acceptance

- The documentation command's suite with the new binary.
- `charmi doc` over `std/` reports no broken link and matches a stored listing of item counts per module.

## Status

Done: `comment` (blocks, examples with fence lines, links, unclosed-block warning), `items` (page model and the
syntax provider), `render` (text, HTML site, `check_docs`), `examples` (`ExampleSet`: the `doc: NAME (line N)` tests),
`args` and `cli/doc_cmd` (`charmi doc [std|DIR] [--open] [--private] [--text] [-o DIR] [--stdlib DIR]`).
`doc std` reports no warning over `std/`.

Remains:
- `driver/test` runs `ExampleSet` as `doc: NAME (line N)` tests (the extraction exists, the runner does not use it).
- `charmi explain CODE` (needs `diag.explain`).
- The stored listing of item counts per module (`write_counts` exists) and its test.
- `@doc("text")` attributes are not read (only `///` lines); a type function's members are found only when its
  body ends with the type; the items come from `syntax` (an `api` provider would add re-exports and generic
  instances: it would fill `Items.record` with the same `Entry`).
