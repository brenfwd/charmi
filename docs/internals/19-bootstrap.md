## Bootstrap (phase 8z; D-1361, D-1363..D-1365; user guide: docs/bootstrap.md)

* Stages. Stage 1 is HEAD's charmc built from the wasm seed (`tests/charmc/wasm_build.py`, `build/wasm-bin/<hash>/charmc`, -O2 since D-1872). Stage 2
  is charmc built by stage 1, stage 3 charmc built by stage 2, both by `scripts/bootstrap.sh` into
  `build/bootstrap/stage{2,3}` (`--out DIR` elsewhere), each with its pre-opt `charmc.ll` written by the same run
  (`--emit-llvm=`). The script exits 0 only when `cmp` finds stage 2 and stage 3 identical, both the executables
  and the pre-opt IR (D-1872: at -O2 LLVM could hide a difference in charmc's own output).
* Levels. `--level O0|O2|Os` (default O2) applies to stages 2 and 3; stage 1's level does not matter, since a
  deterministic charmc's output cannot depend on the level it was built at (the -O0 pair is built by an -O2
  stage 1). `-g` adds debug info.
* Controls. Stages 2 and 3 run under `env -i PATH HOME TMPDIR CC LC_ALL=C TZ=UTC` inside a MemoryMax=8G scope
  (`CHARMI_BOOTSTRAP_SCOPE`), with a `timeout`; the generic CPU (`readelf -n` shows `x86-64-baseline`); the static
  LLVM words of `tools/llvm_config.py --link static` (its version goes to `report.txt`); `charmc/charmi.toml`
  `[build] link_args = ["-Wl,--build-id=none"]` (the script warns when a build-id note appears).
* Prefix map. `charmc build -g --debug-prefix-map OLD=NEW` rewrites DIFile directories (longest prefix at a `/`
  wins); `-g` stages pass `$ROOT/std=<std>` and `$ROOT=.`, so a checkout at another path gives the same bytes.
* Diagnosis. `tools/bootstrap_diff.py STAGE_A STAGE_B` prints the first differing pre-opt IR function with
  context, the first differing executable offset and its section, a build-id note, and `/tmp/` or checkout-path
  strings.
* CI. `./ci.sh --bootstrap`: the -O2 pair (the level of the chain's HEAD charmc, which stage 2 must equal; D-1872), then tests/run, tests/reject and tests/test under the stage-2 charmc
  (`tests/charmc/bootstrap_corpus.py`; failures must equal `tests/known_failures.txt` (D-1374), which only
  shrinks). `./ci.sh --bootstrap --charmc-full` adds the -O0 and -O0 -g pairs.

