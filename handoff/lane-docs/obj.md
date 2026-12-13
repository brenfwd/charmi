# Lane: charmc2/src/backend/obj (object file writers)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-obj (branch rw-obj).
Contract: `charmc2/src/backend/obj/TODO.md` (and `charmc2/TODO.md`: conventions: `unsafe` only in `base` and
`jobs`, no source file over 1,500 lines, both checked by `./x next lint`; `charmc2/PLAN.md` sections 3 and 6).
Implemented below you: `base` (ids, tables, `Store`, hashing, `Ctx`), `targets` (`Target`, `ObjectFormat`,
platforms).  Nothing above you exists yet: the encoders that will hand you sections, symbols and relocations
are later lanes, so your tests build objects by hand through your own surface.
The formats are public standards (the ELF gABI and the x86-64 and AArch64 psABI supplements, Apple's Mach-O
headers documentation): work from them, cite the section beside each structure, and check every object you
write against independent readers available on this machine (`llvm-readobj`, `llvm-objdump`, `llvm-nm` from the
vendored LLVM: find them with `./x deps` or under the repository's dependency directories; `readelf`/`nm` if
installed), in tests that skip with a clear message when no reader is found.  A written object must also link:
where the vendored `lld` is available, link a hand-built object that defines `main` returning a constant with
the repository's start-up objects the way `charmc` does it (observe the installed compiler's link line with
its verbose flag as a black box) and run the result for x86-64 Linux.  Determinism is part of the contract:
the same inputs give the same bytes; no timestamps, no host paths.
There is no turn or context budget: finish the contract yourself, committing verified work as you go.
