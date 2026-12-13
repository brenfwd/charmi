# Workarounds for the installed compiler

Code of `charmc2/` (and std code written for it) that takes a less natural form because the installed compiler
(the bootstrap) refuses or mishandles the natural one.  Each limit has a row here, a marker
`// TODO(workaround/<id>): <what the code does instead>` at every instance, and, once reproduced, a probe
`charmc2/tests/workarounds/<id>.charmi`: the natural form, whose first line `// refused: CODE` names the code the
installed compiler gives today.  `./x next lint` (`charmc2/tests/workarounds.py`) compiles every probe and fails
when one is accepted ("limit <id> is gone: remove its workarounds"), when a marker names a row that does not exist,
and when a row has no marker or (status `confirmed`) no probe.  Once charmc2 is installed, delete the rows, the
markers and the probes together.

A probe is a program (`.charmi`) or, where the limit needs the real types, a patch of the real code (`.patch`, with
`refused: CODE` and `check: FILE` lines before its first `diff`).  A row without a probe fails the lint.

| id | limit of the installed compiler | probe | worked around in | removal condition |
|---|---|---|---|---|
| test-type-in-generic | A type of a `*_test.charmi` module given to a generic of a production module as a `comptime` argument: the generic's body gets N0103 for each member it reads through the parameter (`Q.Key`), though the instance is made from test code.  Needs two modules, so no one-file probe: `q/engine.charmi` with `pub fn key_bytes(comptime Q: type) usize { Q.Key.size }`, and `q/toy_test.charmi` with a `Toy` holding `pub const Key = u64` and a test calling `key_bytes(Toy)`. | - | sema/query/toy.charmi: not named `toy_test.charmi`, `expect_calc_runs` and `expect_odd_warnings` are `pub(test)` | `toy.charmi` is `toy_test.charmi` and `./x next check` accepts it. |
| test-type-satisfies | A private type of a `*_test.charmi` module does not satisfy a production interface through a nested generic (T0301 "is private to its module"); a one-module probe and a two-module probe with one generic did not reproduce it. | - | analysis/ranges/suite.charmi: not named `suite_test.charmi`, `read` is `pub(test)` | `suite.charmi` is `suite_test.charmi` and `./x next check` accepts it. |
