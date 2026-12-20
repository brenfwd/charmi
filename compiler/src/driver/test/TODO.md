# driver/test/: test, bench, fuzz, doc tests

Layer 8.  Depends on: every layer below, `driver/build`.  Milestone 3 (`test`), 6 (the rest).
Behaviour: chapter 7 of the specification (test, bench and fuzz blocks; examples in doc comments), the testing
chapter of `docs/`, and the std inventory's description of the runner's interface with the compiler.

## Owns

- `charmi test`: selecting modules and tests (names, filters, the forms the documentation lists), building the
  test executable (`sema/entry` supplies the test table; the standard library supplies the runner), running it,
  and presenting its results: the text format the corpus expects, the JSON events, the summary, the exit
  status.
- **Doc tests**: code blocks in doc comments compiled and run as tests of their module.
- **Benches**: running, statistics and the output format; comparing with a saved baseline if documented.
- **Fuzz**: building and driving fuzz targets, corpus directories, minimization, time limits, as documented.
- **Options** that change the build of tests: leak checking, sanitizers, filters, parallelism of test
  execution, timeouts.
- Test binaries are built with the development profile's back end unless the command says otherwise; the
  output of a test must not depend on the back end.

## Fast by design (PLAN.md section 6)

- **Test results are cached by what the test can reach.**  For each `test` block the compiler computes a
  fingerprint over the functions reachable from it (their code fingerprints), the constants and statics they
  use, the files the input log says the test's build read, and the settings.  A test whose fingerprint equals a
  stored passing result is reported as passed without being run (`ok (unchanged)`), unless `--rerun` is given
  or the test declares that it depends on something outside (time, network, a file it opens at run time): the
  specification gets an attribute for that, and tests using the file-system or network capabilities are treated
  as such by default.
- `charmi test --affected [BASE]`: only the tests whose fingerprint differs from the stored one (or, with a
  base revision, from that revision's).
- **`charmi corpus DIR...`**: the corpus runner as a command of the compiler: it reads the expectation headers
  of `tests/run`, `tests/reject`, `tests/test` (the directives are listed in `compiler/inventory/tests.md`
  section 2), checks or builds every case in one long-lived session per worker, runs the built programs, compares
  results, and prints the same summary the existing runner prints.  The standard library is processed once per
  worker session; a case's verdict is cached by the fingerprint of what it reached.
- Test execution uses the driver's pool and job classes; the runner never starts its own threads beyond it.

## Invariants

- The order in which results are printed is the order of the test table, whatever the execution order.
- A test's captured output is attributed to that test only.

## Acceptance

- `tests/test` and the test-related command-line suites with the new binary.
- The standard library's own tests pass under both back ends (milestones 3 and 4), with leak checking where
  the CI uses it.
- A bench and a fuzz fixture produce output in the documented formats.
- Caching is sound: for a fixture project, after each of a list of edits (a function a test reaches, one it does
  not, a constant, a file a test embeds), exactly the tests that should re-run do, and a forced re-run of all
  agrees with the cached verdicts.
- `charmi corpus` gives the same verdict as the existing runner on every case, and the whole corpus runs within
  the budget of PLAN.md section 6 when warm; the cold time is recorded.

## State and order (see `compiler/ROADMAP.md` area 5)

Done: `charmi test FILE|DIR` (`cli/run.charmi`, `driver/test/run.charmi`) builds the test executable, runs every
test and prints the text format: failures with their captured output, skips with reasons, leaks, the summary and
the exit status.  It takes the build flags `build` takes (`--release`, `--profile`, `-O*`, `--backend`, `-o`).
Open, in order: JSON events; verdict caching and `--affected` (needs cache lane 3); doc tests; `bench`; `fuzz`;
`charmi corpus`.  Precedent: Go `go test` result caching, rustc libtest.

## Gaps tests/unit skips

What tests/unit tests and this directory does not do yet: each row is skipped by `@gap` on the tests
that need it (tests/unit/gaps.py).  A row goes, with its decorators, when the work lands.
- gap: `charmi test` command-line behaviour of tests/unit/test_testing.py
