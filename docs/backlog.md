# Backlog

Deferred diagnostic-quality and minor findings, one per line: slice, title, repro.


- user 2026-11-01, `-O1` and `-O3` optimization levels: `charmi0` accepts only `-O0` / `-O2` / `-Os` (`charmi0/__main__.py` flag parsing and `--variants`). Add `-O1` and `-O3` through the same `opt_level` path to llvmlite's pass builder, in spec §8 / the CLI help, and in `--variants`; add at least one corpus run at each (not a full CI variant unless cheap). Repro: `uv run charmi0 build -O3 examples/01_hello.charmi` is rejected as an unknown flag.
