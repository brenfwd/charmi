## Seed tag (phase 8za, D-1366..D-1370; charmi0 deleted, D-1477)

* The tag `charmi0-seed-1` names the seed tree (`charmi0/`, `charmc/`, `std/`), kept as history: the audit chain it
  rooted is retired and the wasm seed is the only seed (D-3353).  The freeze rules of 8za (`Seed-fix` / `Tooling-fix` commit trailers, `tools/check_frozen.py`)
  ended with charmi0's deletion from HEAD; nothing checks them any more.
* `// expect-compiler: charmc` (tests/run_tests.py): a case only charmc passes; `--lint` rejects the directive in std/
  and charmc/ (they stay in the language the wasm seed's commit accepts) and any value other than `charmc`.  The `fmt`
  stage leaves such files out.

