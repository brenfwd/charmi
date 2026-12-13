# Lane: charmc2/src/fmt (the formatter)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md (read all of it, including the section added 2026-12-15).
Worktree: ~/source/rw-fmt (branch rw-fmt).
Contract: `charmc2/src/fmt/TODO.md`.
You are the parser's first client: `syntax/` gives you the tree with every token and the comments
(`syntax/tree`, `syntax/view`, `syntax/lexer`'s `Comments`; `parse` reports into a `Buf` you pass).
The oracle is total and local: every `.charmi` file in this repository is already formatted by the installed
formatter (`charmi fmt --check` is part of the repository's checks), so (1) formatting any of them must give the
same bytes back, and (2) for any input, your output must equal the installed formatter's
(`~/source/cp-next/build/bin/charmc fmt` as a black box through `./x run --`; probe it with
deliberately misformatted inputs: long lines, comments in every position, blank lines, trailing commas, nested
closures and matches, brace groups, attributes).  Build a differential test over generated misformattings of
the repository's files (remove and add whitespace and line breaks deterministically from a seed; compare
with recorded outputs of the installed formatter kept as fixtures, so the test itself needs no installed
compiler).  The corpus test may read `tests/`, `std/`, `pkg/`, `examples/`, `charmc2/`; not `charmc/`.
Design first, in the module doc comment (the document model: how breaks, groups and indents are represented
and chosen; how comments attach; what "idempotent" and "width" mean exactly), and send it for confirmation
with any rule of the installed formatter that you find surprising or think wrong (reproduce it anyway; list it).
The parser's item hash must be unchanged by formatting: add that run to your tests (the syntax lane could only
simulate it).
