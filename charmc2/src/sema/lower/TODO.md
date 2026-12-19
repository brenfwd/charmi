# sema/lower/: what remains

- `==` and `!=` of arrays and slices whose elements are not numbers, `bool`s or floats (strings, structs,
  options, nested sequences): `lower: `==` of sequences of elements that are not numbers`
  (`equality.sequence_equal`) stops the build.  The element comparison becomes a call of the element type's
  equality once aggregates and options have one (3, Equality); `Function.is_prefix` is the first user.
- `==` and `!=` of options (`equality.option_equal`) compare payloads that are scalars, tuples or options; a payload
  that is a struct, an enum with payloads, a sequence or a reference stops the build with
  `lower: `==` of options of payloads that are not scalars or tuples`.  Derived equality of structs and enums
  (3, Equality) fills it.
- A deferred call that branches and moves a value (`?T`'s written-out `consume`) stops the build with
  `lower: a deferred call that branches and moves a value` (`exit.run`): its named values need a
  `Deferred` group, and a group is one block (cir/inst.charmi).  The checker makes such a call the call
  of a thunk (`Cx.thunk_body`, sema/body/defers.charmi), so only a form it does not wrap still reaches it.
