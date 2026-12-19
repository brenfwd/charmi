# Inventory 3: the test suites as the oracle for a new compiler

Tree: /home/bforward/source/cp-next (public main).  Counts below come from commands (the corpus runner's own
`discover()` and `parse_expectations()` imported in a script, `find`, `grep -c`), run 2026-12-12.  Paths are relative
to the tree root.  "(inferred)" marks what was not read.  `tests/run_tests.py --lint` (no compiler) reports
**2489 cases = 979 run + 1466 reject + 44 test**, 0 test bugs.  Read of the old compiler's sources: none (only
tests/, docs/, `charmc/src/codes.charmi`, `charmc/explain/`, and the NAMES of files under charmc/testdata, charmc/tests).

## 0. Summary table of what exists

| Suite | Cases | Compiler needed | Run by |
|---|---|---|---|
| tests/run corpus | 979 (894 single file, 85 package dirs) | yes (`build` + run program) | `tests/run_tests.py -k run/` |
| tests/reject corpus | 1466 (1377 single, 89 package) | yes (`check`; `build` for P0202/F0201) | `run_tests.py -k reject/` |
| tests/test corpus | 44 (36 single, 8 package) | yes (`test`) | `run_tests.py -k test/` |
| tests/unit (Python) | 165 modules, 1510 `def test_` | most | `run_tests.py --unit`, or `python -m unittest tests.unit.MOD` |
| tests/charmc (Python) | 58 modules, 1008 methods | yes | `python -m unittest tests.charmc.MOD`; discovered by tools/ci_charmc.sh (per `test_ci_discover.py` docstring) |
| tests/lsp (Python) | 88 modules, 888 methods | yes (`charmi lsp`, `charmi code`) | `tests/run_lsp.py` (docs/lsp.md:276) |
| tests/minecraft | 10 py modules | yes (-O2 build of examples/minecraft) | UNKNOWN which stage runs it (ci.sh not readable) |
| goldens (tests/charmc/goldens) | 53 files + 1146-row ir.tsv | yes | `tests/charmc/golden.py`, `ir_golden.py`, unit modules |
| std own `test` blocks | 851 blocks in 190 of 282 std files | yes | `charmi test std` |
| pkg `test` blocks | 162 blocks (47 files, 6 packages) | yes | `charmi test` in each pkg (inferred) |
| examples/ | 190 .charmi files, 52 numbered programs (01..52) | yes | ir_golden inputs; 5 examples have unit tests |
| docs/by-example | 69 .charmi + 66 .md pages | yes | tests/unit/test_by_example.py |

## 1. Test directories under tests/

Time facts: corpus weights are not recorded per case.  `tests/corpus_runner/shards.py:30-87` (UNIT_WEIGHTS) gives
seconds per unit shard (measured 2026-11-03 and re-measured 2026-12-12, 16-core, shared host).  I measured once here
(warm caches, 16 CPUs): 85 reject cases (`-k reject/t0001_ -j4`) 16 s wall / 60 CPU-s (0.7 CPU-s per case);
3 run cases 1.5 s wall.  Cold-cache whole-corpus time: UNKNOWN (no log readable).  Default hang guards:
compile 120 s, program 10 s (`constants.py:16-17`), both x `CHARMI_TIMEOUT_SCALE`; `// run-timeout:` up to 60 s (`:19`).

| Dir | Files | What it tests | Cases | Command | Needs |
|---|---|---|---|---|---|
| tests/run | 1266 files | programs that must build and print the expected output | 979 | `uv run python tests/run_tests.py -k run/` | compiler, std, a C compiler (`clang`/`cc`/`$CC`) for 13 cases with `// c-source:`; libclang for 5 `c-bindgen` cases (skipped under `CHARMI_SKIP_BINDGEN=1`) |
| tests/reject | 1676 files | programs that must be rejected with exact (file, code, line) sets | 1466 | `-k reject/` | compiler, std |
| tests/test | 79 files | `test` blocks run through `charmi test`, report compared | 44 | `-k test/` | compiler, std |
| tests/fmt | 124 files = 62 pairs `X.in` / `X.charmi` | `charmi fmt`: `.in` formats to `.charmi`, which is a fixed point | 62 | `python -m unittest tests.charmc.test_fmt_charmc` (`GoldenTests`, test_fmt_charmc.py:84-100) | `charmi fmt` |
| tests/fmt_builtin | 111 files = 37 x (`R.charmi`, `R.findings`, `R.fixed`) | built-in lint rules: findings text, and result of `charmi code fix` to a fixed point | 37 | `python -m unittest tests.charmc.test_builtin_lints` (docstring :1-10; `CHARMI_UPDATE_GOLDENS=1` rewrites) | compiler |
| tests/fmt_plugins | 1 (`rules.charmi`, 30 lines) | example fmt plugin used by test_fmt_plugins.py (charmc 81 methods) and lsp | - | via tests.charmc.test_fmt_plugins | compiler + C toolchain (plugin programs are built, inferred from "libc that plugin programs link", test_fmt_charmc.py:36) |
| tests/fix_harness | 3 (`rules.charmi`, `size.in.charmi`, `size.out.charmi`) | fixture pair + plugin for the `charmi code fix` rule harness | 1 pair | tests.charmc.test_fix_examples (9) | compiler |
| tests/audit | 37 files, 6 cases (audited, basic, ffi, generics, macros, pkg) | `charmc audit` output: `cmd` (args), `exit` (status, default 0), `audit.json`, `audit.txt` | 6 | `uv run python tests/charmc/tooling.py --suite audit` (tooling.py:77); tests.charmc.test_audit | compiler |
| tests/bindgen | 37 files: 13 `.h`, per-arch goldens `.x86_64.charmi` / `.aarch64.charmi` (+ zlib.x86_64) | `charmi bindgen HEADER` output text | 13 headers | `tooling.py --suite bindgen` (:116); tests.charmc.test_bindgen_charmc (30) | compiler + libclang (loaded at run time, spec 8.4 layout line) |
| tests/awslc | 2 (charmi.toml, src/smoke.charmi) | std.awslc smoke package | 1 pkg | tests/unit/test_awslc.py | vendored aws-lc build |
| tests/c_malloc | 5 (3 .charmi, leak.c, leak.charmi) | `--c-malloc=scudo|charmi` | 4 | tests/unit/test_c_malloc.py (16) | zig, qemu (flags in grep) |
| tests/llvm | 6 (pkg `llvm`: llvm_tool.charmi, 2 tests, stack_paint.c, lsan.supp) | std.llvm | 1 pkg | tests/unit/test_std_llvm.py (7) | qemu |
| tests/sqlite | 10 (pkg + .sql files) | std.sqlite3 / std.db.sqlite safe API | 1 pkg | tests/unit/test_sqlite.py (6) | vendored SQLite |
| tests/sql | 8 (7 `.test` files + expected.tsv) | SQL conformance corpus for std SQL parser | 7 files | tests/unit/test_sql_conformance_corpus.py (1), tools/sql_conformance.py | compiler |
| tests/wire_ts | 2 (codec.charmi, codec.test.ts) | std.wire.typescript vs std.wire bytes | 1 | tests/unit/test_wire_typescript.py | compiler + `bun` |
| tests/vendored | 1 (main.charmi) | vendored libs link with no flags | 1 | tests/unit/test_vendored_link.py (8) | qemu (grep) |
| tests/backlog | 4 (7a_dep_link_args pkg + dep) | minimal repro of an open bug | 1 | none (not run: not under run/reject/test) | - |
| tests/libc_resolver | 16 (C++ test + shims) | LLVM-libc `getaddrinfo` resolver patch | 1 | tests/unit/test_libc_resolver.py (7) | C++ toolchain |
| tests/minecraft | 30 (10 test_*.py, _build.py, mcclient.py, data/*.json 1.21.1) | server in examples/minecraft over loopback: protocol, play, persist, fuzz, load, static binary | 10 modules | `CHARMI_MC_BINARY`/`CHARMI_MC_STATIC` env (_build.py:1-12); runner UNKNOWN | compiler, loopback network, ~15 s build |
| tests/perf | 2 (incremental_fuzz.py, oracle.py) | build-cache fuzzer driver; perf oracle `record CHARMC OUT.json` | - | `uv run python tests/perf/incremental_fuzz.py [--seeds A..B --steps N --only ast,check,obj]` | compiler |
| tests/data | 16 | crypto PEM fixtures (+ gen.sh), openssl/LLVM-libc symbol lists (inputs of static-link tests) | - | read by unit tests | - |
| tests/charmc/goldens | 53 | see section 6 | | | |
| tests/charmc/size | 2 (hello.charmi, sha256.charmi) | output-size budgets (`goldens/output_size.json`) | 2 | tests.charmc.test_output_size | compiler, static link |
| tests/unit/data/xcli_nav | 8 | fixture tree for repo-tooling tests | - | test_xcli_nav* | none |

Top-level helpers (not tests): `compiler.py` (which compiler), `procs.py` (process pool, `performance` decorator), `jobserver.py`,
`with_tmp.py` (private temp dir), `gitrepo.py` (offline bare repos for package-manager tests), `stdgraph.py` (which std
modules a program reaches), `gen_ffi_struct_abi.py` (generates tests/run/ffi_struct_abi.charmi + .c), `gen_json_suite.py`
(generates tests/run/json_suite/cases.{bin,txt}: JSONTestSuite y_/n_/i_ ~150 inputs), `anchor_std_expectations.py`
(rewrites pinned std lines to `at fn`), `run_lsp.py`, `incremental_fuzz.py`.

Outside tests/ (named only): charmc/testdata/{irwriter/{basic,rstart_aarch64,rstart_x86_64}.ll, support/{bigint,floats,fmt,fraction,repr}.txt,
toml/cases.txt, vendored_pack/x86_64-linux/*.000 (2)}, charmc/tests/goldens/hir.txt (9137 bytes), charmc/tests/hir_golden.charmi
(old-compiler code, not read).  Formats: `support/*.txt` start `# plain golden (computed once from Python ...)` then line records
(`b`,`r`,`i`,`s`,`p` + hex fields): goldens of the old compiler's own runtime-support library (internal, class b).
editors/vscode/test (crosscheck.ts, extract-spec-examples.ts, tokenize.ts, grammar/, unit/): lexes every code block of docs/spec/*.md
(extract-spec-examples.ts:1-10) against the Charmi lexer through `lex_json.py`; run by `bun`.

## 2. Corpus formats (from tests/corpus_runner; module docstring `corpus_runner/__init__.py:1-107`)

### 2.1 Discovery (`cases.py:124-159`)
- Kinds are the three directories `tests/run`, `tests/reject`, `tests/test`.  A directory below them (not the root) containing
  `charmi.toml` is ONE package case; nothing below it is a case of its own; every `.charmi` under it belongs to the case.
- Any other `.charmi` is a single-file case iff it has a directive line (`DIRECTIVE_RE`, constants.py:39) or a line matching
  `^\s*pub\s+fn\s+main\s*\(` (then missing directives = TEST BUG).  Files without either are helper modules (e.g. `tests/run/shared/helper.charmi`).
  Single-file cases that import a non-std helper: run 3, reject 4, test 1 (regex count).
- Package entry (`cases.py:75-100`): `[source] roots[0]` (default `src`) / `[package] main` (default `main`, dots = dirs) + `.charmi`.
  Directives live in the entry file; extra files have none (TEST BUG otherwise, spec.py:56-61).
- Compiler cwd: repo root for single files (path passed as `tests/...`); the package dir for package cases (no FILE argument).
- `charmc.flags` sidecar (cases.py:43-55): extra whitespace-split compiler words; exactly 1 in corpus:
  `run/features_flags_sidecar/` = `--features tls --option rounds=5`.  A package dir with its own `std/` subdir adds `--stdlib std`
  (5 run, 4 reject packages).  `charmi.toml` of a package may carry `# <- CODE` markers (constants.py:50; 21 reject packages, all K0001).
- Case counts by files: package cases hold 193 (run), 186 (reject), 18 (test) files in total, 1 to 8 per case.

### 2.2 Directives (`DIRECTIVE_RE = ^\s*//\s*((?:expect|run|c)-[a-z]+)\s*:(.*)$`; whole-line comments only)
| Directive | Syntax | Meaning | Where used (cases) |
|---|---|---|---|
| `// expect-output:` | alone on its line; block = following consecutive `//` lines, stops at a non-comment line or the next directive | exact stdout (`// text` -> `text`, first space stripped; lines joined, final `\n`; empty block = empty output) (expectations.py:94-130) | run 979, test 44 |
| `// expect-exit: N` | integer, may be negative, once | exit status (default 0); run: program's, test: `charmi test`'s | run 55 (32 non-zero), test 23 |
| `// expect-stderr:` | block as expect-output | program stderr must equal exactly; else stderr unchecked | run 25 |
| `// expect-error: CODE at line N [in FILE]` | CODE = `[A-Z]\d{4}`; FILE relative to the case dir (package cases) | an error at (file, code, line); the SET of distinct (file, code, line) of all `error` diagnostics must equal the expected set (columns, messages ignored; notes ignored) (judge.py:216-262) | reject 1466 cases / 3878 lines (52 in another file, 7 in `<std>/`); test 1 |
| `// expect-error: CODE at fn NAME in <std>/FILE` | NAME = dotted function chain (`Box.new`) or dotted suffix naming one function | error in a std file anchored to the enclosing function, not a line (stdloc.py; constants.py:41; `at fn` only with `<std>/`) | 7 lines |
| `// expect-warning: CODE at line N [in FILE]` | same grammar | the set of reported warnings must equal this set (run, reject, test) | run 24 cases/73 lines, reject 4/7, test 2 |
| `// expect-message: CODE at line N [in FILE]: TEXT` | TEXT nonempty | after the case passes, a second compile (`check`, or `build` if a backend code is expected) renders the HUMAN format; TEXT must be a substring of a diagnostic with that code at that line (message, label, note or help) (judge.py:185-206); needs a matching expect-error/-warning | reject 614 cases/1231 lines, run 11/13 |
| `// expect-compiler: charmc` | only value `charmc` | parsed, stored, never used for skipping in the current runner (grep: no reader of `exp.compiler`); lint forbids it under std/ and charmc/ (args.py:20-40) | reject 2 (`i0102_nesting_limit*.charmi`: parser nesting limit 256) |
| `// run-args: a b c` | split on whitespace, once | program arguments (not quoted) | run 16 |
| `// run-stdin:` | block | fed to stdin; none = `/dev/null` | run 10 |
| `// run-env: KEY=VALUE` | repeatable; key without spaces | added to the program's environment (replaces the compiler env: `COMPILER_ENV` + these) | run 6 (BELL_PORT, BELL_TOKEN, BELL_PROT, R_LIMIT, TOOL_ROOT, TOOL_PORT, CHARMI_GREETING, CHARMI_EMPTY) |
| `// run-timeout: SECONDS` | float in (0, 60], once | widens program hang guard (x scale) | run 2 |
| `// run-hosts: NAME...` | names from x86_64 aarch64 linux macos wasm32 wasi, once | skipped (reported PASS "skipped") unless the host arch or OS is listed; wasm corpus runs only cases whose list names wasm32/wasi or is empty (expectations.py comment) | run 42 (linux 41, macos 34, x86_64 1), reject 5 (linux 2, x86_64 3) |
| `// c-source: FILE.c` | no spaces, `.c`, repeatable | compiled with `$CC`/clang/cc `-c -fPIC -O<level> [-g]` per flag set, passed as `--link-arg=OBJ` (build.py:56-100) | run 13, test 1 |
| `// c-bindgen: HEADER [FLAGS...] -o MOD.charmi` | HEADER relative to the case or absolute (`/usr/include/..`, macOS SDK mapped); MOD relative, no `..` | runs `COMPILER bindgen HEADER FLAGS -o TMP/bindgen/MOD`, adds `-I TMP/bindgen` to the compile (build.py:157-185) | run 2, reject 3, test 1 |
| `// <- CODE[, CODE]` | trailing marker on the offending line | markers and expect-error/warning must agree exactly else TEST BUG (expectations.py:285-350). In charmi.toml: `# <- CODE` | all reject cases; run cases with warnings |
Unknown `expect-*`/`run-*` names are TEST BUGs.  Lint rules (expectations.py `lint_errors`): reject needs at least one error, no `run-*`,
no `expect-output`, no `expect-exit`; run forbids `expect-error`; line numbers must be in range of the file; `in FILE` needs a package case.
Run/test lines of a header count toward the line numbers of later directives.

### 2.3 What the runner executes (`build.py`, `judge.py`, `execute.py`)
| Kind | Command (argv after the compiler) | Pass condition |
|---|---|---|
| run | `build FILE -o TMP/a.out --error-format=short [FLAGS] [pkg flags] [-I bindgen_dir] [--link-arg=OBJ...]` (package: no FILE; cwd = package dir) then `TMP/a.out ARGS` with stdin/env per directives, cwd = TMP | compile exit 0 and exe exists; reported warnings == expected; stdout == expect-output; exit == expect-exit; stderr == expect-stderr if given (judge.py:72-128) |
| reject | `check FILE --error-format=short` (+pkg flags); if any expected code is in `BACKEND_CODES = (P0202, F0201)` (constants.py:33): `build FILE -o EXE --error-format=short` | nonzero exit; error-triple set == expected; warning set == expected; stderr has no Python traceback; no `[I0001]` (judge.py:262-284, diagnostics.py:130-138) |
| test | `test FILE --error-format=short [FLAGS]` (compile+run inside; timeout = compile+run) | stdout == expect-output exactly; exit == expect-exit; warnings/errors as for run/reject (judge.py:37-69) |
Short diagnostic line on stderr (diagnostics.py:15): `^(.+?):(\d+):(\d+): (error|warning|note)\[([A-Z]\d{4})\]: (.*)$`.
Human format parsed for expect-message (judge.py:131-132): header `^(error|warning)\[CODE\]: `, primary span `^\s*--> PATH:LINE:COL`.
Paths: relative to the compiler's cwd or absolute; a path inside `ROOT/std` is mapped to `<std>/rel` (diagnostics.py:59-75).
Child env: `os.environ` + `PYTHONPATH=ROOT` (process.py:60-70; legacy).  stdout/stderr read as UTF-8 with replacement.
Variants: `--variants "-O0;-O2;-Os;-O0 -g;-O2 -g"` (ci docstring) rebuilds every run/test case once per flag set; each must print the same
output as the default build.  With >1 sets the runner makes ONE compiler call `build|test FILE --error-format=short --variants "SET;SET" -o DIR`
and reads, per set K, `DIR/K/a.out`, `DIR/K.status`, `DIR/K.stdout`, `DIR/K.stderr` (build.py:225-257): a CLI contract of the old compiler; `--no-shared-front-end`
falls back to one compile per set.  `--also-variants`, `--sample-seed`, `--shard K/N` (crc32 of case name), `--cache-twice` (3 judgments per case: cold,
cache hit, `CHARMI_CACHE_ONLY=ast,check,obj`; every 16th case also a `file://` remote-cache writer+reader with `CHARMI_REMOTE_CACHE[_WRITE]`, `XDG_CACHE_HOME`;
one run case also with `-g`), `--cache-smoke` (32 cases), `--lint` (headers only), `-k SUBSTR`, `-j N`, `--compiler`, `--timeout`, `--compile-timeout`.
Env knobs: `CHARMI_TIMEOUT_SCALE`, `CHARMI_TEST_JOBS`/`CHARMI_CI_JOBS`, `CHARMI_SKIP_BINDGEN=1`, `CHARMI_SHARD_TIMES=FILE`, `CC`.
Exit status: 0 all pass, 1 failure/test bug, 2 usage (cli.py:36-60).

## 3. Choosing the compiler under test; path assumptions

Selection: `run_tests.py --compiler VALUE` (cli.py:42-54): empty or `charmc` -> `tests/compiler.py:charmi_binary()`; anything else is
`shlex.split` into argv[0:] (so `--compiler /path/to/newcc` or `"newcc --flag"` works).  `charmi_binary()` (compiler.py:52-60):
`$CHARMC`, else `build/wasm-bin/<hash>/charmc` if it exists, else `build/dev/charmc`.  `tests/charmc/tooling.py:56-62 resolve_compiler`
and most Python suites take `$CHARMC`.  The ready-made hook for a second compiler: `tests/charmc/bootstrap_corpus.py CHARMC`
(runs `tests/run_tests.py --compiler CHARMC -k run/ -k reject/ -k test/` from the root, :22-24).

Assumptions (each `file:line`):
| # | Assumption | Where |
|---|---|---|
| 1 | binary found at `$CHARMC`, `ROOT/build/wasm-bin/<wasm_head_hash>/charmc`, `ROOT/build/dev/charmc` | compiler.py:44-60 |
| 2 | the hash key is `tools/chain_hash.py wasm_head_hash(HEAD_LEVEL)` = hash of charmc/, std/, the level and the seed manifest (docstring :1-4); `build_command()` = `uv run python tests/charmc/wasm_build.py` | compiler.py:15-41; tests/charmc/wasm_build.py:1-20 |
| 3 | the binary finds `std/` ABOVE ITS OWN REAL PATH (a hard link inside the checkout: `ROOT/build/wasm-bin/...` -> `ROOT/std`); no `--stdlib` is passed by the corpus except for package cases with their own `std/`; alternatives `--stdlib DIR`, `CHARMI_STDLIB` | compiler.py:44-49 docstring; docs/bootstrap.md:115; docs/getting-started.md:50; cases.py:43-55 |
| 4 | std diagnostics are recognized by absolute/relative path under `ROOT/std` | constants.py:68 `STD_DIR`; diagnostics.py:59-75 |
| 5 | `charmi` and `charmc` are one program; `build/bin/{charmi,charmc}` are links to the HEAD build | tests/charmc/wasm_build.py:49-50; docs/bootstrap.md:104-110; tests/charmc/test_charmi_cmd.py:376 |
| 6 | command-line contract the runner needs: `build -o`, `check`, `test`, `bindgen`, `--error-format=short`, `--variants SET;SET -o DIR` with the DIR/K/{a.out,.status,.stdout,.stderr} layout, `--stdlib`, `--features`, `--option`, `--link-arg=`, `-I`, `-O0/-O2/-Os/-g` | build.py:30-40,187-257 |
| 7 | the language server is `COMPILER lsp` (override `CHARMI_LSP_SERVER`) | tests/lsp/lsp_client.py:30-38 |
| 8 | debug dumps `charmc debug tokens|ast|modules|cir-lowered --target x86_64-unknown-linux-llvm` and `check --dump-hir --dump-cir=lowered` | tests/charmc/golden.py:35-41; ir_golden.py:44-46; docs/tooling.md:1070 |
| 9 | env vars read by tests that are internals: `CHARMI_MEM_STATS` (5 unit modules), `CHARMI_PHASE_TIMES` (12), `CHARMI_CACHE_ONLY` (8), `CHARMI_CODEGEN_SPLIT` (undocumented in docs/), `CHARMI_NO_CACHE`, `CHARMI_MAX_NESTING`, `CHARMI_REMOTE_CACHE*` | grep over tests/; documented in spec 08 only for CACHE_ONLY, PHASE_TIMES, REMOTE_CACHE, MAX_NESTING |
| 10 | tests that name the old compiler's source tree (class b or path-dependent): `unit/test_codes.py:14` (charmc/src/codes.charmi), `test_cli_flags.py:18,51` (charmc/src, usage.charmi), `test_core_layering.py:3,15-16`, `test_diag_help_coverage.py:22`, `test_first_party_table.py:12` (build/project.charmi), `test_orm_sql_lists.py:30` (lsp/features_sql.charmi), `test_static_charmc_crypto.py:53`, `test_awslc_confinement.py:15`, `test_vendored_libs.py:34`, `test_vendored_recipes.py`, `test_macos_link.py:49`, `test_no_foreign_libc.py:24-47`, `test_c_malloc.py:64`, `test_ast_parens.py:67`, `test_cross.py:831` (builds charmc/src/main.charmi for targets), `test_wasm.py:196,253,387-422,811` (targets.charmi, main_wasm.charmi, a copy of charmc/src), `test_seal.py:160` (message names checkers/seal.charmi), `test_out_of_memory.py:4`; `charmc/test_explain.py:40,78` (charmc/explain + codes.charmi: user-visible data), `test_checkkey.py:520,542`, `test_fuzz.py:247`, `test_fmt_charmc.py:361` (`fmt --check charmc/src std`), `test_embed_vendored.py:33`, `ir_golden.py:95` (charmc/src/main.charmi is one IR input), `lsp/test_refactor.py:331` (fake `charmc/src/main.charmi` marks a Charmi source tree), `lsp/test_code_daemon.py:252` | grep `charmc/(src|native|testdata|explain)` over tests/*.py |
| 11 | `tests/unit/test_pub_test_diag.py:15,21`, `test_static_charmc_crypto.py:24-26`, `test_llvm_libc_overlay.py:60`, `test_macos_link.py:13`: hard-code `build/dev/charmc` (or stage1 under build/wasm-bootstrap) instead of compiler.py | grep `build/dev` |
| 12 | `tests/charmc/test_checkkey.py:33` documents `CHARMC=build/dev/charmc` | |
| 13 | 4 modules mark `REQUIRES_CHARMI = True` (skip silently without a compiler; fail under `CHARMI_REQUIRE_CHARMI=1`); the other modules call `compiler.skip_without_charmi` or `compiler.command()` (raises) | shards.py:323-360; compiler.py:69-78 |
Not specified anywhere readable: how ci.sh invokes the stages and which tier runs which suite (ci.sh not in the allowed read set): UNKNOWN.

## 4. Classification of the corpus (acceptance sets)

How counted: `discover()` + `parse_expectations()` from the runner; "code" = source with whole-line `//` comments and trailing `//` comments removed
(for packages: all files of the case); imports = `^\s*(pub )?import std(.X)?`.  Feature regexes (case counts, overlapping):
comptime `\bcomptime\b`; macro `quote\s*{|Ast\(|Tokens`; ffi `extern "c"`; unsafe `\bunsafe\b`; threads `import std.thread|thread.(spawn|scope)`;
fibers `import std.fiber`; sync `import std.sync`; linear `\blinear\b|\blin\b`; select `select\s*{`; actors `\bactor\b`.

| Metric | run (979) | reject (1466) | test (44) |
|---|---|---|---|
| single-file / package dirs | 894 / 85 | 1377 / 89 | 36 / 8 |
| packages with >1 file | 57 | 57 | 4 |
| packages with path/dependency tables in charmi.toml | 23 | 37 | 2 |
| import at least one `std.*` module | 746 | 611 | 42 |
| no `std.` token at all (prelude only, spec 7.5 "Standard library": List, Map, Set, String, Str, Allocator, AllocError, IoError, Env, and `testing` when a `test` block exists, need no import) | 233 | 853 | 2 |
| `std.` used without an import line | 0 | 2 | 0 |
| comptime | 284 | 263 | 3 |
| macro (quote/Ast/Tokens) | 69 | 66 | 1 |
| ffi (`extern "c"`) | 250 | 57 | 4 |
| unsafe | 291 | 81 | 8 |
| threads (std.thread) | 55 | 45 | 1 |
| fibers (std.fiber) | 64 | 20 | 1 |
| sync (std.sync) | 105 | 61 | 2 |
| linear | 180 | 278 | 4 |
| select | 7 | 7 | 0 |
| actors | 3 | 5 | 0 |
| `test "` blocks inside the case | 9 | 20 | 40 |
(Whole-file wording check: e.g. file-name prefix `thread_` 14 run cases, `fiber_` 25, `ffi_` 11, `comptime_` 41, `macro_` 22 (+ 6 macro package dirs).)

Std modules by `import std.X` (case counts; first path component):
- run: io 603, str 387, collections 250, heap 235, mem 198, env 144, sync 105, fiber 64, meta 59, time 59, thread 55, net 51, cli 45, wire 41, db 35, http 26, json 25, process 25, fs 24, pipe 20, crypto 18, os 17, rpc 16, math 15, compress 12, testing 8, hash 7, event 6, target 4, units 4 (45 distinct modules)
- reject: heap 246, collections 170, mem 112, str 67, db 66, sync 61, wire 49, thread 45, meta 43, cli 27, io 26, json 22, fiber 20, env 20, testing 18, pipe 15, rpc 14, crypto 13, build 8, compat 8, fs 7, target 7, net 7, llvm 6, math 6, event 6 (46 distinct)
- test: testing 42, mem 17, collections 7, heap 4, str 4, io 3, crypto 2, fs 2, db 2, time 2, sync 2, env 2, rand 2 (21 distinct)

### 4.1 Run and test: top 60 file-name prefixes (first word split on `_`/`-`; count [of which package dirs])
run: 979 cases, 218 distinct prefixes, top 60 cover 717.
std 56[5], borrow 44, cli 43[1], comptime 41[1], fiber 25, orm 24, macro 22[6], escape 21, web 20[16], pipe 19, wire 19, defer 17, rpc 17, closure 16, env 16,
pkg 15[15], thread 14, collections 13, modules 12[11], ffi 11[1], http 10[1], reflect 10[1], units 10[1], error 9[1], for 9, net 9, precheck 9, dyn 8, fmt 8, from 8,
map 8, sync 8, list 7, str 7, const 6, ct 6, distinct 6, eq 6, fn 6, is 6, linear 6, match 6, spec 6, two 6, coalesce 5, errdefer 5[1], fs 5, lin 5, process 5, ranges 5,
simd 5, t0905 5[1], closures 4, field 4[1], index 4, int 4, io 4, json 4, let 4, meta 4.
test: 44 cases, 37 prefixes (all): fuzz 4, pkg 3[3], test 3, then 1 each: all, bindgen, capture, compress, crypto[1], dep[1], doc, early, embed, env, errdefer, error,
expect, ffi, fiber, fixture[1], lent, mixed, net, no, option, perf, prelude, satisfies, simd, skip, sql, std, t0905, tail, tests[1], thread, toolchain[1], user.

### 4.2 Reject: top 60 file-name prefixes (most are the code the case expects; see 4.3)
reject: 1466 cases, 205 prefixes, top 60 cover 1153.
c0005 137[6], t0001 85[2], l0001 52[2], orm 52, s0001 47, b0101 34, n0001 34, l0104 31, b0001 30[1], b0002 30, c0003 26, wire 26, i0002 23, p0001 23, n0004 22,
k0001 21[21], b0103 20, t0002 19, b 18, l0006 18, t0006 17, t 17, l0004 16, t0601 15[4], l0101 14, n0101 14[6], pipe 14, t0101 14, rpc 13, t0301 13[1], t0602 12[1],
b0102 11, l0002 11, n0102 11[6], p0202 11[1], t0203 11, t1101 11, l0106 10, pkg 10[10], simd 10, t0202 10, t0501 10, l 9, t0004 9, compat 8, t1104 8, c0001 7[1],
c0002 7, f0001 7, l0201 7, modules 7[7], n0002 7, p0101 7, p0201 7, sql 7, t0401 7, t0402 7, t0701 7, c0004 6, l0205 6.

### 4.3 Reject: diagnostic codes (the authoritative count is by `expect-error` code, not by file name)
Registry: `charmc/src/codes.charmi` ERROR_CODES (lines 11-369) lists **238 codes** (CODE_NAMES lines 370-611 the same 238); 17 are warnings
(WARNING_CODES :612-632: N0009 N0205 T0108 T0810 T0905 T0909 L0203 L0204 C0006 M0005 K0005 K0106 K0107 K0204 X0102 X0201 X0202);
5 have long explanations (EXPLAINED :635: T0001 T0202 N0001 L0001 B0001; `charmc/explain/*.md`).  Letter = checker, then block digits (header :1-5).
Corpus: **154 distinct error codes** are expected by reject cases (3878 `expect-error` lines, 1953 case-code pairs); all 154 are in the registry;
17 warning codes in expectations: reject N0009 1, N0205 1, T0905 2; run C0006 4, L0204 6, L0203 2, N0009 3, N0205 1, M0005 1, T0108 1, T0810 1, T0905 5, T0909 1; test N0205 1, T0905 1.
Registry codes never expected in any corpus case (run/reject/test, error or warning): **74** (list below; some are covered by Python suites, see section 5).

Per letter (registry codes / codes with a corpus case / case-code pairs / expect-error lines):
B 6/6/200/416; C 15/11/356/607; F 15/4/21/50; I 4/2/49/95; K 24/2/26/26; L 19/18/329/588; M 7/7/16/43; N 18/18/200/409; P 8/8/82/198;
S 17/10/84/150; T 96/75/587/1291; X 9/3/3/5.  (Letter meaning from registry summaries (inferred): S syntax, N names/modules, T types,
L linearity, B borrowing, C comptime/macros-in-comptime/embed, P proofs: index/overflow/recursion/stack, F unsafe/FFI/link/backend, K manifest/packages/build,
M macros, X lint/doc/fuzz, I internal limits.)

| block | codes | with a reject case | cases (sum) | lines | first code: summary |
|---|---|---|---|---|---|
| B00xx | 3 | 3 | 109 | 245 | B0001: use while mutably borrowed |
| B01xx | 3 | 3 | 91 | 171 | B0101: borrow outlives the borrowed value |
| C00xx | 9 | 6 | 344 | 560 | C0001: comptime code performs I/O, calls extern, or creates linear values |
| C01xx | 4 | 3 | 8 | 19 | C0101: a `std.meta` comptime string cannot be built |
| C02xx | 2 | 1 | 4 | 28 | C0201: `@embed_file` / `@embed_dir` path not a literal, leaves its package |
| F00xx | 4 | 1 | 15 | 40 | F0001: operation requires an `unsafe` block or function |
| F01xx | 6 | 2 | 5 | 9 | F0101: the C header does not parse |
| F02xx | 5 | 1 | 1 | 1 | F0201: linker or LLVM failure |
| I00xx | 2 | 1 | 44 | 90 | I0001: internal compiler error (I0002 not-implemented is the tested one) |
| I01xx | 2 | 1 | 5 | 5 | I0101: out of memory |
| K00xx | 7 | 1 | 21 | 21 | K0001: invalid `charmi.toml` |
| K01xx | 7 | 0 | 0 | 0 | K0101: dependency resolution failed |
| K02xx | 7 | 1 | 5 | 5 | K0201: lockfile or package cache problem |
| K03xx | 3 | 0 | 0 | 0 | K0301: cannot read input file |
| L00xx | 6 | 6 | 164 | 296 | L0001: linear value not consumed on some path |
| L01xx | 7 | 6 | 144 | 233 | L0101: value used after being consumed |
| L02xx | 6 | 4 | 21 | 59 | L0201: `defer` block mentions a linear value |
| M00xx | 7 | 6 | 16 | 43 | M0001: macro argument parse error |
| N00xx | 9 | 8 | 141 | 255 | N0001: unknown name |
| N01xx | 3 | 3 | 46 | 118 | N0101: item is private to its module |
| N02xx | 6 | 5 | 13 | 36 | N0201: cannot find module |
| P00xx | 2 | 2 | 34 | 105 | P0001: index not proven in range |
| P01xx | 4 | 4 | 30 | 67 | P0101: arithmetic not proven free of overflow |
| P02xx | 2 | 2 | 18 | 26 | P0201: recursion in safe code |
| S00xx | 7 | 7 | 71 | 127 | S0001: unexpected token |
| S01xx | 5 | 2 | 10 | 19 | S0101: invalid item or statement |
| S02xx | 2 | 1 | 3 | 4 | S0201: comparison operators cannot be chained |
| S03xx | 3 | 0 | 0 | 0 | S0301: a repeated or unknown `distinct` option |
| T00xx | 13 | 7 | 233 | 504 | T0001: type mismatch |
| T01xx | 11 | 7 | 43 | 83 | T0101: wrong number of arguments |
| T02xx | 6 | 5 | 44 | 95 | T0201: invalid pattern |
| T03xx | 6 | 4 | 27 | 100 | T0301: type does not satisfy an interface |
| T04xx | 6 | 5 | 49 | 94 | T0401: integer literal out of range |
| T05xx | 7 | 7 | 28 | 50 | T0501: invalid `main` signature |
| T06xx | 3 | 3 | 58 | 111 | T0601: cannot assign to immutable binding or place |
| T07xx | 9 | 7 | 32 | 72 | T0701: misplaced or malformed annotation |
| T08xx | 12 | 9 | 21 | 55 | T0801: `if` without `else` must have type void |
| T09xx | 9 | 5 | 9 | 31 | T0901: `??` needs an option on its left |
| T10xx | 9 | 8 | 13 | 32 | T1001: invalid vector shape or lane type |
| T11xx | 5 | 4 | 30 | 64 | T1101: a `distinct` type mixed with its base or another type |
| X00xx | 3 | 3 | 3 | 5 | X0001: a `fuzz` parameter's type cannot be generated |
| X01xx | 4 | 0 | 0 | 0 | X0101: a `.Forbid` rule of the fmt plugins matched |
| X02xx | 2 | 0 | 0 | 0 | X0201: `charmi doc` intra-doc link names no item |

Per code, "CASES/LINES" (cases that expect it / expect-error lines), the 154 codes:
- B: B0001 53/155; B0002 55/82; B0003 1/8; B0101 46/96; B0102 21/42; B0103 24/33
- C: C0001 13/15; C0002 7/18; C0003 35/77; C0004 9/27; C0005 279/422; C0009 1/1; C0101 5/10; C0102 2/8; C0103 1/1; C0201 4/28
- F: F0001 15/40; F0102 2/3; F0105 3/6; F0201 1/1
- I: I0002 44/90; I0102 5/5
- K: K0001 21/21; K0205 5/5
- L: L0001 75/132; L0002 22/27; L0003 12/19; L0004 31/51; L0005 5/5; L0006 19/62; L0101 42/61; L0102 7/9; L0103 10/21; L0104 57/97; L0105 6/12; L0106 22/33; L0201 10/30; L0202 3/12; L0205 6/12; L0206 2/5
- M: M0001 5/13; M0002 2/2; M0003 1/3; M0004 5/15; M0006 1/6; M0007 2/4
- N: N0001 66/120; N0002 15/27; N0003 10/12; N0004 37/67; N0005 7/15; N0006 2/2; N0007 1/2; N0008 3/10; N0101 22/51; N0102 23/52; N0103 1/15; N0201 8/17; N0202 1/2; N0203 1/7; N0204 2/9; N0206 1/1
- P: P0001 29/91; P0002 5/14; P0101 14/34; P0102 8/20; P0103 2/4; P0104 6/9; P0201 7/13; P0202 11/13
- S: S0001 51/96; S0002 6/8; S0003 3/4; S0004 1/2; S0005 2/6; S0006 6/6; S0007 2/5; S0101 9/17; S0103 1/2; S0201 3/4
- T: T0001 147/348; T0002 30/59; T0003 4/8; T0004 12/16; T0005 1/7; T0006 36/62; T0007 3/4; T0101 31/50; T0102 4/4; T0103 1/4; T0104 1/2; T0105 1/7; T0106 4/12; T0107 1/4;
  T0201 14/35; T0202 12/26; T0203 14/29; T0204 3/4; T0205 1/1; T0301 16/52; T0302 4/28; T0303 3/13; T0304 4/7; T0401 21/44; T0402 17/37; T0403 2/2; T0404 8/10; T0405 1/1;
  T0501 11/11; T0502 4/6; T0503 1/2; T0504 4/13; T0505 4/5; T0506 3/7; T0507 1/6; T0601 25/52; T0602 32/53; T0603 1/6; T0701 11/21; T0702 4/13; T0703 2/4; T0704 1/9;
  T0705 6/8; T0706 6/6; T0707 2/11; T0801 1/1; T0802 2/2; T0803 7/16; T0804 1/4; T0805 1/5; T0806 6/19; T0807 1/3; T0808 1/1; T0809 1/4; T0901 2/7; T0902 1/2; T0903 2/11;
  T0904 2/4; T0908 2/7; T1001 2/9; T1002 1/3; T1003 2/4; T1004 1/3; T1005 2/5; T1006 3/4; T1007 1/3; T1009 1/1; T1101 12/17; T1102 7/15; T1103 4/14; T1104 7/18
- X: X0001 1/1; X0002 1/2; X0003 1/2
Registry codes with NO corpus case (74): C0007 C0008 C0104 C0202 | F0002 F0003 F0004 F0101 F0103 F0104 F0106 F0202 F0203 F0204 F0205 | I0001 I0101 |
K0002-K0007 (6), K0101-K0107 (7), K0201-K0204 K0206 K0207, K0301-K0303 | L0107 | S0102 S0104 S0105 S0202 S0301 S0302 S0303 |
T0008-T0013, T0109 T0110 T0111 T0206 T0305 T0306 T0406 T0708 T0709 T0811 T0812 T0906 T0907 T1008 T1105 | X0101-X0104 X0201 X0202.
Some of these have Python-suite coverage (found by grep): K0101 `unit/test_deps_cli.py` (24 methods), F0204 `unit/test_cross.py` TripleTests, I0101
`unit/test_out_of_memory.py`, F0205 `unit/test_seal.py`, K0006/K0007 `charmc/test_package_bins_build.py`, X0103 `charmc/test_manifest_lints.py`,
X0102 `charmc/test_fmt_plugins.py`, X0201 `charmc/test_charmi_doc.py`, K0203/K0206 `charmc/test_generate.py` / `test_build_steps.py` (inferred from docstrings).
`tests/unit/test_diagnostic_messages.py` (88 methods) checks wording/labels the reject corpus does not.

### 4.4 Multi-file and package cases
run 85 (193 files), reject 89 (186 files), test 8 (18 files).  Package case dir names in the corpus start with: pkg* (15 run, 10 reject), web* (16 run), modules* (11 run, 7 reject),
k0001_* (21 reject: manifest errors with `# <-` in charmi.toml), macro_* (6 run), leak_check/* (5 run), n0101_/n0102_ (6+6 reject), etc.  Expectations of errors in
non-entry files use `expect-error: CODE at line N in src/util.charmi` (52 lines in the corpus).  Cases with own `std/`: 5 run, 4 reject.

## 5. Python suites (modules, `def test_` methods; class by judgment from each module's docstring and commands, borderline ones named)

Classes: (a) behaviour through the command line (language/toolchain) - reusable for a new compiler; (b) old-compiler internals, dumps, file layout - not reusable;
(c) repository tooling (tools/, hooks, ./x, CI, vendoring, docs).

| Dir | modules | (a) mod/methods | (b) mod/methods | (c) mod/methods |
|---|---|---|---|---|
| tests/unit | 165 / 1510 | 76 / 615 | 15 / 139 | 74 / 756 |
| tests/charmc | 58 / 1008 | 46 / 939 | 10 / 66 | 2 / 3 |
| tests/lsp | 88 / 888 | 87 / 887 | 0 / 0 | 1 / 1 |
| total | 311 / 3406 | 209 / 2441 | 25 / 205 | 77 / 760 |

**(b) modules**
- unit: test_cli_flags (usage.charmi vs flags table), test_codes (registry file/tables), test_codegen_split (`CHARMI_CODEGEN_SPLIT`), test_comptime_iter_cost (`CHARMI_MEM_STATS` counters),
  test_core_layering (imports inside charmc/src), test_ct_inflate_perf, test_ct_json_perf (`sema.ct.native` step counters), test_diag_help_coverage (scans call sites in charmc/src),
  test_dumps (`debug tokens|ast` line shapes), test_first_party_table, test_incremental (59 methods: build-cache keys/inputs/namespaces, `CHARMI_CACHE_ONLY`; mixed: spec 8.7 specifies the cache),
  test_orm_sql_lists, test_static_charmc_crypto (scans charmc/src, links), test_vendored_recipes, test_wasm (26: the wasm seed/stack tests are about the old compiler's seed; WasmCorpusTests run the corpus on wasm32-wasi and are (a)).
- charmc: test_checkkey (per-function check fingerprint), test_comptime_cow, test_comptime_objects, test_comptime_result_cache (counts `ct_hits`), test_comptime_string_objects,
  test_ct_leak_rodata (IR shape), test_embed_vendored (std packed as `std.cvp.000`), test_ir_golden (hash table), test_precheck_held (`sema.expr.keep_error_operands`), test_wasm_target (checks charmc's own main_wasm.charmi).
**(a) modules with IR/object-text assertions** (need `--emit-llvm`/`--emit-obj`/`debug` shaped output, 30): unit: c_malloc callgraph check_threads codegen cold_attr comptime cross ct_codegen debugger embed embed_dir ffi
fiber in_comptime macros sanitize static std std_env_io std_fmt std_net_event std_perf std_thread_sync table_rodata testing variants; charmc: artifacts buildcache charmi_cmd fmt_charmc.
`--emit-llvm`, `--emit-obj`, `--emit-deps` are documented in spec 08 / docs/tooling.md; `debug` in docs/tooling.md:1070; `--dump-hir`, `--dump-cir` in no doc outside docs/internals.
**(a) unit modules (76)**: ast_parens awslc by_example c_malloc callgraph charmc_support check_memory check_threads cli_app codegen cold_attr compile_speed compiler_perf comptime cross ct_codegen debugger deps
deps_cli diagnostic_messages discarded_error_union doc_programs embed embed_dir eq_perf ffi fiber fmt_perf fuzz_front hidden_fields http_notify in_comptime lazy_std macos_link macros map_key_perf match_str_perf modules net_rfcomm
notes_example orm_example out_of_memory packages phase_times platform_malloc profiling protobuf_example pub_test_diag raft_kv_example sanitize seal service_lifecycle sqlite static static_pie std std_collections
std_compress std_crypto_awslc std_env_io std_fmt std_hash std_json std_llvm std_math std_net_event std_perf std_str std_thread_sync table_rodata testing trap_audit variants vendored_link wasm_place_local wire_typescript.
Stale docstrings: many say "Python codegen" / "Python comptime module"; the code drives `compiler.command()` (the binary).  Differential oracles: std_compress/hash/json/math compare to Python's zlib/hashlib/json/exact ints.
**(c) unit modules (74)**: affected agent_skills awslc_confinement batch_lookups_hook bootstrap cache_entry cbuild_tools check_static ci_discover ci_vendored compiler_pins crosscheck_hang dep_patches dev_stamp doc_links docs_drift
embed_vendored errors_client fuzz_sql gate_sampling gate_tooling harness hooks_common install_layout irhash jobserver libc_resolver libcxx_build llvm_libc_bump llvm_libc_overlay llvm_libc_wasm llvm_static_build macho_fat_lto
makefile_install no_foreign_libc portability preflight ratchet release_local seed_dep shell_edit_hook shell_wait_hook sql_conformance sql_conformance_corpus sql_grammar srgb_icc std_tests std_vendor_neutral style_lint
third_party_licenses tmp_leaks tool_imports toolchain_index tzdata use_x_hook vcs vendored vendored_libs web_heads_client web_socket_client workflow_dx xcli_{build,code,nav,nav_golden,py,registry,scope,startup,sub,tla,try,wait} xlint.
test_harness (80 methods) self-tests tests/run_tests.py (header parsing, matching, discovery) and lints the real corpus: reuse its parsing rules, not its target.
**tests/charmc (a) 46 modules** (all "from the outside"): affected artifacts audit bench bindgen_charmc build_steps buildcache builtin_lints charmi_cmd charmi_doc cli_man comptime_unbounded csources embed_memory explain features fetch
fix_examples fmt_charmc fmt_plugins fuzz generate inproc_lld lint_enforce manifest_lints mvs options output_size package_bins package_bins_build package_brew package_cmd package_hooks package_oci package_rpm packages_toolchain remote_cache scale sim
snapshots targets test_flags test_skip toolchain watch workspace.  (c): fix_port, private_tmp.
**tests/lsp (a) 87 modules**: `charmi lsp` over JSON-RPC (hover, completion, definition, references, semantic tokens, formatting, code actions, rename/move, diagnostics) and `charmi code` verbs (read/write/fix/mcp/daemon);
the biggest: test_features 150 methods, test_units 58, test_refactor 47, test_robustness 34.  These test editor behaviour (docs/lsp.md), not language semantics.
External tools needed (module counts that mention them, unit/charmc/lsp): zig 6/3/0, qemu 8/3/0, wasmtime 3/0/0, bun 5/1/0, gdb or lldb 1/0/0, valgrind 3/0/0, clang or CC 26/6/0, readelf/objdump/llvm-* 29/4/1,
loopback sockets 8/4/1, systemd 7/4/1, dpkg-deb/rpm/docker (package formats) 1/4/0.  Host-only skips: test_cross is x86-64 Linux only (`host_is_x86_linux`, :355,568,702,826); macOS-only: test_macos_link.
Slowest unit shards (seconds, shards.py:30-87): test_cross.CorpusTests 770, test_wasm.SeedStackTests 542, test_wasm.WasmCorpusTests 427, test_harness 329, test_discarded_error_union 341, test_fuzz_front 261,
test_by_example 253, test_cross.CharmcTests 212, test_orm_example 186, test_codegen_split 170, test_wasm.SeedTests 168, test_trap_audit (153+122), test_std_crypto_awslc 119, test_doc_programs 108, test_check_threads 100.
Performance-decorated tests (`@performance`, 23 in 17 modules, run serially by `run_tests.py --perf`, skipped under `CHARMI_PERF=skip`): budgets are CPU-time ratios or counts, not wall limits.

## 6. Golden files

| Golden | Files | Produced by | Kind |
|---|---|---|---|
| tests/charmc/goldens/dumps/{tokens 2, ast 4, modules 5, cir 28}/{run,reject}/CASE.txt | 39 | `tests/charmc/golden.py --update` from `charmc debug tokens|ast|modules|cir-lowered --target x86_64-unknown-linux-llvm` of ~40 chosen corpus cases (golden.py:35-60; a rejected case's golden is its status+stderr) | (b) internal dumps; the 17 reject `cir` ones contain diagnostics text (behaviour-ish) |
| tests/charmc/goldens/ir.tsv | 1146 rows `PATH<TAB>HIR-hash<TAB>CIR-hash` (16 hex) | `tests/charmc/ir_golden.py --update`: `check --dump-hir --dump-cir=lowered --target x86_64-unknown-linux-llvm` on every run/test case, examples, every std module with tests, charmc/src/main.charmi (ir_golden.py:1-46) | (b) hashes of the old compiler's HIR/CIR |
| charmc/tests/goldens/hir.txt | 1 | old compiler's own test | (b) |
| tests/charmc/goldens/fmt/cases.jsonl | 626 lines `{"in","status","out","message","codes"}`; status in ok / syntax / lone-cr / ... | recorded once from the retired Python formatter's `format_source` (test_fmt_charmc.py:5-10,98-125) | (a) formatter behaviour (input -> output or "unchanged + error text") |
| tests/fmt/*.in + *.charmi | 62 pairs | hand-written | (a) formatter output, fixed points |
| tests/fmt_builtin/R.{charmi,findings,fixed} | 37 rules x 3 | `CHARMI_UPDATE_GOLDENS=1` in test_builtin_lints | (a) lint-finding text `FILE:L:C: warning[RULE]: ...` + `help:`/`fix:` lines, and fixed output |
| tests/audit/*/{audit.json,audit.txt} | 6 cases | tooling.py | (a) `charmc audit` text/JSON (case dir removed from paths) |
| tests/bindgen/*.{x86_64,aarch64}.charmi, tests/charmc/goldens/bindgen/wide.* | 25 + 2 | bindgen | (a) generated bindings per arch |
| tests/charmc/goldens/package/ (.service .socket .target .plist .cmd ...) | 9 | `charmi package` | (a) generated service-unit text |
| tests/charmc/goldens/output_size.json | 1 | test_output_size | budget: hello dev 167456 / release 125792, sha256 dev 499176 / release 377920 bytes (x86_64-linux) |
| tests/sql/expected.tsv | 1 (`FILE:LINE<TAB>pass...`) | tools/sql_conformance.py | (a) std SQL parser status per case |
| tests/unit/test_xcli_nav_golden, tests/unit/data/xcli_nav/cases.json | 1 | | (c) |
| charmc/testdata/{support,toml,irwriter,vendored_pack} | 5+1+3+2 | computed once from the retired Python compiler (support/*.txt header) | (b) internals |
| tests/run `expect-output` blocks | 979 | by hand / `--update` for docs | (a) program output |
| tests/reject `expect-error` + 1231 `expect-message` lines | 1466 | by hand | (a) codes, lines, wording fragments |

## 7. Not tested anywhere (what exists vs not)

- Debug info: exists = `unit/test_debugger.py` (8 methods: gdb and lldb on a `-g` build, needs the debuggers), `unit/test_profiling.py` (2: frame pointers, CFI in `.eh_frame`, `.symtab` names),
  `unit/test_bootstrap.py:148-175` (`--debug-prefix-map` DIFile directories in the IR text), `unit/test_cross.py` IrTests (DWARF in a Mach-O object), the `-g` variants of the corpus (only checks the program still
  prints the same).  Not tested: DWARF validity (no llvm-dwarfdump/readelf --debug-dump check found by grep), line tables, variable locations, debug info for linear types/closures/generics.
- Object file validity: exists = `unit/test_cross.py` HeaderTests (ELF/Mach-O header format and machine per triple), `unit/test_check_static.py` (no DT_NEEDED/interpreter, tools/), `unit/test_static*.py` (readelf use),
  P0202 frame sizes read from objects.  Not tested: the LLVM verifier on every module (`debug llvm-raw` is documented as "unverified"), relocation/section sanity, symbol-table completeness; `F0201` has 1 corpus case.
- Determinism: exists = `bootstrap/verify.sh` stage2 == stage3 bit-identical (spec 8.6; test_bootstrap tests the script against a fake compiler, so the real check is outside the Python suites),
  `unit/test_cross.py:1180` DeterminismTests (macOS IR), `test_std.py:149`/`test_testing.py:386` deterministic IR, `test_std_fmt/test_macros/test_embed_dir` DeterminismTests, `test_check_threads.py` (IR identical for 1/2/4 threads),
  `test_incremental` FuzzTests (cache vs `CHARMI_NO_CACHE=1` outputs equal), ir_golden (IR hashes independent of directory), `--cache-twice` of the corpus.  Not tested: bit-identical executables for the corpus across machines/paths; link-order determinism.
- Cross targets: exists = `unit/test_cross.py` (31 methods; triples aarch64-apple-darwin, aarch64/x86_64/riscv64-unknown-linux-llvm, gnu aliases, F0204 for x86-64 macOS/Windows) with zig for linking and qemu-user for aarch64 Linux;
  `unit/test_static.py` (52) / `test_static_pie.py` (17); `unit/test_wasm.py` (wasm32-wasi: run under wasmtime / the seed interpreter); `charmc/test_targets.py` (15).  Not tested: macOS execution (needs a Mac: `tools/target_smoke.sh`,
  not a test), Windows (unsupported), riscv64 execution, bpfel beyond `callgraph`.
- Performance budgets: exists = 23 `@performance` tests in 17 modules (e.g. test_eq_perf, test_map_key_perf, test_match_str_perf, test_fmt_perf, test_compile_speed, test_compiler_perf, test_std_perf), `charmc/test_output_size.py`
  (2 programs x 2 profiles), `charmc/test_scale.py` and `test_check_memory/test_embed_memory` (counts and peak RSS, never wall time), `tests/perf/oracle.py record` (perf oracle, content UNKNOWN).  Not tested: compile-time budgets for the whole corpus,
  generated-code quality beyond the three micro-benchmarks, memory of `build` (only `check` on examples/minecraft).
- Language spec examples: docs/spec code blocks are only LEXED (editors/vscode/test/extract-spec-examples.ts, via `bun`) and are explicitly not compiled by tests/unit/test_doc_programs.py (`UNCHECKED` includes docs/spec/); docs/spec/09-example-programs.md
  programs are not run by any test (inferred: the numbered `examples/01..52` are the compiled counterpart and are covered only by ir_golden hashes plus 5 example tests).
- Codes with no test anywhere found: of the 74 uncovered by the corpus, those without a Python-suite hit (grep by code) include S0102 S0104 S0105 S0202 S0301-S0303, T0008-T0013, T0109-T0111, T0206, T0305, T0306, T0406, T0708, T0709, T0811, T0812, T0906, T0907, T1008, T1105, L0107, C0007, C0008, C0104, C0202 (not verified one by one against Python tests).
- Concurrency/memory-model behaviour of generated code: threads appear in 55 run cases and `unit/test_std_thread_sync.py` (7), `test_fiber.py` (8); TLA+ specs live in specs/tla (not read).
- The `--variants` shared front end and `--cache-twice` legs are runner features of the old compiler's CLI/cache: a new compiler without them runs the corpus with `--no-shared-front-end` and without `--cache-twice`.
- Corpus size per expectation kind: no case checks stdout of `check`; warning set equality is checked only for tests that declare warnings (every other case must report none) -> an extra warning fails a run case.

## 8. UNKNOWN list
1. How ci.sh composes stages/tiers, which stage runs tests/minecraft and tests/charmc (tools/ci_charmc.sh named in test_ci_discover), and the wall time of the whole corpus cold (ci.sh, tools/, docs/internals not readable).
2. Inputs of `tools/chain_hash.py` beyond the docstring (compiler.py:1-4) - relevant only to how the old binary is cached.
3. Whether a program that imports nothing still needs `std/` on disk at compile time (the prelude names Str, List, ... come from std per spec 7.5; the 233 no-`std.` run cases all rely on the prelude or on none).
4. Exact content of tests/perf/oracle.py record output and which gate runs it.
5. Content of the explicitly excluded dirs (docs/internals/20-tests.md "charmc's dumps and goldens": the format of `debug` dumps is defined there, not readable; only their existence is recorded here).
