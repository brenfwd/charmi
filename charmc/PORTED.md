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
| __main__ | 8b | d0bc540 | ca225173b99dc73e6ab729020f6090aa778c1542 | charmc/src/main.charmi, charmc/src/cli.charmi, charmc/src/usage.charmi, charmc/src/driver.charmi, charmc/src/diag.charmi, charmc/src/sys.charmi |
