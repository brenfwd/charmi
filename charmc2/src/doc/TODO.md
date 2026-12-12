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
