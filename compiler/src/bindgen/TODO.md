# bindgen/: bindings from C headers

Layer 10.  Depends on: `base`, `source`, `diag`, `targets`, `fmt`.  Milestone 7.
Behaviour: the `charmi bindgen` section of the documentation, its golden suite (`tests/bindgen`), and the FFI
rules of chapter 7 of the specification.

## Owns

- `charmi bindgen`: from C headers and a configuration, a Charmi module of `extern` declarations: functions,
  structs and unions with C layout, enums, constants from macros where they are simple expressions, typedefs,
  opaque types; `@noescape` promises and documentation taken from the configuration; names mapped by the
  documented rules.
- C is parsed by libclang, loaded at run time as the documentation says; this directory contains the binding
  to it and the translation from its cursor tree to an intermediate description (`CDecl` records), and a
  printer from records to Charmi source, formatted by `fmt/`.
- The same `CDecl` records answer `driver/build`'s header probing questions where the preprocessor alone does
  not.

## Invariants

- The generated text is a function of the headers' contents, the configuration and the target; no absolute
  path or time in it.
- Every generated declaration compiles; a C construct with no Charmi equivalent is reported and skipped by
  name, never emitted wrong.

## Status

Done: `charmi bindgen` over the system libclang headers directory; the 24 goldens of `tests/bindgen` are
byte-identical (`golden_test.charmi`, and by hand over both targets).  Left: regenerate the vendored
libraries' bindings (`std/awslc.charmi`, ...) and compare; run the `// c-bindgen:` corpus case
(`tests/test/bindgen_tests.charmi`) once the corpus runner understands the directive; `charmi bindgen --help`
through `charmi help bindgen`; clang's builtin headers are found only in the usual system paths
(`--clang-arg -isystem DIR` otherwise).

## Acceptance

- The bindgen golden suite passes with the new binary.
- The vendored libraries' bindings in `std/`, regenerated, are byte-identical to the checked-in files.
