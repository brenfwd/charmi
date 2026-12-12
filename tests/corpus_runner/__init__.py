"""Test runner for charmc (spec 8.4, 10; docs/internals/20-tests.md "Tests").

Test kinds:

* ``tests/run/**/*.charmi``: must compile and run.  Expected stdout comes from
  a ``// expect-output:`` comment block, the expected exit status from
  ``// expect-exit: N`` (default 0).
* ``tests/reject/**/*.charmi``: must fail to compile with exactly the listed
  errors, ``// expect-error: CODE at line N`` (one line per error).  The set of
  distinct (file, code, line) triples reported by ``charmc check
  --error-format=short`` must equal the expected set.
  Offending lines carry a trailing ``// <- CODE`` marker; markers and
  ``expect-error`` lines must agree or the test is reported as a TEST BUG
.  A reject test expecting an error only the back end
  reports (``BACKEND_CODES``: P0202, the stack bound checked after LLVM
  codegen) is compiled with ``charmc build`` to a temporary executable
  instead.
* Package tests: a directory below ``tests/run``
  or ``tests/reject`` that contains ``charmi.toml`` is *one* test, a
  package (spec 7.6): the compiler runs in that directory without FILE
  (``charmc build`` / ``check``), so it builds the package's entry module
  (``src/main.charmi``, or ``[package] main`` in the first of ``[source]
  roots``).  Every ``.charmi`` file in that directory tree belongs to the
  test, never a test of its own.  The ``expect-*`` directives go in the
  entry module's file; ``// expect-error: CODE at line N in FILE`` expects
  an error in another file of the test (``FILE`` relative to the test
  directory, e.g. ``src/util.charmi``), whose offending line carries the
  ``// <- CODE`` marker.  If the directory has a ``std`` subdirectory the
  compiler gets ``--stdlib std``.  A ``charmc.flags`` file there holds extra compiler
  words (``--features tls``, ``--option max_players=3``).
* ``// expect-warning: CODE at line N [in FILE]`` (run and reject tests)
  expects a warning (N0205); the set of reported warnings must equal the
  expected set too, and warning lines carry ``// <- CODE`` markers like
  errors.
* ``// expect-error: CODE at fn NAME in <std>/FILE``: an error in the
  standard library is anchored to the function whose body reports it
  (``Box.new``, or a dotted suffix naming one function), not to its line, so
  std edits above it move no test; ``at line N in <std>/FILE`` only for a line
  outside every function.  tests/anchor_std_expectations.py rewrites pinned ones.
* ``// expect-message: CODE at line N [in FILE]: TEXT`` (run and reject tests;
  phase 11a) checks wording: once the case passes, ``charmc check`` (``build`` when a backend
  error is expected) renders the diagnostics in the human format and TEXT must be a substring of the
  diagnostic that has CODE at that line: its message, a label, a note or the help.  Several per case
  are allowed; each needs a matching ``expect-error`` / ``expect-warning`` line.  Keep a line's place
  when adding them (the numbers of the other directives count the header).
* Outside multi-file tests, a ``.charmi`` file is a test only if it has an
  ``// expect-*`` directive (or declares ``pub fn main(``, which without a
  directive is a TEST BUG); other files are helper modules that tests
  import (``tests/run/shared/helper.charmi``), never tests of their own.
* ``tests/test/**/*.charmi`` (phase 5a): `test` blocks,
  run with ``charmc test FILE --error-format=short`` (a package directory
  below ``tests/test``: ``charmc test`` in that directory, its directives
  in ``src/main.charmi``); the report on stdout must equal the ``//
  expect-output:`` block exactly and the exit status ``// expect-exit:``
  (default 0); warnings are matched as for run tests.  ``--variants``
  applies to them too.
* Run-test directives of phase 5f (following D-032's
  block rules): ``// run-args: a b c`` (split on whitespace, the program's
  arguments), a ``// run-stdin:`` comment block fed to its standard input
  (without one, stdin is /dev/null, so no test can hang), repeatable
  ``// run-env: KEY=VALUE`` lines added to its environment, and an ``//
  expect-stderr:`` block its standard error must equal exactly (stderr is
  unchecked otherwise).  Unknown ``expect-`` / ``run-`` names are TEST BUGs.
  ``// run-timeout: SECONDS`` (at most ``MAX_RUN_TIMEOUT``, scaled like the
  default) widens the program's hang guard for a test whose wall time
  follows the host's load, not its own work (thread churn).
* ``tests/unit/test_*.py``: unittest modules, run with ``--unit``, alongside
  the corpus (reported after it): every module is its own ``python -m
  unittest MODULE`` process (``SPLIT_MODULES``: one per class or test
  method) with its own TMPDIR, ``CHARMI_UNIT_JOBS`` at a time (default
  min(8, CPUs/2)), the longest (``UNIT_WEIGHTS``) first.  One ``unit
  tests: Ran N tests in Xs, OK`` line sums them up (``FAILED (failures=F,
  errors=E)`` plus the failing shards' output otherwise), as one ``unittest
  discover`` would.
  tests/run_lsp.py runs tests/lsp the same way.
* ``--perf`` runs only tests/unit's performance-marked tests
  (``tests/procs.py``'s ``performance``; no corpus), one process per module
  and one at a time, so nothing competes for the CPU they time.  ./ci.sh
  runs its unit stage with ``CHARMI_PERF=skip`` (which skips them) and then
  ``--perf`` as its serial performance stage, after every parallel stage.
* Under ./ci.sh's job server (``CHARMI_JOBSERVER``, tests/jobserver.py)
  every corpus case and every shard holds a token while it runs.

Usage::

    uv run python tests/run_tests.py [-k SUBSTR] [-v] [-j N] [--unit] [--perf] [--lint] [--variants FLAGS;FLAGS...] [--cache-twice]

``--lint`` only parses and cross-checks the test headers (no compiler needed).
``--cache-twice`` (phase 7c) judges every run, reject and test case
three times at -O0: the second time served by the build cache (spec 8.7), the
third with ``CHARMI_CACHE_ONLY=ast,check,obj`` (the front end runs, LLVM's
output comes from ``obj``; 12b adds ``ast`` and ``check``); the results must be the
same, so that the directives -- ``// expect-error: CODE at line N``,
``// <- CODE``, ``// expect-output:`` -- hold on a hit exactly as on a miss; one
run case (the first, by name) is also built with ``-g`` each time.  Under
./ci.sh's shared ``XDG_CACHE_HOME`` it checks first build = second build.
With ``--cache-twice`` every ``--cache-twice-remote N``-th case (default 16, by a
stable hash of its name; 1 is all, 0 none) is also built by a writer and then by a
reader of a ``file://`` remote in a temporary directory, each with an empty
local cache, and the results must be the same (phase 12l, spec 8.7).
``--variants`` builds every run test once per semicolon-separated set of
extra ``build`` flags (``"-O0;-O2;-Os;-O0 -g;-O2 -g"``); each build must
print exactly the expected output, i.e. what the default ``-O0`` build
prints.  Reject tests are unaffected.
Exit status: 0 if everything passed, 1 otherwise, 2 on usage errors.
"""

