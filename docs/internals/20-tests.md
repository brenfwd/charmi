## Tests

`tests/run_tests.py` discovers:

* `tests/run/**/*.charmi` -- must compile and run. Header comments:
  ```
  // expect-output:
  // Hello, Charmi!
  // 42
  // expect-exit: 0        (optional, default 0)
  ```
  The expected stdout is the `//` lines following `// expect-output:` up to
  the first line that is not a `//` comment or is another directive (such as
  the `// expect-exit:` above; decisions D-032), each with the leading `// `
  (or `//` for empty lines) removed, joined with `\n`, plus a final newline.
  A file with no `expect-output` block expects empty stdout.
  Phase 5f (D-263) adds `// run-args: a b c` (the program's arguments),
  a `// run-stdin:` block (its standard input; /dev/null without one),
  repeatable `// run-env: KEY=VALUE` lines and an `// expect-stderr:`
  block (matched exactly when present).
  Phase 6a (D-338) adds repeatable `// c-source: FILE.c` lines: the harness
  compiles each file beside the test with `cc -c -fPIC` at the variant's `-O`
  level (and `-g`) into the build directory and links the object through
  `--link-arg` (`Expectations.c_sources`, `c_objects`).
  Phase 6b (D-341) adds repeatable `// c-bindgen: HEADER [FLAGS...] -o
  MODULE.charmi` lines (run, reject and `tests/test` cases): the harness runs
  `charmc bindgen` first (`bindgen_modules`; HEADER relative to the test
  unless absolute), writes MODULE (a relative module path, `c/zlib.charmi`)
  below a temporary root and builds with `-I ROOT`; under
  `CHARMI_SKIP_BINDGEN=1` such a case passes as "skipped".
* `tests/reject/**/*.charmi` -- must fail to compile with exactly the listed
  errors (set equality on (file, code, line); the file is the test itself
  unless `in FILE` is given, see multi-file tests below):
  ```
  // expect-error: L0001 at line 12
  ```
  Offending lines should also carry a trailing marker comment `// <- L0001` so
  humans can see them; the harness cross-checks that every marker line is in
  the expected set (and vice versa) and flags mismatches as test bugs.
* Package tests (decisions D-088, D-108): a directory below `tests/run`
  or `tests/reject` containing `charmi.toml` is one test, a package; the
  harness runs the compiler in that directory without FILE (so it builds
  the package's entry module, `src/main.charmi` or `[package] main`),
  with the repository on `PYTHONPATH`.  Every `.charmi` file in that
  directory tree belongs to it, never a test of its own (a file elsewhere
  is a single-file test only if it has an `// expect-*` directive: a file
  without one is a helper module that tests import, e.g.
  `tests/run/shared/answer.charmi`, unless it declares `pub fn main(`,
  which is a TEST BUG; D-089).  Directives go in the entry module's file;
  an error in another file of the test is expected with
  ```
  // expect-error: L0103 at line 5 in src/util.charmi
  ```
  (`FILE` relative to the test directory), and the offending line in that
  file carries the `// <- L0103` marker.  Matching is on (file, code, line)
  with the diagnostic's file taken relative to the test directory.  A
  `std` subdirectory of the test directory is passed as `--stdlib std`.
  Examples: `tests/run/modules_basic/` (charmi.toml, src/main.charmi,
  src/util.charmi, src/geo.charmi, src/lib/shapes.charmi, src/clib.charmi),
  `tests/run/pkg_imports/` (every import form), `tests/run/pkg_entry_main/`
  (`main = "app.cli"`, two roots), `tests/run/pkg_search_path/` (`[source]
  path`, N0205), `tests/run/pkg_overlap_roots/` (overlapping roots, D-109).
* Files that tests embed with `@embed_file` (phase 4d, D-168) sit next to
  them -- `tests/run/embed_data/`, `tests/reject/embed_data/`, a package
  test's `src/data/` -- inside the test's source root; only `.charmi`
  files are tests or modules.  Files a test must not commit (symbolic
  links, FIFOs, unreadable or huge files) are made by
  `tests/unit/test_embed.py` in temporary directories.
* `// expect-error: CODE at fn NAME in <std>/FILE` (phase 4e, D-178; also in
  single-file tests) expects an error in a file of the repository's
  standard library, e.g. `std.meta.assert(false)`'s C0005 at the
  `@compile_error` of std/meta.charmi: `C0005 at fn assert in
  <std>/meta.charmi`; std files carry no markers.  The anchor (D-1482) is
  the function whose body reports it, not its line, so an edit above it in
  std moves no test: the harness maps a reported std line to the chain of
  functions (and named types) around it, `Box.new` for `fn new` in the
  struct `fn Box` returns, `Str.lit` for `fn lit` in `const Str = struct`.
  NAME is that chain or a dotted suffix naming one function of the file
  (`at fn push` is a TEST BUG when `List.push` and `PriorityQueue.push`
  both exist).  `at line N in <std>/FILE` remains only for a line outside
  every function; a pinned line inside one is a TEST BUG whose message
  gives the anchored form.  Two errors with one code in one function are one
  expectation; tell them apart with `expect-message` lines.  After merging a
  branch that adds pinned std lines, `uv run python
  tests/anchor_std_expectations.py --base MERGE_BASE` rewrites them (with
  the std they were written against) and `--check` lists them.
* `// expect-warning: N0205 at line 4 [in FILE]` (run and reject tests,
  D-106): the reported warnings must equal the expected set (run tests are
  built with `--error-format=short`); warning lines carry `// <- N0205`
  markers like errors.
* `// expect-message: CODE at line N [in FILE]: TEXT` (run and reject tests,
  D-1601; `CODE at fn NAME in <std>/FILE: TEXT` for std, D-1482): the wording.  After the case passes, one more `charmc check` (or
  `build`, for a backend error) prints the human format, and TEXT must be a
  substring of the diagnostic with that code at that line (message, label,
  note or help).  Several per case; each needs a matching expect-error or
  expect-warning.  Later slices test their error texts this way
  (tests/reject/t0202_non_exhaustive.charmi, t0905_beside_errors.charmi).
* `tests/unit/test_*.py` -- `unittest` modules for individual stages.
  `tests/unit/test_trap_audit.py` is the trap audit (D-125): it compiles
  every `tests/run` program and example in-process and fails on any
  `llvm.trap` / `llvm.debugtrap` / `llvm.ubsantrap`, or an `unreachable`
  that is neither directly after a `noreturn` call nor in a block without
  predecessors, in codegen's IR and after the `-O0` and `-O2` pipelines.

`run_tests.py` uses `charmc check --error-format=short` for reject
tests -- `build` to a temporary executable for one expecting a code of
`BACKEND_CODES` (P0202, reported after codegen; D-131) -- and `build` +
executing the binary for run tests, runs tests in
parallel, prints a summary, and exits non-zero on any failure. Options:
`-k SUBSTR` to filter, `-v` for details, `--unit` to also run unit tests,
`--variants "-O2;-Os;-g"` to build every run test once per set of extra
build flags, each of which must print the expected output (D-098).
`--also-variants "-O2;-Os;-g"` to build every run/test case with those
flag sets too, from the front end of its default build, reported as a
second list with its own count (what a separate `-k run/ -k test/
--variants` run reports).  With several flag sets a case is compiled once:
`charmc build|test FILE --variants "FLAGS;FLAGS..." -o DIR` runs the
front end (parse through the CIR checkers, `driver.compile_front`) once
and the back end per set (`driver.compile_variant`: codegen, stack check,
link, on copies of the result and the diagnostics), writing `DIR/K.stdout`,
`DIR/K.stderr`, `DIR/K.status` (last, by rename) and the executable
`DIR/K/<stem>`: exactly what a compile with only set K's flags prints and
exits with; `tests/unit/test_variants.py` checks over the corpus that the
back end leaves the CIR, HIR and call graph unchanged at every set (only
the layout memos of `types`, recomputed and compared, may be filled in)
and that each set's output equals its own compile's
(`--no-shared-front-end` compiles every set separately).  Each compile is a `charmc`
process (tests/compiler.py) in its own process group, with its own working
directory, `/dev/null` as input and its output in files, killed with its
process group at the compile timeout (with several flag sets: the timeout
times their number).  (charmi0's fork server, `tests/forkserver.py`, was
deleted with it.)
`./ci.sh` (the full tier, before every commit) runs everything (`uv run
python tests/run_tests.py --unit --also-variants "-O2;-Os;-g;-O2 -g;-Os
-g"`: the corpus, the run and test-block tests at those flag sets, and
tests/unit; then `charmc test std` and `charmc test std -O2
-g`, then `examples/check.py`, which builds each example at `-O0`, `-O2`,
`-Os`, `-g` and `-O2 -g` (one front end per example), and runs `charmc
test` on each example with `test` blocks at those levels, which must exit
0 and print its `// expect-test-output:` block; then `tests/run_lsp.py` and
the VS Code extension tests).  The stages are independent and run
concurrently, each into its own log; ci.sh prints the logs in that fixed
order.  Its unit tests run with `CHARMI_PERF=skip`, which skips the tests
marked `@performance` (`tests/procs.py`: they time the compiler, and
contention with the other stages made them fail spuriously); once every
parallel stage has finished, a last, serial stage, `performance` (`uv run
python tests/run_tests.py --perf`: only the performance-marked tests of
tests/unit, found by their `charmi_tier` attribute, one process per module
and one at a time), runs them alone.  ci.sh then prints a PASS/FAIL table
(one row per stage, the performance stage included) and exits with the
first failing stage's status.  `./ci.sh --quick` (the inner loop, about
a minute) runs the corpus at `-O0`, tests/unit with `CHARMI_QUICK=1` --
which skips the tests marked `@corpus_wide` or `@performance`
(`tests/procs.py`) -- and `charmc test std`, and says that it is the
quick tier.  `--unit` and `tests/run_lsp.py` run each unittest module as
its own process (`CHARMI_UNIT_JOBS`, `CHARMI_LSP_JOBS`, default min(8,
CPUs/2), longest first by the measured `UNIT_WEIGHTS` / `LSP_WEIGHTS`,
one TMPDIR each; the `SPLIT_MODULES` one process per class or test
method) and print unittest's summary for the whole run; the corpus-wide tests
(`TrapAuditTests`, `test_lower`'s corpus test, `test_variants`, the LSP
`PipelineCorpusTest`, whose two tests share one analysis per file) check
their programs in `CHARMI_TEST_PROCS` worker processes (`tests/procs.py`,
default 4) with their subtests and assertions unchanged; `examples/check.py` checks
`CHARMI_EXAMPLES_JOBS` examples at a time.  The full tier runs those
stages under a job server (`tests/jobserver.py`): `CHARMI_CI_JOBS` tokens in
a named pipe, one taken by every corpus case, test shard, corpus-wide item,
cross build, example and tests/minecraft's server build while it runs
(the shards and corpus-wide items -- the long chains -- first, the corpus,
cross and example builds when a token is free), so the stages share the
CPUs and the memory cap instead of each running its own full parallelism
at once.  Two corpus-wide unit checks run
inside the corpus stage's own `--variants` compiles instead of compiling
every program again (`tests/corpus_hooks.py`, installed in the compile
process by `tests/forkserver.py`): `--check-front-unchanged`
(`tests/front_digest.py`: the front end's CIR/HIR/call-graph digest before
and after every flag set's back end, `CodegenUnchangedTests`' check, which
`CHARMI_FRONT_DIGESTS=corpus` then skips) and `--trap-audit`
(`tests/trap_audit_hook.py`: the trap audit of the -O0 IR of the single-file
run programs, which `test_every_program` then leaves out under
`CHARMI_TRAP_AUDIT=corpus`; `tests/run_tests.py` drops either variable, so
that the unit test checks everything again, when a `-k` filter narrows the
corpus or the check cannot run there: `--no-shared-front-end`, `--compiler`).
A run program that builds at -O0 but leaves no audit record fails, and each
check wants more than 100 programs.  A long corpus-wide test can run as N shards
(`SLICED_SHARDS`; `CHARMI_CORPUS_SLICE=K/N` limits `each_result` to every
N-th item), the cross stage builds over one compile server from threads,
and zig's global cache is the caller's (`ZIG_GLOBAL_CACHE_DIR`), not
rebuilt per run.  `CHARMI_SHARD_TIMES=FILE` records the seconds of every
shard, corpus case, compile, cross build and example (where the weight
tables come from).
`CHARMI_CI_JOBS` (default: the CPU count) scales all of it down.  Timing
assertions in the unit and LSP tests measure CPU time (`time.process_time`,
`os.times` for children, `LspClient.server_cpu_time` for the server), never
wall-clock time, so the parallel run does not make them flaky.

Phase 5a (D-217):

* `tests/test/**/*.charmi` (and package directories under `tests/test`,
  directives in `src/main.charmi`) -- `test` blocks: run with `charmc
  test FILE --error-format=short` (a package: `charmc test` in its
  directory, with `--stdlib std` when it has one) and matched on `//
  expect-output:` (exactly the report on stdout) and `// expect-exit:`
  (default 0); `// expect-error:` / `// expect-warning:` lines with `// <-`
  markers are matched against the diagnostics (a compile error means exit
  1 and an empty report).  `--variants` builds them at each set of flags.
  Examples: `tests/test/mixed.charmi` (every failure description),
  `tests/test/pkg_tests/` (a package with a `tests/` root and N0205),
  `tests/test/early_exit.charmi` (`exit` and a signal).
* The std test policy: every module under `std/` has `test` blocks
  covering its `pub` functions, error paths included
  (`tests/unit/test_std_tests.py`); `./ci.sh` runs `charmc test std`.
* `tests/unit/test_trap_audit.py` also audits the test executables of the
  `tests/test` corpus and of `charmc test std`.

Phase 7b (D-430..D-438): `tests/unit/test_audit.py` -- the goldens of
`tests/audit/<case>/` (`cmd` = the command-line arguments, optional `exit`,
`audit.json` and `audit.txt`, the case's absolute path removed;
`CHARMI_AUDIT_REGEN=1 uv run python -m unittest tests.unit.test_audit`
rewrites them), the site / macro / generic / target / test / embed / cache /
dependency (path and offline git, `tests/gitrepo.py`) interactions, the
`[audit]` K0001 cases, F0002 / F0003 (run_tests.py drives build / check / test
and has no audit cases), two hash seeds, a corpus-wide test (every
`tests/run` program audits without I0001 and its checked sites contain the HIR
sites, equal to them without comptime-only and pre-check sites), and the
performance tests (`audit std` within 1.2 x the front end of `charmc test
std`; 100 and 1,000 sites, memory-capped); `tests/unit/test_std.py` checks
std's SAFETY comments with `audit std`; `examples/packages/audit_demo` has
`audit.expected.txt` (examples/check.py); tests/lsp/test_features.py
`UnsafeAuditFeatureTest` covers the lens and the hover.

Phase 7a (D-424..D-428): `tests/unit/test_deps.py` holds the K0001 / K0101 / K0201
cases (manifest, lock, resolution, views, collisions, interactions, scaling)
and the git tests, which build bare repositories offline with
`tests/gitrepo.py` (`make_bare_repo`, `Repo`, `rmtree_force`: `file://` URLs,
the clean git environment, a private cache; skipped without `git`; 7b reuses
it); package tests below `tests/run` / `tests/reject` / `tests/test` may hold
path dependencies in a subdirectory with their own `charmi.toml`
(`tests/run/dep_path`, `dep_linear`, `tests/test/dep_tests`, the `n0101` /
`n0102` / `n0201` / `l0001` `dep_*` reject packages); tests/lsp/test_packages.py's
`DependencyPackageTest` covers the language server.

### charmc's dumps and goldens (phase 8b, D-482..D-490; M4, D-1475/D-1476)

charmc (charmc/, the compiler in Charmi; conventions in charmc/CONVENTIONS.md) was compared with charmi0 case by case
by a differential harness (`tests/charmc/harness.py`, the reference runs, the parity and divergence ratchets,
`port_map.txt`, `check_port.py`, `PORTED.md`, the reached-stages log, the fork server); all of it was deleted with
the Python compiler.  What replaced it is `tests/charmc/golden.py`: the dumps below of about 40 chosen
corpus cases as readable text, tests/charmc/goldens/dumps/MODE/CASE.txt, so a change in what charmc emits shows as a
diff in review (it began as one digest per case over the corpus and std; w23 cut that to the curated set: 2,023
cases x 4 digests nobody read, regenerated by every train).  Updated by `golden.py --update` in the lane that changes
the output.  `tests/charmc/wasm_build.py` builds HEAD's charmc from the wasm seed; `tests/compiler.py` names it.

* **Dumps** (`charmc check`; stdout, then the diagnostics as usual; several
  FILEs each after a `== PATH` line in argv's spelling, one FILE or package
  mode none). `--emit-tokens` lexes only (stage `lex`): one line per token,
  `line:col kind text [value=..] [suffix=..] [byte] [raw] [escaped]
  [invalid] [deferred=CODE].. [nl] [doc=..]`; a raw group is `line:col group
  N tokens [unterminated] [nl]`, its tokens indented two spaces, then its
  closing brace's line with ` end-group`. `--emit-ast` parses only and prints
  `parser.dump(module, spans=True)`: lists `(head@line:col child ...)` in
  `node_tree`'s order, optional children `_`, flags as words (`pub`,
  `line-start`, `value-next-line`, `nl`, `names-env`, `doc="..."`), broken
  over lines past 100 columns. Scalars: text and doc comments as JSON strings
  (`lexer.dump_str`, `json.dumps(ensure_ascii=False)`), byte strings the same
  when UTF-8 else `b"..\xHH.."` (`dump_bytes`), integers in decimal, floats as
  `float.__repr__`; never Python's `repr` or `id()`. `to_tree`,
  `format_flat` and `format_pretty` are iterative (a work list; `FlatTree`
  holds the tree as arrays), so any nesting the parser accepts dumps.
  Every ast.py field is dumped or listed with a reason in
  tests/charmc/ast_exclude.txt (tests/unit/test_dumps.py checks it).
  `--dump-modules` runs through resolve: per module in load order `module
  NAME path=P roots=[KIND:DIR[@PREFIX], ...] imports=[IMPORT->TARGET, ...]`
  (`|`-joined targets for a package `.*`, `?` for a failed one) and ` extra`
  / ` implicit` for the test runner's extra files and std.testing; `test
  --dump-modules` shows the test executable's graph. Paths are `$STD/...`
  below the standard library and `$ROOT/...` below the working directory
  (`resolve.dump_path`). `--dump-hir` (phase 8g, D-680) runs through sema
  and prints `hir.format_program`: one pretty-printed list per top-level
  entry in `HProgram` order (functions, externs, structs, main, link_libs,
  enums, prechecks, vtables, tests, ...); a node is `(Kind@line:col TYPE
  required-fields... (field value)...)` -- the class name without `H`, the
  type for an expression or pattern, defaulted fields only when not at their
  default; locals `name#id` (a function's `locals` in full), `fn:NAME` /
  `extern:NAME` / `vtable:NAME`, `Kind@line:col` for a reference to a node
  printed elsewhere (`break` targets, unsafe blocks), `#Class` for comptime
  objects. Goldens: tests/charmc/goldens/ and goldens/dumps/MODE/CASE.txt (tests/charmc/golden.py).



