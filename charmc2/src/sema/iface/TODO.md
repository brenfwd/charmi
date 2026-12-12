# sema/iface/: interfaces and views

Layer 5.  Depends on: layers 0-4, `sema/query`, `sema/decl`, `sema/resolve`.  Milestone 3.
Specification: the interface sections of chapter 3 and the `dyn` rules of chapters 3 and 4; inventory sections
3.10 and 4.6.

## Owns

- The `satisfies(type, interface)` query: whether a type has every member the interface requires, with the
  mapping from interface member to the type's member (or the interface's default method), or the first member
  that is missing or does not fit, for the diagnostic.  Satisfaction is structural unless the type declares it
  (`@satisfies`), in which case a failure is reported at the declaration.
- Interface declarations: required members, default methods, associated constants and types if the language has
  them, the `Self` type, parameter promises (`@noescape`) that every implementation is checked against.
- **Views**: making a `dyn Interface` (and `linear dyn`) from a value: which interfaces allow it, the
  virtual-table layout (a deterministic order of slots), what a view of a linear value means.  The call of a
  method through a view.
- Method macros declared on interfaces (section 6.4) as members.
- The list of (type, interface) pairs for which a virtual table is needed, as a result that `entry/` and the
  back ends read.

## Lowering contract (for `lower/`)

A view is a pair: a pointer to the value and a pointer to the virtual table, a static object named by the
stable identities of the type and the interface.  A slot is a function pointer with the receiver as an untyped
pointer.

## Acceptance

- Fixtures: satisfaction with every member kind, default methods, each failure diagnostic, views of free and
  linear values, calls through views, promises checked against implementations.
- The reject and run cases of the interface family.
