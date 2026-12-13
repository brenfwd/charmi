# Lane: charmc2/src/targets

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-targets (branch rw-targets).
Contract: `charmc2/src/targets/TODO.md` (and `charmc2/TODO.md`: the conventions, the decided differences).
`base/` is implemented: read its modules' doc comments for what it gives you (typed ids, `Run`, `Symbols`,
`AppendTable`, `Fingerprint`/`Hasher`, `BitSet`, `Scratch`, `Stop`, `Ctx`).  Other directories of your layer are
being written at the same time by other lanes: use only what their contracts' "Surface" sections promise, and if
you need one of them before it exists, write against the promised surface and say so in your report.
