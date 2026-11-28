# Lane brief template (swarm)

The short, harness-neutral template is `../../charmi-delegate/references/brief.md`: prefer it, and name the skills
(`charmi-nav`, `charmi-inner-loop`, `charmi-land`) instead of restating their rules.  The swarm form:

@lane-<id> You own lane `<lane>`: `docs/checklists/<EXACT FILE — ls it first>` items <N..M>.
- Worktree `/home/user/source/charmi-<lane>`, branch `<lane>`, base origin/<trunk> `<sha>`; push after each green step.
- Read `CLAUDE.md` first (use `./x` for memory caps on every compile/run, `tools/coord/charmc-slot`, no shell wait
  loops, kill only your PIDs, no `git stash`, bugs fixed immediately with a regression test, no wall-clock tests,
  readable code; "Charmi can't X" claims need a `./x try` probe or spec cite).
- Reserved: decisions `D-<a>..D-<a+9>`; error codes `<codes>` if needed (grep trunk + live branches before adding more).
- Tools (the "Instead of / Run" table in CLAUDE.md): first call `./x st; ./x todo <checklist>`; find with
  `./x sym|uses|outline|map|doc|d`, then read a line range (no `grep -rn`, `cat`, or `sed -n` paging); build, test
  and probe as `./x q check` (~8s), `./x q dev` (-O0 into `build/dev/charmc`), `./x q test <mods>` (uses
  `build/dev/charmc` when built), `./x q -- <cmd>`, `./x try`; grep `build/q/*.log`.  std/examples-only lanes use
  the published `-O2` charmc with `CHARMI_STDLIB=$PWD/std`.
- Before DONE: `./x preflight` (tracked `scratch/*`, `./x fmt --check`, and `$STAGE1 check src/main.charmi` 0 errors);
  targeted `./x test` targets; tick checklist items only with evidence; clean tree.
- Ergonomics lanes: before/after on real code, diagnostics with `help`, comparison with Rust/Swift/Zig, docs + LSP +
  formatter in the same slice.
- Keep `docs/llm.md` deleted.
- Report once: `@verifier-<a|b> DONE <lane> <sha> GATE_TESTS="..."` with per-item status and evidence; limitation claims cite their probe.
