# Lane: charmc2/src/project

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-project (branch rw-project).
Contract: `charmc2/src/project/TODO.md` (and `charmc2/TODO.md`: the conventions, the decided differences).
`base/` is implemented: read its modules' doc comments for what it gives you (typed ids, `Run`, `Symbols`,
`AppendTable`, `Fingerprint`/`Hasher`, `BitSet`, `Scratch`, `Stop`, `Ctx`).  Other directories of your layer are
being written at the same time by other lanes: use only what their contracts' "Surface" sections promise, and if
you need one of them before it exists, write against the promised surface and say so in your report.
Scope for now is milestone 1 of your contract: `Manifest` (every key, with diagnostics), `Workspace`,
`SourceRoots`, `Settings` with its fingerprint, the user configuration and the table of environment variables.
`Lock` and `PackageGraph` (version selection) follow in the same lane if time allows; say where you stopped.
`charmc2/inventory/std-contract.md` section 5 lists every table and key with its source in the documentation.
