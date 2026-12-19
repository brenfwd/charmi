# backend/link/: what remains

The directory is implemented: `plan` (the link and its text), `args` (lld's and a C compiler driver's
arguments), `run` (lld in process through `std.llvm.lld`, or the driver as a process; then the checks),
`report` (lld's errors as F0201 / F0202), `image` (the executable read back and checked), `stack` (frame sizes
from `.stack_sizes`).  The start-up code is Charmi source, `compiler/runtime/start.charmi`, over the intrinsics
of specification 10.1 `rt` and `start`.

What needs the driver (driver/build's contract) or the lowering of those intrinsics:

- Hello-world and a program using each vendored library link and run on each target the host can run, as
  static position-independent executables that start at `charmi_entry` (today: a fixed-address executable
  links in process and runs; a position-independent one links and is read back, not run).
- The reject cases of the linking family in the corpus (today: lld's errors are mapped by unit tests).
