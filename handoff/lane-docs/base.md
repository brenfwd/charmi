# Lane: charmc2/src/base

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-base (branch rw-base).
Contract: `charmc2/src/base/TODO.md` (and `charmc2/TODO.md` "Conventions every directory follows").
This is layer 0: every other directory builds on it, several of them are waiting for it, and its concurrent
tables are where a subtle bug would corrupt everything above.  Take the time to make `AppendTable` and `Symbols`
correct under concurrency and to prove it with the tests the contract asks for; keep everything else small.
Probe the language before you design: how distinct types are declared (specification chapter 3) for typed ids;
whether `?Id` of such a type has a niche; what `std.sync` and the atomics in `std` offer for lock-free reads;
which BLAKE2 entry points `std` exposes.  Report each probe's result in one line.
