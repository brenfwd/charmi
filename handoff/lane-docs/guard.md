# Lane: a clean-room guard in the ./x navigation tools

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md (read all of it, including the section added 2026-12-15).
Worktree: ~/source/rw-guard (branch rw-guard).
No contract file: this brief is the contract.  You work on Python tooling (`tools/xcli/`), not on the compiler.
The rewrite's rule is that implementers never look at the old compiler (`charmc/src`, `charmc/tests`,
`charmc/testdata`, `docs/internals`).  Twice a lane ran a navigation command without explicit paths
(`./x find NAME`) and was shown lines from the old tree.  A rule that depends on remembering is not a rule:
make the tools enforce it.
1. A checkout is a clean room when a file `.clean-room` exists at its root (one path per line: the forbidden
   paths; `#` comments).  Add the file name to `.gitignore`; do not track one.
2. In a clean room, every `./x` navigation command (`find`, `grep`, `uses`, `sym`, `sig`, `at`, `outline`,
   `map`, `hover`, `def`, `doc`, `changed --diff`: check `./x help` and `tools/xcli` for the full list) never
   prints a line from a forbidden path: default searches skip those paths silently and say so in one line
   (`N forbidden paths skipped (clean room)`), and an explicit path inside one is refused with exit status 2
   and a one-line message.  Implement it once, where paths are resolved, not per command.
3. Tests in `tests/unit/` beside the existing xcli navigation tests: with and without the marker file, for a
   default search, an explicit forbidden path, and a path that only shares a prefix (`charmc2/` must never be
   caught by `charmc`).  The existing navigation golden tests must pass unchanged (no marker file there).
4. `./x help` mentions it in one line.  `CLAUDE.md` is not changed.
Verify: `./x q -t 900 test tests.unit.test_xcli_nav` and your new test module, `./x preflight`,
`python3 tools/doc_drift.py` (note: that script scans every tracked text file for internal-process wording;
read its messages if it objects to yours).  Report (10 lines).
