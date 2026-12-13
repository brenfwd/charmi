# Lane: charmc2/src/index (declarations, scopes, the module graph)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md (read all of it, including the section added 2026-12-15).
Worktree: ~/source/rw-index (branch rw-index).
Contract: `charmc2/src/index/TODO.md` (read also its amendment on `base.decl`: the declaration path table lives
in `base`; you fill it).  Specification: section 7.6 (modules, packages, imports, source roots), chapter 2
(items), 6.4 (macros: what an expansion may declare), and `charmc2/inventory/language.md` sections on name
lookup order.
Below you: `syntax/` (tree, views, `Decl` view, item hashes), `project/` (`SourceRoots`, `Workspace`,
`Settings`), `source/` (`Files`, loaders, the input log), `base.decl`.
Everything here is syntactic and per file, so it is cached by file content and survives edits elsewhere: that
is what makes the one-second re-check possible.  Design first, in the module doc comment, and send it for
confirmation: what a file's index holds and its stable form (what is a function of the file's bytes alone and
what needs the module graph), how `DeclPath`s are made stable under edits (the invariant in the contract),
how lexical scopes are stored for `sema/resolve` to walk, how the module graph is built incrementally (which
question each import asks of the loader, in the input log's terms), and the fingerprints `sema`'s input
queries will compare.
