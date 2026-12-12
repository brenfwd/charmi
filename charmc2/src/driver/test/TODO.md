# driver/test/: test, bench, fuzz, doc tests

Layer 8.  Depends on: every layer below, `driver/build`.  Milestone 3 (`test`), 6 (the rest).
Behaviour: chapter 7 of the specification (test, bench and fuzz blocks; examples in doc comments), the testing
chapter of `docs/`, and the std inventory's description of the runner's interface with the compiler.

## Owns

- `charmc test`: selecting modules and tests (names, filters, the forms the documentation lists), building the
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

## Invariants

- The order in which results are printed is the order of the test table, whatever the execution order.
- A test's captured output is attributed to that test only.

## Acceptance

- `tests/test` and the test-related command-line suites with the new binary.
- The standard library's own tests pass under both back ends (milestones 3 and 4), with leak checking where
  the CI uses it.
- A bench and a fuzz fixture produce output in the documented formats.
