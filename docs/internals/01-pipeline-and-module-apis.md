## Pipeline and module APIs

```
source text
  project.search_path_for_file(path, cli_paths, stdlib, diags) -> project.SearchPath
      # the charmi.toml above the entry file (read_manifest), its source roots,
      # [source] path, -I roots, the standard library (phase 2.1, D-100/D-101)
  lexer.lex(src: SourceFile, diags) -> list[Token]
  parser.parse(src: SourceFile, diags) -> ast.Module          # calls lex()
  parser.parse_fragment(src, tokens, kind, diags) -> ast.Node | None
      # exactly one `AstKind` `kind` ("Expr", "Stmt", "Block", "Item",
      # "Type", "Pattern") from a token list ending in `eof`, every token
      # consumed (phase 4e, D-175: `Tokens.parse(K)` through
      # macros.parse_tokens, which flattens a `Tokens` value into virtual
      # slots and maps the first diagnostic back to a `ParseError`); phase
      # 4f's splice positions add "Stmts" (block contents: an ast.Block
      # without braces) and "Items" (an ast.Module), D-182
  resolve.resolve(module: ast.Module, diags, stdlib=None, search=None,
                  entry_main=True, overlay=None, extra=None, implicit=None) -> resolve.ModuleScope
      # the entry module's scope; loads (reads + parses) every imported module,
      # scope.graph.modules lists them all, entry first (phase 2d); search
      # defaults to search_path_for_file(module.path, [], stdlib)
      # phase 5a (D-215, D-216): extra -- files loaded as modules too
      # (`charmc test` of a package or of std; N0205 at the first line of a
      # shadowed one); implicit -- module paths loaded when they exist
      # (std.testing for the test runner)
  sema.check(module: ast.Module, scope, diags, embeds=None, tests=None, leak_check=False,
             target=None) -> hir.HProgram   # every module of scope.graph; uses patterns.py
      # phase 5.3 (D-324): target -- the build's targets.TargetInfo (None:
      # targets.default_target(), the host triple and generic CPU, as the
      # language server uses), read by std.target, @target_features, cpu_has
      # phase 5a (D-210..D-215): tests -- a sema.TestMode (the test-root
      # modules, whether to generate the runner) or None (`build` / `run`:
      # no test body is even name-resolved); the checked tests are
      # HProgram.tests, the runner charmi:test_main HProgram.test_main
      # resolves every inferred error set `f.Error` (phase 3c, D-124); evaluates
      # comptime code with comptime.Evaluator over its HIR (phase 4a, D-135),
      # after checking its linearity and borrows on CIR lowered for the
      # checkers only (lower.lower_for_checks, linearity/borrow.check_function,
      # D-144)
      # phase 4b (D-145..D-150, D-153): instances of generics, memoized type
      # constructors, members of constructed types checked once used
      # (lazy), and the pre-check functions of `pub` generics
      # (HProgram.prechecks, never codegen'd; checked before the bodies)
      # phase 4c (D-154..D-160): type reflection through reflect.py
      # (pure functions over types.Type, lists cached on the types),
      # `comptime if` (only the taken branch is checked), `comptime for`
      # (unrolled into hir.HUnrolled), `@compile_error` (C0005), `@This()`
      # phase 4d (D-162..D-166): `@embed_file` through embed.py -- embeds:
      # the embed.EmbedSession that reads each file once (default: a new
      # one; the driver and the language server pass theirs)
      # phase 4e (D-170..D-179): `Tokens`, `Ast(K)` and `quote` -- code
      # values evaluated by comptime.py over macros.py's value model
      # phase 4f (D-180..D-189): raw `{ ... }` arguments converted per
      # parameter, macro calls expanded in place (see "Macros" below)
      # phase 4g (D-191..D-199): interfaces -- member tables, satisfaction,
      # constrained generics checked at their definition, default-method
      # instances (see "Sema", Phase 4g)
      # phase 4h (D-200..D-204): `dyn I` views -- conversions, calls and
      # constants through views, upcasts, one function table per (type,
      # interface) in HProgram.vtables (see "Sema", Phase 4h)
  lower.lower_for_checks(fn: hir.HFunction, frozen_result: bool) -> cir.Function
      # comptime code for the two checkers (never codegen'd; phase 4a, D-144)
  lower.lower_program(prog: hir.HProgram, diags) -> cir.Program
      # also cir.Program.prechecks (lower_for_checks each) and the link-name
      # check (I0001, D-147)
  linearity.check_program(prog: cir.Program, diags) -> None
      # prechecks first: L-codes -> L0006, the rest dropped (D-148, D-153);
      # then the functions (instance notes added, D-150)
  borrow.check_program(prog: cir.Program, diags) -> None      # likewise
  ranges.check_program(prog: cir.Program, diags) -> None   # P0101-P0001, P0002; marks proven ops (phase 3a, 3b)
  callgraph.check_program(prog: cir.Program, diags) -> callgraph.CallGraph   # P0201 (phase 3d, D-127)
      # over the functions reachable from callgraph.run_time_roots(prog);
      # marks cir.Function.reachable / cir.VTable.reachable (phase 4i, D-207)
  codegen.generate(prog: cir.Program, opts: codegen.Options) -> str   # LLVM IR text
      # of the reachable functions and tables only (emitted_program, D-207)
      # with opts.debug: DWARF metadata built by debuginfo.DebugInfo (D-098)
  codegen.emit_object(ir_text: str, opts, frames=None) -> bytes
      # frames: dict filled with the frame size LLVM laid out per LLVM name (D-130);
      # codegen.charmi_frames(frames) gives them by CIR symbol (D-132)
  callgraph.check_stack_bounds(graph, frames, entry, limit, limit_how, diags) -> int
      # P0202 for the entry point `main`; returns its stack bound (phase 3d, D-130)
  driver.compile_file(path, opts, diags) -> driver.Result             # orchestrates all
      # then writes opts.emit_deps_path when the compile succeeded (D-166)
      # opts.tests / test_runner / test_scope / test_files: which tests are
      # checked, and `charmc test`'s runner (phase 5a, D-211, D-216)
  testrun.run_tests(args, usage) -> int      # `charmc test` (phase 5a, D-216)
      # select_targets -> compile_file per executable -> run_one per test
      # (fd 3 the verdict pipe, D-215) -> the report; `--target` is the
      # build's triple, `--no-run` stops after the link (phase 6h, D-387)
```

A *program* is the entry file plus every module its imports reach (spec
7.6, decisions D-085, D-100, D-103); from sema on it is one unit (one
`HProgram`, one `cir.Program`, one object file).  Every `Span` points into
the `SourceFile` of its own module, so diagnostics carry the right file
path.  Warnings (N0205, M0005, T0905, N0009, C0006, `diagnostics.WARNING_CODES`, D-106) go through
`Diagnostics.warning`, never count as errors and never stop a stage;
code-less notes (`Diagnostics.note`, an ignored `charmi.toml` key) neither.

Each stage reports errors through the shared `diagnostics.Diagnostics` sink and
keeps going where it can (parser recovers at item/statement boundaries, sema
continues after a bad expression by typing it as an error type that never
cascades). The driver stops after a stage that reported errors, except that the
four CIR checkers (linearity, borrow, ranges, callgraph) always all run once lowering
succeeded. Lowering only runs if sema reported no errors other than the
no-panic obligations P0101-P0001 it finds while folding constants (decisions
D-044, D-114, D-119) and L0006 for a pre-check function (D-148):
`driver.OBLIGATION_CODES`, shared with the language
server), and `hir.HProgram.lowerable` is set: sema clears it when it left
an error to one of those P005s (a linear element moved out of, or
overwritten at, a constant index past an array's end, D-119). No code is
generated for a program with errors.  After codegen the `stack` stage checks
the stack bound of `main` (P0202) from the frame sizes LLVM reported while
emitting the object, at every optimization level; `charmc check` and the
language server stop before codegen, so they never report P0202 (D-130).

`diagnostics.TooManyErrors` (50 errors) aborts the compile; the driver catches it.
Internal failures (Python exceptions inside a stage) are reported as `I0001`
with the traceback in a note, never as a crash. Nesting deeper than the driver's
recursion budget (a `RecursionError`) is `I0102`, an implementation limit
(decisions D-045).  While `compile_file` runs it also raises the cyclic
garbage collector's generation-0 threshold to `driver.GC_THRESHOLD`
(`tune_collector`; the old thresholds are restored afterwards): the
compiler's objects live for the whole run, and Python's default made the
collector cost 15-25% of a large compile (D-253).

