# sema/generic/: generic functions and their instances

Layer 5.  Depends on: layers 0-4, `sema/query`, `sema/queries`, `sema/decl`, `sema/iface`, `sema/comptime` (it is
below `body/`: the body checks are `checked` queries).
Milestone 3.  Specification: sections 6.1-6.3; inventory section 9.3.

In Charmi a generic function is a function with compile-time parameters; a generic type is a function that
returns a type.  Both are instantiated by compile-time evaluation and memoized by the values of their arguments.

## Owns

- The `instance(template, arguments)` query.  The key's arguments are interned values (`types/`), so two calls
  with equal arguments are one instance, and an instance's identity is stable across runs.  The result is the
  instance's signature with the arguments substituted; its body is a `body` query on the instance.
- **Inference of compile-time arguments** at a call: from the run-time arguments' types and the expected
  result type, by the rules of the specification (which parameters may be inferred, from which positions), and
  defaults.  The rule for compile-time arguments computed by compile-time code (the deferred-call rule) is here.
- **Definition-time checks** of a template, run once per template, not per instance:
  - a parameter bounded by an interface: the body is checked completely against the bound (the parameter's
    type is an abstract type whose members are the interface's);
  - an unbounded `pub` generic: the linearity pre-check of section 6.2 (the parameter is an opaque linear type
    unless the body opts out the specified way).
  Both are `checked(template)` in `Mode.Template` (`body/`'s design): each compile-time type parameter is its
  `types.key.TypeKey.Param { template, index, bound }`, whose members `member` answers from the bound (or
  `None(Unknown)` for an unbounded one).  There is no separate checker.  This directory decides what a
  template's diagnostics are attributed to and gives `body/` `infer_args(db, template, arg_types, want)`:
  the compile-time arguments of a call, or the T0004 data.
- **Instantiation limits and diagnostics**: where an instance's error is reported (at the user's call, with the
  chain of instantiations as notes), recursion depth of instantiation.

## Performance rules

- An instance is created only when a reachable body asks for it.
- Instances whose CIR is identical (`cir.merge_key`) are analyzed and compiled once; the driver merges them.
  Record, at milestone 3, how many of the standard library's instances merge.
- The typed tree of a template is not kept between instances: each instance checks the template's syntax with
  the arguments bound.  If measurement at milestone 3 shows instance checking dominates, propose a cached
  partially-checked form to the design owner; do not build one before measuring.

## Acceptance

- Fixtures: argument inference, defaults, memoization (the same instance from two call sites; `List(u8)` twice
  is one type), definition-time diagnostics, instance diagnostics with their instantiation notes.
- The reject and run cases of the generic family; the standard library's generic-heavy modules compile.
