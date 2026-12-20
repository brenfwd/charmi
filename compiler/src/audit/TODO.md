# audit/: what a program trusts

Layer 10.  Depends on: `api`, `driver/session`, `analysis/callgraph`, `project`.  Milestone 7.
Behaviour: sections 7.1 and the audit rules of chapter 7 of the specification, the `charmc audit` section of
the documentation and its suite (`tests/audit`), and the `[audit]` settings.

## Owns

- `charmc audit`: the report of every `unsafe` block, extern declaration, unchecked promise (`@noescape` on
  extern parameters) and trap site reachable from a program's roots, grouped by package, with the reason
  comment each carries; the policy checks (`deny_unsafe`, the allow list per package) as diagnostics of the
  audit family at build time.
- **Trap audit**: for an optimized build, the list of places where the program can still stop at run time
  (unproven arithmetic), from the `Proofs` tables; the documented switch that makes any such place an error.
- **Licences**: the report over the package graph that the documentation describes.
- Attribution rules: `unsafe` inside a macro expansion belongs to the macro's definition; inside a generic
  instance to the template.

## Invariants

- The report is derived from the same facts the compiler used to build the program (summaries, tables, the
  package graph); nothing is re-analyzed with different rules.
- Deterministic order: by package, module, position.

## Acceptance

- The audit suite passes with the new binary.
- The policy diagnostics fire for the fixtures in the reject corpus's audit family.
