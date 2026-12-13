# Lane: a shareable session store in base, and no `unsafe` outside the foundations

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-store (branch rw-store).  No contract file: this brief is the contract.
Why: `diag` needed two `unsafe` blocks (`diag/keep.charmi`, `diag/sink.charmi`) because safe code cannot keep a
slice copied into an allocator beyond the allocator's borrow, and a struct that holds an allocator cannot be
shared between workers.  `base/symbols` already has what is needed, privately: a page-mapped, append-only byte
store whose slices stay valid for the session.  Every session-wide table will need the same thing.
Deliver:
1. `charmc2/src/base/store.charmi`: the public, shareable (usable from many workers at once), append-only
   session store: `Store.init()`, `deinit`, `keep_bytes(bytes) Stop![]u8` (a copy valid until `deinit`),
   `keep(comptime T, items: []T) Stop![]T` for plain-data element types (state and check at compile time what
   "plain data" must mean for this to be sound), `bytes()` for accounting.  No allocator parameter (page-mapped,
   like the tables).  Concurrent test (8 workers, every kept slice read back equal), sizes and the per-call cost
   recorded.  The `unsafe` this needs lives here, each block with a one-line reason.
2. `base/symbols` uses it instead of its private store (no behaviour change; its tests pass unchanged).
3. `diag/keep.charmi` and `diag/sink.charmi` use it and contain no `unsafe`; diag's tests and golden files pass
   unchanged.
4. A rule with a check: `unsafe` appears only in the foundations.  Add to `charmc2/tests/` (beside `layers.py`,
   run by `./x next lint`) a check that fails when a file outside an allowlist of directories contains an
   `unsafe` block or `unsafe fn`; allowlist to start with: `base`, `jobs`.  Other directories that will
   legitimately need it (the LLVM C interface, the linker interface, the interpreter's memory, object writers)
   are added when their lanes ask the design owner.  Fix or report any other current offender (`source`,
   `targets`, `types`, `project` on `rewrite` as of now); do not touch directories other lanes are writing
   (`syntax`, `cir`, `jobs`, `sema`, `types`, `project`): list their offenders in your report instead.
   Add one line to "Conventions every directory follows" in `charmc2/TODO.md` stating the rule.
There is no turn or context budget.  Verify: `./x next test base diag source`, `./x next lint`, `./x preflight`,
`python3 tools/doc_drift.py`.  Report (15 lines): surface, the soundness condition for `keep`, offenders found.
