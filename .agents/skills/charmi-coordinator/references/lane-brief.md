# Lane brief template (swarm)

The short, harness-neutral template is `../../charmi-delegate/references/brief.md`: prefer it, and name the skills
(`charmi-nav`, `charmi-inner-loop`, `charmi-land`) instead of restating their rules.  The swarm form:

@lane-<id> You own lane `<lane>`: `docs/checklists/<EXACT FILE — ls it first>` items <N..M>.
- Worktree `/home/user/source/charmi-<lane>`, branch `<lane>`, base origin/master `<sha>`; push after each green step.
- Read `CLAUDE.md` first (use `./x` for memory caps on every compile/run, `tools/coord/charmc-slot`, no shell wait
  loops, kill only your PIDs, no `git stash`, bugs fixed immediately with a regression test, no wall-clock tests,
  readable code).
- Reserved: decisions `D-<a>..D-<a+9>`; error codes `<codes>` if needed (grep master + live branches before adding more).
- Inner loop: `./x check` (~8s, type-check only), `./x dev` (-O0 build into `build/dev/charmc`), and `./x test ...`
  (automatically uses `build/dev/charmc` when built); std/examples-only lanes use the published `-O2` charmc with
  `CHARMI_STDLIB=$PWD/std`.
- Before DONE: `./x preflight` (tracked `scratch/*`, `./x fmt --check`, and `$STAGE1 check src/main.charmi` 0 errors);
  targeted `./x test` targets; tick checklist items only with evidence; clean tree.
- Ergonomics lanes: before/after on real code, diagnostics with `help`, comparison with Rust/Swift/Zig, docs + LSP +
  formatter in the same slice.
- Keep `docs/llm.md` deleted.
- Report once: `@verifier-<a|b> DONE <lane> <sha> GATE_TESTS="..."` with per-item status and evidence.
