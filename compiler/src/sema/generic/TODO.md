# sema/generic/: generic functions and their instances

Layer 5.  Depends on: layers 0-4, `sema/query`, `sema/queries`, `sema/decl`, `sema/iface`, `sema/consteval` (it is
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

## State (piece 1 of body part 6)

Done, with fixtures `sema/body/fixtures/generics` and `generic_rejects` (oracle: the installed compiler) and the
work-count test `sema/body/generic_test.charmi`:

- `instance.charmi`: the `instance` query (signature with the arguments in place; compile-time parameters are not
  parameters of the instance, so its `fn` type is the run-time ones).  The instance's body is `checked(.Instance(id))`
  (`body/job.charmi`), one check per instance, memoized by the instance id.
- `infer.charmi`: `infer_types`, the omitted comptime type arguments read from the run-time arguments' types (spec
  6.1 "Comptime type arguments from arguments": `T`, `&T`, `&mut T`, `[]T`, `&[N]T`, `*T`, `?T`, `[N]T`, tuples;
  several sources agree, untyped literals follow typed sources).  `body/generic_call.charmi` reports T0004 and T0101.
- Layer table: `sema/generic` imports `sema/tyexpr` (the signature of an instance is a type expression read at the
  instance's site).

Left, each named `unimplemented` or a TODO (the owners are the later pieces):

- Definition-time checks (6.2).  Done (`body/template.charmi`, `body/job.charmi`): `checked(template)` is the check of
  the instance whose arguments are the template's own type parameters (`TypeKey.Param`), in `Mode.Template(.Bounded)`
  when every parameter is `comptime T: I` and `.Duck` otherwise (`comptime T: type`, a closure bound `comptime F: fn(..)
  R` named by a later parameter's type).  In `.Duck` what a value of an unconstrained parameter type is asked for (a call, a
  member, an operator, a pattern of a `match`) and every `comptime` region are unknown (`Cx.unknown_of`,
  `body/opaque.charmi`, `pattern/opaque.charmi`: no diagnostic, the check does not fail, and linearity follows the
  operands); `driver/build/precheck.charmi` then reports L0006.  Only a `pub` duck-typed
  template is pre-checked (6.2); a private one is not.  Fixture `template_duck`.
  Members of type functions are definition-checked: a `pub` member of a `pub` type function is the instance whose arguments
  are the type function's parameters, then its own (`body/template.charmi` `function_chain`); `Self` is `applied_type`,
  `T` binds as an argument (`bind_enclosing_params`).  Not definition-checked yet (the check is empty, `Code.Bodiless`): templates with a value parameter (`comptime N:
  usize`, needs an opaque value; also a code one of a function that returns no code: the names of its quotes
  are not checked until a call, reject/n0001_quote_splice_name line 16), results written as `comptime if` (`std.math.isqrt`),
  signatures that name an associated type of a parameter (`?Svc.Roles`, `S.Item`), and an `is` or a `for` over an opaque
  value (the check of the body then says nothing).
  An instance whose arguments contain a parameter type is checked in `Mode.Template` (`has_parameter_argument`).
- Parameters bounded by an interface, parameters typed by another parameter (`x: T` with `comptime x: T`), array
  lengths that are compile-time parameters (`[N]u8` needs `const_value(instance, .Expr)`, `comptime`), type functions
  whose body is more than one type literal (`comptime`), a member called by its bare name inside its type function, inferred error sets and `impl fn` results
  of instances, a type constructor over a nested constructor (`xs: &Box(List(T))`; one level is an inference source, `infer.push_constructor_args`).
- The instance diagnostics carry no "in the instance `f(T = u8)`, first instantiated at ..." notes yet.  Design
  decided by the design owner: the origin is a deterministic function of the call sites, e.g. the minimum
  (file, offset) among the sites that request the instance, computed at report time from the recorded reverse edges,
  never stored by whichever job ran first (a write-once table is order dependent and breaks determinism and reuse).
  The fixtures `generic_rejects` (`instance_error`) therefore lack the note the installed compiler prints.
- C0003's second label (the comptime parameter's declaration, in the template's source) is omitted: it is a position
  in another item.
- How many of the standard library's instances merge (`cir.merge_key`) is measured when the driver can build std
  (milestone 3).
