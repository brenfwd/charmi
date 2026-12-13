# Lane: charmc2/src/syntax

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-syntax (branch rw-syntax).
Contract: `charmc2/src/syntax/TODO.md` (and `charmc2/TODO.md`: the conventions, the decided differences).
`base/` is implemented: read its modules' doc comments.  Directories you depend on that are being written in
parallel (`source`, `diag`, `target`): use only what their contracts' "Surface" sections promise; where you
need one before it exists, write against the promised surface behind a small fake in your tests and say so.
This directory is one of the three representations the whole compiler is built on.  Other lanes will write
fixtures in its text form and code against its reader views before anything can produce it from source, so:
get the surface right first, document the text form completely in the module that implements it, and treat any
doubt about the representation as a question for the design owner rather than a local choice.
The grammar is chapter 2 of the specification as it is now (it was just brought up to date), with section 6.4
for macro arguments; `charmc2/inventory/language.md` sections 1-2 list every token, production, prose-only form
and the 20 places that need lookahead or context.  The acceptance list is your oracle: every `.charmi` file in
the repository must parse without a diagnostic, including the frozen `charmc/` tree, which you may feed to your
parser as input files by path (a loop over `git ls-files '*.charmi'`) but never open to read.
