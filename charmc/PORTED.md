# What charmc has ported

One row per charmi0 module (or the part of one) a Phase 8 slice ported: the
slice, the charmi0 commit it was ported from, the git blob of the charmi0
file at that commit (`git rev-parse COMMIT:charmi0/FILE`), and the charmc
files.  tests/charmc/check_port.py fails when a listed module's blob
changed (a charmi0 change to a ported module updates charmc, and this row,
in the same commit), and tests/charmc/harness.py counts a stage as ported
once a row names its slice (tests/charmc/stages.txt).  Which functions each
slice ports: tests/charmc/port_map.txt.

| module | slice | port-from commit | git blob | charmc files |
|---|---|---|---|---|
| __main__ | 8b | 7h (+8g --dump-hir, +8v --emit-llvm-raw --stop-after, +8m --dump-cir=lowered) | 78d5d717cf79b57d8bf2f5b1997874a177b2b01f | charmc/src/main.charmi, charmc/src/cli.charmi, charmc/src/usage.charmi, charmc/src/driver.charmi, charmc/src/sys.charmi |
| diagnostics | 8d | 7h | 67a737cf1e0cfda160fb336d6cf9e09869eda0b6 | charmc/src/diagnostics.charmi, charmc/src/codes.charmi, charmc/src/unicode_width.charmi |
| lexer | 8d | 7h | b4952f4db547c18d5927b80ff361feb744f6ea93 | charmc/src/lexer.charmi |
| inputs | 8d | 7h | a2afacf154a7b86782a16776003c3683d2dbcf36 | charmc/src/inputs.charmi, charmc/src/sys.charmi |
| ast | 8e | 7h | af23a8286d0bc8853de62d7c89541bb4a35079e5 | charmc/src/ast.charmi |
| parser | 8e | 7h | d3912c30f9b876f6b85dde31f4902d95d11b9e36 | charmc/src/parser.charmi, charmc/src/astprint.charmi |
| resolve | 8g | ec247b2 | 571d3f082a465c4958b33d0e62b24761dab5f0be | charmc/src/resolve.charmi |
| hir | 8g | ec247b2 | 6d6fdd4b1e4e901ad319571e6f5fcb769050bc9b | charmc/src/hir.charmi |
| types | 8f | 566233a | 73009585e4750e2978d11ff78c908829d5a0e47b | charmc/src/types.charmi, charmc/src/ids.charmi |
| targets | 8f | 566233a | c87a636c8e77258ec38fd0b13b0293ec5d50d428 | charmc/src/targets.charmi |
| project | 8f | 566233a | 20c5a4e8b67866059bfb796400a01468180f07a2 | charmc/src/project.charmi, charmc/src/toml.charmi |
| csyms | 8f | 566233a | 3c902e593fabad5ff585fb6de2dafddda42011a2 | charmc/src/csyms.charmi |
| fmt/__init__ | tool | b0eda17 | 96fa00183a6cc02617cab3ce083ca751d232e6c5 | charmc/src/fmt.charmi |
| fmt/doc | tool | b0eda17 | da78df95a44aab27ddd4dc7c5fa2cb407a41d540 | charmc/src/fmt/doc.charmi |
| fmt/trivia | tool | b0eda17 | b3361f8daae295c8ee361ae5e275f8861425043f | charmc/src/fmt/trivia.charmi, charmc/src/lexer.charmi |
| fmt/printer | tool | b0eda17 | fd7225b5ae0718f9927ddd40f807908df49582ff | charmc/src/fmt/printer.charmi |
| fmt/equiv | tool | b0eda17 | 5fd9f0fab2c7ebc9a7138cb3246ec4d9f1c96fbc | charmc/src/fmt/equiv.charmi |
| fmt/cli | tool | b0eda17 | d9f435ea7d9f68277ec236fdddfefed283ab94f4 | charmc/src/fmt/cli.charmi, charmc/src/fmt/diff.charmi |
| bindgen/__init__ | tool | b0eda17 | a17c6dab872e946d4ec80252b099bcbe47b9729b | charmc/src/bindgen.charmi |
| bindgen/clang_env | tool | b0eda17 | f57f47ce97c4169467e5debd152515a4cf4f476d | charmc/src/bindgen/clang_env.charmi, charmc/src/bindgen/clang.charmi |
| bindgen/emit | tool | b0eda17 | 974b69861bb82060482e8b10870eecf78f2dc352 | charmc/src/bindgen/emit.charmi |
| bindgen/types | tool | b0eda17 | 1b1d037228ef7eb512cd7c0ab610974b0ceda11f | charmc/src/bindgen/walk.charmi |
| bindgen/walk | tool | b0eda17 | 162ecf3586cb2f85c6c57b133d5741baafad50ee | charmc/src/bindgen/walk.charmi, charmc/src/bindgen/strs.charmi, charmc/src/bindgen/regex.charmi |
