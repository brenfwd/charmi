# The new charmc: plan

This directory holds a complete re-implementation of the Charmi compiler and its tools, written from the language
specification.  The implementation in `charmc/` is frozen: it builds this one until this one builds itself, and is
then deleted; this directory then takes its name.

Every directory below `compiler/src/` starts as a `TODO.md`: the contract for that directory (what it owns, its
public surface, its invariants, how it is tested).  Implementing a directory means making the contract true and
deleting its `TODO.md`.  The `TODO.md` files that remain are the work that remains:

```
find charmi -name TODO.md | sort
```

## 1. Rules

### Clean room

The new code is written from these sources and no others:

- `docs/spec/` (the language), `docs/` user documentation (the tools' behaviour), `charmc/explain/` and the table of
  diagnostic codes (what users see);
- `std/`, `pkg/` and `examples/`, read as programs the compiler must compile;
- `tests/` (the expectations) and the behaviour of the installed compiler observed from outside: its output,
  its exit status, the files it writes;
- this plan, the `TODO.md` contracts, and the code already written under `compiler/`.

Nobody who writes code here reads the implementation under `charmc/src/` or `docs/internals/`.  A question the
sources above do not answer goes to the design owner (section 2), who answers it in the contract or in the
specification.  Chapter 8 of the specification describes the previous compiler's structure where it names
directories, representations and caches; this plan replaces those parts, and the chapter is rewritten when the new
compiler lands.  Its statements about observable behaviour (layout, ABI, targets, determinism, what a cache may and
may not change) stay in force.

### One design

- The design is decided centrally.  A contract says what a directory provides; an implementer decides how, inside
  that directory, and never changes another directory's contract or invents a cross-directory interface.
- A contract that turns out wrong, incomplete or ambiguous is a question, not a judgement call.  Stop, ask, and
  work on another part of the directory until the contract is amended.
- A directory imports only the directories its contract names under "Depends on".  Those are in lower layers,
  or in its own layer where the contract says so; there are no cycles between directories.  The allowed edges are
  one table, `compiler/tests/layers.tsv`, and `compiler/tests/layers` fails on an import outside it.  Changing the
  table is a design decision.  Inside `sema/`, directories that need each other in both directions meet through
  queries: a query's key and result types are declared in `sema/query`, its implementation is registered by its
  owner, and a caller imports only the declaration.
- No adapter to, import from, or data format shared with `charmc/`.

### Code

- Idiomatic Charmi: payload enums with exhaustive `match` (no catch-all arm over a closed set); typed 32-bit ids
  and `?Id` (no sentinel values); methods on the type that owns the data; iterators; error sets that name what can
  fail; linear values for things that must be finished (arenas, buffers, job results); capabilities passed in (only
  `source/` and `driver/` touch the file system, only `driver/` the network, the clock and processes).
- Data-oriented where it is hot: flat arrays of small records addressed by index, struct-of-arrays for tokens,
  syntax, CIR and LIR; one arena per job, freed at once.
- No text as identity: names are interned symbols, kinds are enums, keys are structured.
- No global mutable state.  Shared state is the intern pool and the query table, both append-only.
- Deterministic: nothing observable (diagnostics and their order, emitted bytes, cache keys, dumps) depends on a
  pool id, an address, a hash-map iteration order, the thread count or the time.  Order by stable keys: a
  declaration's path, a node's position inside its declaration.
- Functions stay under about 60 lines and one level of abstraction; every `pub` item has a `///` line; a comment
  says what the code does or why, never how it came to be.
- Every stage has a text form that round-trips (`syntax` dump, CIR text, LIR text), so that a stage is tested
  alone from files and a failure is reported as a small input.
- Tests are part of the directory: `test` blocks for units, fixture files beside the code for stage tests.  A
  directory is done when its acceptance list passes, not when its code compiles.
- Until the compiler is complete, a construct that is not implemented yet is reported, never mis-compiled:
  `ctx.unimplemented(what)` stops the compile, and the driver prints `charmc: not implemented: WHAT` and exits
  with status 70.  The corpus runner counts such a case as not yet supported and any other wrong result as a
  failure.  No call of it may remain at milestone 8 (a test counts them).

## 2. Process

- **A directory is one unit of work.**  Its `TODO.md` names what it depends on; work starts when those are done or
  their public surface is frozen (marked `Surface: frozen` at the top of their `TODO.md`).
- **Questions.**  An implementer who meets a design question writes it to the design owner with the directory, the
  sentence of the contract or specification in doubt, and the options seen.  The answer is written into the
  `TODO.md` (or into `docs/spec/` when it is a fact about the language) before work continues on that point, so
  the next reader finds it there.
- **Done.**  The acceptance list in the `TODO.md` passes; `./x preflight` passes; the directory's `TODO.md` is
  deleted in the same commit as the last piece of work; anything learned that a later directory needs is already
  in that directory's `TODO.md`.
- **Commits** end with the project's attribution line and never touch `charmc/`.

## 3. Architecture

```
            per file, in parallel                         queries (memoized, cycle-checked, fingerprinted)
 load ──► lex + parse ──► index ───────────────────────► declaration · signature · constant · layout · members
 source/   syntax/         index/                         satisfies · error set · instance · macro expansion
                                                             ▲ asks                       ▲ values
            per function body, in parallel                   │                            │
 bind body ──► typed tree ──► CIR function ──► analyze ──► emit            interp/ (runs CIR at compile time)
 sema/body     sema/tt        cir/             analysis/     backend/
                                                  │ summaries      │ objects
                                                  ▼                ▼
                                         whole-program checks     link ──► executable
```

- **Load** reads the project: packages, source roots, the module graph.  Nothing after it touches the file system.
- **Lex and parse** each file into flat token and node arrays (5 bytes a token; 13 bytes a node plus its run of
  children, about 19 on average).  The parser recovers at item and statement boundaries and always produces a tree,
  which it returns allocated to outlive the job; its problems go into the job's diagnostic buffer.  Comments and spacing are the source bytes between
  tokens; the formatter reads tokens, tree and bytes.
- **Index** records, per file, what is syntactically evident: lexical scopes, the declarations a module contains,
  its imports.  It runs no code and resolves nothing across modules.
- **Queries** answer every fact about a declaration on demand: what a name in a module refers to, a signature, a
  constant's value, a type's layout and members, whether a type satisfies an interface, an inferred error set, a
  generic instance, the expansion of a macro call.  A query is a pure function of other queries; results are
  cached, a cycle is a diagnostic, and each result carries a fingerprint for incremental builds.  Queries are per
  declaration, never per expression.
- **A body job** takes one function body through the rest of the pipeline on one worker: bind its local names,
  check it into a transient typed tree, lower that to a CIR function, run the analyses, hand the CIR to the back
  end, free the arena.  A generic instance is a body job keyed by (template, interned arguments); instances whose
  CIR is identical are merged before analysis.
- **CIR** is the one mid-level IR: a control-flow graph per function with explicit slots, moves, copies, borrows and
  projections.  Linearity, borrow and range analysis run on it; the interpreter runs it at compile time; both back
  ends read it.  It is the widest interface in the compiler and has a text form.
- **Analyses** share one control-flow analysis per function (order, liveness, loops) and are dataflow problems over
  it.  What crosses function boundaries is a per-function summary, computed bottom-up over the call graph; the
  whole-program checks (recursion, stack bounds, reachability on a target) read only summaries.
- **Two back ends** behind one interface:
  - *native* (debug builds, the default for `check`-`run`-`test` loops): CIR to LIR, a machine-independent
    low-level IR close to assembly (virtual registers, explicit memory operations, explicit calls); then per target
    legalization, a fast register allocator, an encoder, and an object writer.  x86-64 and arm64 first; a new target
    is an encoder, a calling convention and a relocation table.
  - *LLVM* (release builds, WebAssembly, vector code at full quality): CIR to LLVM bitcode written directly, then
    LLVM's optimizer and code generator per shard, ThinLTO across shards.
  Both produce relocatable objects linked by lld in process.  The corpus runs through both and must agree.
- **Tools** (formatter, lints, language server, `charmi code`, MCP, documentation) are clients of `api/`, a narrow
  query interface, or of `syntax/` alone.  Every job can be cancelled, and every stage yields a usable result for
  a program with errors.
- **Identity.**  A declaration is identified by its path (package, module, nested names); a syntax node inside a
  declaration by its position within it; a generic instance by its template and interned arguments.  These, not
  pool ids, are what fingerprints, cache keys, symbol names and orderings are made of, so an edit above a function
  does not disturb it and two runs with different thread counts produce the same bytes.

Budgets for the compiler checking itself on 16 cores, to be measured at every milestone: cold check 6 s, check
after editing one body 1 s, peak memory 1 GB; a debug build of a 20,000-line program in under 1 s.  Section 6 has
the budgets of the development loop.

## 4. Directory map

A directory may import from directories in lower layers and from `std`.  `M` is the milestone (section 5).

| Layer | Directory | Owns | M |
|---|---|---|---|
| 0 | `base/` | typed ids, flat arrays, bit sets, stable hashing, interned symbols, small utilities std lacks | 0 |
| 1 | `source/` | files, bytes, line tables, positions and spans, the overlay for unsaved editor text | 0 |
| 1 | `diag/` | diagnostics as values, the code table, per-job buffers, ordering, renderers (human, short, JSON) | 0 |
| 1 | `jobs/` | the worker pool: running slots, job classes, scopes, futures, cancellation | 1 |
| 1 | `targets/` | target triples, CPU features, data layout facts, object format and C ABI selection | 0 |
| 2 | `syntax/` | tokens, lexer, tree, parser, tree text form, token-level queries | 0 |
| 2 | `project/` | `charmi.toml`, packages, source roots, features and options, the lock file (data only) | 1 |
| 3 | `index/` | per-file declaration index, lexical scopes, imports, the module graph | 1 |
| 4 | `types/` | the intern pool (types and comptime values), type kinds, layout, niches | 1 |
| 4 | `cir/` | CIR: definition, builder, reader, verifier, text form | 1 |
| 5 | `sema/` | the query engine and everything that gives a program meaning (subdirectories below) | 1-4 |
| 5 | `interp/` | the CIR interpreter for compile-time evaluation | 3 |
| 6 | `analysis/` | flow analysis, linearity, borrows, ranges and proofs, call graph, summaries | 2 |
| 7 | `backend/` | ABI, LIR, the native targets, LLVM, objects, debug info, linking (subdirectories below) | 1-5 |
| 8 | `driver/` | the compile session, the incremental cache, build plans, packages, test running | 1-6 |
| 9 | `api/` | the query interface for tools | 6 |
| 10 | `fmt/`, `lint/`, `code/`, `lsp/`, `doc/`, `bindgen/`, `audit/`, `dist/`, `dev/` | the tools | 0-7 |
| 11 | `cli/` | the command table, argument parsing, `main` | 1 |

`sema/` subdirectories: `query/` (the engine), `decl/` (items, visibility, attributes), `resolve/` (module-level and
member lookup), `tyexpr/` (type expressions), `body/` (expressions, statements, calls, methods, operators,
coercions), `pattern/` (patterns and exhaustiveness), `errset/` (error sets, `?`, `??`, `defer`), `closure/`,
`generic/` (instances, constraints), `iface/` (interfaces, `dyn`), `consteval/` (compile-time regions, reflection,
type functions; not `comptime`, a keyword), `wire/` (the queries that need the checker and lowering together), `macro/` (expansion, hygiene, quoting), `builtin/` (built-in methods and intrinsics as tables),
`tt/` (the typed tree), `lower/` (typed tree to CIR), `entry/` (program roots: `main`, tests, benches, exports).

`backend/` subdirectories: `abi/` (calling conventions and aggregate passing per target), `lir/` (the low-level IR,
its builder from CIR, verifier, text form), `native/` (liveness, register allocation, frames, shared by targets),
`x86_64/`, `arm64/` (legalization and encoding), `obj/` (ELF and Mach-O writers), `dwarf/` (line tables, frame
information, variables), `llvm/` (bitcode writer, CIR to LLVM IR, running LLVM), `link/` (lld, the start-up entry).

`driver/` subdirectories: `session/` (wiring the stages), `cache/` (the store,
fingerprints, the remote cache), `build/` (profiles, targets, steps, C dependencies), `pkg/` (fetching, version
selection, lock), `test/` (test, bench and fuzz running, doc tests).

## 5. Milestones

Each milestone ends with a list of tests that pass through the new compiler alone.  Work inside a milestone runs in
parallel wherever the contracts allow; the text forms of the syntax tree, CIR and LIR let a later stage be built and
tested from fixture files before the earlier stage exists.

| M | Result | Acceptance |
|---|---|---|
| 0 | Foundations: `base`, `source`, `diag`, `targets`, `syntax`, and `fmt` as the parser's first client | every `.charmi` file in the repository parses with no diagnostic and round-trips; the formatter corpus (`tests/fmt`) passes; the syntax-error reject cases report the expected code and line |
| 1 | A program without std runs: index, queries, core types, bodies without generics, CIR, LIR, x86-64, ELF, link | the run and reject cases that import nothing pass under the native back end |
| 2 | The safety analyses: linearity, borrows, ranges and proofs, recursion and stack bounds | every reject case of those families that needs no std; CIR fixture suites written from chapters 4 and 5 |
| 3 | Compile time: the interpreter, generics, interfaces, macros, reflection; std compiles | the whole corpus under the native back end; std's own tests |
| 4 | LLVM: bitcode, release builds, WebAssembly, vectors; the two back ends agree | the corpus under both back ends and every profile; the cross targets |
| 5 | arm64 and Mach-O for the native back end; debug information for both targets | the corpus on arm64; debugger smoke tests |
| 6 | The driver in full: incremental cache, packages, steps, test, bench and fuzz; the tool interface | the command-line suites; an edit-and-recheck suite with time budgets |
| 7 | Tools: lints and fixes, `charmi code`, MCP, the language server, the daemon, doc, bindgen, audit | the tool suites |
| 8 | Self-hosting: the new compiler builds itself to a fixed point with both back ends, meets the budgets, becomes the seed; `charmc/` is deleted; chapter 8 and `docs/internals/` are rewritten | the full CI on the new compiler alone |

## 6. Development speed is a requirement

The compiler is developed with itself, so its own edit-build-test loop is the first user of everything above, and
it has budgets like any other feature.  On 16 cores, for the compiler's own sources:

| Step | Budget |
|---|---|
| re-check after editing one function body | 1 s |
| rebuild the compiler (native back end) after that edit, linked and runnable | 3 s |
| run the unit and fixture tests the edit can affect | 5 s |
| the corpus, all of it, warm | 60 s |
| the quick CI tier for a typical change | 3 min |
| the full CI | 15 min |

What makes these reachable is designed in, not added later:

- **Incremental by construction.**  Function-level fingerprints and summaries mean an edit re-checks one body,
  re-analyzes it and the callers whose summaries changed, re-emits its code, and relinks.  The native back end
  emits a function in microseconds and writes objects itself.
- **Tests know what they depend on.**  A `test` block's result is a function of the code it can reach and the
  files it reads.  The compiler knows both (the call graph and the input log), so `charmi test` keeps results by
  that fingerprint and re-runs only tests whose reachable code changed (`driver/test`).  This is a feature of the
  language's tooling for every project; the compiler's own suite is its largest user.
- **Stage tests run in process.**  Fixtures (syntax dumps, CIR text, LIR text) are read and checked by `test`
  blocks: thousands per second, no process per case.
- **The corpus runs in one session per worker.**  `charmc corpus` (`driver/test`) reads the expectation headers
  itself and checks every case in a long-lived session, so the standard library is parsed, checked and compiled
  once, not once per case.  A case's result is cached by the fingerprint of what it reached.
- **One job budget.**  Everything the CI runs asks the same pool for its slots (`jobs`), with a separate
  limit for memory-heavy work; no stage brings its own pool.
- **No stage waits for another that it does not need.**  The CI's stages are jobs with declared inputs; a change
  that cannot affect a stage (decided from fingerprints, not from file paths) skips it.

Each milestone records the measured numbers against this table; a regression beyond a budget is a failure of
the milestone's acceptance.

## 7. Oracles

1. The corpus: `tests/run`, `tests/reject`, `tests/test`, `tests/fmt` and the command-line suites, run against the
   new binary.
2. Agreement of the two back ends on every program's output and exit status.
3. The installed compiler as a black box, for behaviour the specification leaves open: the answer is recorded in
   the specification, then implemented.
4. Fixture suites per stage in each directory, written from the specification before the stage is implemented.
5. The compiler compiling itself: stage 2 equals stage 3, with either back end building the other.
6. Fuzzing: the parser, the CIR verifier and the LIR verifier never fail on arbitrary input; the interpreter and
   the native back end agree on generated CIR.
