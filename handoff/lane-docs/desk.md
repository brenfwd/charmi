# Lane: the behaviour desk (the contract between the compiler and the standard library)

You are on the SPECIFICATION side of a clean-room rewrite of the Charmi compiler.  The implementers of the new
compiler may never read the old implementation (`charmc/src`), so everything they need to know that only the old
implementation defines has to be written down as specification.  You may read everything in the repository,
including `charmc/src` and `docs/internals`.  You write PROSE AND TABLES ONLY: rules, layouts, sequences of calls,
names, numbers.  Never copy, paraphrase line by line, or describe the structure of old compiler code; describe
what a program or the standard library can observe or must be able to rely on.

Worktree: ~/source/rw-desk (branch rw-desk).  Read first: `charmc2/PLAN.md` (the new design, so you
know what the implementers will need), `charmc2/inventory/std-contract.md` (what std requires of the compiler; its
UNKNOWN list), `/tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/spec-desk.md`
(what another lane settled by observation and its two open decisions).  Repository rules: `CLAUDE.md`; lookups
through `./x` with explicit paths; never push; commits end with
`Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

Deliver a new chapter of the specification, `docs/spec/10-compiler-and-standard-library.md` (add it to
`docs/spec/index.md` and to docs/README.md's map): the complete contract between the compiler and `std/`, such
that someone who has only the specification and `std/` can write a compiler that runs every program:
1. **Intrinsics**: for each of the 97 `@intrinsic` names std declares (inventory section 1): its signature, its
   exact semantics (including what happens at the edges: zero, overflow, alignment, ordering arguments of
   atomics, what is undefined), and whether it may be evaluated at compile time.  Group by namespace.
2. **Builtins and attributes** whose meaning the specification leaves open (the inventory and the desk report
   name them: `@field`, `@payload_of`, `@comptime_alloc`, `@comptime_slice`, `@stack_hint`, `@link`,
   `@thread_spawn` and its kinds, `@repr(c, packed)`, and any other you find used in std without a definition).
3. **Compiler-known library items**: every std declaration the compiler calls or gives meaning to: the program
   entry and start-up sequence (what the compiler-generated entry calls, in what order, with what arguments; how
   `main`'s result becomes an exit status and a message), the test, bench and fuzz runner entry points and the
   shape of the test table the compiler builds, the trap and fatal paths (the routine an arithmetic trap calls,
   the message format, the exit status), leak checking hooks, the allocator protocol the language relies on,
   iteration (`for`) and formatting protocols, release methods, `select` (the exact sequence of std calls a
   `select` statement becomes, with a worked example), thread and fiber spawning (the kinds, what the compiler
   checks, what it passes), the fiber context: its layout and what the context switch must save and restore on
   each architecture, thread-local storage slots the compiler uses, the comptime-native functions (which std
   functions may be executed natively at compile time and why that is unobservable).
4. **Layout and ABI facts std depends on** that are not in chapter 3 or 8: the layout of slices, options,
   error unions, closures, `dyn` views and virtual tables (slot order), enums' tag sizes, strings; the calling
   convention between Charmi functions only where std's `extern` or assembly-level code can observe it.
5. For each item say how you know: observable (a probe: keep probes under
   .../scratchpad/pub/rewrite/probes-desk/), stated in std's own doc comments, or defined only by the old
   implementation.  For the last kind, also judge it: is this a contract worth keeping, or an accident of the
   old implementation that the new design should be free to change?  List those judgements at the end of your
   report for the design owner; in the chapter, write only what you recommend keeping, and mark each such
   sentence so it can be found (`(implementation-defined until now)`).
Also fix, in `std/` doc comments only (no code changes), places where an intrinsic or a compiler-known function
is declared without saying what it does; the chapter may then point at them.
Keep the specification's voice (present tense, rules not tutorials).  Verify: `python3 tools/doc_drift.py`
prints nothing; `./x q -t 1500 test tests.unit.test_doc_links tests.unit.test_docs_drift
tests.unit.test_doc_programs` passes; `./x preflight` passes (std doc comment edits must not change behaviour:
`./x q check` is enough for them).
Final answer (25 lines): counts per section, how many items were observable, documented in std, or
implementation-defined; the judgements that need the design owner (one line each); the chapter's path.
