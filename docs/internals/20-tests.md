## Tests

The compiler's tests are a corpus of annotated Charmi programs (`tests/run`, `tests/reject`, `tests/test`), Python
`unittest` modules (`tests/unit`, `tests/charmc`, `tests/lsp`), golden files, and the examples.  `./ci.sh` runs them in
tiers.  The test runner's own docstring (tests/corpus_runner/__init__.py) is the reference for directives and flags;
this chapter is the map.

### The corpus

`tests/run_tests.py` (the package tests/corpus_runner) discovers:

* `tests/run/**/*.charmi`: must compile and run.  Header comments:
  ```
  // expect-output:
  // Hello, Charmi!
  // 42
  // expect-exit: 0        (optional, default 0)
  ```
  The expected stdout is the `//` lines after `// expect-output:` up to the first line that is not a `//` comment or
  that is another directive, each with the leading `// ` (or `//` for an empty line) removed, joined with `\n`, plus a
  final newline.  A file with no `expect-output` block expects empty stdout.  More run directives:
  * `// run-args: a b c`: the program's arguments (split on whitespace);
  * a `// run-stdin:` block: its standard input (`/dev/null` without one, so no test can hang);
  * repeatable `// run-env: KEY=VALUE`;
  * an `// expect-stderr:` block: stderr must equal it exactly (unchecked otherwise);
  * `// run-timeout: SECONDS`: widens the program's hang guard, up to 60, for a test whose time follows the host's load;
  * `// run-hosts: NAME...`: runs the test only on a host named by an architecture or OS (`x86_64`, `aarch64`,
    `linux`, `macos`, `wasm32`, `wasi`) and skips it elsewhere;
  * repeatable `// c-source: FILE.c`: the harness compiles each file beside the test with `cc -c -fPIC` at the variant's
    `-O` level (and `-g`) and links the object through `--link-arg`;
  * repeatable `// c-bindgen: HEADER [FLAGS...] -o MODULE.charmi` (run, reject and `tests/test` cases): the harness
    runs `charmc bindgen` first, writes MODULE (a relative module path such as `c/zlib.charmi`) below a temporary root
    and builds with `-I ROOT`; under `CHARMI_SKIP_BINDGEN=1` (no libclang) such a case passes as "skipped".
  An unknown `expect-` or `run-` name is a TEST BUG.
* `tests/reject/**/*.charmi`: must fail to compile with exactly the listed errors, a set equality on (file, code,
  line):
  ```
  // expect-error: L0001 at line 12
  ```
  Offending lines carry a trailing marker `// <- L0001`; the harness cross-checks that every marker line is in the
  expected set and vice versa and reports a mismatch as a TEST BUG.  Reject tests run `charmc check
  --error-format=short`; one that expects a code only the back end reports (`BACKEND_CODES`: P0202, F0201) runs `charmc
  build` to a temporary executable instead.  A reject test may not have `run-*` directives.
* `// expect-warning: N0205 at line 4 [in FILE]` (run and reject tests): the reported warnings must equal the expected
  set; warning lines carry `// <- N0205` markers like errors.
* `// expect-message: CODE at line N [in FILE]: TEXT` (run and reject tests): after the case passes, one more `charmc
  check` (or `build`, for a backend error) prints the human format, and TEXT must be a substring of the diagnostic with
  that code at that line (message, label, note or help).  Several per case; each needs a matching `expect-error` or
  `expect-warning`.  Tests check their error texts this way (tests/reject/t0202_non_exhaustive.charmi,
  tests/reject/t0905_beside_errors.charmi).
* Package tests: a directory below `tests/run`, `tests/reject` or `tests/test` that contains `charmi.toml` is one test,
  a
  package.  The harness runs the compiler in that directory without FILE, so it builds the package's entry module
  (`src/main.charmi`, or `[package] main`).  Every `.charmi` file in that directory tree belongs to it.  Directives go
  in the entry module's file; an error in another file is expected with
  ```
  // expect-error: L0103 at line 5 in src/util.charmi
  ```
  (FILE relative to the test directory), and the offending line in that file carries the `// <- L0103` marker.  A `std`
  subdirectory is passed as `--stdlib std`; a `charmc.flags` file holds extra compiler words (`--features tls`,
  `--option max_players=3`).  A package test may hold path dependencies in subdirectories with their own `charmi.toml`
  (tests/run/dep_path, tests/run/dep_linear, tests/test/dep_tests).  Examples: tests/run/modules_basic/,
  tests/run/pkg_imports/ (every import form), tests/run/pkg_entry_main/ (`main = "app.cli"`).
* Outside packages a `.charmi` file is a test only if it has an `// expect-*` directive.  A file without one is a helper
  module that tests import (tests/run/shared/answer.charmi), and one that declares `pub fn main(` without a directive
  is a TEST BUG.  Files that tests embed with `@embed_file` sit beside them (tests/run/embed_data/,
  tests/reject/embed_data/)
  inside the test's source root; files a test must not commit (symbolic links, FIFOs, unreadable or huge files) are
  made by tests/unit/test_embed.py in temporary directories.
* `// expect-error: CODE at fn NAME in <std>/FILE` (also in single-file tests) expects an error in a file of the
  standard library, e.g. `std.meta.assert(false)`'s C0005 at the `@compile_error` of std/meta.charmi:
  `C0005 at fn assert in <std>/meta.charmi`; std files carry no markers.  The anchor is the function whose body
  reports it, not its line, so an edit above it in std moves no test: the harness maps a reported std line to the chain
  of functions (and named types) around it (`Box.new` for `fn new` in the struct `Box` returns).  NAME is that chain or
  a dotted suffix naming one function of the file (`at fn push` is a TEST BUG when `List.push` and `PriorityQueue.push`
  both exist).  `at line N in <std>/FILE` remains only for a line outside every function; a pinned line inside one
  is a TEST BUG whose message gives the anchored form.  Two errors with one code in one function are one expectation;
  tell them apart with `expect-message` lines.  `uv run python tests/anchor_std_expectations.py [--base REV]` rewrites
  pinned expectations (`--check` lists them).
* `tests/test/**/*.charmi` (and packages under `tests/test`, directives in `src/main.charmi`): `test` blocks, run with
  `charmc test FILE --error-format=short` (a package: `charmc test` in its directory) and matched on `// expect-output:`
  (exactly the report on stdout) and `// expect-exit:` (default 0); `expect-error` and `expect-warning` lines with `//
  <-` markers are matched against the diagnostics (a compile error means exit 1 and an empty report).  Examples:
  tests/test/mixed.charmi (every failure description), tests/test/pkg_tests/, tests/test/early_exit.charmi (`exit` and
  a signal).

### Running the corpus

`uv run python tests/run_tests.py [options]` compiles with `$CHARMC` (the compiler of `tests/compiler.py`, or
`--compiler CMD`), runs cases in parallel, prints a summary and exits non-zero on any failure (2 on a usage error).
Options (`tests/run_tests.py --help`):

| Option | Effect |
| --- | --- |
| `-k SUBSTR` | only cases whose path contains it (repeatable) |
| `-v`, `-j N` | details for passing tests; parallel jobs (default: the CPU count) |
| `--unit` | also run tests/unit as shards (below) |
| `--perf` | only the performance-marked unit tests, one process at a time |
| `--lint` | only parse and cross-check the test headers; no compiler needed |
| `--timeout S`, `--compile-timeout S` | hang limits for a program and for one compiler run |
| `--variants "-O2;-Os;-g"` | build every run test once per `;`-separated set of extra flags |
| `--also-variants "..."` | build every run and test case with those flag sets too, from its default build's front end |
| `--no-shared-front-end` | compile every flag set separately |
| `--cache-twice`, `--cache-smoke` | judge each case again from the build cache (below) |
| `--shard K/N` | only shard K of N of the cases (a stable hash of the path) |
| `--sample-seed SEED` | sample the variants and cache cases deterministically (`./ci.sh --sample`) |

With several flag sets a case is compiled once: `charmc build|test FILE --variants "FLAGS;FLAGS..." -o DIR` runs the
front end once and the back end per set, writing `DIR/K.stdout`, `DIR/K.stderr`, `DIR/K.status` (last, by rename) and
the executable `DIR/K/<stem>`: exactly what a compile with only set K's flags prints and exits with
(tests/unit/test_variants.py checks that the back end leaves the front end's results unchanged and that each set's
output equals its own compile's).  Each compile is a `charmc` process in its own process group with its own working
directory, `/dev/null` as input and its output in files, killed with its group at the compile timeout (with several
flag sets: the timeout times their number).

`--cache-twice` judges every run, reject and test case three times at `-O0`: the second time served by the build cache,
the third with `CHARMI_CACHE_ONLY=ast,check,obj` (the front end runs, LLVM's output comes from `obj`); the results must
be
the same, so that the directives hold on a hit exactly as on a miss.  One run case is also built with `-g` each time,
and
every `--cache-twice-remote N`-th case (default 16) is also built by a writer and then a reader of a `file://` remote
with empty local caches.  `--cache-smoke` is a fast subset of about 32 representative cases, including the `-g` and
remote legs.

### Unit tests

* `tests/unit/test_*.py`, `tests/charmc/test_*.py` and `tests/lsp/test_*.py` are `unittest` modules.  `--unit` (and
  `tests/run_lsp.py` for tests/lsp) runs each module as its own process, with its own `TMPDIR`, `CHARMI_UNIT_JOBS` at a
  time (default min(8, CPUs/2)), the longest first by the measured `UNIT_WEIGHTS`; modules in `SPLIT_MODULES` run one
  process per class or test method, and `SLICED_SHARDS` run as N slices (`CHARMI_CORPUS_SLICE=K/N`).  One `unit tests:
  Ran N tests in Xs, OK` line sums them up, as one `unittest discover` would.
* Corpus-wide tests (marked `corpus_wide` in tests/procs.py; the trap audit, `test_variants`, the LSP pipeline test)
  check their programs in `CHARMI_TEST_PROCS` worker processes (default 4).  Tests marked `performance` time the
  compiler against CPU-time budgets (`time.process_time`, `os.times` for children, never wall-clock time); they are
  skipped under `CHARMI_PERF=skip`, and `run_tests.py --perf` runs them alone, one process per module and one at a
  time.  `CHARMI_QUICK=1` skips both kinds.
* The trap audit (tests/unit/test_trap_audit.py) compiles programs and fails on any `llvm.trap`, `llvm.debugtrap` or
  `llvm.ubsantrap`, or an `unreachable` that is neither directly after a `noreturn` call nor in a block without
  predecessors.
* tests/charmc/ holds the tests that need a built charmc: `test_*.py` for the build cache, packaging, targets, the
  formatter and lints, bindgen, the language server's CLI and more (`ci_skip.txt` lists the exceptions, each with its
  reason; tests/unit/test_ci_discover.py enforces that every other module is run), `tooling.py` (charmc's tools
  against their goldens: `charmc audit` on tests/audit/<case>/ with `cmd`, optional `exit`, `audit.json` and
  `audit.txt`;
  `charmc bindgen` on tests/bindgen/*.h and tests/charmc/goldens/bindgen/), `golden.py` (below) and `wasm_build.py`,
  which builds HEAD's charmc from the wasm seed.
* The std test policy: every module under `std/` has `test` blocks covering its `pub` functions, error paths included
  (tests/unit/test_std_tests.py); `charmc test std` runs them.

### ci.sh

`./ci.sh` prints its tiers in its header; the stage rows of its final table are:

* The **full tier** (`./ci.sh`, run before a commit that changes charmc, std or the tests) runs, concurrently and each
  into its own log (printed in a fixed order): `charmc-build` and `charmc` (tools/ci_charmc.sh: charmc's own `test`
  blocks, the dump goldens, the tools' goldens, every tests/charmc module), `cross` (every run program linked for
  aarch64 Linux and macOS and run under qemu where installed, built for wasm32-wasi), `corpus + variants + unit` (the
  corpus at `-O0`, every run and test case again at `-O2`, `-Os`, `-g`, `-O2 -g` and `-Os -g`, tests/unit),
  `build cache (--cache-twice)`, `static (LLVM-libc)` (tools/ci_static.sh: `--static` executables against LLVM-libc;
  it skips and passes while the cache of built libraries is empty, and `CHARMI_STATIC_BUILD=1` builds it),
  `std -O0`, `std -O2 -g`, `pkg -O0`, `examples` (examples/check.py), `game server` and `game server load`
  (tests/minecraft), `fmt --check`, `llvm (std.llvm)` (tools/ci_llvm.sh; skips and passes without the pinned LLVM),
  `lsp` (tests/run_lsp.py) and `vscode` (the extension's tests, with Bun installed); then, alone on the host, the serial
  `performance (serial)` stage.  The vendored static libraries are built once before any stage.
* `./ci.sh --quick` (the inner loop) runs the corpus at `-O0`, tests/unit under `CHARMI_QUICK=1`, `charmc test std`,
  `charmc test pkg/web` and the LLVM check, and says that it is the quick tier.  `--affected [BASE]` runs only the stages tools/affected.py maps the
  changed paths to; `--bootstrap` builds charmc with itself (bootstrap/verify.sh) and compares; `--charmc-only` runs the
  charmc stages alone; `--sample[=SEED]` builds each corpus case with one of the variant flag sets.  `--only=STAGE,...`
  runs just those stages.
* Any other argument goes to tests/run_tests.py (`./ci.sh -k reject/ -v`).
* The exit status is that of the first failing stage in the table's order.
* A job server (tests/jobserver.py) holds `CHARMI_CI_JOBS` tokens (default: the CPU count) in a named pipe; every
  corpus case, test shard, corpus-wide item, cross build, example and game-server build takes one while it runs, so the
  stages share the CPUs and the memory cap instead of each running its own full parallelism.  `CHARMI_UNIT_JOBS`,
  `CHARMI_LSP_JOBS`, `CHARMI_EXAMPLES_JOBS`, `CHARMI_CROSS_PROCS` and `CHARMI_TEST_PROCS` scale one stage; lower
  `CHARMI_CI_JOBS` (and `CHARMI_TEST_PROCS`) rather than raise a limit.  `CHARMI_SHARD_TIMES=FILE` records the seconds
  of
  every shard, corpus case, compile, cross build and example (where the weight tables come from);
  `CHARMI_TIMEOUT_SCALE` scales the hang timeouts.

### charmc's dumps and goldens

`charmc debug WHAT [FILE...]` prints the compiler's intermediate forms on stdout (`charmc help debug`):

| WHAT | Shows | Stops after |
| --- | --- | --- |
| `tokens` | one line per token: `line:col kind "text" [value=..]`, plus flags such as `nl` | the lexer |
| `ast` | the syntax tree as nested lists: `(module@1:1 (fn@1:1 main pub ..))` | the parser |
| `modules` | one line per module in load order: `module NAME path=P roots=[..] imports=[..]` | name resolution |
| `test-modules` | the same for the test build's module graph (`charmc test`'s inputs) | name resolution |
| `hir` | the typed tree sema made, one S-expression per function, extern, struct, vtable, test (`--dump-hir`) | sema |
| `cir-lowered` | the CIR as lowered, before the checkers | lowering |
| `cir` | the CIR after the checkers (`--dump-cir`; both flags together: HIR, `;; cir`, lowered CIR) | the checkers |
| `llvm-raw PATH` | the LLVM IR text generation wrote, into PATH | code generation |

Several FILEs each follow a `== PATH` line.  Paths in a module dump are `$STD/...` below the standard library.  Each is
the hidden `check` (or `test`, `build`) flag it expands to (`--emit-tokens`, `--emit-ast`, `--dump-modules`,
`--dump-cir=lowered`, ...), so the options of that command apply.

tests/charmc/golden.py keeps about 40 chosen corpus cases as readable text, tests/charmc/goldens/dumps/MODE/CASE.txt
(MODE is `tokens`, `ast`, `modules` or `cir`; a rejected case's golden is its diagnostics), so a change in what charmc
emits shows as a diff in review:

```
uv run python tests/charmc/golden.py                 # check (exit 1 on a difference or a missing golden)
uv run python tests/charmc/golden.py --update        # rewrite goldens/dumps/ from charmc's current output
uv run python tests/charmc/golden.py -k NAME         # only cases whose name contains NAME
uv run python tests/charmc/golden.py --show NAME MODE [--raw]
uv run python tests/charmc/golden.py --diff NAME MODE --against OTHER_CHARMC
```

For a non-std case the `modules` and `cir` dumps leave out the standard library's internal modules, functions and
vtables, so a std edit does not dirty a user golden.  Whoever changes what charmc emits runs `--update` and commits the
diff; nothing regenerates the goldens automatically.  That every other case still compiles and runs is the corpus's job.

#### The IR oracle

`./x golden` (tests/charmc/ir_golden.py) is the check that a refactoring of sema, lowering or resolution leaves charmc's
output alone.  For every program of tests/run and tests/test, every example (the numbered programs and each package), every
`std/*.charmi` module with its tests, and `charmc/src/main.charmi`, it runs `charmc check --dump-hir --dump-cir=lowered`
(the typed tree, a `;; cir` line, the lowered CIR) and compares a hash of each part with tests/charmc/goldens/ir.tsv
(`PATH<TAB>HIR<TAB>CIR`).  The dumps are the same bytes for any directory, job count and run: file paths in them are
`<std>/..` or relative to the working directory, and a dump that names the checkout fails the run.

```
./x golden                      # every input; exit 1 and the names that differ (DIFF, MISSING, STALE)
./x golden --fast               # the fast subset (FAST_PARTS in the script)
./x golden -k NAME --dump DIR   # NAME.hir and NAME.cir of the inputs into DIR (run on both sides, then diff -r)
./x golden --update [-k NAME]   # rewrite the table (or those rows)
```

Run it with the compiler built from the tree under test (`./x dev`, or the HEAD build `tests/charmc/wasm_build.py`
makes; the latter is about four times faster).  Run it after every refactoring step: a step that must not change
output leaves the table alone.  A step that means to change it (a new coercion, a fixed fold) says so in its commit
message and runs `--update` in the same commit, so the table's diff is the change's footprint.  Not part of ci.sh: the
whole set costs minutes.
