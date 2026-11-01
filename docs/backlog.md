# Backlog

Deferred diagnostic-quality and minor findings, one per line: slice, title, repro.


- user 2026-11-01, `-O1` and `-O3` optimization levels: `charmi0` accepts only `-O0` / `-O2` / `-Os` (`charmi0/__main__.py` flag parsing and `--variants`). Add `-O1` and `-O3` through the same `opt_level` path to llvmlite's pass builder, in spec §8 / the CLI help, and in `--variants`; add at least one corpus run at each (not a full CI variant unless cheap). Repro: `uv run charmi0 build -O3 examples/01_hello.charmi` is rejected as an unknown flag.
- user 2026-11-01, std file tested by path is not treated as std: `charmi0 test std/testing.charmi` (also with an absolute path) checks the file as a user module, so type names print without the `std.` prefix (2 expect_eq tests in std/testing.charmi fail: "expected std.testing.Color.Red, actual Color.Red") and the D005 target check, which looks for the `std.sys` module, does not fire (on macOS the build reaches the linker and fails on `__errno_location` / `clock_nanosleep` instead of reporting D005). `charmi0 test std` passes. Fix: a file under the stdlib directory resolves as its `std.*` module. Repro: `uv run charmi0 test std/testing.charmi`.
