# Lane: follow-ups in types/ and cir/ (C-variadic functions, the verifier's missing checks)

Worktree: ~/source/rw-cirfix (branch rw-cirfix).  No contract file: this brief is the contract.
Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Conventions (`charmc2/TODO.md`): `unsafe` only in `base` and `jobs`; no hand-written source file over 1,500
lines; both checked by `./x next lint`.  There is no turn or context budget: finish the contract yourself,
committing verified work as you go.  Send design questions to the design owner (SendMessage to `main`), batched,
and keep working on what they do not block.
Language traps earlier lanes met: `package`, `union`, `type`, `linear` are keywords; `.{ .. }` does not exist
(name the struct in a literal); a line beginning with `.Variant(` continues the statement above; safe code may
not recurse (use work lists, or `@recursive` with a bound); `pub(test)` items are usable only inside `test`
blocks; a `Ctx` is linear; a struct holding `&T` beside a `Ctx` keeps `T` borrowed for the session (pass the
big thing as its own parameter); a method named `name` on a type breaks `expect a == b` on it.
Both directories are complete; their lanes reported these gaps.  Read `types/key.charmi`, `types/text.charmi`,
`types/read.charmi`, `cir/inst.charmi`, `cir/verify.charmi`, `cir/check.charmi` (doc comments first).
1. C-variadic functions.  `FnKey` has no variadic flag, so an `extern "c"` function with `...` cannot be typed
   and a CIR call takes exactly one operand per parameter.  Add the flag to the function type key (canonical
   form, stable hash, pool test), its text spelling (as the language writes a variadic `extern` declaration:
   check chapter 7.2 of the specification and std's declarations for the exact form), display, mangling if
   function types appear in symbols, and the CIR rule: a call of a variadic function takes the fixed operands
   and then any number of further operands, each already promoted as C requires (a narrower one is a verifier
   violation); a fixture with a `printf`-like call.
2. `Reader.read_type` / `read_value` leave the cursor after trailing spaces and line breaks, and `cir/parse`
   backs up over them.  Decide the cleaner rule (the reader stops at the last byte of what it read), apply it
   in `types/read`, remove the back-up from `cir/parse`.
3. `BitCast` sizes are not checked by the CIR verifier because it has no target.  Give `verify` an optional
   `&Layouts` (present in code-generation mode); with it, check `BitCast` sizes and any other rule that needs a
   size or alignment (list them in the doc comment); a broken-function fixture for each.
4. Verifier violations are a rule and a place.  Add a rendering of a violation as one line of text through
   `types.display` (types and values spelled as diagnostics spell them) for use in `Bug` reasons and test
   failures; `cir` still does not import `diag`.
5. `cir`'s reader ends the process through `base.stop.fatal_bug` for a foreign id; `fatal_bug` is reserved for
   base's table invariants.  Make those `ctx.bug(what)` stops instead, or say why that cannot be.
Verify: `./x next test types cir`, `./x next lint`, `./x preflight`, `python3 tools/doc_drift.py`.
Report (15 lines).
