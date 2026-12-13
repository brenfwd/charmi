# Lane: diagnostics without a location

Worktree: ~/source/rw-diagloc (branch rw-diagloc).  No contract file: this brief is the contract.
Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Conventions (`charmc2/TODO.md`): `unsafe` only in `base` and `jobs`; no hand-written source file over 1,500
lines; both checked by `./x next lint`.  There is no turn or context budget: finish the contract yourself,
committing verified work as you go.  Send design questions to the design owner (SendMessage to `main`), batched,
and keep working on what they do not block.
Language traps earlier lanes met: `package`, `union`, `type`, `linear` are keywords; `.{ .. }` does not exist
(name the struct in a literal); a line beginning with `.Variant(` continues the statement above; safe code may
not recurse (use work lists, or `@recursive` with a bound); `pub(test)` items are usable only inside `test`
blocks; a `Ctx` is linear; a struct holding `&T` beside a `Ctx` keeps `T` borrowed for the session (pass the
big thing as its own parameter); a method named `name` on a type breaks `expect a == b` on it.
The installed compiler prints some diagnostics with no location and no source excerpt: the code, the message,
then notes and help.  The `project` lane found them (`charmc2/src/project/`: its doc comments and
`golden/` directory name the cases: the unsupported-target error, the lint-table and format-table
configuration errors, the `build.generate` / `fetch` / `step` "needs ..." errors, the profile-name error) and
had to point them at a manifest entry instead, because `diag` has no such form.  The human rendering is
compared byte for byte with the installed compiler's, so:
1. Give `diag` a diagnostic with no primary position (in `Diagnostic`/`Builder`, `Buf`, `Sink` ordering: say
   where such diagnostics sort; `place`; the byte codec `diag/codec.charmi`), and render it in all four forms
   (human, short, JSON, JSON events) exactly as the installed compiler does: probe it as a black box
   (`~/source/cp-next/build/bin/charmc` through `./x run --`) with one input per case and each
   `--message-format`, and add golden files.
2. Make `project` use it for exactly the cases the installed compiler prints without a location (probe each;
   keep the entry position where the installed compiler has one), and update `project`'s golden renderings so
   that those cases are byte-identical to the installed output too (the first line of each golden file says
   how it was obtained).
Verify: `./x next test diag project`, `./x next lint`, `./x preflight`, `python3 tools/doc_drift.py`.
Report (12 lines): the form you added, per case same/different/not producible.
