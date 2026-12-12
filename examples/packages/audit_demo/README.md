# audit_demo

A package for `charmi audit`: every `unsafe` block, `unsafe fn` and `extern` of the package, checked against an
`[audit]` policy.

```
cd examples/packages/audit_demo && charmi run
charmi audit --deny-unsafe --require-safety      # prints audit.expected.txt
charmi audit --format=json                       # the same report as one JSON document
```

The unsafe code is in package `sys` (`src/sys/`): an `unsafe fn` and a `pub(package)` wrapper around C's `abs`, and a
macro whose expansion makes an `unsafe` block at its call site (the audit attributes it to the macro).  `main` has one
block of its own.  `[audit] allow_unsafe` in `charmi.toml` names the modules where `--deny-unsafe` accepts `unsafe`,
and `--require-safety` asks every block to carry a `// SAFETY:` comment.  `audit.expected.txt` is the exact output of
the second command; its last rows count the same things in `std`.
