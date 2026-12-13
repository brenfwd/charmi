# Lane: charmc2/src/diag

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-diag (branch rw-diag).
Contract: `charmc2/src/diag/TODO.md` (and `charmc2/TODO.md`: the conventions, the decided differences).
`base/` is implemented: read its modules' doc comments for what it gives you (typed ids, `Run`, `Symbols`,
`AppendTable`, `Fingerprint`/`Hasher`, `BitSet`, `Scratch`, `Stop`, `Ctx`).  Other directories of your layer are
being written at the same time by other lanes: use only what their contracts' "Surface" sections promise, and if
you need one of them before it exists, write against the promised surface and say so in your report.
`charmc2/data/codes.tsv` holds the code table (code, name, family, severity, summary); `charmc2/explain/` the
explain texts.  The exact renderings are observable behaviour: `charmc2/inventory/std-contract.md` section 6
records the three formats with probes; reproduce them byte for byte and keep golden files for them.
`source/` is being written in parallel: you need only `FileId`, `Span`, `Files.bytes`, `line_col` and `line_text`
from it; define a small in-test fake behind the same signatures until it lands, and no private copy in the code.
