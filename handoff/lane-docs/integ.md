# Lane: make the whole new package compile and test as one

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md (read all of it, including the section added 2026-12-15).
Worktree: ~/source/rw-integ (branch rw-integ).  No contract file: this brief is the contract.
Many lanes wrote `charmc2/src` in parallel and each tested its own directory (`./x next test DIR`).  Merged,
the package as a whole does not compile in test mode: `./x next test` (no arguments: what the CI stage
`tools/ci_next.sh` runs) fails.  Known breaks (there may be more behind them; the compiler stops at 50 errors):
- `backend/obj/testctx.charmi`: a `match` over `base.stop.Stop` lacks the two newer variants (`Abandoned`,
  `Exhausted`); look for the same in every other directory's tests.
- `syntax/corpus.charmi`: uses `diagnostic.primary.at`; `Diag(P).primary` is now `?Label(P)`.
- `project/kit.charmi`, `project/workspace.charmi`: borrow errors (B0101) that only show when the whole
  package is compiled; `project/settings.charmi`: four unused-result warnings.
Deliver:
1. `./x next test` (the whole package) passes with no error and no warning, and so does each directory alone.
   Fix each break where it is, minimally and in the style of the file; do not change any directory's public
   surface without asking the design owner (SendMessage to `main`).  Where a fix needs a judgement about a
   lane's design, ask.
2. `./x next check` checks nothing today, because `charmc2/src/main.charmi` is a stub that imports nothing.
   Make the whole tree checked: find out how the installed compiler can be asked to type-check every module of
   a package without a `main` that reaches it (probe: `charmc check` with a directory or several files, a test
   build without running, a root module that imports every directory); choose the form that reports every
   error in every file including code no test reaches, and make `./x next check` do that.  Say what you found
   about why per-directory test runs did not show the `project` borrow errors (which code does a per-file test
   build not check?), since every lane's verification relied on it; if the answer is that the installed
   compiler checks only reachable code, then `./x next check` must be the full check and
   `/tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md`'s verification line should say so: propose the sentence in your report.
3. `./x next lint` and `./x next fmt` pass, except for what another lane is fixing right now: do not touch
   `charmc2/src/sema/query` (a lane is rewriting it onto base primitives and formatting it) beyond the
   minimum needed to compile; list anything you had to change there.
4. Measure and report: wall time of `./x next check` and `./x next test` for the whole package on this
   machine (one run each; these are the development loop of the new compiler until it compiles itself).
Other lanes are working in parallel in `backend/lir`, `interp`, `analysis/flow`, `fmt`, `index`, `sema/tt`,
`sema/queries`, `sema/builtin`, `sema/query`, and will merge `rewrite`: keep your changes small and local so
their merges stay clean.  Verify also `./x preflight` and `python3 tools/doc_drift.py`.  Report (15 lines).
