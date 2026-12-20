# sema/entry/: the roots of a program

Layer 5.  Depends on: layers 0-4, `sema/query`, `sema/decl`, `sema/errset`, `sema/iface`.  Milestone 1 (`main`),
3 (tests and the rest).  Specification: chapter 7 (the entry, tests, benches, fuzz targets, exports) and 8.3
(start-up); the std inventory's list of the functions the compiler calls at start-up and in test runs.

## Owns

- **Roots**: what a compile must check and emit.  For a program: `main` and what it reaches.  For `check`:
  additionally every `pub` item's definition-time checks.  For a test build: every `test`, `bench` and `fuzz`
  block of the selected modules, doc-comment examples, and the runner.  For a library or an object: exported
  functions.  The specification says what is checked without being reached; this is the one place that list
  lives.
- **`main`**: its permitted signatures, how it receives the environment, what happens with its result (the
  message and exit status for an error): expressed as a synthesized function, in typed-tree form, that calls
  the standard library's start-up function and the user's `main`.  Nothing about start-up is written directly
  in CIR or in a back end.
- **Test builds**: the table of tests (name, module, kind, position, fixtures they ask for) handed to the
  standard library's runner as a constant; test selection and listing; the entry that runs them.
- **Exports and `extern` declarations**: symbol names, the C signature check, link requests (`@link`).
- **Reachability for emission**: the worklist that starts at the roots and asks for each reachable function's
  `body`; instances and virtual tables are discovered through it.  Functions that are never reached are checked
  only where the specification requires it and are never emitted.

## Invariants

- The set of emitted functions and statics is a function of the roots and the program, ordered by stable
  names.
- Target availability (a reachable call into a module the target lacks) is decided on this worklist together
  with `analysis/callgraph`.

## Acceptance

- Fixtures: each `main` form and each result behaviour, compared with the installed compiler's exit status
  and message; a test build's listing; an exported function called from C.
- The run and test cases of the corpus that exercise entry behaviour; the `tests/test` suite at milestone 3.

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`compiler/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "a generic main": not handled yet (check, main); owner: `sema/entry`.
- "a generic start-up function": not handled yet (boot, start); owner: `sema/entry`.
- "a main without a body": not handled yet (main); owner: `sema/entry`.
- "a start-up function the standard library lacks": not handled yet (start); owner: `sema/entry`.
- "a test with a parameter of no known type": not handled yet (tests); owner: `sema/entry`.
- "a fixture parameter of a test": not handled yet (tests: a parameter whose type declares no `test_fixture`); owner: `sema/entry`.
- "a fixture function of no known type": not handled yet (tests); owner: `sema/entry`.
- "a fixture whose release is generic": not handled yet (tests); owner: `sema/entry`.
