# Macros

## The rule

There is no macro language.  A macro is a comptime function whose parameters or result are code: `Tokens` (a token
tree) or `Ast(K)` with `K` one of `Expr, Stmt, Block, Item, Type, Pattern`.  `quote { .. }` builds code from literal
source, `$x` splices a comptime value, `$( .. )*` repeats over a comptime slice, `$$` is a literal `$`.  A call of such
a function in a position that expects code is expanded in place, and the result is parsed as that position's kind
(expression, statements, module-level items, type).  See spec 6.4 for the full syntax.

- **Brace arguments.**  A bare `{ .. }` argument is lexed as a raw token tree and not parsed.  The parameter decides
  what it becomes: `comptime Tokens` keeps the tokens, `comptime Ast(K)` parses them as `K` (error `M0001`), any other
  parameter parses an ordinary block, so `f({ a + b })` means what it always did.  A trailing brace after the call's
  `)` is sugar for the same argument.
- **Variadic tail.**  `comptime args: ..Ast(.Expr)` or `..Tokens` takes the remaining arguments as code, never
  evaluated by the call (a run-time local is fine).  It forwards: `quote { fmt($s, $( $args, )*) }`.
- **Method macros.**  An associated function returning code whose first parameter is `comptime self: Ast(.Expr)` is
  called as `x.m(..)`; the receiver is code, spliced as written.  A method macro in an interface applies to every
  satisfying type, with the receiver borrowed.  `x.m { .. }` is the paren-less brace form.
- **One signature, checked at its definition.**  A function whose every parameter is comptime code is not a
  template: its body is checked once where it is written, so a broken macro nobody calls is still reported.
- **Expanded code is ordinary code.**  It is name-resolved, type-checked, linearity-checked, borrow-checked and
  range-checked like handwritten code.  Expansion has no rights the call site lacks: visibility, destructuring and
  `unsafe` are judged as at the call, and `unsafe` made by a macro is attributed to the macro for audit.
- **Hygiene.**  Identifiers a `quote` makes carry the macro's context and neither capture nor are captured by the
  caller's names (locals, parameters, pattern bindings, closure captures, comptime parameters, `_`).  Tokens that
  arrive through arguments keep the caller's context.  Not hygienic: names after `.`, field names, variant names,
  module items.  `meta.ident` makes an unhygienic name on purpose, `meta.gensym` a fresh one.  A free name in a macro
  body resolves in the macro's module, and the result must be visible from the caller.
- **Errors land in the caller's code.**  Every node of an expansion gets a real span: tokens the caller wrote keep
  their own, the rest point at the outermost call with a label at the macro token that made them and the note "in this
  expansion of `m`".  `@compile_error_at(span, msg)` stops the expansion at a token, node, field row, type or element.
  `@caller_span()` names the call that reached a library function, and a `@compile_error` raised inside std reports at
  the user's innermost call into std.
- **Limits.**  Expansion nests at most 128 deep (the 129th level is `M0003`) and shares the comptime quota.
  Walking code is charged per token before it runs, so a tree that shares its groups cannot evade the quota.  Two
  calls whose code differs in any observable way (spans and line breaks included) are two instances.
- **Module-level macros** run first, per module in import order, before constants, signatures and bodies.  They
  cannot generate imports (those are resolved before macros run) and a non-macro call at module level is an error.

## Why

**A macro is a function so that one language is learned.**  A second language for macros (Rust's `macro_rules!`,
C's preprocessor) has its own scoping, its own errors and its own tools.  Here the type checker, the formatter, the
language server and the debugger already understand comptime functions, so macros come with hover, go-to-definition
and quick fixes for free.  Typed code (`Ast(.Expr)` and `Ast(.Type)` are distinct types) catches a macro that splices
a type where an expression goes at the macro, not in its output.

**Raw groups keep DSLs possible without parsing everything twice.**  Deciding at the callee's signature, after name
resolution, whether a brace group is a block or a token tree means ordinary code never pays for the feature, and a
DSL (`html() { <div>..</div> }`) can use tokens no Charmi expression accepts.

**Checking the macro at its definition** is what separates this design from C++ templates and from Rust's
declarative macros, where a macro is only checked when expanded.  The cost is that no type in a macro's signature
may name one of its parameters; a function that takes code and other comptime parameters is a template, checked at
its definition with the code unknown and then per instance.

**Expanded code gets no special rights** because macros are a common way to smuggle unsafety or to bypass
visibility.  The expansion goes through every check the handwritten equivalent does, so the safety story needs no
exception clause for macros, and `charmi audit` can list the `unsafe` a macro hides at its call.

**Errors at the caller's token** are the usability bar.  A macro error that points into the macro's source tells the
user nothing they can fix.  Spans of generated code, `@compile_error_at` on a field or type, and the automatic
caller-site rule for std make "the library rejects this call" appear at the call, with the generator named in a note
for the library author.

**Method macros** exist because the most common macro use is a formatted write, `out.println("x = {}", x)`.  Rust
needs the writer as the first macro argument (`writeln!(out, ..)`), Zig needs a tuple (`out.print("x = {}\n", .{x})`),
Swift uses string interpolation, not a checked format.  Spelling a macro like a method means the type's reader sees
what it offers, with no `macro` keyword or attribute.  The receiver is passed as code so the macro decides how
often it is evaluated.

## Alternatives rejected

- **A separate declarative macro language** (`macro_rules!`): a second language, weak errors, no types.
- **Unhygienic by default** (C, Lisp without gensym): the macro's `tmp` captures the caller's `tmp`.  Hygiene is the
  default and escape is explicit (`meta.ident`).
- **Spans pointing at the macro body**: unfixable by the user.
- **Memoizing instances by tree shape only**: a macro can read spans and line breaks, so equal trees at two sites
  could return the first site's `span().line`, or bypass a `@compile_error` guard.  Keys compare everything
  observable.
- **Unqualified member access inside a macro-made struct** (so `make()` would find the struct's own `make`): members
  are not in scope unqualified in any struct, because that would make every name lookup a member lookup and let a
  member shadow a module item silently.  The fix is in the error, not the rule: the help says "write `Self.make`", and
  the language server offers it as a quick fix.
- **Macros that are never methods** (Rust's `write!(w, ..)` over the provided trait method `write_fmt`): the writer
  becomes the macro's first argument instead of the receiver every other method has.
- **A paren-less `x.m { .. }` that also matches struct literals everywhere**: a struct-literal-shaped body still parses
  as a literal first; sema reads it as a call only when the path's root is a local value, since a value is never a
  type.  A `{` after a non-macro method is its own error (`M0007`) with the fix, never a silent block.

## What would change the answer

- A use that needs macros to declare new syntax (infix operators, new statement forms): the call-shaped, brace-group
  design stops there.  The answer would be a syntax-extension mechanism with its own formatter and parser story, not
  a looser `quote`.
- Evidence that definition-time checking blocks real macros that need to inspect a type argument's shape before they
  can typecheck: the template route (check per instance) already exists, so this would widen it, not drop the rule.
- Macro expansion becoming the compile-time bottleneck: keys that include spans make every call site its own
  instance, and a coarser key for macros that never read spans would be a possible optimization.
