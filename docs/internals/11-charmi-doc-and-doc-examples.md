## charmi doc and doc examples

`charmi doc` (charmc/src/tools/docgen.charmi, D-2082) lexes and parses each module of the package and of std (driver.read_source
and driver.parse_into; no sema), walks the module's items and the members of types (also the type a `fn ... type`
returns), and copies names, signatures (source text up to the body, dedented), `///` texts (fields and variants:
scraped from the lines above, as the language server does) and line numbers into one byte pool (`Site`).  Only
when the pool is complete are pages rendered from views of it: docmd.render turns the Markdown into escaped HTML,
`LinkSet` gives each page its links (the module's own items, then full paths, then unique type names), and the
site is written to target/doc.  Doc examples (D-2083): when a test runner is compiled, driver.doc_test_scope sets
`Diagnostics.doc_tests`; driver.read_source (the entry) and resolve.load_module (a module of the tested scope) run
doctest.rewrite on the text before parsing, mark the file (`mark_doc_file`), and the parser lifts a `test` found in
a member list of a marked file to module level (`lift_doc_test`).  The rewrite keeps every line and column.

Features (D-2042..D-2046): build/features.charmi.  project.read_doc hands `[features]` to features.read_features_table
(`Manifest.features`, one `FeatureSpec` per entry, its items `,`-joined in one pool text) and a dependency entry's
`optional` / `features` / `default-features` to read_dep_feature_key (`DepSpec`); features.check_features then checks
the manifest (K0002: unknown items, `dep:` rules, cycles; K0107). driver.stage_project calls features.resolve after the
search path is built: a work list over the packages from the root (`--features` / `--no-default-features` /
`--all-features` as `features.Selection`), the requests of every built package to its dependencies repeated until
nothing changes (Cargo's union), written to `PackageInfo.features_on` / `features_declared`.  sema copies them into
`state.EmbedPkg` (embed_check.set_search_path); reflect_body's `build.feature` finds the calling package through the
call's file (module -> root -> package, as `@embed_file` does) and folds to a `bool` literal or reports K0002.
buildstore.build_key adds the canonical selection (features.canonical: sorted, deduplicated) and the two flags.

`charmi watch` (D-2067, D-2068) is tools/watch.charmi, dispatched from cli.run before the compiler's commands.  It
spawns this executable again (sys.exe_path_into) with CMD and its arguments, and polls the root (the manifest's
directory made absolute, so a removed package is a failed `stat`): watch.fingerprint walks it with sys.list_dir and
sys.stat_ids (lstat) and folds path, inode, size and mtime into an order-independent sum (`ignored` names the
skipped entries).  watch_loop starts a run once `State.last_change` is DEBOUNCE_MS old; supervise polls the child
(`try_wait`) and the tree, and for `run` / `test` stops the child on a change (watch.stop: SIGTERM through
sys.signal_pid to the child and the descendants read from /proc/PID/task/*/children, SIGKILL after
KILL_AFTER_MS).  poll keeps the interval at max(POLL_MIN_MS, POLL_FACTOR x the last walk).  Tests:
tests/charmc/test_watch.py.

