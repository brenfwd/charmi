# Comptime

Spec: section 6 (6.1 to 6.4), 3.5 (interface constraints).  Interpreter: `compiler/src/interp/`, inside semantic
analysis.

## The rule

Types are values of type `type`; generics are ordinary functions with `comptime` parameters.  The compiler contains
an interpreter that evaluates comptime code on the typed HIR before lowering.

- A `comptime` parameter is known at every call site.  Each distinct tuple of comptime arguments is one instance,
  memoized by value (types by identity).  `List(u8)` twice is the same type.
- Comptime positions: `comptime { }` blocks, `const` initializers, array lengths, `[x] ** N` counts, `Range`
  bounds, attribute arguments, comptime arguments.  Anything else whose operands are all known *may* be folded; a
  position that needs a type or a length *must* be comptime (`C0003` "not evaluable at compile time").
- `comptime if`, `comptime for` and `comptime match T { A | B => .., _ => .. }` unroll at compile time.  Only the
  taken branch is type-checked.
- Comptime code cannot do I/O or call `extern` functions (`C0001`).  It may create and consume linear values, but
  the result of an evaluation may not be linear (`C0001`).  It allocates through an ordinary `Allocator` (at compile
  time `std.heap.page()` is the comptime heap); the memory is discarded after the evaluation.  A slice over comptime
  memory that reaches run time is frozen into static data.
- There is no step quota: an evaluation runs until it finishes.  What stops a runaway one is a memory cap per
  top-level evaluation and a call depth of 1,000 frames, both `C0002`.
- `@compile_error` has type `never` and fails only when evaluated.  `@compile_error_at` and `@caller_span()` report
  at a field, variant, element or the user's call, so a library check points into the user's code.

## Why

- **One language.**  There is no template sublanguage and no separate macro language: a generic is a function, a
  type constructor is a function returning `type`, a macro is a function whose parameters or result are `Tokens` or
  `Ast(K)`.  Users and library authors learn one set of rules, and everything the language can do at run time it
  can do at compile time, minus I/O.
- **Evaluation inside sema.**  A constant is needed while signatures and other constants are evaluated, and an array
  length while a type is, so the interpreter runs on the typed HIR during checking, not on the lowered IR.  It is a
  tree walker with an explicit frame stack; `break`, `continue`, `return` and failure are values of one `flow`
  field, never host exceptions, and an unknown node is `C0003`, not an internal error.
- **Every position goes through one entry point.**  A body checker checks the expression as a comptime region, then
  evaluates it.  A function a constant calls has its signature and body checked on demand, and a cycle through a
  function body is reported, not looped on.
- **Safety rules still apply.**  Comptime code is checked like any code.  Macro-expanded code is name-resolved,
  type-checked, linearity-checked and no-panic-checked like handwritten code; `unsafe` it emits is attributed to the
  macro definition for audit.  Macros cannot bypass a rule.

## Generic checking

Generic bodies are fully checked after instantiation, on concrete types, so errors name real types.  Two additions
keep library authors honest:

- A **linear pre-check**.  Every `pub` generic with `comptime T: type` is checked once at its definition with `T`
  as an opaque linear type; any linearity failure is `L0006` there, so a library fails at its own definition and
  not for the first linear `T` a user passes.  `comptime assert_free(T)` opts out; a `comptime if T.linear` branch
  that raises `@compile_error` marks the function unavailable for linear `T` and is not an error in the pre-check.
- **Interface constraints.**  `comptime W: Writer` is checked in full at the definition: the body may use exactly the
  interface's members (`T0302` otherwise).  An unconstrained `comptime T: type` keeps duck typing in the body.

The pre-check treats `T` as opaque: members, methods and operators of `T` are untyped free values, arguments are
moved, and a receiver of unknown kind stops being tracked, so it reports no more than it can know.

## Untaken branches

Only the taken branch of a `comptime if` is type-checked, but an untaken one is still **name-resolved**: an unknown
or private name there is an error.  Without this a misspelled name in the branch that is not active on the
developer's platform survives until it is.  What depends on types (a member after a value or type, struct literal
field names, `.Variant` shorthands, method names) is not checked, nothing is evaluated, and no instance, build
input or comptime evaluation is added.  Names inside macro-expanded code resolve by the macro's hygiene contexts.
Linearity is untouched: `comptime if false { t.redeem() }` still leaves `t` live.

## Inference and ergonomics

- `comptime T: type` may be left out when a later run-time parameter has type `T`, `&T`, `[]T`, `*T` and so on;
  `T` is read through that shape.  All such parameters are left out or none, several sources must agree, and an
  untyped literal follows a typed source.  `mem.swap(&mut a, &mut b)` needs no `i32`.
- Comptime code may call a generic with arguments it computed (the call is made when it runs), so a builder
  recurses through a comptime loop; callees whose signature names a parameter stay eager and recurse over an index.
- Strings are built with `std.meta.text.concat` and `fmt` at compile time without `unsafe`, and `text.name(T)` is the
  reflected name.  The toolkit exists so that codecs do not each re-implement the same helpers with raw-pointer
  writes in `unsafe`.
- `comptime match T` replaces a `comptime if F == A` ladder: the match names the scrutinee once, `u8 | i8` reads as a
  pattern, and a type no arm covers is an error (`C0103`) instead of falling through an `else`.  Arms are types joined
  by `|` (or `_`), each meaning `T == A`; no guards and no binding patterns, so no new pattern grammar for types.
- `@in_comptime()` chooses a pure path at compile time and an extern one in the program, so a function can be both
  comptime-callable and fast without two names.

## Macros

A call to a comptime function returning `Tokens` or `Ast(K)` in a position that expects code is expanded in place.
Design points: bare `{ }` arguments are raw token trees only when the parameter type is `Tokens` or `Ast`, so
`f({ a + b })` is still an ordinary block elsewhere; hygiene by context (`quote` identifiers cannot capture or be
captured; `meta.ident` opts out, `gensym` makes a fresh one); a depth limit of 128; method
macros (first parameter `comptime self: Ast(.Expr)`) so a type can offer `out.println("x = {}", x)` with a
compile-time-checked format.

## Alternatives rejected

- **Templates or C++-style two-phase lookup.**  Errors arrive at instantiation with unreadable notes; types as values
  with one language is simpler.
- **Rust-style trait bounds as the only generic mechanism.**  Interfaces constrain a type when wanted, but the
  unconstrained form keeps the Zig-style ability to branch on `T`'s shape (`T.fields`, `T.kind_of`).
- **Proc-macro crates or a separate macro language.**  A second toolchain and a second semantics; comptime Charmi
  already has the reflection.  The cost is that macros run inside the compiler, so a slow macro slows every build.
- **Evaluating comptime on lowered IR.**  Sema needs values while types are still being built.
- **Type-checking untaken branches** (a Zig-like lazy approach checks nothing).  Name resolution is cheap and
  catches typos without needing types.
- **Comptime I/O.**  It would make builds depend on the environment.  `@embed_file` and `@embed_dir` are the only
  doors: the compiler reads the file, confined to the package, records it as a build input, and keeps builds
  deterministic.

## Consequences

- Comptime memory is copy-on-write: an aggregate read marks the value shared, a write copies one level, so reads do
  not deep-copy.
- Errors in library instances are reported at the user's call with the library line as a note.
- A package feature is a comptime `bool` (`comptime if build.feature("tls") { .. }`), so a configuration choice
  reaches code through `comptime if` like everything else, and the untaken branch is still name-resolved.

## What would change the answer

If macro-heavy code makes compile times unpredictable, expansion caching keyed by the macro's inputs would be added
before limiting the language.  If users keep writing pre-check opt-outs, the pre-check needs a richer model of `T`
(constraints inferred from the body) rather than a weaker rule.
