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
