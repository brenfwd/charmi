# sema/lower/: what remains

- `==` and `!=` of arrays and slices whose elements are not numbers, `bool`s or floats (strings, structs,
  options, nested sequences): `lower: `==` of sequences of elements that are not numbers`
  (`equality.sequence_equal`) stops the build.  The element comparison becomes a call of the element type's
  equality once aggregates and options have one (3, Equality); `Function.is_prefix` is the first user.
- `==` and `!=` of options (`equality.option_equal`) compare payloads that are scalars, tuples or options; a payload
  that is a struct, an enum with payloads, a sequence or a reference stops the build with
  `lower: `==` of options of payloads that are not scalars or tuples`.  Derived equality of structs and enums
  (3, Equality) fills it.
- A deferred call that branches and moves a value, which the checker could not make the call of a
  thunk (`sema/body/defer_thunk`: one that also borrows a linear local, or changes a copied one), is
  I0002 at its `defer` (`exit.run`): its named values need a `Deferred` group, one block.
