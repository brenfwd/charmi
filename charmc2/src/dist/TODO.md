# dist/: packaging a program for distribution

Layer 10.  Depends on: `driver/build`, `project`, `backend/obj` (to inspect executables).  Milestone 7.
Behaviour: the packaging section of `docs/tooling.md`, the `[package.dist]` and service tables of the manifest,
and the packaging suites and goldens the test inventory lists.

## Owns

- `charmi package`: from a built program, the distribution formats the documentation lists (archive, Debian
  and RPM packages, an OCI image, a Homebrew formula, a zip, service units), each reproducible: the same inputs
  give the same bytes.
- Each format is one module with one entry: `write(plan, inputs) bytes`; the plan (file list, modes, metadata,
  maintainer scripts, units) is computed once from the manifest and shared by all formats.
- Signing and checksums use the vendored cryptography through the standard library; no format or primitive is
  implemented from scratch where the standard library has it (archives and compression come from `std`).

## Boundary

Nothing below `driver/` knows this directory exists.  It may later become a separate program built with the
compiler; keep its only dependency on the compiler the public functions of `driver/build` and `project/`.

## Acceptance

- The packaging goldens and suites with the new binary; a reproducibility test (two runs, identical bytes).
