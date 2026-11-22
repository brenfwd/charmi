# Compiler internals: stage contracts (charmi0 and charmc)

> charmi0 (`charmi0/*.py`, `charmi0.X` below) was deleted from HEAD (D-1477); it is at the tag `charmi0-seed-1`.  Sections that
> describe its modules are the contracts charmc ports; the file and function names in them are the Python ones.

This document is the contract between the stages of the bootstrap compiler.
`charmc` (`charmc/src`) ports the same stages and keeps their contracts; where it
differs, its section says so.  `charmi0` was deleted from HEAD (D-1477; the tag
`charmi0-seed-1` keeps it, see "Seed tag" below and docs/bootstrap.md): new stages
and contracts land in `charmc` only.
The language itself is defined by the spec (`docs/spec.md`); deviations and
gap-filling rules live in `docs/decisions.md`. When this file and the code
disagree, fix one of them in the same change.

charmi0 was Python 3.12, standard library + `llvmlite` only, written so that its
structure ports line by line to Charmi (it did); charmc is Charmi on std and
LLVM-C (`std.llvm`). The test drivers (tests/*.py, examples/check.py) are Python,
run with **uv** (`uv run python tests/run_tests.py ...`). No parser generators.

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
      # (`charmc test` of a package or of std; N013 at the first line of a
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
      # (unrolled into hir.HUnrolled), `@compile_error` (C011), `@This()`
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
      # check (I001, D-147)
  linearity.check_program(prog: cir.Program, diags) -> None
      # prechecks first: L-codes -> C003, the rest dropped (D-148, D-153);
      # then the functions (instance notes added, D-150)
  borrow.check_program(prog: cir.Program, diags) -> None      # likewise
  ranges.check_program(prog: cir.Program, diags) -> None   # P001-P005, P008; marks proven ops (phase 3a, 3b)
  callgraph.check_program(prog: cir.Program, diags) -> callgraph.CallGraph   # P006 (phase 3d, D-127)
      # over the functions reachable from callgraph.run_time_roots(prog);
      # marks cir.Function.reachable / cir.VTable.reachable (phase 4i, D-207)
  codegen.generate(prog: cir.Program, opts: codegen.Options) -> str   # LLVM IR text
      # of the reachable functions and tables only (emitted_program, D-207)
      # with opts.debug: DWARF metadata built by debuginfo.DebugInfo (D-098)
  codegen.emit_object(ir_text: str, opts, frames=None) -> bytes
      # frames: dict filled with the frame size LLVM laid out per LLVM name (D-130);
      # codegen.charmi_frames(frames) gives them by CIR symbol (D-132)
  callgraph.check_stack_bounds(graph, frames, entry, limit, limit_how, diags) -> int
      # P007 for the entry point `main`; returns its stack bound (phase 3d, D-130)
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
path.  Warnings (N013, M005, W001, W002, W003, `diagnostics.WARNING_CODES`, D-106) go through
`Diagnostics.warning`, never count as errors and never stop a stage;
code-less notes (`Diagnostics.note`, an ignored `charmi.toml` key) neither.

Each stage reports errors through the shared `diagnostics.Diagnostics` sink and
keeps going where it can (parser recovers at item/statement boundaries, sema
continues after a bad expression by typing it as an error type that never
cascades). The driver stops after a stage that reported errors, except that the
four CIR checkers (linearity, borrow, ranges, callgraph) always all run once lowering
succeeded. Lowering only runs if sema reported no errors other than the
no-panic obligations P001-P005 it finds while folding constants (decisions
D-044, D-114, D-119) and C003 for a pre-check function (D-148):
`driver.OBLIGATION_CODES`, shared with the language
server), and `hir.HProgram.lowerable` is set: sema clears it when it left
an error to one of those P005s (a linear element moved out of, or
overwritten at, a constant index past an array's end, D-119). No code is
generated for a program with errors.  After codegen the `stack` stage checks
the stack bound of `main` (P007) from the frame sizes LLVM reported while
emitting the object, at every optimization level; `charmc check` and the
language server stop before codegen, so they never report P007 (D-130).

`diagnostics.TooManyErrors` (50 errors) aborts the compile; the driver catches it.
Internal failures (Python exceptions inside a stage) are reported as `I001`
with the traceback in a note, never as a crash. Nesting deeper than the driver's
recursion budget (a `RecursionError`) is `D003`, an implementation limit
(decisions D-045).  While `compile_file` runs it also raises the cyclic
garbage collector's generation-0 threshold to `driver.GC_THRESHOLD`
(`tune_collector`; the old thresholds are restored afterwards): the
compiler's objects live for the whole run, and Python's default made the
collector cost 15-25% of a large compile (D-253).

## Error codes and where they are reported

The registry is `ERROR_CODES` in charmc/src/codes.charmi (hand-edited, the
source of truth, D-1600; tests/unit/test_codes.py checks its shape). Only codes
listed there may be emitted. The **line** of the primary span is part of the test contract
(`// expect-error: CODE at line N`), so every stage must use these spans:

| Code | Emitted by | Primary span |
| --- | --- | --- |
| S0xx | lexer/parser | the offending token (an open range `a.. { ... }` in a head: the `..`, D-083) |
| I001 (formatter) | `fmt.format_source` (phase 5.2) | a formatter bug, nothing written: a cursor mismatch (the token the printer met, `FmtError.offset`), a token or comment not emitted exactly once, or output that does not parse, is not `equiv.equivalent` or holds other comments (the message names the first differing node; start of the file) (D-296, D-297) |
| S009 (charmc only) | charmc's parser (`enter`, MAX_NESTING = 256) | the token that would open level 257 (a block, expression, type or pattern), label "level 257 starts here"; charmi0 has no limit (D-1375) |
| I002 (charmc only) | charmc's `driver.not_ported` (phase 8b, D-481) | no span: "not ported yet: QUALNAME", the charmi0 function (a row of tests/charmc/port_map.txt) charmc stops at; exit status 2 like I001; never in charmi0's `ERROR_CODES` (8d's registry diff exempts it), never a pass of the harness; 8y deletes it once everything is ported |
| N009, D001 (imports), S0xx and N002 of imported files | resolve | the `import` item (a syntax error in an imported file: its token, in that file) (D-084, D-103) |
| N007 / N001 / T015 (single-item imports) | resolve | the item's segment of the import (`Request` in `import a.b.Request`); T015 (`pub import` of an item or `.*`): the import (D-103) |
| N010 | resolve | the `package a.b` line (D-102) |
| N011 | resolve | the later of two clashing imports, or the import clashing with a declaration, with a label at the other binding (D-105) |
| N012 | sema | each use of a name two on-demand imports supply, with labels at both candidates (D-105) |
| N013 (warning) | resolve | the import that resolved the shadowed module (the `.*` import for a package import), once per module path (D-106) |
| N016 | resolve (`case_clash`) | the import that resolved a module file whose directory also has a module file or package directory differing only in case, once per name (D-514) |
| D004 | project (driver) / resolve | the line of the offending `charmi.toml` key, or the line a TOML syntax error names (D-101) |
| D005 | driver (after resolve) | no span: `std.sys` is in the module graph and the target OS (`--target`, else the host) is not Linux (phase 5b, D-222) |
| D008 | `deps` / `project` | the dependency's key line in the `charmi.toml` that wrote it (no name or version, a mismatched name, two sources, a cycle, a root outside the package, a name equal to a module of another root, overlapping roots), notes naming the chains (phase 7a, D-424, D-427) |
| D009 | `deps` | the dependency's key line: no lock, a stale lock entry, not in the package cache, a hash mismatch, a git failure, a symbolic link or submodule in the tree; a malformed `charmi.lock` (its line) (phase 7a, D-425, D-426) |
| D010 | `audit` (`charmc audit --deny-unsafe`) | the `unsafe` keyword of a site outside `[audit] allow_unsafe` (a macro-made one at the macro call), listed in the report's `violations`, not as a diagnostic on stderr (phase 7b, D-433, D-436) |
| D011 | `audit` (`charmc audit --require-safety`, default for `std`) | the `unsafe` keyword of a site with no `// SAFETY:` comment on its line, the three before it or in the comment block above (a macro-made one: at the `unsafe` in the macro's `quote`, which the report names by the call), listed in `violations` (phase 7b, D-433, D-436) |
| D021 | `audit` (`charmc audit --deny-audited`, `audit.charmi`) | the `@audited` attribute of a function outside `[audit] allow_unsafe` (default `["std"]`), listed in `violations` (phase 11y unit 5, D-2190) |
| D007 | `charmc bindgen` | the location clang gives for each error of the C header (one per error; nothing is written) (phase 6b, D-340) |
| N007 | sema | the private item's name as written (`hidden` in `util.hidden()`, `m` in `x.m()`; the variant of a `.Variant` shorthand of a non-exported enum of another module, D-089), once per span (D-086) |
| N001 / N005 / N006 / N007 / N012 / N014 / T016 (untaken branches; phase 4i) | sema (`UntakenResolver`, `Checker.resolve_untaken`, reported by `emit_untaken_errors` when sema ends) | the name as written in an untaken `comptime if` branch (or a `comptime for` body with no iteration), once per (code, place) of the program (`diag_place`: the span and, in expanded code, the token's origin), without instance or iteration notes; never where a checked branch reported any error at the same place; no N001 after a statement that may be a macro call, or in a block whose macro call failed to expand (D-208, D-209) |
| N008 | sema | the private field's name (`p.y`, a pattern's `y`); for a struct literal (also of a field-less struct of another module, D-089) the literal's type expression (D-086) |
| T026, N002 (externs) | sema | the later extern's name, with a label at the first declaration of that C name (T026) or at the program's `main` (N002) (`Checker.check_extern_names`, D-089) |
| T027 | sema | the capture's name in the capture list (not a local variable), or the use of an enclosing local the closure did not capture, with a label at its declaration (D-091) |
| L009 (non-linear use) | sema | the closure value coerced to a `fn` type (also an argument for a `fn` parameter) or passed to `map` / `map_err`, with a label at the linear capture (D-092) |
| L011 / T006 (`map` through a reference) | sema | the argument of `map` / `map_err` (`&c`, `&cn`) whose call cannot be made through that reference (D-095) |
| T006 (reborrowed argument) | sema | a `&mut` place passed for a `&mut` parameter but reached through a shared reference (`bump(*pp)`, D-096) |
| N014 | sema | the module name used as a value or type (D-085; N010 before phase 2.1, D-102) |
| N015 | resolve (`resolve.check_item_name`: module items, import aliases) / sema (associated items, enum variants, local constants) | the name `_` of the declaration (D-134) |
| N0xx, T0xx, U001 | sema | the offending expression/name (T021: the type annotation, parameter/result type, struct name or literal where a too-large type is first used, D-066) |
| T022 | sema | the `match` keyword (the message names a missing pattern, D-068; when only `_` is missing, as for strings, `matching.t022_open_set`: "`match` on `T` is not exhaustive: add `_ => ..`", D-1680) |
| T016 (string pattern) | sema (`pattern.str_pattern_mismatch`) | the string literal pattern whose scrutinee is no `[]u8`, `[]mut u8`, `[N]u8` or `&[N]u8`; the help names `s.bytes()` for `Str`, `s.as_bytes()` for `String` (D-1680) |
| T023 | sema | the unreachable alternative's pattern; an arm with no reachable alternative: the arm's whole pattern, once (D-074) |
| T016 (refutable `let`) | sema | the `let` pattern |
| P001–P004 (phase 3a) | ranges (sema for a constant zero divisor, constant `MIN / -1`, a constant shift amount out of range, D-114) | the operator token (binary, also `+=` / `-=` / `*=`) / the whole `-x` (negation), with a note giving the intervals (D-113) |
| P005 (phase 3b) | ranges (sema for a constant index or constant slice bounds past an array's end, D-119) | the index expression (`cir.BoundsSite` of the `IndexRef`); for slicing the whole `xs[a..b]` (the `MakeSlice`'s site), saying which half failed |
| P008 (phase 3b) | ranges | the expression coerced into a `Range` type (the `Cast`'s `BoundsSite`), with the interval found (D-120) |
| L007, L011 | sema | the pattern / the moving expression |
| L010 | sema | each outermost linear-typed expression in a `defer` block body, or in a `defer <call>` inside one (`check_deferred_call`, D-1620) (a linear local's name, a call making a linear value, ...), once per span, with a secondary label at the `defer` keyword (D-081); not a place behind a reference (`r.id`); a constant-folded `ts.len` at the `ts.len` (D-082) |
| T024 | sema | the `return` keyword / `?` / `try` / `break` / `continue` that would leave a `defer` body (D-081) or the call of a `defer <call>` (`errdefer_exit_error`, label at the `defer`, D-1620), or a `comptime` block / a constant's initializer (`BodyChecker.comptime_exit_error`, phase 4a, D-137) |
| C001 (phase 4a) | sema (comptime.py `Evaluator.ev_call` / `linear_value`; `Checker.finish_comptime` for a linear result) | the extern call, or the expression creating a linear value (a literal, a call returning one), when it executes; a top-level evaluation of a linear type: its site.  Secondary labels: each comptime call site, innermost first (at most 10, then a note "... N more frames"), and the top-level evaluation site (D-136, D-139) |
| C002 (phase 4a; type size 4b, D-153) | sema (comptime.py `Evaluator.tick` / `charge` / `reserve` / `hold` / `call_function` / `eval` / `ev_type_op`; `Checker.instantiate`, `bounded_type`, `type_too_large`) | the loop keyword or call that exceeded the eval quota, the read or `[x] ** n` whose copying work exceeded it, the call nesting deeper than 1,000 frames, the expression nesting deeper than `MAX_EVAL_DEPTH` levels, the expression exceeding the memory bound (also a literal bigger than it, or a temporary held while its siblings are evaluated), with the frame labels; the call that would make the 129th nested instantiation, with notes naming the chain (D-141, D-142, D-144); the type expression, comptime type argument or type built at compile time with more than `types.MAX_TYPE_PARTS` parts (D-153) |
| C008 (phase 4a) | sema (`BodyChecker.report_runtime_value`, `runtime_type`, `runtime_value_hir`, `const_to_expr`, `check_comptime_builtin`, `topic_ref`, the parameters in `declare_fn_in_module`; comptime.py for a pointer `@bit_cast`) | the run-time local / parameter / capture / `_` read in comptime code (labels at its declaration and at the comptime parameter; a comptime argument that comptime code computes: "not known when this call is checked"), an earlier run-time parameter in a signature's type, the comptime-only type in a run-time position (also an inferred `let` / `var` type), the run-time call / `comptime` block / constant use whose value holds a comptime-only type, the allocator builtin in run-time code, the `@bit_cast` (D-139, D-144) |
| C003 (phase 4b) | sema (`Checker.precheck_body`: L007 / L009 / L010 / L011 found in a pre-check function) and linearity / borrow (`check_program` on `cir.Program.prechecks`, before the functions), both through `diagnostics.precheck_errors` | the span of the L-code it replaces, with that error's labels plus "pre-checked with `T` linear" at the fn name, a note naming the rule, a help naming `comptime assert_free(T)`; every other diagnostic the pre-check reports (`Diagnostic.precheck`) is dropped, those of real work it causes stay (D-148, D-153) -- except in a full definition check of a constrained generic, which keeps them as real errors and drops only its artefacts (`Diagnostic.artefact`, D-199) |
| C005 (phase 4g) | sema (`Checker.require_satisfies` from `check_template_call` and `BodyChecker.check_iface_call`; `Checker.add_member` / `check_own_member` while an interface is built) | the comptime type argument (`File` in `greet(File, &mut f)`, also a constrained type constructor's, and the inner call of an instance, with its instance note), the `I.m(x)` receiver; one note per member missing or different, in member-table order, labels "required here" at the interface member and "declared here" at the type's member (or its declaration).  At the interface: the later conflicting member (its name, or the embedding entry that brings it) with a label "first declared here" at the earlier one; the method without a receiver, the `comptime` parameter, the constant without a type (D-192, D-193, D-195).  A `&Self` method satisfies a `&mut Self` member (`member_mismatch`, D-257) |
| C005 (`dyn` conversions, phase 4h) | sema (`BodyChecker.make_view` through `Checker.require_satisfies`; `check_upcast`) | the whole `dyn I(&x)` conversion, with one note per member missing or different as for a constraint; an upcast to an interface the view's does not embed: the whole `dyn J(v)`, note "`I` does not embed `J`" (D-201) |
| C007 (phase 4h) | sema (`BodyChecker.report_c007`, from `check_view_call` and `check_view_const`; reasons from `Checker.view_layout`) | the method or constant name used through a view (`take` in `v.take()`): a `self: Self` method through any view, a `&mut Self` method through a `dyn &I` (also a parameter, after an upcast), a method mentioning `Self` outside its receiver, a constant of a comptime-only or `Self`-dependent type; a label at the member's receiver declaration (a constant's name) and a help (D-201) |
| C007 (phase 5c) | sema (`Checker.ldyn_has_consumer`, from `dyn_iface` for every `linear dyn I` type and conversion, once per span; `BodyChecker.check_ldyn_call`) | the `linear dyn I` type or conversion of an interface with no `self: Self` member a `linear dyn` can call; a member mentioning `Self` outside its receiver called through a `linear dyn` (the `(E, Self)!T` idiom is unavailable); a consuming member through a view made from one is the 4h case (D-235, D-238) |
| T001 / T006 / N005 / C008 / T015 (views, phase 4h) | sema (`BodyChecker.report_dyn_arg`, `view_mismatch_help` in `coerce`, `make_view`, `view_operand`, `Checker.dyn_iface`, `check_dyn_convert`, `check_view_call`, `check_view_const`) | T001: the argument of `dyn I(..)` that is no reference (also a reference to a view, a raw pointer, a `?&T`), or the value where a view is expected (`&mut f` for `dyn Writer`, a `dyn &I` for a `dyn I`), with a help; T006: the `&mut` place reached through a shared reference that a conversion, a view argument or a `&mut Self` call through a view would reborrow (`(&w).write(x)`: the receiver); N005: the `X` of `dyn X` that is no interface; C008: the conversion / call / constant read in comptime code; T015: `linear dyn` (D-201) |
| C006 (phase 4g) | sema (`Checker.report_c006`, from the definition check of a constrained generic, a constrained type constructor's member or a default method: `BodyChecker.constrained_method_call`, `constrained_assoc_call`, `constrained_assoc_value`, `constrained_misuse`, `closed_mismatch`, `Checker.param_assoc_type`; `default_const_value`) | the member name (`flush` in `w.flush()`, `MAX` in `W.MAX`, a field's name), the operator token, the struct literal's type, the pattern, the `as`, the index, the `?` / `??`, the `*`, the callee, the iterable; the value used as another type (a condition, an argument, `let y: u32 = x`); a `Self` in a default constant's value; label "not a member of `Writer`" (or "`S.Item` has no members", "a method, used as a value"), once per span (D-196, D-197, D-199) |
| C010 (phase 4b) | comptime.py (`Evaluator.ev_builtin`, when the `HComptimeBuiltin` "assert_free" that `BodyChecker.check_assert_free` makes is evaluated) | `HComptimeBuiltin.at`: the instantiating call's type argument (`FnSymbol.arg_spans`; for a member of a constructed type the constructor call's, `Checker.made_arg_spans`), else the argument of `assert_free`, with a label "required free by this `assert_free`" and the instance note (D-149, D-153) |
| instance notes (phase 4b) | sema (`Checker.note_instance`, members of constructed types in `check_fn_body` and `eval_const`, a constructor's evaluation in `memo_finish`) and the CIR checkers (`HFunction.instance_notes`, copied to an instance's closures), through `diagnostics.note_instance_errors` | an error found in an instance stays at the generic body's span and gets "in the instance `max(T = Ticket)`, first instantiated at FILE:LINE:COL", innermost first, at most 8, then "... in more instances"; the same (code, span, message) of another instance is dropped and counted ("also reported for N more instances") (D-150, D-153) |
| M004 (phase 4e) | sema (`BodyChecker.quote_splice` / `report_bad_splice`, `quote_repeat`, `check_intrinsic_call`) and comptime.py (`Evaluator.emit_repeat`, `meta_lit`, `meta_ast_binary`, `meta_ast_field`) | the `$x` splice of a value that is not code (an integer, bool, string, `type`, struct, a slice outside `$( ... )*`), the `$(` of a repetition naming no slice or -- when evaluated -- over slices of different lengths (a note with both lengths, frame labels as for C009), the `std.meta.lit(..)` / `std.meta.ast.binary(..)` / `std.meta.ast.field(..)` call whose value has no literal / whose operator is not a binary one / whose name token is no identifier or decimal tuple index (D-172, D-173, D-176, D-179) |
| W001 (phase 5.1b, warning) | sema (`BodyChecker.warn_unused_result`, called where a value is discarded as a bare statement: `check_stmt`'s `ast.ExprStmt`, `check_block`'s void-expected tail and `check_arm_body`'s void arm; not `check_assign`, so `_ = e` is silent) | a free `E!T` (`T.is_result`, not `?T`, not linear -- that stays L006) discarded in statement position, at the value; there is no tail walk: an `if` / `match` / block statement is checked with a `void` expectation, so each branch tail is discarded by the branch's own block or arm and warns there (D-291).  Reported once per (code, span) through `Checker.reported_once`, so generic instances, comptime `for` unrollings and a `defer` body's per-exit copies (checked once in sema) do not repeat it; skipped inside an `errdefer`'s call; macro-made code gets `link_expansion` (a label at the origin and the expansion note) like errors |
| W008 (lane errlift, warning) | sema (`stmts.warn_discarded_ctor`, from `warn_unused_result`'s call sites) | a variant constructor named alone as a statement (`CE.W` for `CE.W(x)`: a function value, D-1651), at the value; once per span (`state.once_key`); `_ = CE.W` is silent (D-2774) |
| W010 / W011 (lane defer-dead-release, warning) | linearity (`warn_dead_releases` at each disarmed copy of a `defer <call>` in `errdefer_begin_in`; `warn_dead_defers` after `run`, grouping the copies of one `defer` by `ErrRun.kw`) | W010: a hand-written copy of the deferred call (`is_deferred_call_at`) whose value the copy at this `return` / block-end exit would have released, when the source between it and the exit holds only other such calls and a plain tail (`only_exit_follows`); at the call, label at the `defer`.  W011: every copy of a `defer` disarmed by a hand-off that is no W010 release; at the `defer` keyword, a label at each hand-off, and a note that the call owns the value on its error path when the first hand-off is an argument of a call a `?` follows (`consumed_by_fallible_call`, a text scan; lane push-handback).  Not for macro-made code; once per span across instances (`Diagnostics.has_warning_at`) (D-3363 and the defer-dead-release decision) |
| W003 (phase 11u, warning) | sema (`builtins.check_compile_warning`, when a checked function or instance evaluates `@compile_warning`; `user_span` walks `ck.insts.instantiating`) | the innermost call site outside the standard library in the chain of instances, with a secondary label at the builtin; the builtin itself in user code (D-1807) |
| W002 (phase 11b, warning) | sema (`pat_support.report_alias_shadows`, called at the end of `fnbody.check_body`; the shadowing locals are recorded by `pat_support.warn_alias_shadow` where a local or pattern binding enters its scope, the alias uses by `visibility.import_of`) | a local with the name of an `import .. as name` alias (`SymKind.Import`) that the same body also uses as a module path; at the binding.  Not for macro-hygienic, `$` or `_` names (D-1610) |
| M005 (phase 5e, warning) | sema (`BodyChecker.warn_unexpanded_macro`, from `check_method_call`) | in comptime code, a method call on a call of a function returning code written with a brace argument or passing arguments to a variadic code parameter (`fmt("{}", 12).len()` in a `const` initializer is `Tokens.len`; once per call site; D-254, D-292) |
| M006 (phase 5.1c) | sema (`Checker.check_rest_params` from `declare_fn_in_module`, once per declaration; `BodyChecker.rest_call_ok` from `check_template_call`, `comptime_only_call`, `finish_fn_call`) | the variadic parameter that is not the last, the second of two, not `comptime`, of an element type other than `Ast(.Expr)` / `Tokens`, or in a function returning no code; the trailing brace argument of a call of a macro with one; after a declaration's M006 (`FnSymbol.rest_error`) its calls report nothing (D-292) |
| T039 (phase 5.1c) | sema (`Checker.satisfies_attr_form` from `check_attrs`; `check_declared_satisfies`) | a `@satisfies` on anything but a `struct` / `enum` type expression (a `fn`, an `interface`, a `const` of anything else, module attributes), with no argument, a keyword argument (at its value), or an interface listed twice (the second, with a label at the first); a `union` reports only its T015 (D-294) |
| T001 / T015 / T018 (`impl fn(..)` results, D-3030) | sema (`impl_result.declare` from `declare_fns.params_and_ret`; `impl_result.result_value` from `check_return` and `closures.check_block`; `impl_result.ensure_known` from `signatures.ensure_declared`) | T015: `impl` before a type other than `fn(..) R`, or on a body-less function (the `impl`); T001: the returned value not callable as the `fn` type, or a second closure literal returned (the value; the first as a secondary label); T018: the function used in its own body before its result is set (the use) |
| C005 (`@satisfies`, phase 5.1c) | sema (`Checker.check_declared_satisfies`, through `report_unsatisfied`; queued by `queue_satisfies`, drained by `drain_satisfies` / `satisfies_first`) | the attribute's argument naming the interface, label "`@satisfies` declares `T` satisfies `I`", notes and labels as for a constraint, plus a mismatch for a member less visible than both the type and the interface (`visibility_mismatches`); an instance's gets its instance note and a label at the outermost call that made it.  The failed pair (`Checker.declared_failed`) makes later `require_satisfies` calls fail silently.  N005 (no interface) and N001 (`Self` / `@This()`, `self_in_satisfies`) at the argument (D-294) |
| T001 (intrinsics, phase 4e) | sema (`Checker.intrinsic_attr`, `check_intrinsic_sig`) | an unknown intrinsic name; the name of a declaration whose signature differs from the operation's (`INTRINSIC_SIGS`; its calls then report nothing, D-173, D-179) |
| T006 (`push`, phase 4e) | sema (`BodyChecker.check_meta_method`, `check_borrow`; `code_readonly_reason`) | the receiver of `push` that is no mutable place -- a constant, a comptime parameter, a read-only field such as `g.tokens`, a temporary -- and `&mut` of a constant code value or a read-only field (D-173, D-179) |
| T015 (splicing, phase 4e / 4f) | sema (`Checker.report_splice_later`: `comptime_only_call`, `check_intrinsic_call`) | the run-time call of a macro through method-call syntax, which is not spliced (D-182); `@intrinsic` outside the standard library: the attribute (D-173); a generated `import` (D-183) |
| M001 (phase 4f) | sema (`BodyChecker.check_raw_group`; `Checker.expand_call`) | for a `comptime Ast(K)` argument: the offending token of the `{ ... }` group (its `}` for an early end; a deferred lexical error: its token), with a label at the whole group naming the parameter (D-181); for a result: the outermost caller-written call, when an `Ast(K)` result does not fit the position (label at the macro) or a `Tokens` result does not parse there (label at the offending token) (D-182) |
| M002 (phase 4f) | lexer (`Lexer.close_unterminated`) | the `{` of the outermost raw group the file ends inside, with a label at the end of the file; no S005 follows (D-180) |
| M003 (phase 4f) | sema (`Checker.report_depth`) | the outermost caller-written call of a chain whose 129th nested expansion it would be, once per root expansion, with a note naming the chain (D-187) |
| C002 (expansions, phase 4f) | sema (`Checker.expand_call`; the interpreter for the macro's own code) | the outermost caller-written call when splicing a result exhausts the quota its root expansion shares (D-186) |
| (expansions, phase 4f) | every stage (`diagnostics.link_expansion` in `Diagnostics.error`) | an error at code a macro made has the outermost caller-written call as its primary span (`Span.expansion` set), a secondary label at the macro-made token and the note ``in this expansion of `m` ``; argument tokens keep their own spans (D-184) |
| C008 (`quote`, phase 4e) | sema (`BodyChecker.check_quote`, `parse_kind_arg`) | the `quote` in run-time code; a run-time `AstKind` passed to `parse` (the comptime parameter `K`), as for any comptime argument (D-172, D-175) |
| C011 (phase 4c) | sema (`BodyChecker.check_compile_error`); comptime.py (`Evaluator.ev_builtin`) in the body of a comptime-only function that is no template instance (`BodyChecker.late_ct`, phase 4e, D-179) | the `@compile_error(...)` call, message = `msg` verbatim; instance notes as for every instance error (a member of a constructed type also names its first use, `Checker.member_note`), the same (span, message) of another instance counted in the first; never in the generic pre-check (D-157, D-159); when the interpreter reports it, the message it computed and the frame labels, once per evaluation that reaches it (D-179) |
| N001 / T002 (`@This()`, builtins; phase 4c) | sema (`Checker.this_type`, `BodyChecker.check_builtin_call`, `Checker.eval_type`) | the `@This()` outside every struct / enum body (N001) or with arguments (T002); an unknown `@name(...)` (N001) (D-157, D-158) |
| C011 / C008 (`@compile_error_at`, phase 4f) | comptime.py (`Evaluator.ev_builtin`); sema (`BodyChecker.compile_error_at`) | C011: the `Span` value it was given (a caller token's span for argument tokens), message `msg`, with a label at the call and the frame labels; C008: the call in run-time code (D-188) |
| C012 (phase 11p) | ct/eval.charmi (`meta_fmt`: `fmt_count_error`, `fmt_value_error`, the lone-brace check) | the `std.meta.text.fmt(..)` call: placeholder count against the values given, a value of a type it cannot show (the type as written), a lone `{` / `}`; each with a help (D-1751) |
| C013 (phase 11q) | sema/build.charmi (`check_build`, `param_is_row`) | the `build(P, ..)` call: `P` not a struct type, the second argument not a closure written in place with one parameter, a parameter typed other than `Field`; each with a help (D-1760) |
| C014 (comptime-meta-2) | sema/untaken.charmi (`check_comptime_match`, `no_type_arm`) | the scrutinee of a `comptime match` over types none of whose arms matches and which has no `_` arm; the type in the message, help: add an arm or `_` (D-3011) |
| C015 / T002 (`@in_comptime`) | sema (`control.comptime_in_comptime` from `check_if`; `builtins.check_in_comptime`) | C015: the condition `@in_comptime()` of a `comptime if`, help: drop `comptime`; T002: the call with arguments (decision in-comptime).  The interpreter answers `true` (`ct/eval/allocator.builtin_in`); lowering answers `false` and drops an `if @in_comptime()` then-branch outside the checkers' lowering (`lower.deep_eq.lower_if`) |
| C004 / D003 / T002 (`@embed_file`; phase 4d; C004 "leaves its package", phase 4i) | sema (`BodyChecker.check_embed_file`, `Checker.embed`, `Checker.embed_boundary`, `Checker.embed_report`; the rules in `embed.resolve_path` / `embed.read_file`) | C004: the path literal (the argument itself when it is not a literal: a name, a concatenation, a `comptime` block), once per call site, with a note naming the boundary (the package directory, or the source root of a module of no package, D-206) and, once resolved, the file and the directory it is relative to; D003: the literal of a file over `embed.EMBED_LIMIT` (16 MiB); T002: the whole call with zero or two arguments or a keyword argument (D-162..D-165) |
| N004 / T018 / T003 / T021 (reflection; phase 4c) | sema (`Checker.reflect`, `BodyChecker.reflect_member`, `check_assoc_call`) | N004: the member name of a reflection member that does not apply (`i32.fields`), with a help naming the one that does; T018: the whole `S.size` / `S.fields` / `S.linear` / `S.view` of a type whose fields are being evaluated (`Checker.defining`; a `true` kind is final), naming that type (`reflect.defining_part`: `` `(?S).size` ... `S` is still being defined ``); T021: the whole `T.size` / `T.align` / `T.fields` of a type larger than `isize.MAX` bytes, once per type; T003: `T.size()` (D-154, D-161) |
| D003 (`comptime for`; phase 4c) | sema (`BodyChecker.check_comptime_for`) | the `comptime for` / `inline for` keywords of the loop whose iteration would be the function instance's 16,385th, once per function (D-156) |
| C009 (phase 4a) | sema (comptime.py `Evaluator.safety`; `Freezer` for values leaving the evaluation) | the failing operation (operator token, index, the whole `xs[a..b]`, the coerced expression, the dereference, a `@comptime_slice` outside a `@comptime_alloc` block), with the frame labels; for a `&mut` / raw pointer / freed cell / dead frame object leaving the evaluation: the evaluation site (D-139, D-140, D-144) |
| L00x, B00x in comptime code (phase 4a) | sema (`Checker.check_comptime_code`, calling `linearity.check_function` / `borrow.check_function` on `lower.lower_for_checks`) | as for run-time code (the rows below), reported during sema: a comptime-only function's body after it is checked, a top-level evaluation before it runs (D-144) |
| T028 | sema | the `??` token whose left operand is not a `?T` (an `E!T`, an integer, a `&?T`, ...), with a secondary label at the left operand (D-111) |
| T029 | sema | the `break` keyword / `continue` in a `while` condition, outside a loop of the condition's own (D-112) |
| T033 | sema (`BodyChecker.check_pipeline`, `report_unused_topic`) | the `\|>` token of a pipeline whose right-hand side has no `_` (none resolved to it, and checking it reported nothing else), with a secondary label at the right-hand side (D-133) |
| T034 | sema (`BodyChecker.topic_ref`, `report_topic_capture`) | the `_` used as a value (also a callee, a field base, a capture `fn \|_\|`) outside the right-hand side of a pipeline (D-133); in the arguments of a code-returning call in a right-hand side, the call is expanded before `_` has a value (`report_piped_macro_topic`, `Vars.piped_macro`) |
| T035 | sema (`BodyChecker.topic_ref`, `report_topic_capture`) | the `_` inside a closure body in a pipeline's right-hand side, or the capture `fn \|_\|` there, with a secondary label at that pipeline's `\|>` (D-133) |
| T025 | sema | the `break` / `continue` inside a `defer` body that would leave a block with a pending nested `defer`, with a secondary label at that `defer` (D-082) |
| S008 (`test` items, phase 5a) | parser (`Parser.parse_test_decl`; `parse_stmt` for a test in a body) | the `pub` / `pub(package)` before a test, each attribute before it, the name literal (raw, empty, a control character), the `test` inside a body (D-210) |
| N002 (tests, phase 5a) | resolve (`define_module_names`) | the name literal of the second of two tests of one module named alike, with a label at the first (D-210) |
| N013 (`tests/`, phase 5a) | resolve (`resolve(extra=..)`) | line 1 of a `tests/` file of `charmc test`'s package whose module path an own root also has (it is not compiled; D-216) |
| T001 (test tails, phase 5a) | sema (`BodyChecker.test_value`) | a test's tail that is neither `void` nor coerces to the test's `!void` result (a `u32`, a `?u32`) -- for a tail block, `if`/`else` or `match`, the branch's value (D-219) --, with a help naming `?` and `Ok({})` (D-211) |
| T013 (no `main`, review 5a) | driver (`report_no_main`, before codegen) | `build` / `run` (an output executable) of an entry module without `main`: the module's first `test "name"` (help: `charmc test FILE`), else offset 0 of the file (D-219) |
| T013 (`main` forms, phase 5f) | sema (`Checker.check_main`; `build_env_start` for an inferred set) | `main`'s name: one note per problem -- `&Env` / `&mut Env`, two parameters, a program's own `Env`, `i32` with an `Env`, a result other than `void` / `!void` / `E!void`, `unsafe`, not `pub` -- and a help naming `pub fn main() i32`, `pub fn main() void`, `pub fn main(env: Env) !void`; an error variant of `main` with a linear payload (also once an inferred set is resolved, D-255) |
| T037 (phase 5f) | sema (`Checker.check_test_params`, after the sets) | the parameter list of a test that takes anything but none, `env: Env`, `alloc: Allocator` or both (D-262) |
| T040 (phase 5.3) | sema (`eval_vector_type`, `types.vector_shape_error`) | the `Vector(..)` call: the rule it breaks in the message and help (D-320) |
| T041 / T042 / T043 (phase 5.3) | sema (`cond_value`; `check_for`, `check_match`) | the mask condition / the `not` `and` `or` operator / the `for` or `match` head, help `.all()` `.any()`, `~ & \|`, `to_array()` (D-320) |
| T044 (phase 5.3) | sema (`check_vector_method`: `shuffle` / `swizzle`) | the offending index (or the non-constant index array), the lane count in the message (D-320) |
| T045 / T046 / T047 (phase 5.3) | sema (`callee_features_ok`, `table_features_ok`, `foreign_value_ok`, `Checker.fn_target_features`, `unknown_feature`, `target_features_attr_ok`, `check_attrs`, `check_main`) | the call, fn value, `dyn` conversion or use of a comptime value / the feature-name string / the attribute (D-320, D-325, D-329) |
| T048 / T049 (phase 5.3) | sema (`check_borrow`; `check_ffi_type`) | the `&v[i]` / the vector type in the extern signature (D-320) |
| T038 (phase 5.1) | sema (`stmts.check_deferred_call`, `errdefer_exit_error`) | the operand of an `errdefer` or a `defer` that is not a call (or, for `defer`, a block); a `defer <call>` or `errdefer` inside the call of another; the `?` / `try` / `return` / `break` / `continue` that would leave its call (label at the `errdefer`); the `errdefer` keyword in a `defer` body, another errdefer's call, a `comptime` block, or a function returning neither `E!T` nor `?T` (D-290) |
| T075 (defer-let) | sema (`stmts.check_deferred_binding`, `nominal.release_of_decl`) | the binding of a `defer let` / `errdefer let` that is a pattern, a `let .. else` or `_`, or (at the name) whose type has neither a `@release` method nor `deinit`; a `@release` attribute on a declaration other than a `fn name(self: Self)` method, or on a second method of the type (D-defer-let) |
| L006 (`errdefer`) | sema (`check_errdefer`) | the call of an `errdefer` whose result is linear, once (not per copy), label at the `errdefer` (D-290) |
| T036 (phase 5a) | sema (`Checker.check_test_sets`, once the sets are resolved) | the test's name literal, when its resolved error set has a variant with a linear payload other than std.testing's `TestFailed(Failure)` (also from a nested `!T` helper), with a secondary label and a note at the contribution that brought it (`set_contribution`) and a help to consume the value first (D-212) |
| N009 (phase 5a) | sema (`Checker.build_test_runner`) | the first test's name, when `charmc test` finds no std.testing (or no runner function in it, or one whose signature differs from std/testing.charmi's, D-219) (D-215) |
| C011 / C010 (std.testing, phase 5a) | sema / comptime.py | `expect_eq` of a type without equality: std/testing.charmi's `@compile_error` (`expect_eq: `<T>` has no equality: ...`), with the instance note naming the call; `expect_ok` with a linear `E` / `expect_err` with a linear `T`: their guards; a linear `T` for `expect_eq`: C010 at the type argument (its `comptime assert_free(T)`) (D-213, D-214) |
| C011 (spawn closures, phase 6d) | sema (`BodyChecker.check_spawn_closure`, at a `@thread_spawn` function's call); borrow.py (`check_spawn_loans` at a `@thread_spawn` call, `check_thread_loans` at a `@thread_spawn(scoped)` call) | the closure argument with the capture and the part that is not `Send` (or the parameter count, a non-closure `F`, a result that is not `Send`, holds a reference or is `never`); a plain spawn's call with the borrowed place (`check_spawn_loans`, D-360); the scoped spawn's call with the borrowed place and why its type is not `Sync` / `Send`, the borrow as secondary label; borrow.py `check_thread_inflow` (D-410): the first instruction storing a loan a scoped closure could not hold into memory a running scoped thread borrows, the borrow as secondary label; later L008 / B003 about the refused locals are not reported (D-350, D-353) |
| T015 (`@send` / `@sync` / `@not_send` / `@thread_spawn` / `@thread_start`, phase 6d) | sema (`check_attrs`, `send_attr_form`, `thread_attrs`) | the attribute: outside std, misplaced, or malformed (D-350, D-353) |
| C011 (fiber spawns, phase 6i) | sema (`check_fiber_closure`, at a `@thread_spawn(fiber, ..)` call) | the closure argument: a stack size outside [32 KiB, 1 GiB], a result holding a reference or `never` (D-392) |
| B004 (a fiber's result, phase 6i) | borrow.py (`check_fiber_result`) | the `return` / tail of a fiber entry's call function whose value holds a loan on the closure's own captures, `(*self).f..` with no further dereference (D-394, D-400) |
| B003 (a fiber stores a capture's borrow, phase 6i review) | borrow.py (`check_fiber_store`, after each instruction of the check pass) | the instruction after which memory outside a fiber entry's call function (SINK) holds a loan on the closure's own captures, the borrow as secondary label; once per loan (D-400) |
| C008 (fibers at compile time, phase 6i) | comptime (`fail_fiber`) | the call that entered std.fiber, naming it, with the outer frames labelled (D-398) |
| P007 (threads, phase 6d) | driver (stage "stack", `callgraph.check_stack_bounds(.., thread_site=)`) | the closure passed to a spawn, the deepest path in notes, against its `comptime stack_size` (D-353) |
| N004 (phase 5a members) | sema (`Checker.reflect`, `eval_type_inner` for `T.child`) | the member name of `T.child` / `T.MIN` / `T.MAX` / `T.BITS` / `T.signed` on a type it does not apply to, with a help naming what it applies to (D-214) |
| T030 | sema (`Checker.add_set_variant`, while resolving) | the contribution (`?`, the widened value, `error.Name`) that brings a second variant of one name with another payload into an inferred error set, with a note naming the first (D-124) |
| T031 | sema (`Checker.ensure_error_set` / `report_t031`) | the use that needs the variants of an inferred error set while the body of its function (or of one it takes errors from) is being checked: the call, the type expression, the parameter, the pattern's `match`, the `error.Name` / `.Name` / variant pattern (`BodyChecker.set_unknown`); once per set and body (`Checker.t031_reported`), notes naming the chain of sets and of early body checks, secondary labels at each link (D-124, D-126) |
| L007 (widening) | sema (`BodyChecker.widen_error`) | the `?` / the widened value / the returned call when a linear enum of another module (not `pub destructure`) is widened into an inferred error set (D-124) |
| N007 (widening) | sema (`BodyChecker.widen_error`) | the `?` / the widened value / the returned call when an enum whose variants this module cannot use (`Checker.variants_visible`: a private enum of another module, a package-private one of another package) is widened into an inferred error set (D-126) |
| T015 (`f.Error`) | sema (`Checker.error_set_nameable`) | the `f.Error` path in a struct field, enum payload, module / associated constant (annotation or value) or extern declaration, once per span (D-124, D-126) |
| L001 | linearity | the `StorageDead` span: the closing `}` of the scope the local was declared in (normal scope end), or the `return`/`break`/`continue` expression that exits the scope early; for `?` / `try` the `?` / `try` token (D-071); for a match-arm binding the end of the arm; for a pipeline's topic `_` the `\|>` token (D-133) |
| L002 | linearity | the use after the move (a consumed `match` scrutinee: the scrutinee, D-068); in an unrolled `comptime for`, with the iteration notes every CIR error there gets (`cir.BasicBlock.iterations`, D-156, D-161) |
| L012 (phase 5.1, 11c) | linearity (`errdefer_begin_in`, `report_errdefer_mix`) | the exit (`?`, the `return`, a `break` / `continue`, the closing `}` of the scope) where a `defer <call>` (any exit, D-1620) or an `errdefer` (error exits) names a consumed and a live value, or one consumed in part; labels at the `defer` / `errdefer` keyword and the move; once per exit; the named locals are then in conflict (D-290) |
| L014 (phase 11d) | sema (`matching.check_is_drop`, called from `finish_match` for an origin-2 or origin-3 match) | the `_` arm the parser made for an `if` / `while` condition's `is` test or a `let .. else` (without `else |other|`), when the scrutinee is a linear enum consumed by a binding test and an unnamed variant has a linear payload (D-1630) |
| L009 (called twice) | linearity | the call of a linear closure that was already consumed (`Function.callable_once`), with a label at the consuming use (D-092) |
| L003 | linearity | the `merge_span` of the join block = the `if`/`match` keyword, or the `and`/`or`/`??` operator, or the loop keyword for disagreeing `break`s |
| L004 | linearity | the `loop_span` of the loop header = the `while`/`loop`/`for` keyword |
| L005 | linearity | the assignment statement |
| L006 | linearity | the expression statement / the `_` pattern (for a linear part of a tuple or struct pattern: that part's `_`, from `Destructure.wild_spans`) |
| L008 | borrow | the consuming use |
| D003 | linearity | moving a part out of a value tracked only as a whole (D-064): the moving use |
| B001, B002 | borrow | the conflicting use / move / assignment / borrow (a loop's `&mut` borrow conflicting with its own loan from an earlier iteration: that borrow, e.g. a `&mut` loop's pattern, with a label at the assignment that kept the earlier loan, D-083) |
| B003 | borrow | the `StorageDead` of the borrowed local; for a temporary stored in memory outside the function, the `return` (or closing `}`) (decisions D-047, D-097) |
| B004 | borrow | the `return` keyword / `?` / `try`, or the closing `}` for a tail value, whose value holds a borrow of this frame (a local, a parameter's slot, a temporary), or -- for a view-typed result -- borrows of more than one parameter; with a label at the borrow (decisions D-097) |
| P006 (phase 3d) | callgraph (`check_recursion`) | the call that closes the cycle through the first function (program order) of a strongly connected component of the call graph without `unsafe fn`s, `@recursive` functions and calls in `unsafe` blocks, once per component; secondary labels at the cycle's other calls (and where the callee's address is taken, for a call through a `fn` value), notes listing the cycle (D-127); a call through a view: "calls `Node.visit` through a view, which may be `Walker.visit` (in the function table of `Walker`)" (phase 4h, D-203) |
| P007 (phase 3d) | callgraph (`check_stack_bounds`, the driver's `stack` stage after codegen) | the name of the entry point (`main`), with secondary labels at the calls of the deepest path and notes giving each frame, the recursion pieces, the extern's stack, the total and the limit's source (D-130) |
| T032 (phase 3d) | sema (`Checker.declare_recursive`, `check_recursive_results`, `recursive_attr`) | an `@recursive` function's result type (not an error union; an explicit error type without a payload-less `StackExhausted`, checked once sets are resolved), its linear parameter, a `max_depth` out of `[1, 4294967295]` (the value), a second `@recursive` (the attribute) (D-128) |
| T050 (phase 6a) | sema (`Checker.check_attrs`, `repr_attr`, `c_entry_attrs`) | the misplaced or malformed `@repr` / `@export` attribute (an argument list other than `(c)` / `(c, packed)`, a packed union, a second `@export`, an `@export` on anything but a module-level function with a body -- on an associated function once per attribute (`report_once`), not per type-function instance); a non-C-identifier `@export` symbol: its string literal (D-330, D-331, D-335) |
| T051 (phase 6a) | borrow (`BorrowChecker.check_packed_ref`) | the `&` / `&mut` / `as *T` / auto-borrowed receiver / run-time index / subslice of a `@repr(c, packed)` field whose type's alignment exceeds 1, once per (local, span) (D-331) |
| T057 (phase 11k) | sema (`distinct.check_binary`, `consts.made_distinct`) | the operator of an expression mixing a distinct type with its base or another type (secondary labels: each operand with its type); the base of `distinct X` when `X` is itself distinct (D-1700, D-1702) |
| T058 (phase 11k) | sema (`distinct.check_binary`, `check_unary`, `check_method_call`, `check_assoc_call`) | the operator outside the distinct type's operator set, or the method / associated function name on a type without `.all` (D-1701, D-1703) |
| T059 (phase 11l) | sema (`consts.niche_value`, `consts.made_distinct`, `distinct.check_not_niche`, `distinct.from_runtime_error`) | the `N` of `.niche = N` (out of the base's range, not an integer constant, a float base, a type with `.additive` / `.all`); the literal or `from(..)` call that is the niche value; the `from(x)` call whose `x` is not known at compile time (D-1710, D-1712) |
| T056 (phase 11h) | sema (`nominal.discriminants`) | the `= N` of an enum variant: with no tag type, on an enum with payloads, not a constant integer (the discriminant expression); a value that does not fit the tag type (the expression, or the variant name when it is the implicit previous + 1), or used twice (secondary label at the first variant) (D-1671) |
| T007 (11h: enum / struct / `?T` equality) | sema (`ops.compare_op`) | `==` / `!=` on a struct, an enum with payloads (label names the first payload variant), a result, an inferred error set, `?T` with an incomparable `T`: the operator (D-1670) |
| T052 (phase 11d) | sema (`matching.match_arms`) | the pattern of a boolean `e is PAT` (an origin-1 match the parser made) that binds a name (D-1630) |
| T053 (phase 11e) | sema (`matching.let_else_block`, from `match_arms` for an origin-3 match) | the `else` block of a `let .. else` whose type is not `never` (D-1640) |
| T054 (phase 11f) | sema (`nominal.record_lift`, from `enum_body`'s `lifts`) | the second `@from` source (an argument of `@from(..)`, or the bare attribute) that names a type (or `None`, D-1660) another variant of the enum, or the same marker, already lifts; secondary label at the first (D-1650) |
| T055 (phase 11f) | sema (`nominal.lifts`, `lift_source`, `lift_none`) | the `@from` argument that is not the variant's payload type, a linear source on a payload-free variant, `@from(None)` on a variant with a payload (D-1660) or a keyword argument; the bare `@from` on a payload-free variant (D-1650) |
| L006 (hand-back `?`, phase 11f) | sema (`trycoalesce.handback_error`, from `check_try`) | the `?` of a `(E2, T..)!R` with a linear part in a function whose `E!U` differs and does not lift the tuple: the handed-back value would be dropped (D-1650) |
| T001 (`?` / `Err(e)` without `@from`, phase 11f) | sema (`check_try`, `variants.err_payload`) | the `?` (or the `Err` payload) whose error type no variant of the user enum `E` lifts; the help names `@from(E2)` (`say_from_help`, D-1650) |
| T001 (closure error sets, phase 11x) | sema (`closures.fitted_fn` from `coerce.closure_to_fn`) | a `!T` closure used as a `fn(..) E!T` value whose inferred set has variants `E` lacks (by name and payload), naming them, at the use (D-1832) |
| T064 (phase 11x) | sema (`closures.finish_closure`) | a closure parameter written without `: Type` where no `fn(..)` type of the closure's arity is expected (D-1831) |
| T065 (phase 11x) | sema (`template_call.infer_type_arg`) | a left-out `comptime T: type` whose source arguments give two types, an argument without the parameter's shape (`&T` given `i32`), or only literals (D-1833) |
| T066 (w21 arrinfer) | sema (`type_eval.eval_array_length`, `fnbody.eval_decl_type`) | the `_` of `[_]T` outside a `let` / `var` / `const` type (and outside a pipeline, where `_` is its value), or of a binding whose initializer is not an array literal (D-2650) |
| T070 (tls-ct-check) | sema (`distinct.secret_operands`, `secret_method`, `refuse_secret` from `coerce.check_index_operand`, `pattern.check_pat`, `control.check_for_range`; `ops.compare_op`; `distinct.check_cast_into`; `consts.made_distinct`) | the operator, pattern, index, cast or method name that would let a `distinct(.secret)` value steer time or memory, the `declassify` call without a reason, the base of a secret float type |
| T001 (FFI, phase 6a) | sema (`Checker.check_ffi_type`, `ffi_problem`, `check_c_signature`, `c_entry_attrs`, `link_attr`) | the parameter's or result's type expression of an extern, `@export` or item-level `extern "c" fn` that is not FFI-safe (the message names the struct and its field); the function name for an export that is not `pub` / is `unsafe` / is `main`, and for a generic C entry; the `@link` attribute with an invalid library name (D-330, D-333, D-335, D-337) |
| N002 (exports, phase 6a) | sema (`Checker.check_export_names`) | the second `@export("sym")` string literal: a symbol exported twice, also declared `extern`, or `main` (secondary label at the other); any `@export` symbol `csyms.reserved_reason` names (the start-up's C functions, LLVM libcalls, C implementation names, the host C library's / libm's / `@link` libraries' symbols) (D-335, D-339) |
| T001 / T015 (attributes) | sema (`Checker.check_attrs`, `recursive_attr`, `stack_hint_attr`) | T001: the malformed attribute (`@recursive` without exactly `max_depth = N`; `@stack_hint` without one integer constant in `[0, 2^40]`, or given twice) or its non-integer argument; T015: `@recursive` on an item without a body, `@stack_hint` on anything but an extern fn, another attribute (D-128, D-130) |
| S008 (`fuzz` items, phase 12j) | parser (`Parser.parse_fuzz_decl`; `parse_stmt` for `fuzz` in a body) | a `fuzz` block without parameters (`fuzz "name" (x: T) { ... }`), or a `fuzz` item written inside a function body (D-2074, D-2430) |
| D028 (`--target` / `charmi target`, phase 12j) | cli (`resolve_target_args`), `targetcmd` | unknown or unsupported target triple (with closest alias help), missing runtime when `CHARMI_NO_AUTO_TARGET=1` is set (`charmi target add TARGET`), or `fuzz`/`bench` target with no host/qemu/`runner` (D-2430, D-2431) |
| D029 (`fuzz` parameter, phase 12j) | `sema/tests.charmi`, `std/testing.charmi` (`fuzz_check_type`) | a `fuzz` parameter whose type cannot be generated by reflection (no `pub fn arbitrary(f: &mut testing.Fuzz) Self`, not a primitive, tuple, array, slice, `?T`, payload-free enum, `String`, or struct of generatable `pub` fields) (D-2430) |
| D033 (build artifacts) | `sema/reflect_body.build_emit` (run-time position), `ct/eval/allocator.ev_build_emit` (a `comptime` block); messages in `artifacts.charmi` | a bad `std.build.emit` path: the path argument; a second, different artifact at one path: the second call, with a label "first emitted here" at the first (none when it is the same call: a loop round or another instance) (decision comptime-artifacts) |

Each linearity error names the value (``linear value `t` ...``) and carries a
secondary label at the local's declaration (``created here``); L002 and L003
also label a use that consumed it (``consumed here``, decisions D-053).
Report each (code, local, span) at most once.

## Lexer

`lex(src, diags, trivia=None)`; with a `lexer.TriviaSink` (the formatter,
phase 5.2, D-296) the comments (`lexer.Trivia`: kind, exact text, span,
`own_line`, `blank_lines_before`) and the newline count before each token
are kept too, the tokens unchanged.

`Token(kind, text, span, value, nl_before)`:
* `kind`: `"ident"`, `"int"`, `"float"`, `"str"`, `"char"`, `"kw"`,
  `"punct"`, `"builtin"` (`@name`), `"group"` (a raw brace group, phase
  4f), `"eof"`.
* A hex byte string `x"de ad"` (`Lexer.lex_hex_string`, decision
  hex-bytes-literal) is a `"str"` token whose value is the decoded bytes; its
  text (which may span lines) starts with `x"`.  A group with a non-hex
  character (`bad_hex_digit`) or an odd digit count (`odd_hex_group`) is
  S011 with a help; with no closing `"` (or a later line holding other
  than hex digits and whitespace) it is S002 and ends at its first line.  The formatter prints a multi-line one with `Trivia.hex_string`.
* Raw brace groups (phase 4f, decisions D-180, D-190): `lexer.GroupMarker`
  decides from the tokens so far whether a plain `{` is in a candidate
  argument position -- the first token after a call's `(` or after a `,`
  in it, or on the same line after a call's `)` (a trailing group); never
  after a name or a path (a struct literal and the paren-less `name { .. }`
  are ordinary code), nor the `{` ending an `if` / `while` / `match` /
  `for` head or opening a `fn` / closure body.  The group is one `group` token: `value` its inner tokens
  (nested groups are `group` tokens), `open_tok` / `close_tok` its braces,
  its span `{`..`}`, the `{`'s `nl_before` / `doc`; braces are counted
  iteratively (escaped `\{` `\}` never count).  Inside, a mid-line `\\`
  is one escaped `punct`, a `\\` starting its line still a raw string;
  any other `\`, a stray `@`, `#`, a backquote or a non-ASCII character a
  one-character `punct` with `invalid` set; S003 / S004 / S006 are kept on
  the token (`deferred`, `lexer.LexError`) for the parser, S002 is
  reported.  An unterminated group is M002 at its `{`.  A group with a
  mid-line `\\` directly inside has `relex` set: read as code (a block, a
  struct-literal body) the parser takes `lexer.relex_group(src, g)`, its
  text lexed again as ordinary Charmi (errors kept on the tokens; None
  when that reading does not end at the group's `}`), so a raw string may
  start there (D-190).
  `lexer.nest_groups(src, flat)` makes the same groups of a flat token
  list (a macro expansion's).
* `nl_before`: True if at least one newline separates this token from the
  previous one. The parser uses it for the newline rules below.
* `value`: decoded int / float / bytes / code point; for `builtin` the name
  without `@`.
* Doc comments (`///`) are attached to the next token as `doc`.
* Extra fields: `suffix` (`"u8"`, `"f32"` on int/float literals, else None),
  `is_byte` (`b'a'`), `is_raw` (`\\` raw string), `escaped` (`\{` / `\}`
  punctuation; its `text` is the two source characters). `text` is always
  the exact source slice.  `invisible` (phase 4e, D-174) marks a
  parenthesis made up by a fragment parse for an invisible group; `lex`
  never sets it, and the parser copies it into `ast.Paren.invisible`.
  Lexer details: decisions D-037; `??` is one
  token (longest match, so `x??` is never two `?`; decisions D-111), and
  so is `|>` (phase 2.3, D-133; closure capture bars are unaffected).
  `interface` (4g, D-191) and `dyn` (4h, D-200) are reserved keywords.

Phase 5i (D-285): `lex_token` tries identifiers first (`IDENT_START_CHARS`,
the rest matched by the compiled `IDENT_REST_RE` at a position), then the
punctuation that can start with the character (`PUNCT_BY_FIRST`, longest
first, the order PUNCT3 / PUNCT2 / PUNCT1 gave), then numbers, strings,
chars, `@` and `\\`; blanks are skipped with `BLANKS_RE`.  `Token` is a
slotted dataclass (no attribute outside its fields can be set).
`SourceFile` finds its line starts with `str.find`.  GroupMarker, D-037's
raw-string lines and `nl_before` are unchanged; tests/unit/test_phase5i.py
compared every token stream of the repository with the old lexer's while
the slice was open; the old lexer was then deleted and its streams for the
edge texts kept as digests (`LexerTests`).

## Parser

Recursive descent for items/statements, Pratt for expressions, precedence per
spec §2 plus: `as` binds just below prefix operators (level 2.5), `..` is the
lowest (below `or`), non-associative. `|>` (level 13, phase 2.3, D-133)
binds between `..` and `??` and is left-associative (`ast.Binary` op
`"|>"`; `_` is an ordinary `ast.Name`). `??` (level 12, phase 2.2, D-111) binds
between `|>` and `or` and is right-associative (`ast.Binary` op `"??"`); in
prefix position the `??` token is two option types (`??T`, like `**p`), and a
binary `??` followed by a token that cannot start an expression is S001 at
the `??` with a help naming `(x?)?` (`Parser.check_coalesce_rhs`). In an
`if`/`while`/`match`/`for` head (`no_struct`), `break` / `return` take no
value starting with `{`: the `{` is the body (`while o ?? break {`, D-112).
`!` (error union) binds like a postfix type operator: after parsing a postfix
expression, `E!T` is `ErrorUnionType`.

Newline rules (the grammar is newline-insensitive, but a few tokens are
ambiguous at the start of a line, see decisions D-002): a `(` or `[` with
`nl_before` does not continue the previous expression as a call/index, a
`{` with `nl_before` does not start a struct literal, and a `-`, `*`, `&`
with `nl_before` starts a new statement rather than continuing a binary
expression (`??` and `|>` are not among them: at the start of a line they
continue, D-111, D-133).  A `.name` at the start of a line still continues the previous
expression; `ast.Field.line_start` records it so sema's errors can explain
that a `.Variant` shorthand cannot start a line there (D-075).

Struct literals are not allowed in `if`/`while`/`match`/`for` heads or in a
function's return-type position unless parenthesized.  An `if`/`while`/`for`
head that is a range with a bare block as its upper bound and no `{` after it
was an open range whose body became the bound (`for i in 0.. { ... }`): S001
at the `..`, and the block is the body (`parse_head_and_block`, D-083).

The last expression statement of a block (if not followed by `}`-less
statements) becomes the block's `tail`.

Refinements (decisions D-038..D-042): the newline rules apply only outside
`(...)`/`[...]`; `return`/`break` operands must start on the same line;
struct-literal vs block and array-literal vs array-type disambiguation;
`comptime expr` is a comptime `Block`; attributes with no following item go
to `Module.attrs`; S005 points at the innermost unclosed delimiter. The AST
never contains error nodes: a failed construct is dropped at the recovery
point.  In a file with more `{` than `}`, an item start in column 1 closes every open
block, `match` or member body (`at_resync` / `close_body`, D-3150): one S005 names the unclosed `{` (the one
whose `}` was misindented, else the innermost) and the later items parse as usual.  Debug dump: `charmc check
--emit-ast FILE` / `--emit-tokens FILE`.

Phase 4f (D-180, D-181): `Parser.__init__` flattens `group` tokens back
(`flatten_groups`: the braces and inner tokens, `group_end` / `group_tok`
by flat index, `deferred_at` the lexical errors `advance` reports when it
consumes a token, rule-6 `invalid` tokens dropped).  Where the grammar needs
an ordinary `{` the tokens parse exactly as before.  A raw group that is a
whole call argument (`,` / `)` after it) is `take_raw_group` ->
`ast.RawGroup` (tokens, braces, its block parse made silently --
`silent_begin` / `silent_end`, a scratch sink -- and that parse's errors);
a same-line group after a call, a name or a path (`parse_group_after`, not
in `no_struct` heads or type positions) is a struct literal with `raw` set
when it has the D-039 shape and parses as one, else a call
(`trailing_group`, `paren_less`) whose last argument is the group
(`struct_errors` keeps the failed struct-literal parse's diagnostics).
`pub` before a module-level macro call is S008.  `parse_fragment`'s
"Stmts" / "Items" (`parse_fragment_stmts` / `parse_fragment_items`) read
block contents / items up to the end.

Phase 4e (D-172): `quote { ... }` is `Parser.parse_quote`, a template in
`ast.Quote.parts` -- `QuoteTok` (one lexer token; `$$` is one `$` token over
both characters), `QuoteGroup` (a balanced group: `delim`, both delimiter
tokens, inner parts; `parse_quote_parts` recurses), `QuoteSplice` (`$` and a
greedy path `Name { .IDENT | .INT }` as ordinary AST, `nl_before` of the
`$`), `QuoteRepeat` (`$( ... )*`, `open_span` / `close_span`).
`parse_quote_dollar` reports S001 at the `$` for anything else after it and
for `$( ... )` without `*`; `closes_enclosing` (delimiters from
`quote_base`, the quote's own `{`, up) tells an unclosed delimiter (S005 at
it) from a stray closer (S001).  `parse_fragment` (D-175) runs one `K`
parse on a token list and fails on a trailing token ("unexpected ... after
the expression"; an invisible parenthesis reads as the token after it).
An invisible parenthesis (`Token.invisible`, an `Ast(K)` splice) is never
call parentheses in `parse_postfix`, and `is_struct_lit_type` looks
through it, so `$P { x: 1 }` is a struct literal (D-179).  A function declared with `@intrinsic` may omit its body
(`has_attr`, D-173).

Phase 4g (D-191): `interface { ... }` is `Parser.parse_interface_type`
(from `parse_primary`, and after attributes through `is_type_decl_start`):
`ast.InterfaceType(embeds, decls, attrs)`.  `parse_interface_member` reads
a member -- `parse_interface_fn` (a signature whose return type starts on
its line, `extern_ret_follows`, then an optional body: a default method),
`parse_interface_const` (`const NAME [: T] [= value]`; `ConstDecl.value`
None for a required constant), or any expression (an embedded interface)
-- and `interface_separator` wants `,` or a newline; a field, `pub` or an
attribute on a member is S001 with recovery at the member
(`attrs_before_member_ahead` tells attributes from a builtin call).  A
body-less `fn` elsewhere is S001 at its name.

Phase 4h (D-200): `dyn` is `Parser.parse_dyn` (from `parse_primary`;
`linear dyn` too): `dyn [&] (path | "(" expr ")")` is `ast.DynType`
(`shared` for `&`, `linear`), with a same-line `( arg )` after it
`ast.DynConvert`.  A primary, so postfix operators apply to the view.
S001 with a help for `dyn &I(e)`, no or several arguments, a missing
interface (at the `dyn` when nothing follows on its line) and `dyn &mut`.
`can_start_expr` / `starts_type` accept `dyn` (`[3]dyn &I`, `?dyn I`).
The dump prints `(dyn & Shape)` / `(dyn-convert Writer (&mut f))`.

Phase 5a (D-210): `test "name" { ... }` is `Parser.parse_test_decl`
(after the visibility and attributes `parse_item` read): `ast.TestDecl`
(`name` decoded, `name_span` the literal, `doc`), never `pub` and without
attributes -- S008 for `pub` / `pub(package)`, each attribute, a raw,
empty or control-character name, without aborting the item; a test in a
body stays `parse_stmt`'s S008.

Phase 2.1 (D-102..D-104): `package a.b` is parsed only as the first item
(`Module.package`, `package_span`, `package_seg_spans`; elsewhere S008);
`Parser.parse_visibility` reads `pub` / `pub(package)` before items, struct
members and extern fns (`Item.pub_package` -- a keyword-only dataclass
field, so every item class has it -- and `FieldDecl.pub_package`);
`pub_destructure_len` recognizes the `pub destructure` / `pub(package)
destructure` type prefixes (`StructType/EnumType.package_destructure`).
An import path is identifiers joined by `.`, optionally ending in `.*`
(`ImportDecl.star`, no alias allowed), with `seg_spans` per segment and
`alias_span`; relative `./` / `../` paths still parse (`relative`) so that
resolve can reject them with a helpful N009.

## Sema (resolve + sema)

* **Source roots and the search path** (`project.py`, phase 2.1, D-100,
  D-101).  `find_manifest` walks up from a directory to the nearest
  `charmi.toml`; `read_manifest` reads it with `tomllib` into a `Manifest`
  (`name`, `version`, `main`, `roots`, `path_entries`; D004 for bad
  values, a note for ignored keys); `make_search_path` builds the
  `SearchPath`: `SourceRoot`s in search order -- own roots (`kind`
  "package", or "file" = the entry file's directory without a manifest),
  `[source] path` ("path"), `-I` ("cli"), the standard library ("std",
  `prefix` `["std"]`).  `module_files(segs)` lists every `(root, file)`
  where module `segs` exists, in order (the first wins), `package_dirs`
  every directory of a package, `locate(file)` the first root containing
  a file and its module path (every segment `is_identifier`: an
  identifier that is not a keyword), `locate_dir(dir)` the package of a
  directory (for an entry file named unlike a module), and
  `no_module_path_reason(file)` why a file under a root has no module path
  (for N010 / N009 helps); `entry_module_file` the file of `[package]
  main` (or a message naming the files that do not exist),
  `entry_module_help` / `entry_module_span` its N009's help and location
  in `charmi.toml`; `is_file_name` checks `[package] name` (D004, D-109).
* **Packages and dependencies** (phase 7a, D-424..D-428; `deps.py`).
  `read_manifest` also reads `[dependencies]` / `[dev-dependencies]`
  into `DepSpec`s (`Manifest.dependencies`, `dev_dependencies`; D004 for
  unknown keys, wrong types, `path`+`git`, a bad ref, URL or key).
  `deps.Resolver` (breadth first from the root; modes "build": the lock
  and the cache, no network; "fetch": also git) produces a `Graph` of
  `project.PackageInfo` (name, dir, manifest, `deps`, `dev_deps`,
  `dev_only`, `spec`, `chain`, `source`, `url`, `commit`, `hash`,
  `subdir`, `checkout`, `roots`) and reports D008 (resolution) / D009
  (lock, cache, git).  `project.search_path_with_deps` is
  `make_search_path` plus the graph: `Graph.install` adds a `SourceRoot`
  of kind `"dep"` (prefix `[name]`, `package`) per source root of each
  package after the `-I` roots and before `std`, and
  `deps.check_roots` reports the D008 name collisions and root
  overlaps.  `SearchPath.view_for(package, tests)` is the list of
  `(root, import prefix)` a module's imports search: its own package's
  roots unprefixed, the direct dependencies' under both their local manifest
  keys (`DepMount.prefix`) and derived reverse-DNS repository `id`
  (`mvs.reverse_dns_id`: `github.com/foo/http` -> `com.github.foo.http`,
  sharing the package's global `ModId` and cache unit; `resolve.warn_id_prefix_shadow`
  emits `warning[N013]` when a local module shadows a reverse-DNS prefix) (the
  root's dev-dependencies from the `tests/` root only), then `std`;
  `module_entries(segs, view)` / `module_files` / `package_dirs` /
  `odd_module_paths` / `describe` take the view (None: global paths,
  which `by_module_path` and `locate` use), `hidden_package` names the
  package of an N009's "add `x` to `[dependencies]`" help.
  `ModuleScope` has `package` (`PackageInfo`), `local_segs`,
  `local_package_path` (what `check_package_decl` compares), `view()`
  and `in_dependency()`; `segs`, `module_path`, `display_name` and
  `link_prefix` stay global (`http.client`).  A dependency file's
  `SourceFile.value_path` is `name/rel.charmi`.  **The lock** is
  `charmi.lock` (`LOCK_VERSION = 2`; `serialize_lock` / `parse_lock` read v1 and v2 with optional `aliases`, reserved `id` and `key_fingerprint` fields, and `fetch_here` notes v1-to-v2 upgrades on stderr; `verify_locked_graph` checks `--locked` on `build`/`check`/`test`/`run`/`tree`):
  `fetch_graph` (`charmi fetch` / `update`, `deps.main`) writes it,
  `load_for_build` only reads it.  `vsel` (`mvs.canonical_repo_url`) unifies multiple dependency keys and URL spellings naming one repository under one resolved version (diagnosing conflicting majors with `D016`) and follows transitive semver requirements behind pinned (`rev`/`tag`/`branch`) git dependencies.  `make_package` emits `warning[D027]` when `[package] id` disagrees with the repository URL's reverse-DNS id (forks/mirrors keep working), and `audit.allowed_group` matches `[audit] allow_unsafe` against short name, derived `id`, or `[package] id`.  **Vendoring** (`pkgcmd.vendor`): copies resolved git dependencies into `DIR` (default `vendor/` beside the workspace lock directory, skipping `.charmi-pkg`) and writes `charmi-vendor.txt`; `git_locked` and `git_fetch` call `vendor_resolve` to verify that `charmi-vendor.txt` matches the locked URL/commit/hash and hash-check `vendor/<name>` (`content_matches`, `D009`).  `update_mirror` applies `CHARMI_GIT_PROTOCOL` (`ssh`/`git`/`http`) to `https://` remote fetch URLs while keeping canonical mirror keys and lock sources; `resolve_request` emits `warning[D026]` for `branch` dependencies on non-root edges; `project.read_fetch_limit` and `deps.fetch_max` share the MiB `[workspace] fetch-limit` cap.  **The cache** (`--package-cache`,
  default `$XDG_CACHE_HOME/charmi/pkg`): `git/db/<sha256(url)[:16]>.git`
  bare mirrors under `flock`, `git/src/<name>-<commit[:12]>/` read-only
  trees with a `.charmi-pkg` marker (`url`, `commit`, `hash`) made from
  `git ls-tree` / `cat-file` in a temporary directory and `os.replace`d;
  git runs with a clean environment (`git_env`); a `rev` is looked up
  among objects only (`commit_with_prefix`), tree entries are checked by
  `unsafe_tree_path` (a top-level `.charmi-pkg` is reserved), cache
  `OSError`s are `CacheError`, refused trees `TreeRefused` (both D009).
  Builds rehash a cached package (`content_matches`, memoized per process
  by `stat_signature`); `extract` replaces a copy that fails it (D-429).
  A file of `tests/` checked alone gets the `tests` root
  (`project.add_tests_root_for_file`).  The driver takes the
  view at its call sites: `sema.embed_boundary` (a dependency's own
  directory), `Sema.in_dependency` (no `pub` run-time roots),
  `driver.mark_dependency_diagnostics` (a note on errors in a dependency
  file, no warnings), `link_args_of`, `build_inputs`, `test_roots`
  (never `dep`), `debuginfo.file_node` (`<dep>/name/...` directories).
* **Resolve** builds the module graph and one scope per module (phases
  2d, 2.1; D-085, D-103, D-109): `setup_entry` gives the entry its module
  path (`locate`; else, in a package directory, that package plus its
  stem; else its stem); then breadth first, per module:
  `check_package_decl` (N010) and `plan_import` per `import` (an
  `ImportPlan`: "module", "item", "star-module", "star-package", or ""
  after N009 / T015), loading the modules it names (`find_module` ->
  `load_module`, keyed by module path and real path; a loaded file's
  module path is always its `locate` path, whichever import reached it;
  N013 via `warn_shadowed`, which says so when the shadowed file is the
  entry; D001 for an unreadable file; `overlay` texts replace files).
  `ModuleGraph.add` registers a module under its module path only if no
  earlier root has another file for it (`first_on_search_path`: an entry
  file in a later root is not what `import` names).  Once every module is
  loaded, `assign_display_names` chooses the display names (they qualify
  symbol names), `define_module_names` defines each module's declarations
  (one symbol per top-level `const` / `fn` / extern fn, N002), and the
  names are bound:
  `bind_module_import` (an `ImportSymbol` in `symbols`, N011 / N002),
  `bind_item_import` (an `ItemImportSymbol` in `item_imports`, N001 /
  N007 / N011; each offending import is reported once,
  `ModuleScope.clash_reported`), `bind_star_import` (a `StarImport` in `star_imports`; a
  package's modules as synthesized `ImportSymbol`s), and failed imports
  last (`bind_failed_import`: the name is bound to nothing, so uses do
  not cascade).  `ModuleScope` carries `path`, `real_path`, `segs` /
  `module_path` / `package_path`, `package_dir` (the real directory,
  which decides `pub(package)`), `root`, `display_name` ("" for the entry
  module, else its module path, or the `sub/util` / `./util` fallback when
  the nested items of another module's top-level `const` would print like
  it -- the entry's `const sub` for `sub.util`, module `a`'s `const b` for
  `a.b`; D-100, D-109), `link_prefix`
  (`util:`; link names are `charmi.` + link prefix + qualified name,
  `resolve.link_name`), `imports` and `graph` (`ModuleGraph`: `search`,
  `modules`, `by_module_path`, `by_real_path`, `entry_main`).  Every
  `Symbol` has `module` (its `ModuleScope`), `is_pub` and `pub_package`.
  `lookup_unqualified(ms, name)` is the Java lookup of D-105 (declarations
  and module imports, then single items, then on-demand candidates, which
  never supply a built-in type or variant name: `is_builtin_name`, D-109);
  `visible_from(sym, ms)` / `same_package` the visibility of D-086 /
  D-104.  Local scopes are handled in sema while walking bodies
  (shadowing allowed for `let`).
* Phase-2d sema (D-085..D-087): one `Checker` checks every module of the
  graph in phases (all constants, then T019/T021, then all signatures, then
  all bodies).  `Checker.scope` is the *current module*; `eval_const`,
  `declare_fn`, `declare_extern` and `check_fn_body` switch to the symbol's
  module (`enter`/`leave`).  Every unqualified module-level name goes
  through `Checker.lookup_name(name, span)` (phase 2.1, D-105:
  `resolve.lookup_unqualified`; N012 once per use of an ambiguous
  on-demand name, which is then an `ErrorSymbol` that every site treats
  as already reported, like a failed single-item import; as the base of a
  path, `import_of` treats it as an unresolved import, so `util.T` is
  silently ERR; a bare pattern whose ambiguous candidates include a
  constant is N012, `BodyChecker.pattern_name_is_error`, D-109).
  `import_of(e)` recognizes a module path (`util`, `m.sub` through a `pub
  import`, a module supplied by `import pkg.*`), `module_member` looks an
  item up in
  it (N001, N007), and every name position handles `util.x`: values and
  calls (`symbol_value`, `check_module_call`), types (`type_path`,
  `eval_type`, `symbol_type`; a module as a type or value is N014),
  constant patterns (`check_module_const_pat`).  Visibility (D-086,
  D-104): `visible(sym)` (`resolve.visible_from`: `pub`, or
  `pub(package)` in the same package directory -- `resolve.same_package`;
  every standard-library module is one package, `resolve.is_std_module`,
  D-368), `check_assoc_visible`
  (associated items, methods),
  `field_visible` (N008 for field reads, patterns, struct literals with
  a private field, or a literal of a field-less struct of another
  module; a `pub(package)` field is visible in its package); fields of a
  linear struct of another module are read-only
  (`BodyChecker.place_mutability`: T005/T006; a binding inside its struct
  pattern matched through `&mut` is T006, `BodyChecker.pat_readonly`).  A
  struct or enum is `exported` (`types.StructType/EnumType.exported`, set
  by `create_struct` / `create_enum` / `mark_exported`) when a `pub` const
  of its module names it, and `package_exported` (`mark_package_exported`)
  when a `pub` or `pub(package)` one does; a `.Variant` shorthand of an
  enum of another module that the current module cannot name is N007
  (`check_variant_visible`).  Externs of
  different modules naming one C function must have identical signatures,
  raw pointers of any pointee agreeing (`check_extern_names`,
  `types.same_c_abi_type`: T026; an extern `main` is N002; D-089, D-375).  L007 (D-087,
  D-104): `BodyChecker.owns(t)` is "the current module defines `t`, or `t`
  is `pub destructure`, or `t` is `pub(package) destructure` and the
  current module is in its package" (`types.StructType/EnumType.module`
  is the defining `ModuleScope`).  Only the entry module's `main` is
  checked as `main`, and only if `graph.entry_main` (D-107); a
  single-item import binding `main` in the entry module is T013 (D-109).
  An executable built from an entry module without `main` is T013 too,
  reported by the driver (`report_no_main`, D-219); `check` and `test`
  accept such a module.
* Type expressions are evaluated by a small type evaluator: primitive names
  (all integer widths, `f32`/`f64`; `comptime_int` / `comptime_float`
  only where comptime code may hold them, phase 4a, D-137),
  `const X = struct {...}` bindings, `Self`, `&T`, `&mut T`, `*T`,
  `*mut T`, `?*T` / `?*mut T` (D-060), `[N]T` with a `usize` `N` known at
  compile time (`Checker.comptime_eval`, phase 4a, D-143), `[]T` (D-058), tuples
  `(A, B)` (D-059), `const E = enum {...}` bindings, `?T` and `E!T`
  (memoized built-in Option/Result instances, D-067); later phases add the
  rest.
* Phase-2a HIR (see `hir.py`): `HFloatLit`, `HNullLit`, `HTupleLit`,
  `HArrayLit`, `HArrayRepeat`, `HIndex` (constant index only), `HMakeSlice`
  (`&[N]T -> []T` and `xs[a..b]`), `HRawAddr` (`.ptr` of an array),
  `HBitCast`, `HPatTuple`, `HCoerce(kind="ptr")` for raw-pointer weakening,
  binops `fadd fsub fmul fdiv ptr_add ptr_sub`, unop `fneg`. String
  literals are `&[N]u8` (D-055). Tuple fields and slice halves are
  `HField`. `HIntLit.is_char` marks char/byte literals: typed `u32`/`u8`
  constants with no implicit conversion, which `as` converts when the value
  fits (D-062). `.ptr` is safe (D-060); a `never` base, index, bound or
  operand makes its expression `never` (D-063), possibly as an `HBlock`
  that first evaluates the operands before it. `ast.FloatLit.text` keeps a
  float literal's digits so `f32` literals round once (D-056).
* Phase-2b HIR (decisions D-067..D-072): `HMakeEnum` (variants, also
  spec 3.4's `T` to `?T`), `HMatch` / `HMatchArm` (or-free alternatives,
  `ref_mode` "" / "ref" / "mut"), patterns `HPatLit` / `HPatVariant`,
  `HIndexGet` (`xs.get(i)`), `HSliceGet` (`xs.slice(a, b)`),
  `HIntConvert` (`try_from` / `truncate`), `HCheckedArith`.  `e?` / `try e`
  and `is_some()` & co. are desugared into `HMatch`.  Enum types are
  `types.EnumType` (built-in Option/Result: `builtin`, `args`, `niche`);
  `?*T` stays `RawPtrType(nullable=True)` and the `types.variant_*` /
  `is_enum_like` helpers treat it as `Option(*T)`.  Exhaustiveness and
  reachability (T022, T023, refutable `let`) come from `patterns.py`, a
  usefulness check over a pattern matrix that returns a witness pattern
  (`missing_pattern`, inhabited values only, D-073) and decides the
  reachability of all alternatives in one batched pass
  (`unreachable_alternatives` / `seq_useful`, D-074); `check_exhaustive`
  groups the result per arm.  A pattern sema reported an error in (an
  `ERR`-typed part, also a binding named like a variant) skips both checks.
  Calls that fail (unknown callee, erroneous receiver, missing method)
  still check their arguments, except ones naming a type
  (`infer_unused_args`): an error never cascades.
* Phase-2c HIR (decisions D-079..D-081): `HFor` (`kind` "range" with
  `lo`/`hi`, "array" by value, "view" over `[]T` / `&[N]T`, "mut" over
  `&mut [N]T`; `elem` is the element type, `mode` the pattern's binding
  mode "value" / "ref" / "mut", `index_pat` the `usize` index pattern of
  `xs.enumerate()`; a `&mut [N]T` place iterable is wrapped in an explicit
  reborrow `HAddrOf(HDeref(r), mut)`); the statement `HDefer(body)`.  A
  `for` whose iterable or bound always diverges becomes an `HBlock` that
  only evaluates the head (D-063).  Sema reports L010 (linear values in a
  defer body; places behind a reference are not mentions, a folded
  `ts.len` is reported when it is folded, D-082), T024 (control flow out
  of one) and T025 (a `break` / `continue` inside a defer body leaving a
  block with a pending nested defer: `BodyChecker.block_defers` holds the
  latest `defer` per open block, `LoopCtx.block_base` the blocks a jump
  leaves, D-082).  `hir.expr_children` / `hir.stmt_children` enumerate
  sub-expressions for HIR walks (lowering's `_may_exit`, sema's L010
  walk).
* Phase-2e HIR (decisions D-090..D-095): `fn(A, B) R` evaluates to
  `types.FnType` (`Checker.eval_fn_type`); a function named without a call
  is `HFnRef` (`BodyChecker.fn_value`; not externs, `unsafe fn`s or
  `main`); calling a non-function value goes through `call_value`: a `fn`
  value is `HCallIndirect`, a closure `call_closure`, a value with a `call`
  method an ordinary method call (`call_method_of`); `s.f(x)` / `t.0(x)`
  call a callable field.  `check_closure` closure-converts a literal: the
  captures (`check_capture`, checked like `x` / `&x` / `&mut x`) become the
  fields of a fresh `StructType` with `closure` = `types.ClosureInfo`
  (signature, `self_kind` "none" / "ref" / "mut" / "value", capture modes,
  call function), listed in `HProgram.structs`; the body is checked by a
  nested `BodyChecker` for a new `HFunction` (`closure_of`, collected in
  `Checker.closure_fns` and appended to `HProgram.functions`) whose scope
  (`closure_scope`) holds the captures (`CaptureEntry`), the params, the
  enclosing local constants, and `Uncaptured` markers for every other
  enclosing local (T027).  A capture denotes `(*self).x` / `*(*self).x`,
  or for a linear closure a local the body's prologue
  (`let Closure { .. } = self`) binds; capture places are read-only
  (`place_mutability`: T005 / T006).  `closure_to_fn` is the spec 3.3
  coercion (L009 for a linear capture); `check_map` desugars `map` /
  `map_err` into an `HMatch` (`call_hir` builds the call;
  `map_receiver_error` checks its receiver adjustment up front in terms
  of the argument; a `never`-typed function still evaluates the receiver
  first).  `ClosureInfo.has_error` marks a closure whose capture or
  signature failed to check (no cascading T001).  A call or `fn` coercion
  of a closure without captures evaluates the closure expression (an
  `HExprStmt` reading the place) before the `HCall` / `HFnRef`, unless it
  is the literal itself (D-096).  `(s.f)(x)` -- a parenthesized field
  callee -- reads the field (`check_field`) and calls the value.
  Value-entry checks in name lookups use `is_value_entry` (locals,
  captures, uncaptured locals).
* Phase 2f (D-097): struct fields and user enum payloads may hold
  references (view types, `types.is_view` / `contains_view`); T020 is only
  a `never` field.  Sema needs nothing else: auto-deref, method calls and
  `&mut` uniqueness (D-014) work through reference fields as through any
  reference, and a view holding a `&mut` is affine.  Every coercion site
  that checks a by-value use first (a block's tail, a `match` arm, a `let`
  with an expected type, besides `expr_to`) goes through `use_value_as`,
  which leaves a `&mut` place that `coerce` reborrows shared unmoved
  (D-096, D-099).
* Phase 2.2 (D-111): `opt ?? alt` (`BodyChecker.check_coalesce`) is
  desugared into `match opt { Some($some) => $some, None => alt }`, an
  `HMatch` whose `match_span` is the `??` token (so lowering's join, and
  L003, are there), like `?` (D-071).  Neither operand sees the `??`'s own
  expected type, so an annotation never changes what it computes.  The left
  operand must be a `?T` (also `?*T`; T028 otherwise,
  `report_coalesce_operand`; an untyped `None` / `null` / `.V` there is T018,
  `untyped_coalesce_lhs`).  The right-hand side goes through `check_alt`
  with payload `T`: through parentheses, blocks, `if`/`else` branches and
  `match` arms (the optional `alt_opt` parameter of `check_block`,
  `check_if`, `check_else`, `check_match`, `check_arm_body`) each tail is
  checked against `T`, and a tail of exactly type `?T` is kept, making that
  block / `if` / `match` a `?T` whose other `T` tails `alt_some` wraps in
  `Some`; an option constructor (`None`, `Some(..)`, `.None`, `.Some(..)`,
  `null` for `?*T`; `is_option_ctor`) is checked as a `?T` when `T` is not
  an option.  Then `never` makes the result `T`, exactly `?T` makes it `?T`
  (the `Some` arm rebuilds `Some($some)`, `variant_value`), anything that
  coerces to `T` is coerced; otherwise T001 (`report_coalesce_alt`, with a
  precedence help for a comparison / `and` / `or` on the right) and the `??`
  is an error expression, so its uses report nothing more.  A
  non-copyable left place is moved out (`check_move_out`, L011 / L007).  A
  failed or diverging left operand still checks the right-hand side
  (`check_unreached_alt`: no T018 for an untyped `None` there).
* Phase 2.3 (D-133): `lhs |> rhs` (`BodyChecker.check_pipeline`) checks
  `lhs` with no expected type and binds it like a call argument
  (`pipe_operand`: a `&mut` place reborrowed as `HAddrOf(HDeref(place),
  mut=True)`, T006 when not unique; anything else `use_value` +
  `materialize`) to a fresh `HLocal` named `_` with `topic` set, then
  checks `rhs` with the pipeline's expected type while a `TopicCtx` for it
  is on `BodyChecker.topics`; the result is `HBlock { let _ = lhs; rhs }`
  whose `end_span` is the `|>` token, the tail handled like a block's.  A
  literal `lhs` (`is_literal_topic`: an `HIntLit` / `HFloatLit` /
  `HBoolLit`, also a folded constant) makes no local: every `_` read is
  `copy_literal` of it and the result is `rhs` itself (so pipelines fold
  in constants; any other left operand there is T015), recorded in
  `Checker.literal_topics` (`HProgram.literal_topics`, for tools).  A
  borrow `&_` / `&mut _` of a literal topic (`check_borrow`) makes the
  hidden local after all (`literal_topic_place`: typed by the expected
  pointee, its `HLet` first in the block), and a place-shaped `rhs` or a
  made local turns the result into the block (never a place, D-134).
  Array lengths and `Range` bounds in a type written in a right-hand side
  see its topics: `eval_type` / `type_path` lend `topics` /
  `closure_topic` to the checker (`lend_type_topics`), whose constant
  checkers for a body's types take them (`see_type_topics`; a literal
  folds, another topic is T015, D-134).  `_` in an
  expression is never looked up: `check_name` (and `check_call` for a
  callee `_`) go to `topic_ref` -- the innermost `TopicCtx` (an
  `HLocalRef`, a literal copy, or an error expression after a failed /
  diverging `lhs`, which makes the pipeline `never`), else T035 when
  `closure_topic` is set (a closure written in a right-hand side:
  `check_closure` passes `enclosing_topic()` to the body's checker), else
  T034; `check_capture` sends a capture `_` to `report_topic_capture`.
  Each `_` counts in `TopicCtx.uses`; a right-hand side with none is T033
  (`report_unused_topic`) unless checking it reported another error.
  `_ = e` stays the discard (`check_assign`), `_ op= e` in a right-hand side
  is T005 about the topic; `place_mutability` / `mutability_help` explain
  that the topic is immutable.  Parameters named `_` (functions, closures)
  and `var _` are not defined in the scope and never clash (N002); an item
  named `_` is N015 and `Checker.lookup_name("_")` is None (D-134).  The
  L010 walk skips the `HLocalRef`s of topics made in the `defer` body
  (`topic_depth` at least the body's depth: their left operand is
  reported), not those of a pipeline around the `defer` (D-134).
* A `while` condition is checked with `while_cond_base` = the number of
  enclosing loops, so a `break` / `continue` in it that is not inside a
  loop of its own is T029 (D-112); the `while`'s `LoopCtx` is pushed only
  for the body.
* Call arguments go through `arg_to` (D-006, D-096): a place holding a
  `&mut T` passed for a `&mut T` parameter is left as the place (lowering
  reborrows it), with T006 when it is reached through a shared reference
  (`unique_reason`); `expr_to` (every coercion site) skips the move-out
  check for a `&mut` place that `coerce` reborrows shared
  (`shared_reborrow`: `&mut T` to `&T`, `&mut [N]T` to `[]T`, D-027).
* Desugaring locals (`$map_value`, `$map_fn`, `$ok`, ...) have names
  starting with `$` (`hir.is_internal_local`); no message may show them.
* Output is `hir.HProgram` (see `hir.py`, which documents the invariants;
  `literal_topics` lists the constant pipeline topics for the language
  server, D-134).
  Sema is responsible for: types of every expression, literal ranges (T004),
  type sizes (T021, D-066), mutability (T005/T006, including `&mut`s held
  behind a `&`, D-014), method resolution and receiver adjustment, auto-deref
  for field access, unsafe checking (U001), constant folding and the
  arithmetic obligations no range can discharge (P002 for a constant zero
  divisor, P003 for constant `MIN / -1`, P004 for a constant shift amount
  outside `[0, bits)`; decisions D-114 -- the range analysis on CIR
  handles every other P001-P004), constant-index proofs (P005, D-057),
  L007 and L011.  Phase 3a: an arithmetic `HBinary` keeps its `op_span`,
  and one from a compound assignment the operator written (`compound`)
  and the help line naming `v = v +% a` (`help`); `saturating_*`,
  `shl_wrapping` / `shr_wrapping`, `min` / `max` / `clamp` are
  `hir.HIntOp` (D-116); a shift amount may have any integer type (D-115).
* Phase 3b (D-119..D-122): `Range(T, lo, hi)` in a type position is
  `Checker.eval_range_type` (`is_range_ctor`: no declaration named `Range`
  shadows it; bounds by `range_bound`, a const-mode `BodyChecker`), giving
  `types.RangeType`; `X.Index` is `Checker.index_type` for an array local,
  an earlier parameter (`Checker.sig_params` while a signature is
  evaluated), a field path of one (`bb.data.Index`, `index_base_value`)
  or an array type alias.  `coerce` handles `Range` sources and
  targets in `coerce_range` (`HCoerce(kind="range")`, `checked` when the
  value may leave the target's bounds: P008 on CIR); `BodyChecker.decay`
  turns a `Range` value into its integer (`HCoerce` to the base type) in
  `operand_value` -- every operator, method argument, index, `as`, `for`
  bound -- and for method receivers, variadic arguments, compound
  assignments and un-annotated `var`s; `as` from a `Range` is lossless when
  the target holds all its values (`range_source`), never to one (T012);
  integer patterns accept `Range` types (`int_pattern`).  `check_index`
  makes `HIndex` for any `usize` index into an array or slice (P005 only for
  a constant past an array's end, `HIndex.reported`); `check_slice` makes
  `HMakeSlice` for constant array bounds and `hir.HSubslice` otherwise.
  Runtime-indexed places: `runtime_index_on_path` (no move out: T015; no
  linear overwrite: L005; a constant index past the end is
  `reported_index_on_path` instead: no second error, `Checker.lowerable`
  cleared), `slice_elem_on_path` (L011, T005, T006 through
  `place_mutability` / `unique_reason`), `simple_place` accepts a local
  index for `op=`.  `check_for_range` gives constant-bound counters the
  type `Range(T, lo, hi)` (`HFor.var_ty`).
* Phase 3c (D-124): inferred error sets.  `declare_fn_in_module` gives a
  `!T` return type `Result(T, f.Error)` (`inferred_result_type`); the set
  is `Checker.get_error_set(sym)` -- an `EnumType` with `error_set` =
  `types.ErrorSetInfo` (owner `FnSymbol`, `sources`, `resolved`,
  `has_error`), made on first use, kept on `FnSymbol.error_set` and in
  `Checker.error_sets` / `enums`.  `eval_type` makes `!T` elsewhere T015;
  `f.Error` is `eval_error_set_type` (`path_fn_symbol` finds `parse`,
  `util.parse`, `Parser.next`; N004 for a fn without `!T`; T015 outside
  signatures and bodies, `error_set_nameable`: also in every constant
  evaluated before `Checker.sigs_declared`, and in extern declarations,
  `in_extern_sig`), `type_path` returns it too (after the same check).  The body adds to its
  own set (`BodyChecker.own_error_set`): `check_try` widens the operand's
  error, `coerce` widens an error enum or set into the own set
  (`widens_into`) and an `E!T` into `S!T` (`widens_result_into`) --
  `widen_error` records the source (`ErrorSetInfo.add_source`), checks N007
  for an enum whose variants are not visible here and L007 for a linear
  foreign enum, and builds `hir.HErrWiden`; `error.Name`
  (`is_error_name`: no local or item `error` in scope; `check_error_name`)
  and `.Name` against the own set (`check_dot_variant`) build
  `hir.HErrorName`; patterns `error.Name` are `check_error_name_pat`.
  Bodies are checked in `fn_order`, but every use of a set first resolves
  it (`Checker.ensure_error_sets`: the callee signature in
  `BodyChecker.ensure_signature_sets` from `finish_fn_call` / `fn_value`,
  parameters and -- without T031 -- the result type at a body's start,
  types from `BodyChecker.eval_type` / `type_path`, `sets_checkable`
  before exhaustiveness and irrefutability, `set_unknown` before a variant
  pattern, `error.Name` or `.Name` looks a variant up):
  `try_resolve` checks the bodies of the set and its unresolved sources
  first (`Checker.check_fn_body(sym, need, need_at)`, guarded by
  `FnSymbol.body_state`; it asserts the signature exists, and keeps the
  stack of bodies being checked and why in `checking_fns` /
  `checking_needs` / `checking_needed_at`), then
  flattens each (`flatten_error_set`, `add_set_variant`: T030) -- the
  fixpoint of a cycle -- unless a body of the group is being checked: then
  only `BodyChecker.pending_call` (the call operand of a `?`, a call
  checked against the own `!T` result type) may use it, anything else is
  T031 (`report_t031`, from the chain `try_resolve` leaves in
  `block_chain` / `block_via`); after a T031 the call's arguments are
  checked against no type, and a `loop` / `match` whose value had an error
  has an error type (no cascade).  `resolve_all_error_sets` resolves what is left after every body
  and checks the signatures' sizes (T021).  Sets of functions whose body
  had errors (`has_error`) report no N004 / T022 / T023 / T016 (no
  cascade); `as` of a set is T012.  Messages print a set with its
  variants (`types.error_set_text`); `short_type_name` / `variant_display`
  use its name (`parse.Error`).
* Phase 3d (D-128, D-130): `check_attrs(attrs, allowed)` leaves the
  attributes an item may carry to it (`item_attr_kinds`: `@recursive` on a
  function with a body, `@stack_hint` on an extern fn).  `declare_fn_in_module`
  reads `@recursive(max_depth = N)` (`recursive_attr`: the argument is a
  constant folded by a const-mode `BodyChecker`, `attr_int`) and
  `declare_recursive` checks it: no linear parameter, a result that is an
  error union -- an inferred `!T` set gets the payload-less source
  `StackExhausted` at the attribute, first; an explicit `E!T` is checked by
  `check_recursive_results` once every set is resolved -- and sets
  `HFunction.max_depth` / `recursive_span` (0 after a T032).
  `declare_extern_in_module` reads `@stack_hint(N)` (`stack_hint_attr`) into
  `HExtern.stack_hint` (-1 when absent; 0 is a hint).  An attribute argument
  whose folding reported an error (`attr_int`: the error count grew) reports
  nothing more; a `max_depth` that failed so counts as 1, so the call graph
  sees a breaker (no cascading P006).  `HFunction.name_span` is the declared
  name.
* Phase 4a (comptime, D-135..D-143; `charmi0/comptime.py`, spec 8.1 step 4,
  8.4).  **The interpreter** (`comptime.Evaluator`) walks sema's typed HIR
  with an explicit frame stack (`Frame`: bound locals, a stack of live
  objects and pending `defer`s); control flow and failures are
  `Evaluator.flow` values (`FLOW_*`), dispatch is `expr_table` /
  `binop_table` / `meta_table` (the module-level `EXPR_TABLE` /
  `BINOP_TABLE` / `META_TABLE` of unbound methods, called `f(self, ..)`,
  built once rather than per evaluation, D-253); every `hir` class is evaluated (`EVALUATED_STMTS`,
  `EVALUATED_PATTERNS`) or is C008.  **Values**: Python ints (every
  integer width, `Range`, `comptime_int`), floats, bools, `VOID`, `VAgg`,
  `VEnum`, `VFn`, and handles `VRef` / `VSlice` / `VPtr` into
  `MemObject`s -- frame (dead at its block's or call's end), static
  (read-only: a string literal's bytes, or frozen data) and heap.
  `comptime.Memory` counts live cells (bound `MAX_CELLS`) and is the
  comptime allocator (`alloc` / `free`) under `@comptime_alloc` /
  `@comptime_free` / `@comptime_slice` (`hir.HComptimeBuiltin`, only in
  comptime code, D-138).  Every obligation the CIR checkers prove at run
  time is checked on the values (C009), an extern call or a linear value
  is C001, the quota (`DEFAULT_QUOTA` back edges and calls, and copying or
  creating aggregates at `WORK_CELLS` work per unit, `charge` / `work_of`;
  raised by `@set_eval_quota`), the call depth, the nesting depth
  (`MAX_EVAL_DEPTH`) and the memory bound (frames, the heap and held
  temporaries, `hold`) are C002; a `@recursive(max_depth = N)` function's
  (N+1)-th live activation returns `Err(error.StackExhausted)`
  (`Evaluator.active`) (D-139, D-141, D-144).  f32 values keep their exact
  bits, NaN payloads included (`f32_from_bits` / `f32_bits`).  The fold helpers (`wrap_int`, `fold_int_op`,
  `fold_float`, ...) live in comptime.py; sema imports them.
  **Entry points**: `Checker.comptime_eval(expr, expected, owner, scope,
  site, label)` checks an expression with a fresh `BodyChecker` whose
  `ct_floor` is its root scope, then `finish_comptime` evaluates it (a
  literal needs no interpreter; errors -- or only no-panic obligations,
  placeholder 0 -- skip evaluation) and freezes the value
  (`comptime.Freezer`, D-140) into a `CtResult`; regions of a body
  (`BodyChecker.enter_ct_region` / `leave_ct_region`: `comptime { }`,
  local constants, repeat counts, comptime arguments, run-time calls of
  comptime-only functions, `@set_eval_quota`) call `finish_comptime`
  directly.  `Checker.comptime_body` / `comptime_set_variant` are the
  interpreter's host interface (bodies checked on demand, T018 for one
  being checked; phase 4b adds `memoized` / `memo_entry` / `memo_start` /
  `memo_finish` / `make_nominal`, and D-153 `option_of` / `result_of` for
  `HTypeOp` and `dyn_instance` for `HDynCall`).  A constant's value is a `resolve.ConstValue` (kind
  "value" for aggregates, references, slices, `fn` values;
  `Checker.const_value_hir` makes an aggregate's uses the place
  `HDeref(HStatic(&T))` over one static object per constant).  A comptime
  block's value becomes run-time HIR through `Checker.value_hir`
  (`comptime.to_hir`; T015 for a reference to static data holding a `fn`
  value, D-140).
  **Comptime-only functions** (`FnSymbol.comptime_only`: the result type
  holds a comptime-only type, `contains_comptime_only`) are checked with
  `BodyChecker.ct_all` and never lowered for codegen; **templates** (`FnSymbol.is_template`: comptime parameters)
  are instantiated per call by `BodyChecker.check_template_call` /
  `Checker.instantiate` (key: template link name + `comptime.
  canonical_text` of the frozen arguments; `instances`, `instance_order`;
  the instance's `comptime_binds` are constants of its signature and body;
  depth limit `MAX_INSTANCE_DEPTH`; `note_instance`); signatures and
  bodies are declared / checked on demand (`FnSymbol.sig_state`,
  `body_state`, `Checker.ensure_declared`).  `Checker.evaluations` lists
  every top-level evaluation's site (tests), `HProgram.instance_calls` the
  instance signature of each call (the language server).
  **Linearity and borrows of comptime code** (D-144):
  `Checker.check_comptime_code(hfn, frozen_result)` lowers a comptime-only
  function's body (after `check_fn_body`; errors set `body_errors`) or a
  top-level evaluation (`comptime_unit`: a parameterless `<comptime>`
  function returning the value, its body the expression itself when that
  is a block) with `lower.lower_for_checks` and runs
  `linearity.check_function` and `borrow.check_function` on it before
  `finish_comptime` evaluates it (errors skip the evaluation) -- except
  code `sema.borrow_free_comptime` / `borrow_free_fn` show cannot break
  either rule (literals, static data, local and field reads, arithmetic,
  constructors, calls, `quote`, blocks of `let x = e`; every type
  copyable, no address taken), which is not lowered at all (D-253).  **Run-time
  values of comptime-only types**: `BodyChecker.runtime_value_hir` (a
  run-time call of a comptime-only function, a `comptime` block) and
  `const_to_expr` report C008 for a type that holds a comptime-only type
  other than a bare `comptime_int` / `comptime_float` (whose values become
  literals; a `comptime` block's bare literal value is returned unwrapped
  so it coerces like any constant).  A run-time `@set_eval_quota(n)` stays
  an `HComptimeBuiltin` with `n` as an `HIntLit` (it raises the quota when
  comptime code calls the function).  Instance comptime parameters are
  `ConstValue`s with `is_param` (a pattern name shadows them).
  `Checker.sig_param_spans` (beside `sig_params`, None outside a signature
  and while a constant is evaluated) gives C008 for an earlier run-time
  parameter in a signature's type.
* Phase 4b (generics; D-145..D-152).  **Types as values**: a type in
  comptime code is `hir.HTypeValue` (`BodyChecker.type_value`,
  `check_type_expr`, the `&T` / tuple / `Range` cases of `check_unary`,
  `check_tuple`, `check_call`), a `struct` / `enum` expression
  `hir.HTypeExpr` (`type_expr_value`: the scope and the visible locals);
  in run-time code C008.  `comptime.VType` holds a type in the interpreter;
  `ConstValue` kind "type" in constants and comptime parameters (`const X:
  type = u8`, `type_annotation_ok`); `==` / `!=` on types in `compare_op`.
  A struct with a `type` field is `comptime_only` (`holds_only_types`).
  **Type parameters**: `comptime T: type` is an ordinary comptime parameter
  (`check_template_call`: `type_arg` for a `type` parameter, T001 "expected
  a type"; the key compares types with `comptime.type_key` /
  `Checker.type_keys`; link names from `link_arg_text`, `#k` by
  `spelling_suffix`; `FnSymbol.short_text` names an instance `max(i32)`,
  its error set `max(i32).Error`); the instance binds `T` as a
  `ConstValue` of kind "type" in the `LocalScope` of its signature and body.
  **Type constructors**: a fn whose result holds `type` is comptime-only
  and `FnSymbol.memoized`; the interpreter asks the host (`memoized`,
  `memo_entry`, `memo_start`, `memo_finish`; `CT.MemoEntry`), and a type
  position with literal arguments hits the memo directly (`memo_hit`).
  `Checker.make_nominal` evaluates an `HTypeExpr` (`create_struct` /
  `create_enum` with a name, module, environment and `MemoEntry`; the
  environment's "runtime" constants for locals without values), names it
  like the call (`memo_display`), registers it as the call's result under
  construction (`MemoEntry.partial`), and checks T019 / T021 once no
  constructor runs (`check_pending_types`).  `eval_type` / `type_path` /
  `is_type_like` / `compute_const` take constructor calls (`ctor_symbol`,
  `eval_ctor_call`, cached per (expression, scope, owner) in `ctor_cache`;
  `type_calls` for tools).  **Lazy members**: the fns of a constructed type
  (`FnSymbol.lazy`, `env`) are declared on first lookup and queued by
  `use_fn` (calls, `fn` values) into `lazy_fns`, checked after the bodies
  (`check_lazy_fns`) and emitted in that order; not those of a
  pre-check-only type.  **Pre-check functions** (D-148):
  `run_prechecks` -> `precheck_fn` / `precheck_constructor` ->
  `precheck_body` binds each type parameter to a `types.ParamType`
  (`precheck_binds`, `leading_assert_free`), checks the signature and body
  with `BodyChecker.precheck` (`HOpaque` for members, methods, operators
  and generic calls on `T` values: `opaque_op`, `is_opaque`,
  `tracked_root`; `coerce` of `ANY_FREE`), maps its diagnostics
  (`diagnostics.precheck_errors`, inside the generic's declaration only,
  with `Diagnostics.limit_suspended`) and adds it to `prechecks` when
  nothing was reported or dropped.  `assert_free` is `check_assert_free`
  (C010).  **Instances**: `instantiate` (one chain `instantiating` of
  instance checks and constructor evaluations for the depth limit;
  `instance_chain_notes`) and `note_instance` (`note_instance_errors`).
  `HProgram.structs` / `enums` leave out pre-check-only and comptime-only
  types; `HProgram.prechecks`, `constructed`, `type_calls` are new.
* Phase 4b review (D-153).  **Pre-check context**: `begin_precheck` /
  `end_precheck` raise `Diagnostics.precheck_depth`, so what is reported
  then is `Diagnostic.precheck` (what `precheck_errors` maps or drops);
  real work the pre-check causes runs between `begin_real` / `end_real`
  (`declare_fn`, `check_fn_body` and `eval_const` of a non-pre-check
  symbol, `memo_start` / `memo_finish` of a real constructor call); a
  closure made in the pre-check context is `HFunction.precheck`.
  `run_prechecks` runs before the bodies.  A generic called with a
  `ParamType` gets a signature-only instance (`instantiate(.., body=False)`);
  `opaque_try` / `opaque_coalesce` model `?` / `??` on `T` values;
  `precheck_constructor` makes one pre-check type per exemption set
  (`precheck_type`; `exempt_params`, `assert_free_shadowed`).
  `check_assert_free` makes an `HComptimeBuiltin` "assert_free" with `at`
  (`type_arg_site`).  **Bounds**: `bounded_type` / `type_too_large` (C002
  over `types.MAX_TYPE_PARTS`), argument texts cut by `comptime.clip_text`;
  member link names get `#k` (`declare_fn_in_module`, `member:` keys).
  **Constructors**: `BodyChecker.mark_result` marks the result expression
  (`HTypeExpr.result`, `FnSymbol.result_expr`; `type_expr_locals`), which
  `make_nominal` names after the call and registers as the type under
  construction; other types are `F(u8).struct#k` (`MemoEntry.made`, from
  `FnSymbol.types_made`); a local `const X = struct {..}` in comptime code is
  checked as `let`.  **Types as values**: `value_rooted` /
  `eval_type_value` (`C.t`, `TS[0]` in type positions); in comptime code
  `dynamic_type` (`hir.HTypeOp`) and `dyn_template_call` (`hir.HDynCall`,
  `Checker.dyn_callable`, `dyn_instance`) build types when the code runs.
  `hir_has_error` keeps an evaluation with an error placeholder from
  running; `ast_children` / `mentions_local` find comptime locals in
  arguments.  `HProgram.member_uses` (constants of constructed types) is
  new, for tools.
* Phase 4c (reflection and the comptime constructs; D-154..D-160).
  **Reflection** (`charmi0/reflect.py`: pure functions over `types.Type` --
  `kind_name`, `layout_problem`, the row builders and `cached_list`, which
  keeps one frozen list per type and visibility class in
  `StructType.reflect_cache` / `EnumType.reflect_cache`, tuples in
  `Builtins.structural`; `Builtins` holds the soft built-in types `TypeKind`,
  `Field`, `Variant`, `Decl`, made on first use by `Checker.builtins`):
  `Checker.reflect(member, t, arg, ...)` answers a member (`Reflected`:
  "ok" with a frozen value, "unknown" in the pre-check, "error"), reporting
  N004 / T018 unless quiet; `hides_reflection` (a variant or associated item
  wins), `reflect_view` (the visibility class), `soft_builtin_type`.  The
  hooks: `BodyChecker.check_assoc_value` / `check_assoc_call` (`T.x`,
  `T.has(name)`, `check_reflect_has`), `check_field` / `check_call` for a
  parenthesized compound type and for a `type` value (`reflect_value_member`:
  `hir.HReflect`, answered by `Checker.reflect_dynamic` for the
  interpreter), `check_method_call` (`kind.is_numeric()`,
  `check_is_numeric`), `Checker.eval_type` / `type_path` (the `ast.Field`
  branch, `@This()`), and `Checker.static_path` -- the value of a path over
  data known at check time (a comptime-only constant such as a `comptime
  for` element, a reflection list: `f.name`, `T.fields[1].offset`,
  `f.ty`), used by `check_field`, `check_index` and `type_path`;
  `BodyChecker.static_hir` turns such a value into HIR (C008 for a
  comptime-only one in run-time code).  `Checker.defining` holds the
  structs / enums whose fields or payloads are being evaluated
  (`create_struct`, `create_enum`).  **`comptime if`**
  (`check_comptime_if`, `comptime_cond`): the condition is a comptime
  region evaluated by `finish_comptime`; only the taken branch is checked
  and returned (an `HBlock`; a false condition without `else` an empty
  `void` block); in the pre-check an unknown condition checks both branches
  into an `HIf` on an `HOpaque` (`check_unknown_if`, `ct_unknown`); a call of
  a generic with the pre-check's opaque `T` (`comptime if mem.disposable(T)`)
  is unknown too (`calls_precheck_instance`, D-279).
  **Untaken branches** (phase 4i, D-208): `check_comptime_if` hands the
  untaken branch to `BodyChecker.resolve_untaken` -- also, in the
  pre-check, both branches of an unknown condition, and a `comptime for`
  body no iteration checks (an empty iterable, or one the pre-check skips),
  its pattern bound untyped -- which runs an `UntakenResolver` over the AST
  in the body's scopes (`UntakenScope`s of `UntakenLocal`s for the
  branch's own bindings on top of `BodyChecker.scope`): names in value
  and type positions (`value_name`, `type_name`, `untaken_builtin_name`),
  module paths and the item at their end (`path`, `module_path`, with
  `Checker.check_visible`; D-178's fully qualified paths by
  `resolve.import_by_path`), builtins, `Self` / `@This()`, macro callees
  (a struct-literal-shaped macro call keeps its group: `macro_struct_lit`,
  with `callee_target` / `member_target` finding the function a callee
  names -- also `Gen.mac` / `Self.mac` of a known type -- or "unknown"
  for a member of a type it cannot know, which may be a macro), closure
  captures and `quote` splices; never members (`_.w` of the pipeline
  topic too), struct-literal field names, `.Variant`s, raw groups, and
  nothing is declared, instantiated, evaluated, expanded or read.  After
  an expression statement that may be a macro call (`may_declare`) the
  block's `UntakenScope.macro_made` is set, and in such a block, or below
  a checked block whose statement macro failed to expand
  (`resolve.LocalScope.macro_failed`, set by `BodyChecker.block_stmt`), a
  name the walk cannot find is no N001 (`after_macro`; D-209).  The codes
  follow the taken branch's: N006 for `!a`, T016 for a bare enum-pattern
  name, N005 for a comptime local type named in its own initializer
  (bound "pending" by `type_local`) and for a constant whose value is no
  type (`scalar_const_kind`; a module-level one by the value phase 2
  computed).  `Checker.resolve_untaken`
  points `Checker.diags` at a scratch sink for the walk and keeps its
  errors once per (code, place) of the program (`untaken_errors`,
  `diag_place`), so no pre-check drops them and no instance or iteration
  note is added; `emit_untaken_errors` reports them at the end of
  `run_phases` unless a checked branch reported an error at the same
  place, whatever its code.  `Checker.untaken_use` records each resolved
  name for `HProgram.untaken_uses`, with the innermost branch holding it
  (`UntakenResolver.branch`); `Checker.checked_branch` records the
  branches a checking pass type-checks (a taken branch, an iteration's
  body, both branches of an unknown condition), and the uses in such a
  branch are `HProgram.untaken_checked` (checked code for tools).
  **`comptime for`** (`check_comptime_for`, `comptime_iterable`,
  `ct_pattern_ok`, `bind_ct_pattern`): the iterable is one top-level
  evaluation; the body is checked once per element into `hir.HUnrolled`
  with a `LoopCtx` whose node is the `HUnrolled`, the pattern bound as
  `ConstValue`s (`is_param`); `note_iteration` keeps one error per (code,
  span) with the note "in the `comptime for` iteration `f = x`";
  `BodyChecker.unrolled` counts against `reflect.MAX_UNROLLED` (D003).
  **Builtins** (`check_builtin_call`, `KNOWN_BUILTINS`, `LATER_BUILTINS`):
  `check_this` / `Checker.this_type` (`@This()`: the owner, like `Self`),
  `check_compile_error` (C011, then `ct_stopped`: `check_expr` and
  `check_block` check nothing more of this body; in the pre-check, on a
  known path, `unavailable_linear` -> `HFunction.unavailable_linear`, which
  `precheck_body` turns into "report nothing, check nothing on CIR"),
  `comptime_bytes` (a comptime-known `[]u8`).  For tools:
  `HProgram.reflect_uses`, `this_uses`, `compile_errors`.
* Phase 4c review (D-161).  `Checker.reflect` answers `linear` / `view` of
  a type being defined only when final (`reflect.defining_part`, else
  T018), and reports T021 (`report_too_large`) for a type larger than
  `isize.MAX`; `method_names` decides `Decl.is_method`, and
  `reflect.member_names` / `builtin_member_names` (`INT_VALUE_MEMBERS`,
  ...) what `has` is true for.  **What the pre-check uses is not real
  use**: `precheck_binds` evaluates the comptime parameter types inside
  `begin_precheck` and drops only pre-check diagnostics
  (`diagnostics.drop_precheck_errors`); `use_fn` queues no lazy member while
  `prechecking`; a real instance made while `prechecking` is
  signature-only and `FnSymbol.body_deferred` (left out of the program)
  until a real call finds it (`check_deferred_instance`, with that call's
  notes) or a body needs it (`check_fn_body` clears the flag).  A lazy
  member's notes add the instances whose checking first used it
  (`FnSymbol.first_use_notes`).  `check_alt` routes a `comptime if` to
  `check_comptime_if` (and `check_unknown_if` handles `alt_opt`);
  `static_walk` roots a reflection path at a compound type
  (`compound_type_root`); `const_int_of` folds `-`, `+`, `*`, `/`, `%` and
  static paths; `eval_type` evaluates a `comptime if` and a
  `@compile_error` in a type position (`eval_type_value`); `names_ct_local`
  looks into an array length (`mentions_local`); `select_region` /
  `comptime_local` name a comptime local in a `comptime if` condition or
  `comptime for` iterable (C008).  `HUnrolled.bindings` carries the loop
  pattern's names and types for tools.
* Phase 4d (`@embed_file`, D-162..D-166, D-169; `charmi0/embed.py`).
  `BodyChecker.check_embed_file` (dispatched by `check_builtin_call`; T002
  for another number of arguments or a keyword argument, C004 for a
  non-literal argument, `embed_arg_text`) hands the literal to
  `Checker.embed`: `module_of_file` finds the module whose source contains
  the literal (its span's file), `embed.resolve_path` applies the path
  rules against that module's real directory and its boundary
  (`Checker.embed_boundary`, an `embed.Boundary`; phase 4i, D-206): for a
  module of the package -- its source root (`ModuleScope.root`: an own,
  `[source] path` or `-I` root) lies inside the directory holding
  `charmi.toml` (`SearchPath.manifest.dir`), or it is an entry file
  outside every root inside it -- the package directory or the module's
  own root (`embed.package_boundary`); otherwise its source root alone
  (`embed.root_boundary`: no `charmi.toml`, a root outside the package or
  below a nested `charmi.toml` -- `embed.nested_manifest`, D-209 -- the
  `std` root; an entry file outside every root: its real directory).  A
  module whose real path is outside its boundary embeds nothing; one in
  `EmbedSession.unsaved`, an editor buffer without a file, neither; and
  the per-compilation `embed.EmbedSession` (`Checker.embeds`) reads each
  real path once (`embed.read_file`: `stat`, `open(O_NONBLOCK)`, `fstat`,
  read; C004 / D003 come back as `embed.EmbedRead`s, worded per call by
  `embed.failure_message` and reported once per call site by
  `embed_report`).  Every path a message, the depfile or
  `embedded_files` shows is `Resolved.printed`: the boundary as printed
  (the source root for a file inside it, else the package directory)
  joined with the file's path below its real path, so it names the file
  read (`Boundary.printed`, `embed.printed_below`), with control characters escaped in
  messages (`embed.show`).  The result is an `hir.HStrLit` of
  `str_lit_type(N)` with `origin` the printed path, so nothing downstream
  changes; the interpreter keeps every source of a content's one static
  object in `MemObject.origins` for its messages (`comptime.bytes_name`;
  `HStrLit.shared` carries the further ones through a frozen constant).
  `Checker.embedded` ((printed, real) -> bytes) becomes
  `HProgram.embedded_files` (sorted, `embedded_list`), each checked call
  `HProgram.embed_uses` (for the language server).  `EmbedSession.
  attempted` lists every real path asked for (also failed ones and links
  leading out of the root); `embed.FileCache` lets the language server
  keep bytes across sessions.
* Phase 4e (`Tokens`, `Ast(K)`, `quote`; D-170..D-179; `charmi0/macros.py`).
  **Code values in the interpreter** (D-174, D-177, D-179): `macros.MTok` /
  `MGroup` / `MTokens` / `MAst`; `macros.canonical` (instance keys, through
  `comptime.canonical_text`) covers everything observable -- kind, text,
  `escaped`, `nl_before`, hygiene context and span of each token, the
  delimiter, `AstKind` and spans of each group, an empty value's span, an
  `Ast(K)` by the value it was parsed from and its slots -- memoized per
  object (`key`) and compacted with SHA-256 above `KEY_HASH_MIN`, so a tree
  sharing its groups is keyed in time linear in its distinct objects;
  `tokens_size` / `tree_size` (memoized `size`) give the tokens a walk
  visits, and the evaluator charges `TOKEN_CELLS` per token before it
  walks (`Evaluator.charge_walk`: `to_text`, `parse`, `std.meta.ast`'s
  parses; C002 when over the quota); `display` makes only a prefix of the
  text; `concat` appends in place when the left window ends its list
  (`concat_cost`); spans show files by `SourceFile.value_path`
  (`<std>/meta/ast.charmi` for the standard library, set by
  `resolve.load_module`).
  **Types**: `types.MetaType` (`TOKENS`, `TOKEN`, `GROUP`, `SPAN`) and the
  memoized `types.AstType` per `AstKind` (`types.ast_type`), comptime-only
  and free; `macros.MetaBuiltins` (`Checker.meta`) the per-program enums
  (`AstKind`, `TokenKind`, `Delimiter`, `NodeKind`, free: they join
  `enums`) and comptime-only types (`TokenTree`, `AstChild`, `ParseError`,
  `CallNode`, `BinaryNode`, `FieldNode`); `Checker.soft_builtin_type` names
  them (`macros.META_TYPE_NAMES`; `user_name_exists` lets a declaration
  win; `resolve.SOFT_BUILTIN_NAMES` keeps on-demand imports from supplying
  them), `is_ast_ctor` / `eval_ast_type` make `Ast(K)` in `type_path`,
  `eval_type`, `is_type_like`, `eval_ctor_call` and `check_call`.
  **Macro functions** (`is_macro_decl`, `FnSymbol.macro_params`): every
  parameter `comptime` and of a code type as written
  (`is_code_param_type`), declared as an ordinary comptime-only function
  whose comptime parameters are `HLocal` parameters; other templates whose
  comptime parameters hold code get `Checker.definition_check` (the body
  checked once with unknown comptime constants, `defn_checks` > 0 making
  `finish_comptime` fail silently; `body_errors` after an error).
  `code_callee` / `report_splice_later` give T015 for code used at run time.
  **`quote`** (`BodyChecker.check_quote`): only in comptime code (C008
  elsewhere); `quote_parts` builds `hir.HQuote`'s template -- `HQuoteTok`
  (a `macros.MTok` made once, with `hygiene_ctx()`), `HQuoteGroup`,
  `HQuoteSplice` (`splice_kind`: "tokens", "token", "group", "tree", "ast";
  `report_bad_splice` M004), `HQuoteRepeat` (`quote_repeat`:
  `collect_splice_roots`, `quiet_slice_elem`; each driving root rebound in an
  inner scope to an element local, `new_local`; M004 without one).  **API**
  (`check_meta_method`, `check_meta_field`, `meta_method_type`): `hir.HMeta`
  with an `op` name (`tokens.*`, `token.*`, `group.*`, `span.*`, `ast.*`);
  `push` adjusts the receiver to `&mut` (`adjust_receiver`), `parse`'s `K`
  is a comptime argument (`parse_kind_arg`), the result types come from
  `option_of` / `result_of`.  `for t in toks` is `HFor` kind "tokens"
  (`check_for_each`).  **Intrinsics** (`intrinsic_attr`, `in_stdlib`,
  `declare_intrinsic`, `check_intrinsic_call`; `INTRINSICS`): a body-less
  std declaration whose calls are `HMeta` named after it; `anytype`
  parameters are `types.ANY_VALUE`; `check_intrinsic_sig` compares the
  declaration with `INTRINSIC_SIGS` (T001, then `body_errors`).  **Review
  rules (D-179)**: in the body of a comptime-only function that is no
  template instance (`BodyChecker.late_ct`) `@compile_error` becomes an
  `HComptimeBuiltin` with its message as an argument, reported by the
  interpreter, and `plain_select` checks a `comptime if` / `for` naming a
  parameter as the plain form; `push` needs a mutable place
  (`code_readonly_reason`); a comptime-only function whose signature has an
  error gets `body_errors` (`declare_fn`); a code parameter of a definition
  check is an `HOpaque` of its type (`const_value_hir`); `note_soft_shadows`
  notes an on-demand import that has an item named like a built-in of
  macros; `type_origin` tells apart two types spelled alike in T001.  **Full module paths**: `import_of`
  falls back to `full_path_import` (`resolve.import_by_path`, D-178).
  Constants and comptime parameters of code types reach comptime code as
  `hir.HMetaValue` (`comptime.to_hir`).  `HProgram.comptime_fns` lists the
  comptime-only functions with a body and the instances of comptime-only
  templates, for tools (D-179).
* Phase 4g (interfaces; D-191..D-199).  **Interface values**:
  `Checker.create_interface` (from `compute_const`, `make_nominal`) makes a
  `types.InterfaceType` -- nominal, a `type` value of kind `Interface`,
  with `module`, `env`, `exported` / `package_exported` -- binds the
  constant's value to it first (phase 4h review, D-205: its own member
  signatures may name its view), evaluates its
  embeddings (`eval_type_inner`, which returns
  interfaces; N005 for a non-interface, T018 "embeds itself" for an
  interface still being built: a cycle) and builds its
  member table (`build_members`, `add_member`: embedded tables first, a
  diamond member once, then the own members; C005 for conflicts,
  `check_own_member` for a missing receiver, a `comptime` parameter, an
  untyped constant, `default_const_value` for a default constant, C006 for
  `Self` in it).  `eval_type` reports N005 for an interface in any value
  type (`report_interface_as_type`); `Checker.interfaces` lists them all.
  **Signatures**: `member_sig(m, self_ty, quiet)` evaluates a member with
  `Self` defined in a scope over the interface's `env`, in its module,
  memoized per (declaration, interface, type) in `sig_memo` (`MemberSig`,
  `same_as`; a failed quiet evaluation drops its errors,
  `diagnostics.drop_errors_since`).  **Satisfaction**: `satisfies(t, I,
  ms)` -> `list[Mismatch]` memoized per (interface, type, module) in
  `satisfy_memo` (`satisfy_hits` for tests): `member_mismatch` for a struct
  or enum (declared on demand, visibility from `ms`, the constant rule
  `const_coerces`), `opaque_satisfies` / `opaque_proves` for a constrained
  `ParamType`; `require_satisfies` reports C005 (real even in a definition
  check: `begin_real`).  **Constraints**: `comptime_param_type` gives
  (`type`, interface) for `comptime W: I`; `probe_constraints` /
  `declared_constraint` set `FnSymbol.constrained` and
  `ComptimeParam.constraint` (step 4, or on demand); `check_template_call`
  checks the argument and puts the interface on its `ConstValue`
  (`constraint`); `constraints_for(t, scope)` finds the interfaces a type
  must satisfy where a scope is (an instance's, a default instance's
  `Self`), which `BodyChecker.constrained_member`,
  `check_assoc_visibility`, `Checker.constraint_requires` and
  `default_type_member` use.  **Definition checks**:
  `ensure_definition_checked` -> `definition_check_fn` /
  `check_interface_defaults` -> `check_default_method` ->
  `run_definition_check` (on `precheck_body`: C006 / C005 kept, C003s
  after another error dropped, `FnSymbol.defn_failed` after an error, the
  CIR not checked for a `HFunction.defn_partial` body -- a `comptime for`
  over an unknown iterable).  A constrained type constructor, `pub` or not,
  is checked by `precheck_constructor(sym, True)` (every member); a `pub`
  interface constructor's defaults by `precheck_constructor` too, with its
  type parameters opaque (`check_default_method(.., env_linear, ..)`);
  `ensure_default_checked` checks a default before its first instance, and
  an interface made by a pre-check (`InterfaceType.precheck_only`) has no
  defaults checked of its own; `FnSymbol.late_constraint` (`comptime S:
  Sink(T)`) asks `definition_check_fn` to evaluate the constraint.  **Full
  checks** (D-199): when every comptime parameter is a constrained type
  (`all_params_constrained`, the binds of `definition_check_fn`, always for
  a default method of a real interface), `precheck_errors(.., full=True)`
  keeps every error the check finds as a real one, except the artefacts
  of values it does not know (`Diagnostic.artefact`, reported while
  `Diagnostics.artefact_depth` is positive: `finish_comptime` evaluating an
  `HOpaque`, the C008 of `check_template_call`), which are dropped (the CIR
  is then not checked).  **Closed parameters**: `types.is_closed_param` --
  a constrained `ParamType` or an opaque `W.Item` (`item_param`, linear
  unless `free_items` holds it: a leading `comptime assert_free(W.Item)`,
  `note_free_items`) -- is never duck-typed: `constrained_misuse` reports
  C006 for operators (also `unify_operands`), fields, literals, patterns,
  casts, indexing, `?`, `??`, `*w`, `w(x)`, `for x in w` and member calls
  of an item; `BodyChecker.closed_mismatch` (from `coerce` and
  `index_operand`) reports C006 for a value that would coerce to another
  type (`types.contains_closed_param` / `contains_open_param`).  In the
  body a constrained `ParamType` value has only its interface's members --
  and those of `J` in the branch of `comptime if P.satisfies(J)`
  (`narrowings`, `BodyChecker.narrowed`, `param_member`, `narrow_proves`):
  `constrained_method_call` / `constrained_assoc_call` call
  `member_stub_call` (an `HCall` to `Checker.member_stub`, a body-less
  `HFunction` of the member's signature), `constrained_assoc_value` gives
  an `HOpaque` of the constant's type (or the opaque item type); an unknown
  `comptime if` checks both branches (`check_unknown_if`).  A member
  signature that needs a per-type value with an opaque `Self` (`[Self.N]u8`)
  is no error at the interface (`member_sig` -> `sig_unknown`,
  `sig_known_per_type`).  **Bindings** (D-199): each constrained use a
  definition check resolves is recorded in `Checker.member_bindings` under
  (the generic or default template -- `binding_key`, 0 for a constructor's
  members --, the use's AST node) as a `MemberBinding` (member, the
  parameter's scope key, receiver dereferences, narrowed?);
  `BodyChecker.record_key` / `lookup_key` select the recording check and
  the instances, and `find_binding` / `bound_method_call` /
  `bound_assoc_call` / `bound_assoc_value` resolve the use in an instance
  to the bound type's own member, else the member's default, before any
  built-in method (an associated constant coerced to the member's type);
  the type-based `constrained_member` is only the fallback of an unbound
  use.  **Defaults and explicit calls**: `default_instance(m, t, span)`
  makes one instance per (default declaration, interface, type)
  (`default_instances`, a template per default `default_template`; link
  name `charmi.Writer.write_all(File)`, appended to `instance_order`; none
  after its definition check failed), called by `default_method_call`, the
  bindings and the `check_assoc_call` / `check_assoc_value` fallbacks;
  `check_iface_call` is `I.m(x, ..)` (`receiver_arg`; its argument count
  includes the receiver, `count_receiver`); `default_method_help` is
  N004's help.
  **Reflection**: `check_reflect_satisfies` (`T.satisfies(I)`; `HReflect`
  "satisfies" for a computed type, `reflect_dynamic`); `Checker.reflect`
  answers only `name` / `kind_of` for an interface.  For tools:
  `Checker.iface_uses` (member uses).
* Phase 4h (`dyn I` views; D-200..D-205).  **Types**: `ast.DynType` in a
  type position is `types.DynType(I, mut)` (`Checker.dyn_iface`: the
  interface via `eval_type_inner` -- one still being built is fine, so a
  member signature may name its own interface's view, D-205: `create_
  interface` binds the constant's value before its members are built, as
  `create_struct` does; `eval_constraint_type`, `require_satisfies` and
  `reflect_dynamic` report T018 through `unbuilt_interface` for a
  constraint or satisfaction question on it, and `satisfies` asserts it is
  built --, N005 for anything else, T015 for
  `linear dyn`, None after an interface error); `dyn I` (mutable, affine)
  coerces to `dyn &I` of the same interface (`coerce` -> `HCoerce(kind=
  "view_shared")`; `shared_reborrow` keeps a view place usable), other
  view mismatches are T001 with `view_mismatch_help`.  **Conversions**:
  `BodyChecker.check_dyn_convert` -> `make_view` (`&T` / `&mut T`, also
  `&V` for a view type `V` that satisfies `I`, an all-default interface:
  a view of the view, D-205; C005 through `require_satisfies` unless `T`
  is itself an unconstrained type parameter -- a type built from
  parameters, `Wrap(T)`, is checked at the definition, D-205; a `&mut`
  place is reborrowed, T006 when not unique; `hir.HMakeView` with the
  table `Checker.vtable_for` made, None in a pre-check or definition
  check) or `check_upcast` (`Checker.embed_path`, linear: a failed
  interface is not searched twice; `hir.HUpcast`), `report_dyn_arg` for
  anything else (T001; the help names an upcast only when one exists).  A
  diverging argument makes `HCoerce(dyn I, "never")` (D-205).
  **Calls and constants**: `check_method_call` / `check_field` send a
  view-typed receiver (after auto-deref) to `check_view_call` ->
  `hir.HCallView` (the slot, the member's parameter types and result with
  `Self` the interface's opaque `Self`; `view_operand` checks the unique
  path of a mutable view a `&mut Self` call reborrows) and
  `check_view_const` -> `hir.HViewConst` (wrapped in `HDeref` for a
  constant whose slot points to static data); `report_c007`; C008 in
  comptime code.  `arg_to` reborrows a mutable view place passed for a
  mutable view parameter (D-006).  **Tables**: `Checker.view_layout(I)`
  (memoized `ViewInfo`: a `ViewMember` per member -- signature, slot,
  reason -- and the `types.ViewLayout` it stores on the interface),
  `vtable_for(T, I, span)` (memoized per (interface, type key); embedded
  interfaces' tables first; `table_method`: the type's own method --
  queued by `use_fn` -- or `default_instance`; `table_const`: the type's
  constant or the default, as a literal / `HStatic`, or `HDeref(HStatic)`
  for a slice or aggregate), appended to `vtable_list`
  (`HProgram.vtables`) and the concrete type to `InterfaceType.
  view_types` (the borrow checker's pointee types of a view) once every
  slot is filled (`HVTable.complete`); a table whose making failed after
  an error that does not stop lowering (a default's C003 or folded
  P-code) stays incomplete and out of the list (D-205).  For tools:
  `Checker.view_uses` (`HProgram.view_uses`: each conversion with its
  concrete type and what it borrows, each member used through a view with
  its signature).
* Phase 5a (`test` blocks; D-210..D-215).  **Which tests**: `sema.check(..,
  tests=TestMode(roots, runner))`; `Checker.test_root_order` sorts the
  roots by module path (`test_module_label`), and `collect_tests` (step 3,
  after the module fns) makes one `resolve.FnSymbol` per `ast.TestDecl`
  of a root -- `test_decl` the item, `test_symbol` the link name
  `charmi:test:<module>:<k>`, `decl` a synthesized `ast.FnDecl` named
  `test "adds"` (`test_display`) returning `!void` with the test's body --
  appended to `fn_order`, so `declare_fn_in_module` (which takes the
  link name and sets `HFunction.test_name`), `check_fn_body` and the
  inferred-set machinery treat it like any function; its set is `test
  "adds".Error`.  Without `tests` no symbol is made and
  `check_unread_groups` skips the bodies (`test_items`): `build` / `run`
  never look inside a test.  **The body**: `BodyChecker.check_fn_body`
  checks a test's block with `check_block(.., test_result=ret)`, whose tail
  goes through `test_tail` / `test_value` (no / `void` tail:
  `HMakeEnum(Ok, {})` after it; a tail coercing to the result: returned;
  else T001; a block, an `if` with `else` or a `match` tail passes the
  result on, `check_if` / `check_else` / `check_match(.., test_result=..)`,
  so each branch is a test tail of its own, D-219).  **After the
  bodies**: `check_test_sets` reports T036 for a resolved set holding a
  linear payload other than std.testing's `TestFailed(Failure)`
  (`testing_module` finds std.testing by module path or by the standard
  library's real path, `failure_type` its `Failure`); `build_test_runner`
  (runner mode only) lists `HProgram.tests` (`hir.HTest`) and builds
  `charmi:test_main(index: u32) i32` (`TEST_MAIN_SYMBOL`) as HIR: a
  `match index` with one arm per test -- a by-value `HMatch` of the test's
  call over `Ok` and every variant of its set (`test_case`; `TestFailed`
  binds a `$failure` local handed to `runner_fail`, the others call
  `runner_error` with the variant's name, `runner_call`) -- and a last
  arm giving 2; it is appended to `functions` and set as
  `HProgram.test_main`.  **Reflection** (D-214): `Checker.reflect` answers
  `child` (`CT.VType` of `reflect.child_type`), `MIN` / `MAX` / `BITS`
  (`comptime_int`, `reflect.int_member`) and `signed` (`bool`), N004 where
  `reflect.applies` says so; `eval_type_inner` / `type_path` take `T.child`
  as a type; a constrained parameter has only `reflect.SPEC_MEMBERS`.
* Functions are checked lazily from `main` and `pub` items (spec 8.1); in
  checkpoint 1 simply check every function in the file (phase 2d: in every
  module of the program).

### Mutable slices and run-time intrinsics (phase 5b, D-220, D-222)

* `[]mut T` is `types.SliceType(elem, mut=True)`: affine (`contains_mut_ref`).
  `coerce` makes `&mut [N]T -> []mut T` (an `HMakeSlice` over a mutable
  reborrow) and `[]mut T -> []T` (`HCoerce(kind="slice_shared")`);
  `shared_reborrow` keeps a `[]mut` place usable as an argument.
  `place_mutability` allows `s[i] = v` through a `[]mut T` reached uniquely
  (`unique_reason`); `slice_elem_on_path` looks through it.  `check_slice` of
  a `[]mut T` gives a `[]mut T`; `slice_field` gives `.ptr: *mut T`;
  `get_mut` / `slice_mut` go through `check_get`, which leaves a `[]mut`
  place unmoved (lowering reborrows it).  `for x in s` coerces to `[]T`.
* `RUNTIME_INTRINSICS` (sema.py) lists the std intrinsics callable at run
  time.  `declare_runtime_intrinsic` checks the declaration's shape (its
  `unsafe` and parameter names) and gives it `ANY_VALUE` parameters;
  `check_runtime_intrinsic` checks each call against the fixed signature
  (U001 for the unsafe ones) and makes an `hir.HIntrinsicCall(name, args,
  type_arg)`.  Their symbols are not lowered (`check` skips them when it
  collects the program's functions).  Phase 6f adds the safe
  `crypto.secure_zero(buf: []mut u8) void` (std.crypto.ct, D-370).

### Phase 5g: numeric members, conversions and math intrinsics (D-267..D-271)

* **Reflection members.**  `reflect.MEMBERS` gained `INF`, `NAN`, `EPSILON`
  and `MIN_POSITIVE` (`FLOAT_ONLY_MEMBERS`); `MAX` is shared with the
  integers (`FLOAT_MEMBERS` lists the five).  `reflect.float_member` gives
  the Python float, `applies` says N004 for any other type (and names the
  float constants for an integer's `MIN` ...).  `Checker.reflect` answers a
  float member with a *typed* value (`Reflected("ok", float, t)`, so
  `f32.EPSILON` is an `f32`); the three consumers (`static_hir`,
  `reflect_dynamic`, the language server) need no change.  `member_type`
  says `f64` for the dynamic path.
* **`x.bit_cast(U)`** is `BodyChecker.check_bit_cast_method`, dispatched
  from `check_method_call` before the pointer / meta methods (a user method
  of the same name wins): it makes the same `hir.HBitCast` as `@bit_cast`
  (so lowering, the interpreter and codegen are shared) after restricting
  both sides to integer / float types of one size (T012 otherwise; a
  `Range` receiver is checked against the *undecayed* receiver type).
* **`U.try_from(x)` / `F.round_from(x)`** are `BodyChecker.check_try_from`
  (called from `check_assoc_call` for an integer, float or `bool` type and
  for any `round_from`): integer to integer stays `hir.HIntConvert`; every
  pair with a float is `hir.HNumConvert(kind="try_from" | "round_from")`
  (T001 for the wrong target); a constant integer argument is folded in sema
  (`comptime.num_try_from` / `int_to_float`).
* **Math intrinsics.**  `sema.MATH_INT_INTRINSICS` / `MATH_FLOAT_INTRINSICS`
  are in `RUNTIME_INTRINSICS` (and `INTRINSICS`): `math.count_ones`,
  `leading_zeros`, `trailing_zeros` (u32), `byte_swap`, `reverse_bits`
  (`comptime T: type, x: T`, `T` an integer type) and `float.sqrt`, `floor`,
  `ceil`, `trunc`, `round`, `round_even`, `abs`, `copysign`, `minimum`,
  `maximum`, `fma`.  The float ones are declared with real types
  (`pub fn sqrt(x: f64) f64`, `sqrt_f32(x: f32) f32`): `declare_runtime_intrinsic`
  reads them into the `HFunction` (a parameter or result that is not one
  float type is T001) and `check_runtime_intrinsic` checks the arguments
  against them.  They stay `hir.HIntrinsicCall`; unlike the 5b ones the
  interpreter evaluates them (`comptime.ev_intrinsic_call` ->
  `charmi0/mathfold.py`).

### Phase 5.3: vectors and target features (D-319..D-328)

* **Types.**  `types.VectorType(lanes, elem)` (frozen, structural; `is_vector`,
  `vector_shape_error(n, elem)` -> the T040 rule text or "", `lane_bits`) with
  an explicit `layout_of` rule (numeric N·size, masks ceil(N/8)).
  `sema.is_vector_ctor` recognizes `Vector(N, T)` where no user declaration
  shadows it, `eval_vector_type` evaluates it in type and comptime-value
  positions.  reflect.py: `T.lanes` (`VECTOR_MEMBERS`), `TypeKind.Vector`
  (last, not numeric), the value-member tables (`vector_value_members`).
* **Expressions.**  Every vector operation is one `hir.HVectorOp(ty, span, op,
  args, extra, site)` (`BodyChecker.vec_op`): operators from `binary_op`
  (`vector_binary`, `vector_shift`, `vec_mismatch`), `check_unary`, lane reads
  from `check_index` (`check_vector_index`, site = the index span for P005),
  lane writes from `check_assign` (`check_lane_assign`), methods from
  `check_method_call` (`check_vector_method`; arity table `VEC_METHOD_ARGS`),
  associated functions from `check_assoc_call` (`check_vector_assoc`), `as`
  from `check_cast_value` (`vector_cast`; the scalar path is
  `check_scalar_cast`).  Conditions (`cond_value`) give T041 / T042, `for` /
  `match` T043, `&v[i]` T048 (`check_borrow`), FFI types T049
  (`check_ffi_type`).  A constant vector is `HVectorOp("const", extra=lanes)`.
* **Target features.**  `Checker.target` is the build's `TargetInfo`.
  `fn_target_features(sym)` validates `@target_features` once (T046 / T047;
  `FnSymbol.tf_names`, `tf_foreign`); `fn_extra_features` is what codegen
  adds.  `BodyChecker.features` is the set the body is compiled with,
  `callee_features_ok` the call rule (U001 / T045; a fn value always needs
  `unsafe`, D-329), `table_features_ok` the same for the methods a `dyn` /
  `linear dyn` conversion puts in a function table, `Checker.foreign_value_ok`
  (from `value_hir`) T045 for a comptime value holding a function never
  emitted (`comptime.foreign_fn_in`), `inherit_features` the set a generic
  instance made here inherits (closures do not: they are fn values, D-329;
  `check_main` refuses the attribute on `main`, T047)
  (`FnSymbol.inherited_features`; `instantiate(.., features)` keys and
  suffixes the instance `.tf.<minimal set>`).  `dead_foreign` counts the
  enclosing untaken target regions (an `if` whose condition is a
  `foreign_false` `cpu_has`, a `match target.arch` arm not taken; such an
  `if` gets `HIf.dead_then`).  `check_fn_body` sets
  `HFunction.target_features` / `foreign_target`.
* **Typed intrinsics** (`TYPED_INTRINSICS`: std.target, std.arch, std.hint):
  declared with real types (`declare_typed_intrinsic`), checked by
  `check_typed_intrinsic`; target facts fold to literals / `HMakeEnum` of
  the built-in `TargetArch` / `TargetOs`; a run-time `cpu_has` is
  `HIntrinsicCall("arch.cpu_has", [feature index])`.

### Phase 6a: FFI in sema (D-330..D-338)

* **Types.** `types.StructType` gains `repr_c`, `packed` and `is_union`; `struct_layout_info` lays out C structs
  in declaration order (packed: alignment 1, no padding), unions with every member at 0, and records `offsets`
  (`types.field_offset`, `misaligned_field`).  `types.FnType.c_abi` marks `extern "c" fn(..) R` (`is_c_fn`;
  printed with its prefix); `make_option` gives `?extern "c" fn` the null niche.
* **Unions.** The AST keeps `UnionType`; `sema.union_struct(node)` makes (and caches on the node) an
  `ast.StructType` stand-in with `is_union`, so every struct path (`create_struct`, `eval_type`, `compute_const`)
  serves both.  `union_member_ok` (T020), `union_lit` (T008: exactly one member; `HStructLit.union_member`),
  `check_field` (U001 for a read unless the field expression is `union_write_target`, set by `check_assign` for
  `u.m = x`), `check_struct_pattern` (T016), equality (T007).
* **Attributes.** `check_attrs` accepts `repr` only on a type expression (`repr_attr`), `export` only on a
  function with a body; `link_attr` validates and deduplicates into `link_libs`.
* **FFI safety.** `check_ffi_type(ty, span, is_ret)` -> bool reports through `ffi_problem(ty, as_field,
  visiting)` (code, message, help) and `struct_ffi_problem`, memoized per struct uid in `ffi_memo` once layouts
  are final (`layout_ready`, `kind_complete`).  Extern declarations, `@export` functions, item-level `extern "c"
  fn`s and `eval_fn_type` for a C fn type all use it.
* **C entries.** `c_entry_attrs(sym, hfn, d)` (from `declare_fn`): an item-level `extern "c" fn` (parsed as an
  `FnDecl` with `abi = "c"`, `is_extern = False`) or an `@export` function sets `HFunction.c_abi`, and an export
  `c_symbol` and `is_export`; `check_export_names` (called by `check_extern_names`) is N002, also for a symbol the
  program already uses (charmi0/csyms.py `reserved_reason(name, link_libs, host)`: fixed lists of the start-up's
  C functions and LLVM libcalls, C's `__x` / `_X` names, and on a Linux host the defined dynamic symbols of
  `libc`, `libm`, `libpthread` and each `@link` library, read by a small ELF64 reader from the file
  `cc -print-file-name=libX.so` finds, linker scripts followed; cached per process; D-339).  Naming an extern
  function as a value is `HExternRef`; naming a C-ABI function gives a `FnType` with `c_abi`.  Calls through a C fn
  value require `unsafe` (U001) and promote variadic arguments (D-009).
* **Comptime.** `comptime.ev_extern_ref` gives a `VFn` holding the `HExtern` (a link-time constant, turned back into an `HExternRef` by `to_hir`); calling it at comptime (`ev_call_indirect`) and a union literal / member read are C001 (D-339); `field_offsets` reports the C
  offsets for `repr_c` / packed / union structs.  `reflect.kind_name` gives `Union`.

### Phase 5c: `linear dyn I` (D-235..D-238)

* `types.LinearDynType(iface, alloc)`: compared by interface only;
  `alloc` is std.mem's `Allocator` struct, which every type walk treats
  the value as (it carries the erased box's allocator loans; `is_view`,
  `contains_ref`, `exposes_ref_memory` are true; always linear).  Layout
  `{ data, alloc, vtable }`.  `TypeKind.LinearDyn`.
* The `Box` lang item: `Checker.std_mem()` (std.mem in the program, else
  N009 through `ldyn_alloc`), `Checker.box_elem(t)` (`T` of a
  `Box(T)` made in std.mem), `Checker.ldyn_alloc(span)` (std.mem's
  `Allocator`), `Checker.hides_ref(t)` (the boxed-`T` reference rule:
  `Allocator`, `Box(U)` and `linear dyn` fields are allowed, D-240).
* Borrow checker (D-240): `reaches_raw_ptr`, `ref_pointees` and
  `writable_pointees` treat a `LinearDynType` as a raw pointer to
  `{erased I}` plus its `Allocator`, so call results and call stores keep
  the loans it was built from, like `Box(T)`.
* `Checker.view_layout` also lists the consuming members
  (`ViewInfo.consumers`, `ViewLayout.consumers`; `ViewMember.cslot`;
  reason "consuming_self" for one mentioning `Self` elsewhere);
  `ldyn_has_consumer` reports C007.
* `BodyChecker.check_linear_convert` -> `hir.HMakeLinearDyn` (a subclass
  of `HMakeView` whose `ref` is the moved box); `ldyn_view_convert` ->
  `hir.HLinearDynView` (+ `HUpcast`) for `dyn J(&ld)`;
  `check_ldyn_call`: a consuming member -> `HCallView(consumes=True,
  slot=cslot)`, others -> `check_view_call` on an `HLinearDynView` of the
  auto-borrowed receiver; constants likewise through `check_view_const`.
* `Checker.ldyn_table` fills `HVTable.consumers` with one generated entry
  per consuming member (`Checker.ldyn_entry`: HIR `unsafe {
  Box(T).from_raw(p, alloc) }.unbox().member(args)`), listed in
  `HProgram.functions`.  `HProgram.ldyn_uses` / `iface_uses` are for tools.

### Phase 5e: `@type_of` (D-249; 5e's `.{...}`, D-248, was removed in 5.1c, D-293)

* `sema.UNSUPPORTED_EXPRS` is empty.
* `@type_of(e)` (`KNOWN_BUILTINS`): `BodyChecker.unevaluated_type` checks
  `e` with `ct_floor` cleared (so run-time locals may be named inside a
  comptime argument) and returns only its type; the HIR is discarded, so
  nothing reaches lowering or the checkers.  As a value
  (`check_type_of`) it is `HTypeValue` in comptime code and C008 in
  run-time code; in a type expression `Checker.eval_type_inner` calls
  `type_of_type`, which needs `Checker.type_of_body`, set by
  `BodyChecker.eval_type` while it lends its scope.
* `@field(x, name)`, `@tag_of(r)`, `@payload_of(r, i)` (D-250):
  `check_field_builtin` evaluates `name` (`comptime_bytes`) and checks a
  fresh `ast.Field`; `check_variant_builtin` builds a by-reference
  `HMatch` (one arm per variant returning its index, or variant `i`
  binding `&payload` into `Some`, `_` into `None`), so lowering and the
  checkers see ordinary matches.
* For tools, `Checker.type_uses` -> `HProgram.type_uses`: (span, type,
  "type_of") of each `@type_of(e)`; the language server shows them on
  hover, and a macro-made `@type_of(args)` (fmt's) gives a `fmt` call's
  argument types.
* Link names (D-252): `resolve.link_safe` / `comptime.link_spelling`
  write control characters of an instance's arguments as `\xNN`, so every
  LLVM symbol is one line in LLVM's frame-size report (P007).

### Phase 5.1c: `@satisfies` and variadic macro parameters (D-292..D-294)

* `ast.Param.rest` (`comptime args: ..T`, `ty` the element type);
  `resolve.FnSymbol.rest_error` after an M006 (`Checker.check_rest_params`).
  A template's variadic parameter is bound in `check_template_call`, a macro
  function's is its last HIR parameter (`[]Ast(.Expr)` / `[]Tokens`,
  `check_rest_args`); both build the value with `BodyChecker.rest_value`:
  each remaining argument's code from `Checker.arg_code` -- the original
  trees of an expansion's call (`ast.Call.code_frag` / `arg_slots`, set by
  `macros.Remapper.node`) or the file's tokens lexed again
  (`Checker.file_tokens`, `sema.tokens_within`), with `nl_before` cleared
  outside braces (`sema.paren_level_layout`, D-318: the argument reads as
  the call's `( )` read it), read with `macros.raw_trees`
  in the caller's context --, parsed with `macros.parse_tokens` for
  `Ast(.Expr)`, frozen into a static `VSlice` (`HMetaValue`).
  `mark_groups_read` marks the raw groups inside as read (D-190).
* `@satisfies`: `Parser.parse_const_decl` moves the item form onto a
  `struct` / `enum` / `union` value's `attrs`; `check_attrs(.., type_expr)`
  checks the form (`satisfies_attr_form`, T039); `create_struct` /
  `create_enum` queue each well-formed attribute (`queue_satisfies`:
  type, attribute, module, environment, outermost instantiating call),
  skipping pre-check-only types; `drain_satisfies` runs the queue after
  step 3's signatures, after each outermost `run_comptime` (`ct_runs`) and
  after the bodies; `satisfies_first` runs a type's pending checks before
  `require_satisfies` answers for it.  `check_declared_satisfies` evaluates
  each argument with `eval_constraint_type` in the type's environment and
  module, checks `satisfies(t, I, module)` plus `visibility_mismatches`,
  reports through `report_unsatisfied` (C005) and records
  `declared_failed`; it runs as real work (`begin_real`), never as a
  generic pre-check's, and records each (type, interface) listing in
  `satisfies_listed` (a second listing, in any attribute, is T039; D-295).
  `macros.parse_tokens` nests raw groups again (`lexer.nest_groups`) like
  `parse_code`, so a trailing-group macro call parses as one `Expr`
  argument; `check_unread_groups` reads a variadic parameter's unread
  group as its parameter does (`sweep_param`).
  `UntakenResolver.type_body` resolves the arguments of
  an untaken branch's type.  The language server walks the arguments
  (`Indexer.walk_attrs`, also for a type function's result) and lists them
  on a type's hover (`features.satisfies_names`).
* `borrow_free_comptime` accepts `hir.HQuoteRepeat` over copyable element
  locals and `hir.HIf`, so `fmt`'s instance per call stays on the fast path
  (D-293).

### Phase 5d: `for` over iterators and drains (D-244), `T.copyable`

* `BodyChecker.check_for_each` tries `check_for_protocol` (via
  `for_protocol_kind`) before T001: a type (or `&mut` place, reborrowed)
  with `next(self: &mut Self) ?X` is `HFor` kind `"iter"`; a by-value type
  whose `next(self: Self)` returns an enum `Item(X, Self)` / `Done(D)` is
  kind `"drain"` with `ty` `D`.  The iterable goes into `HFor.hidden` (a
  `var` named `FOR_HIDDEN`, unspellable), and `HFor.step` is the HIR
  `match` on `hidden.next()` (checked from a synthesized `ast.Call`) whose
  first arm binds the loop pattern and runs the body (drain: `hidden =
  rest` first) and whose second arm breaks (drain: with the `Done`
  payload).  `HFor.body` is an empty block.  `check_break` reports L001
  for a value-less `break` out of a drain `for`.  The comptime interpreter
  refuses both kinds (C001).
* `T.copyable` (`reflect.MEMBERS`): `types.is_copyable`; `false` for any
  linear type, an opaque linear pre-check `T` included, "unknown" for other
  opaque types.

## Macros (phase 4f: raw arguments, splicing, hygiene; decisions D-180..D-189)

* **Raw arguments** (`sema.BodyChecker.check_raw_group`): an
  `ast.RawGroup` checked against a `comptime Tokens` parameter is an
  `hir.HMetaValue` of `macros.raw_trees(tokens, ctx)` (explicit stacks;
  balanced groups are `Group`s, unbalanced `(` `[` `)` `]` plain `Punct`s,
  the caller's hygiene context); against `comptime Ast(K)` its
  `macros.parse_tokens` (M001 at the offending token, label at the group,
  `BodyChecker.raw_param` names the parameter); against anything else its
  block (`raw_block`, reporting the parse's kept errors).  A
  `StructLit.raw` is a macro call when its type names a function whose
  remaining parameter takes code (`Checker.struct_macro_call`).  The
  parser makes the paren-less call `name({ .. })` only of a
  struct-literal-shaped group of ordinary tokens that is no struct literal
  (`Parser.parse_parenless`, `flat_raw_group`; D-190).  Every reading sets
  `RawGroup.read`; at the end of sema, `Checker.check_unread_groups`
  checks the groups of code no phase checked (untaken `comptime if`
  branches, uninstantiated generics, unused comptime fns): the callee is
  looked up by name only (`sweep_callee`), and a block / struct-literal
  reading reports its kept errors, an `Ast(.K)` one its M001; a callee
  that depends on a comptime parameter is left alone.  It walks only the
  items with a group sema did not read: the parser lists, per item, the
  groups its parse made (`ast.Module.item_groups`, None for a fragment:
  walk every item; phase 7c, it was a tenth of a rebuild).  When the file has
  syntax errors (sema does not run), `parser.parse` reports the
  struct-literal errors of a paren-less `P { .. }` of a `const` the file
  declares (`Parser.report_struct_fallbacks`).  A token of a group keeps
  its lexical errors in a fragment (`macros.virtual_token`), so parsing it
  as code -- `Tokens.parse`, a splice -- fails there (M001).
* **Expansion** (`Checker.expand_call(call, sym, pos, owner, scope)`):
  the call is checked by a fresh comptime `BodyChecker` over `scope` and
  evaluated once (`finish_comptime`; `Checker.quota_state` hands the root
  expansion's `macros.QuotaState` to `run_comptime`), its `Tokens` /
  `Ast(K)` value charged (`SPLICE_TOKEN_UNITS` per token +
  `SPLICE_UNITS`), stamped with the expansion's context (`macros.stamp`),
  parsed for `pos` ("Expr", "Stmts", "Items", "Type"; `macros.parse_code`
  re-finds raw groups with `lexer.nest_groups`) and given real spans and
  hygiene ids by `macros.Remapper`.  Only a result type written `Tokens` /
  `Ast(K)` makes a macro (`sema.returns_code`); a `?Tokens` / `E!Tokens`
  / `[N]Tokens` result is a comptime-only value (C008 at run time).
  Callers: `BodyChecker.check_call` (expressions; `spliced_expr` expands
  a `for` iterable and an index first, so a macro-made range slices),
  `block_stmt` / `check_block` (statements, the tail),
  `Checker.expand_type` (types, cached per call and scope),
  `compute_const` (`const_macro_call`: brace-argument forms, again while
  the expansion is one), and `expand_macro_items` (module level, first in
  `run_phases`, the modules a module imports first:
  `expand_module_macros`; generated items inserted after the call and
  defined by `define_generated`; a callee nothing defines is N001,
  `unknown_callee`).  Calls in comptime code are values, never expanded.
* **Records**: `macros.Expansion` (id = hygiene context `#id`, kind
  "macro" / "gensym", macro, definition span and module, the outermost
  caller-written call, parent, depth, root, the root's quota and
  `stopped`, `def_owner` the struct or enum whose body declares the
  macro), in `Checker.expansions`; `Checker.expanding` is the stack
  being evaluated (`ident_ctx`, `gensym_ctx`: the interpreter's host
  interface for `std.meta.ident` / `gensym`).  M003 beyond depth 128
  (`report_depth`).
* **Spans** (D-184): a node of an expansion spans its tokens when the
  caller wrote all of them (inside `Expansion.call`), else the call, with
  a `diagnostics.ExpansionLink(macro, origin)` naming the macro whose
  `quote` made the origin token (`Remapper.exp_at`, by the token's
  context: a token an outer macro passed in is the outer macro's);
  `Diagnostics.error` adds the origin label and the note.  A span derived
  from a node's (`kw_span`, a `?`, a capture name) keeps the link whole.
  `@embed_file` resolves a macro-made literal against the link's origin
  file.
* **Hygiene** (D-185, D-190): `resolve.hkey(name, hyg)` keys every local
  entry -- bindings, comptime parameters, local constants, closure
  captures and parameters (`sema.scope_entry`; `resolve.hkey_name` shows
  `tmp#3` as `tmp`); every name lookup of sema passes the name's
  `hygiene`, so `Checker.lookup_name(name, span, hyg)` looks up a
  macro's free names -- in value and type positions -- in the macro's
  module (`lookup_hygienic`, N007 for an item the caller may not see) and
  among generated items (`Symbol.generated`; a gensym-named item is kept
  under `hkey`, `Symbol.gensym`, its link name spelled with
  `Symbol.link_qual` = `hkey(qual, N)` and its type's members' with
  `types.StructType.link_base`).  A macro-made `Self` names the macro's
  own struct (`Checker.self_owner`, `Expansion.def_owner`) unless it is
  inside a type the same expansion wrote (`StructType.hygiene`).  A
  pipeline's topic `_` is hygienic: `_` refers to the nearest `|>` of its
  context (`ast.Binary.hygiene`, `TopicCtx.hygiene`,
  `BodyChecker.topic_of`).
* **Audit** (D-188): `hir.MacroOrigin` on `HBlock` / `HFunction` -- the
  macro whose `quote` wrote the `unsafe` keyword (by the token's context,
  so one an outer macro passed through an inner one is the outer's) --,
  `HFunction.unsafe_blocks`, and `hir.unsafe_sites(prog)` -- the input of
  Phase 7's `charmi audit`.
* **Tools** (D-189): `HProgram.expansions` (call, callee, signature,
  text) and `raw_token_args` for the language server.

## Lowering (HIR -> CIR)

* One `cir.Function` per `hir.HFunction`, same `symbol`.
* Locals: params (`kind="param"`), user bindings (`"user"`), temps (`"temp"`).
  Diagnostic-only fields: `Local.note` (an extra L001 note) and
  `Local.referent` (what a hidden reference temporary points to).
* Expression lowering yields an `Operand` (or a `Place` for place expressions).
  By-value use of a place: `Copy` if `types.is_copyable(ty)` else `Move`.
* `&mut T` used as a call argument where the parameter is `&mut T`, and the
  argument is a place holding a `&mut`: lowered as a reborrow
  `tmp = Ref(place.deref(), mut=True)` and `Move(tmp)` (decisions D-006).
* Method-call receivers: sema gives `HAddrOf(receiver)` (or the `&mut`
  place itself, reborrowed per D-006). Lowering evaluates and borrows the
  receiver first, left to right, as a two-phase `Ref` (`two_phase=True`
  when mutable) that the borrow checker activates at the call (decisions
  D-007, D-048).
* `if`/`match`/`and`/`or` join blocks get `merge_span`; loop headers get
  `loop_span`; the exit block of a `loop` with breaks gets `merge_span = loop
  keyword`.  `??` needs nothing of its own: its `HMatch` (D-111) lowers to
  the discriminant test, the `Some` binding (a move of a non-copyable
  payload), the right-hand side on the `None` edge only, and the join with
  `merge_span` = the `??` token.  A pipeline (D-133) needs nothing either:
  its `HBlock` declares the hidden `_` like any `let` in a block (the CIR
  local is a user local named `_` with `Local.topic`), and ends it at the
  `|>` (`end_span`), where L001 / B003 for the topic are reported.
* Scope exit protocol: see `cir.py` module docstring (StorageLive/Dead,
  Discard, Destructure). Early exits emit StorageDead for all locals of all
  scopes being exited, innermost first, with the exiting expression's span,
  *after* the return/break value has been evaluated into a temporary.
* `HLet(HPatStruct)`: evaluate init into a place (a temp if not a place);
  for each field pattern: `HPatBind` -> `Assign(local, Use(Move/Copy(place.field(i))))`;
  nested struct pattern -> recurse; `HPatWild` -> nothing; then
  `Destructure(place)`.
* `HExprStmt(e)`: lower `e`; if it produced a value operand, `Discard(op)`.
* `HLet(HPatTuple)` lowers like a struct pattern (`lower_destructure`:
  bind/recurse per element, then `Destructure`).
* Phase 2a: `HTupleLit`/`HArrayLit` -> `MakeAggregate` (operands evaluated
  like struct-literal fields), `HArrayRepeat` -> `RepeatArray`, `HIndex`
  -> a `ProjIndex(i)` place (or a temporary + projection for a value
  base), `HMakeSlice` -> `MakeSlice(ptr, start, len)` over the reference
  operand, `HRawAddr` -> `RawAddr(place)`, `HBitCast` -> `BitCast`,
  `HCoerce("ptr")` -> `Cast`. Tuple `==`/`!=` is expanded into per-element
  `BinOp`s joined by `and`/`or` (D-059); CIR `BinOp` never sees a tuple.
* Phase 2b (D-068, D-070): `HMakeEnum` -> `MakeEnum`.  `HMatch` lowers the
  scrutinee once (a place by value or by reference, or a temporary), then
  per or-free alternative a chain of tests (`Discriminant` + `eq`, `eq` for
  literals, branching to the next alternative) and the binding code
  (`bind_pattern`), then a jump to the arm body; all alternatives of an arm
  initialize the same pre-declared binding locals; the last alternative of
  the last arm is not tested (exhaustive).  By value, a non-copyable
  payload is moved out whole (`Move(e.<k>)`, consuming `e`), an enum
  variant with a copyable or no payload is consumed by `Destructure(e,
  variant=k)`, a linear value under `_` is `Discard`ed (L006); by
  reference, bindings are `Ref`s.  Test and binding reads of the
  scrutinee carry its span.  `HIndexGet` / `HSliceGet` / `HIntConvert` /
  `HCheckedArith` become explicit range tests around `IndexRef` /
  `MakeSlice` / `Cast` / `OverflowOp`, joined into an option temporary.
  Phase 3a (D-114, D-116): an integer `+ - * / % << >>` or negation from
  the source carries a `cir.OpSite` (`lower.op_site`: the operator token,
  the operator as written -- `+=` for a compound assignment -- and sema's
  help), its no-panic obligation for the range analysis; operations
  lowering creates itself carry none (safe by construction).  `HIntOp`
  becomes control flow the analysis sees through: `saturating_*` an
  `OverflowOp` whose overflow edge stores the bound passed, a wrapping
  shift an `and` with `bits - 1` then the shift, `min` / `max` / `clamp`
  comparisons selecting into a temporary (`select_by`).
  `let` patterns go through the same `bind_pattern` (no tests).
* Phase 3b (D-119, D-120, D-122): `lower_place(e, mut)` -- an element that
  is not a static constant one (`_static_index`) is `element_place`: the
  index first, then the slice (`ptr`) or a borrow of the array
  (`array_ref`: `&mut` when `mut`, or the element reference of an outer
  index itself), an `IndexRef` with a `cir.BoundsSite` (none when sema
  reported P005), and the place `*r`.  `mut` is set for assignment targets,
  `&mut` borrows, reborrowed `&mut` arguments, `*mut` raw addresses and
  `mut` matches, and passes through a `&mut` dereference.  Values read
  through an element reference are copied into a temporary at once
  (`read_dyn`); a by-value `match` / `let` destructuring of such a place
  matches that copy.  `HSubslice` is `lower_subslice` (`len = end -%
  start`, wrapping because it precedes the obligation that makes it exact,
  then a `MakeSlice` with `end` and a site).  `HCoerce("range")` is a `Cast`
  (with a site when `checked`); a `Range` loop variable is bound by a
  `Cast` of the counter; literal patterns on a `Range` place compare its
  base integer.
* Phase 3c (D-124): `hir.HErrWiden` is `lower_match(widen_match(e))`: a
  by-value `HMatch` built on the fly (fresh `$payload` / `$ok` / `$err`
  HIR locals) with one arm per variant of the source error type, each
  rebuilding the set's variant of the same name (`set_variant`) with the
  payload moved; `Result(T, E)` into `Result(T, S)` matches `Ok` / `Err`
  and widens the error; a source without variants has no arm (the empty
  match: an infinite loop, D-051).  `hir.HErrorName` is a `MakeEnum` of the
  variant `set_variant(ty, name)`.
* Phase 4a (D-140): `hir.HStatic` (read-only static data computed at
  compile time, ``ty`` `&T` or `[]T`) lowers to `cir.Const(obj, ty)` whose
  value is the frozen `comptime.MemObject`; an aggregate constant used at
  run time is the place `HDeref(HStatic(&T))`, lowered through a
  temporary holding the pointer like any dereference; a frozen `[]T` is
  `HMakeSlice(HStatic(&[N]T), start, len)` (constant bounds, D-144).  A
  run-time `@set_eval_quota` (`hir.HComptimeBuiltin`) lowers to nothing;
  the allocator builtins never reach `lower_program` (C008 outside comptime
  code).
* Phase 4a (D-144): `lower_for_checks(hf, frozen_result)` lowers comptime
  code for the linearity and borrow checkers only (`ProgramContext.
  check_only`): a callee outside the program is a signature-only stub
  (`new_function_builder`), an allocator builtin uses its arguments and
  yields an opaque `Const`, a `comptime_int` / `comptime_float` coercion is
  a `Cast`, an error-set variant that is not resolved yet is 0, and no
  `@recursive` prologue is emitted.  With `frozen_result` (a top-level
  evaluation) the function's `frozen_result` is set and the locals of its
  outermost block are recorded in `frozen_locals` (their `StorageDead`s are
  still emitted, for L001).  It builds the `match` of only the body's own
  `HErrWiden`s (`widen_body`: those under the body, then those the built
  matches contain), not the program's (`widen_all`, which `lower_program`
  keeps): one comptime body per `comptime` expression and comptime-only
  function made that quadratic (examples/minecraft on std.wire: 3.7 GB).
* Phase 4b (D-145, D-147, D-148): `hir.HTypeValue` / `HTypeExpr` lower to
  an opaque `Const` of type `type` (comptime code, `check_only`, only);
  `hir.HOpaque` (pre-check functions only) to a `Call` of a fresh stub whose
  arguments are a shared `Ref` of each read place and each moved value,
  then a `cir.Forget` of the receiver place (`lower_opaque`).
  `lower_program` lowers `HProgram.prechecks` with `lower_for_checks` into
  `cir.Program.prechecks` and checks that every link name is unique
  (`check_link_names`, I001); `cir.Function.instance_notes` /
  `debug_name` come from the `HFunction`.  D-153: `hir.HTypeOp` /
  `HDynCall` (comptime code only) use their operands and are an opaque
  `type` `Const`; `p.read()` (`HDeref.raw_owned`, no place) is one `Assign`
  marked `raw` moving the pointee into a temporary (`lower_raw_read`), and
  `p.write(x)` (`HAssign.raw_owned`) one `Assign` marked `raw` into `*p`.
* Phase 4c (D-156, D-157, D-159): `hir.HUnrolled` is `lower_unrolled`: its
  blocks one after the other, no back edge and no loop header; block `k`'s
  `continue` target is the start of block `k + 1` (past the last: the exit),
  `break` goes to the exit (`merge_span` = the `comptime for` keywords);
  each iteration starts in a block of its own and every block lowered for
  it gets its label in `cir.BasicBlock.iterations` (after the labels of
  loops nested in it; D-161).  `hir.HReflect` (comptime code, `check_only`)
  uses its operands and is an opaque value; `HComptimeBuiltin`
  "compile_error" (only in check-only CIR: a pre-check function, its
  closures, comptime code) and "compile_error_at" (comptime code, after
  using its operands; phase 4f, D-188) end their path with
  `cir.Unreachable(span, compile_error=True)`, which
  `linearity.check_terminators` accepts like one after a never-returning
  call (D-161).
* Phase 4e (D-172..D-174): `hir.HQuote` / `HMeta` / `HMetaValue` (comptime
  code, `check_only`, only) are uses of their operands and an opaque value
  (`lower_quote`, `lower_quote_parts`: a repetition uses its drivers, binds
  its element locals to opaque values in a scope of its own around its
  parts); a `push` receiver is a `&mut` borrow, so the borrow checker sees
  it.  `HFor` kind "tokens" uses its iterable and loops over an opaque
  length, binding each element to an opaque `TokenTree`.
* Phase 3d (D-127, D-129): `FunctionLowerer.unsafe_depth` counts the
  `unsafe { }` blocks around the code being lowered (a deferred block is
  lowered with the depth where it was written, `ScopeEntry.unsafe_depth`;
  the call function of a closure written in `unsafe` code,
  `HFunction.unsafe_context`, starts at 1); every `Call` lowered inside one
  has `in_unsafe`.  An `@recursive` function
  (`Function.max_depth` from `HFunction.max_depth`) starts with
  `lower_recursion_prologue`: `%ok = EnterRecursion(N)`, a branch to the body
  or to a block that makes `Err(error.StackExhausted)` (the error type's
  variant by name, `set_variant`), ends the parameters' storage and returns
  it.  `ExternFn.stack_hint` / `span` come from the `HExtern`.  A function's
  address (`HFnRef`) is a `Const` whose `span` is the reference's (where
  P006 says the address is taken).
* Struct and tuple patterns record each `_` part in `Destructure.wild_spans`
  (field index -> the `_`'s span), so a linear part left to `_` is L006 at
  that `_`, once per arm, while the other reads and moves of a match
  scrutinee keep the scrutinee's span.
* Phase 2c (D-079, D-080): `HFor` evaluates the iterable (or both
  bounds, left to right) once, inside a hidden scope pushed around the
  loop; a `usize` counter temporary (the range type for ranges) is tested
  in the header (`loop_span` = `for` keyword) against the length (`N`, the
  slice's `len` copied once, or the upper bound) and incremented in a latch
  block, which is the `continue` target (`LoopContext.continue_depth`
  keeps the hidden scope alive across `continue`; `break` leaves it).  The
  per-iteration bindings live in a scope between the hidden scope and the
  body block.  Elements: ranges bind the counter; by-value arrays take
  `TakeElem(holder, counter)` -- a copyable array is copied into a
  temporary holder, a non-copyable one is moved into a scoped `kind="user"`
  holder named after the source (with a `Local.note` for L001) that the
  normal exit (the header test failing) ends with `IterEnd` before its
  StorageDead; views bind through `IndexRef(&T, src, counter)`, `&mut`
  loops through `IndexRef(&mut T, <fresh reborrow of the hidden &mut>,
  counter)`, using `bind_pattern` in the HIR `mode`.  The exit block has
  `merge_span` = `for` keyword.  The hidden reference of a view or `&mut`
  loop gets `Local.referent` (the source-like name of its referent, `xs` /
  `*r`) from the `Ref` that made it, for diagnostics (D-083).
* Phase 2c (D-081): lowering scopes are lists of `ScopeEntry` (a local or
  an `HDefer`) in declaration order; `HDefer` only appends its entry.
  `exit_scopes` walks each exited scope backwards emitting `StorageDead`
  for locals and lowering a fresh copy of each deferred block
  (`lower_deferred`), so every exit -- block end (after the tail value is
  stabilized), `return` (after its value), `break`, `continue`, `?` -- has
  the defers' code inline, innermost scope first, reverse declaration
  order.  Sema's T024 guarantees a deferred block ends where it began, and
  T025 that a nested defer inside a deferred block is only lowered at the
  normal end of its block, so the copies cost at most (exits x pending
  defers) source-sized blocks, never exponential in the nesting (D-082).
* Phase 5.1 (D-290): an `HErrDefer` appends a `ScopeEntry` with
  `errdefer` set.  `exit_scopes(depth, span, error_exit)` lowers it only
  at an error exit (`lower_return` passes `HReturn.error_exit`, which sema
  sets on D-071's `?` / `try` returns, `return Err(..)` and `return None`
  of a `?T` function), in the same backwards walk as the defers
  (`lower_errdeferred`): `ErrDeferBegin(id, places)` (the `named` places
  lowered) ends the current block with a `Goto` to a fresh block, the
  call is lowered there (its value discarded with `Discard(errdefer=True)`),
  and `ErrDeferEnd(id)` jumps to a fresh block where the exit goes on;
  `begin.region` / `begin.after` delimit the copy's blocks.  Every copy of
  one errdefer reuses the temporaries and scoped holders the first copy
  made (`errdefer_pools`, `pooled_local`): the copies are on disjoint
  paths and ask for the same locals in the same order, so the locals grow
  with the errdefers, not with the copies.  The `StorageDead`s of an error
  exit carry `error_exit` (the L001 help suggests `errdefer`).
* Phase 2e (D-090, D-092): `HFnRef` is `Const(<cir.Function>, FnType)`;
  `HCallIndirect` evaluates the callee then the arguments (`lower_args`,
  so a callee place is copied into a temporary first) into a `Call` with
  `func` None and `callee` set.  Closures need nothing special: the literal
  is a `MakeStruct` (borrow captures are `Ref`s), the call function is an
  ordinary function.  The call function of a linear closure is marked
  `Function.callable_once`; a call of it whose receiver is a place passes
  `Move(place)` directly in the `Call` (after the other arguments), so a
  second call is L009 at that call.  A desugaring local
  (`hir.is_internal_local`) becomes a `"user"` local without a name (the
  checkers call it a temporary), or, when a `let` moves a user local (or a
  field of one) into it, takes that local's name and declaration span
  (`name_internal_local`, as `hold_in_scope` does for call arguments,
  D-049, D-095).
* Phase 4h (D-202): `ProgramContext.vtable` makes one `cir.VTable` per
  `hir.HVTable` (in `HProgram.vtables` order, before the functions are
  lowered; `table_const` turns each constant into a `cir.Const`).
  `HMakeView` is `lower_make_view` (the reference through `lower_args`, so
  a `&mut` place is reborrowed, then `MakeView(ref, table, ty)`; the table
  is None for an incomplete `HVTable` only when `ProgramContext.
  errors_reported`, the program then being checked but never compiled,
  D-205, else LowerError);
  `HCallView` is `lower_call_view`: `view_value` reborrows a mutable view
  place as `Ref(*w, mut)` into a view-typed temporary (a two-phase receiver
  for a `&mut Self` method; `ref_into_temp` accepts a view type), copies a
  shared one, then the arguments, then `Call(dest, None, [view] + args,
  slot=ViewSlot(..))`; `HViewConst` is `ViewConst(place, index, ty)` (a
  value is materialized first); `HUpcast` is `Upcast(view_value(..),
  path, ty)`; `HCoerce` "view_shared" is `Ref(*w, False)` for a place, else
  a `Cast`.  `is_reborrow_arg` covers a mutable view place passed for a
  mutable view parameter.
* Unreachable code after a diverging expression is lowered into a fresh block
  with no predecessors (dropped from `reachable_blocks`).
* Evaluation order, temporaries and the remaining details (receiver
  detection, scoped holders for pending linear temporaries, `and`/`or`
  merge span from `HBinary.op_span`): decisions D-043.
  `tests/unit/test_lower.py` has an invariant checker (`Verifier`) for the
  protocol that every lowered function is run through.

### FFI (phase 6a, D-332, D-333)

`HFunction.c_abi` / `c_symbol` are copied to `cir.Function`.  `HExternRef` lowers to `Const(ExternFn)`.  A union
literal is `cir.MakeStruct` with one operand and `union_member` (the member's index; -1 for a struct); a union
member place is an ordinary `Field` projection (codegen bitcasts the base pointer).

### Vectors (phase 5.3, D-319)

`lower_vector` turns an `HVectorOp` into `cir.VectorOp(op, ty, args, extra,
site)` (an `Rvalue` beside `Intrinsic`; the checkers treat both alike).  The
ops in `VECTOR_CHECKED_OPS` are lowered as control flow by
`vector_checked`: `load` / `store` test `at + N <= len` without overflow,
`checked_*` branch on `overflows_<op>` / `div_ok` / `convert_ok` and build
the `?V` (`option_result`), `get` tests the index.  A lane write is
`place = insert(place, i, x)`.  An `HIf` with `dead_then` lowers only its
`else`; `hint.unreachable` is `cir.Unreachable(span, False, hint=True)`.
`Function.target_features` / `foreign_target` are copied from the
`HFunction`.

### Run-time intrinsics and slice reborrows (phase 5b, D-220, D-222)

* `HIntrinsicCall` lowers its arguments like call arguments (`lower_args`)
  and emits one `cir.Intrinsic(name, ty, args, type_arg)` into a temporary;
  `mem.from_raw_parts[_mut]` emit a `cir.MakeSlice` instead.
* A `[]mut T` place used as a reborrow (an argument for a slice parameter,
  the base of an element access, a subslice, `get` / `slice` / `get_mut` /
  `slice_mut`: `is_reborrow_arg`, `slice_operand`, `slice_base_tys`) is
  `Ref(*s)` typed as a slice -- mutable when the use is.  `slice_shared`
  is `Ref(*s)` typed `[]T`.

### Numeric conversions (phase 5g, D-269)

* `HNumConvert` "round_from" is one `cir.Cast` (`sitofp` / `uitofp` /
  `fptrunc` / `fpext`).  "try_from" is explicit control flow
  (`lower_num_convert`): float to integer tests `x >= MIN` and `x < 2^bits`
  (exclusive upper bound, a power of two, exact in the float; `inf` for an
  `f32` that cannot hold it), converts with a `Cast` (codegen `fptosi` /
  `fptoui`, only in the in-range branch) and compares `sitofp` of the result
  with `x`; an integer into a float skips the tests when the integer has at
  most 24 / 53 bits, otherwise converts, tests the rounded value against the
  bound and converts back; `f64` to `f32` compares `fpext(fptrunc x)` with
  `x` (NaN passes).  The range analysis has no fact for a float-to-integer
  `Cast`, so the result has its type's bounds.
* `x.bit_cast(U)` lowers as `@bit_cast` (`cir.BitCast`).

### `linear dyn` (phase 5c, D-237)

* `HMakeLinearDyn` -> `cir.MakeLinearDyn(box, table, ty)`;
  `HLinearDynView` -> `cir.LinearDynView(&ld, None, ty)` (both subclasses
  of `cir.MakeView`, so the checkers need no new case).  A consuming
  `HCallView` moves its receiver (`lower_args`) and emits a view `Call`
  whose `ViewSlot.consumes` is set.  `lower.Context.vtable` copies
  `HVTable.consumers` into `cir.VTable.consumers`.  The call graph adds an
  edge from a consuming call to every reachable table's entry in that
  slot, and a reachable table reaches its entries.

### `for` protocols (phase 5d, D-244)

* `lower_for_protocol`: a hidden scope holds `HFor.hidden` (bound from the
  iterable; its CIR local is named "the iterator" / "the drain", the drain
  with a `note` naming `pop` / `remove` and `drain_each`); the header block
  (`loop_span`, the `continue` target) lowers `HFor.step`, then jumps back.
  `break` / `return` / `?` exit the hidden scope (L001 for a live drain);
  the drain's `Done` arm breaks with the loop's value into the result
  temporary.

## CIR checkers

Phase 5.1 (D-290): linearity.py runs first and owns the `errdefer`
markers.  At `ErrDeferBegin` (`errdefer_begin`) it reads the states of the
copy's `places`: every obligation node `LIVE` (or no place) -- the copy
runs; none -- it is disarmed (`FnState.skipping` = its id, part of the
lattice: the instructions and terminators up to its `ErrDeferEnd` are
skipped; a join of differing `skipping` values drops it, transiently);
a mix or a partly moved place -- L012 at `exit_span`, the named locals put
in conflict, the copy skipped.  The reporting pass records each copy's
decision (`errdefer_runs`); `finish_errdefers` then deletes the disarmed
copies (begin block `Goto(after)`, region blocks emptied to
`Unreachable`) and removes every marker.  borrow.py, ranges.py, the call
graph and codegen therefore see plain code; they treat the markers as
no-ops anyway, and `cir.fmt_inst` prints them (`errdefer_begin #k (..)`,
`errdefer_end #k`) for `--dump-cir`, which prints the program after the
checkers.  A `Discard` with `errdefer` set (an errdefer call's result) is
never L006 here: sema reported a linear one.  A diagnostic reported in a
copy's blocks (`copy_exit`: block id -> `exit_span`) gets a secondary
label "the `errdefer` runs at this error exit".  `cir.Local.held` marks
the named holder `lower.hold_in_scope` moves a user local into while a
call or literal it is an operand of is still built (`take(a, step()?)`);
L001 at an error exit for such a holder explains that an `errdefer`
naming the local does not cover it.

Phase 4h (D-202, D-203): views need almost nothing new.  linearity.py:
a mutable view is affine (`contains_mut_ref`), so a moved one used again
is L002; `MakeView` / `Upcast` use their operand, `ViewConst` reads its
place; a view call's view is its first argument.  borrow.py: `MakeView`
and `Upcast` hold their operand's loans, `ViewConst` none; the reborrow
`Ref(*w)` is an ordinary loan on the place `*w` (type
`types.ErasedType(I)`), so it freezes `w` while it lives; the erased type
stands for each of the concrete types of the interface's tables
(`InterfaceType.view_types`): `ref_pointees` of a view is it (and what
those types point to), `has_component` / `_reaches` ask each of them,
`reaches_mut_ref` is true for a mutable view, and the result of a view
call holds every loan of its view (`call_result_loans`).  ranges.py:
the new rvalues carry no integer facts; the view call's two-phase reborrow
kills `*w` like any `&mut` receiver.  callgraph.py: a view call is an edge
to the function in its slot of every table of its interface
(`Program.vtables`), a function stored as a table constant is
address-taken.

**linearity.py** (spec 4.3): forward dataflow per function over reachable
blocks. State per *tracked* local (linear or affine type) and, for struct
and tuple locals, per field path, and for arrays of non-copyable values
(up to `types.MAX_TRACKED_ARRAY_LEN` elements) per element (`ProjIndex` is a
path element like `ProjField`, D-057): `Uninit`, `Live`, `Moved`,
`Partial(moved paths)`.
Opaque nodes (arrays of more than `MAX_TRACKED_ARRAY_LEN` non-copyable
elements, nesting deeper than `linearity.MAX_NODE_DEPTH`) have no child
nodes: assigning a strict part needs the node `Live` (L002) and changes no
status (L005 for a linear part); moving a strict part of one holding
linear values is D003 (D-064).
`Destructure` reports the live linear parts it would drop grouped by the
`_` that left them (`wild_spans`), else at its own span; with
`drain_item` (a drain `for`'s hidden `Item(x, rest)`, from
`HPatTuple.drain_item`) a `_` loop variable is reported as the drained
element (D-246).
Join of differing states: L004 at loop headers (back edge disagrees with
entry), L003 elsewhere (at `merge_span`); after reporting, the joined state is
an error-suppressing `Conflict`. `Moved` and `Uninit` join silently. A Move of
a non-Live place: L002. Assign to a Live linear place: L005 (an Assign
directly after `StorageLive` is initialization). StorageDead of a (partly)
Live linear local: L001. `Discard`/`Destructure` of linear Live parts: L006.
Affine locals (`&mut T`) get L002 on use-after-move but no L001/L003/L004/L005.
Enums are leaf nodes (D-070): a payload place `e.<k>` is part of `e`'s node
(reads need it live; moving a non-copyable payload out consumes `e`);
`Destructure(e, variant=k)` consumes an enum whose variant `k` has a
copyable or no payload, anything else is a contract violation (I001);
`Discriminant(e)` is a read.
`TakeElem(a, i)` (a by-value `for` loop, D-080) needs the holder `a` live
and changes no state; `IterEnd(a)` marks it consumed with no L006.
A `Call` reads its `callee` operand (an indirect call, D-090); the first
argument of a call to a `callable_once` function (a linear closure's call)
that is no longer live is L009 instead of L002 (D-092).  `place_name`
renders `(*self).x` / `*(*self).x` in a closure's call function as the
capture `x` (`closure_capture`).  The nodes inside a closure value (its
hidden captures) are shown as the closure (`Node.display` / `shown_ty` of
the closure, `Node.in_closure`): L001 / L003 / L004 / L006 name `c`, never
`c.t`, and their help says to call it (D-096).  L001
for a holder with a `Local.note` reports that note instead of the
still-holding list (which elements remain is only known at run time); L001
for a pipeline's topic (`Local.topic`) at its `|>` says that the right-hand
side must consume `_` (D-133), and to pipe a borrow `&t |> ...` when the
left operand was the place `t`; an L002 whose "consumed here" is a topic's
left operand (`_FnChecker.topic_spans`) says the value was moved into the
pipeline (D-134).

Phase 4b (D-148, D-150, D-153): `check_program` first checks
`cir.Program.prechecks` in pre-check mode (`Diagnostics.precheck_depth`):
every L-code is one C003 (`precheck_errors`), everything else is dropped;
then the functions, adding an instance's `instance_notes` to the errors
found in it (`note_instance_errors`, also in ranges.py).
`cir.Forget(place)` (pre-check functions only) puts the local into the
error-suppressing conflict state; the borrow checker ignores it.  Phase 4c
(D-156, D-161): an error linearity.py, borrow.py or ranges.py reports in a
block with `iterations` (an unrolled `comptime for`) is reported once per
(code, span, message) of the function, with one note per label, "in the
`comptime for` iteration `f = x`" (`diagnostics.iteration_notes`, the
checker's `cur_block` and `unrolled_seen`; an L002 there is never L004).  In an
`Assign` marked `raw` (`p.read()` / `p.write(x)`), a place whose last
dereference is of a raw pointer (`linearity.in_raw_memory`) is memory the
pointer owns: moving a linear value out of it is no L011 and assigning one
into it no L005 (D-150, D-153); `*p` and `*p = x` keep both.

Both checkers also run, from sema, on comptime code lowered by
`lower.lower_for_checks` (`check_function(fn, diags)` per function, D-144);
such a function is never codegen'd.  For a top-level evaluation
(`Function.frozen_result`) the borrow checker reports no B004 (its result
is frozen, so it may borrow the frame) and no B003 at the `StorageDead` of
a `Function.frozen_locals` local (the outermost block's locals live until
the result is frozen).

**borrow.py** (spec 4.4, simplified NLL): loans are created by `Ref`
rvalues; a forward may-hold analysis tracks which loans each local may hold
(copy/move of a reference propagates; a call returning a reference holds the
union of its reference arguments' loans; assignment kills); a backward
liveness analysis gives live locals; a loan is live at a point if a live local
may hold it. Access checks at each instruction against live loans on
overlapping places of the same base local:
* read/copy of the place, or shared `Ref`, while a **mut** loan is live: B001
* `Ref(mut)` while a **mut** loan is live: B001; while a **shared** loan is live: B002
* assignment while a mut loan is live: B001; while a shared loan is live: B002
* move of a **linear** place while any loan is live: L008; of a non-linear
  (affine) place: B002
* StorageDead of a local with a live loan: B003
Accesses *through* a reference (places with `ProjDeref` based on the
reference local) are not accesses of the borrowed local.
`MakeSlice` holds the loans of its pointer operand (a slice borrows like
the reference it was made from, D-058); `RawAddr` (`.ptr` of an array) and
casts to raw pointers create or keep no loan and are checked as reads.
`MakeEnum` holds its payload's loans, `IndexRef` (`xs.get(i)`, `for`
loops) those of its pointer, `Discriminant` is a read; `TakeElem` is a
read (a move for non-copyable elements) of the holder and its result holds
the holder's loans; `IterEnd` is no access; a payload place `e.<k>` overlaps `e`
(prefix rule) and the binding `Ref`s of a by-reference `match` are ordinary
loans (D-069).
References that may leave the function (decisions D-047, D-097): each
reference-carrying parameter holds its own pseudo-loan EXTERNAL
(`Loan.param`); storing through a reference that holds one puts the
stored loans into always-live outside memory (SINK); a call
may store argument loans through any `&mut` reachable from an argument, at
any depth (`call_stores`, refined by D-093): every loan the argument holds
whose place could hold a reference to a stored loan's place receives it,
outside memory too if a pointee type reachable in the argument could hold
one (raw pointers count as references to memory of their pointee type
here, even behind a shared reference, so `slot.put(&x)` for `Slot { p:
*mut &i32 }` makes `slot` borrow `x`; a value owning such memory carries
its loans, `carries_loans`, D-099) -- except the argument's own pointee when it always points into the
frame (`local_ref`: a reference local, not a parameter, whose every
definition is `&mut x` of a place not behind a deref, a borrow through one
deref of another such local, or a copy of one, and which is never mutably
borrowed itself: a closure receiver, `let r = &mut add`, its reborrows,
`map`'s `$map_fn`); a loan on
a temporary still held by the outside memory at a `Return` is B003
there.  A call's result holds only the argument loans its type allows
(`call_result_loans`, D-097, D-099): arguments a reference in the result
could be derived from (compatible pointee types, or the argument reaches a
raw pointer: it may own memory of any type), and of their loans those
`value_loans` keeps: the EXTERNAL ones, those on a place the result could
point into, and those on a place reaching a `&mut` (a reborrow through it)
or a raw pointer (memory it owns, `cell.get()`).  The same filter applies
to a reference copied out of memory behind a reference (`copy (*hr).r`,
`operand_loans`): it holds the loans stored there, not the container's.
A sealed view's pointees stop at its erased pointee; a kept loan on a place
that may hold an allocator object also keeps that place's local's loans
(transitively, D-246).  The overlap tests (`compatible`, `can_point_into`,
`types_overlap`) match a pointee that is part of the memory, or one that
encloses it (`encloses`) -- except an allocator object, the erased pointee
of a sealed view, which encloses nothing: a view of one is made only from a
reference to the whole object, so a `[]u8` is never an `Allocator`'s
source and a `List(u8)` copied from it borrows only the allocator (D-419).
Final owner rules (D-233, D-279): a std owner's raw
pointer field counts as its pointee stored inline (`owned_field`), the
pointer of a `linear dyn I` as the erased value of `I` stored inline
(`_reaches`, `ref_pointees` and `has_component` agree, D-281: a reference into
the box -- the erased value or any part of it, `&u32` into a `Step` -- keeps a
loan on the `linear dyn` place or on any holder of it, while the box is no
pointee of its own, so a drained element keeps nothing), and a std struct declaring `SEALED_FIELDS` (`Allocator`) has no
components but itself in `has_component` -- which is why `Allocator.depth` can
be a `u8` -- and a raw pointer to one owns no memory a stored reference could
point into (`reaches_open_raw`, D-400); one declaring `INTERIOR_MUT` is
writable behind a shared reference (`interior_mut`, D-400).  A B001 / B003 / B004 inside a std function instance gets the
`note_stored_reference` note naming a user type and field that keep a
reference (its walk keeps a visited set keyed by type uid).
The type walks (`ref_pointees`, `has_component`, `reaches_mut_ref`,
`reaches_raw_ptr`) never empty their `visiting` set, so they are linear on
type DAGs, and the filter's queries are memoized per function.  At a
`Return` whose value holds references (`check_returned_borrows`, B004):
every loan it holds must be EXTERNAL or a reborrow (a place behind a
deref, judged by the loans it inherits); for a result type containing a
view type the EXTERNAL loans of all `return`s together must be one
parameter's (B004 at the first `return` in source order that adds a
second one).  `collect_returned` gathers, before the check pass, the frame
loans any return may hold, so their local's StorageDead does not report
them again as B003, and that first `return` (D-099).  One conflict
(B001 / B002 / L008) is reported per place and source position.  An indirect
call's `callee` is a read.  A two-phase receiver loan
(decisions D-048) conflicts only with moves until the call that consumes its
temporary, where it is checked like a fresh `&mut`.
The instruction that creates a loan and the instruction that last uses it do
not conflict with themselves.  A `Ref(mut)` that conflicts with the loan it
created itself in an earlier loop iteration is reported as "borrowed again"
with the live named local holding that loan and the assignment that stored
it there (found by replaying the may-hold transfer from the fixpoint, D-083).
A block's entry state keeps only the holders live at its entry (and SINK;
the borrow checker's `liveness` runs before the may-hold fixpoint): a dead local's loans
are never read again before it is redefined, so the states stay as small
as the live references (phase 3b: every runtime index borrows its array,
D-119).
Places are named by `linearity.place_name`; `*tmp` of a temporary with a
`Local.referent` renders as the referent, and a field or element through
references is written with auto-deref (`r.x`, not `(*r).x`, D-097;
`rr.a[1]` through two, D-099).  A closure's receiver parameter is named
by its captures in B004 (`param_text`).

**ranges.py** (spec 5.2, 8.1 step 6; decisions D-113, D-114, D-118, phase 3a):
an intraprocedural interval analysis per function and the no-panic
arithmetic obligations.  State per program point: an interval per tracked
place (`State.vals`: local -> projection key -> `(lo, hi)`; integers,
`bool`s, enum discriminants; projections are fields, constant indices,
variant payloads and dereferences of references, never of raw pointers; a
place without an entry has its type's bounds, a slice's `len` `[0,
isize.MAX]`), the facts a `bool` place implies when true / false
(`State.preds`, from comparisons, `not`, `and` / `or` and the joins of
their short-circuit CFGs; at most 64 facts per side), and which integer
places hold copies of one value (`State.same`: each place -> the root of
its class; tuple and struct fields built from places are members too; a
class whose root is reassigned or dies takes a new root).  A `Branch`
assumes its edge's facts (a contradiction makes the edge dead; an empty
meet on a variant payload is no contradiction, it means "the enum holds
another variant", D-118), and a comparison narrows every member of its
operands' classes.  Assignment kills a place's facts and its parts'; a `&mut`
borrow (`Ref` mut, a mutable `IndexRef`) kills the borrowed place, a call
kills the places of the two-phase `&mut` temporaries it receives; raw
memory turns tracking off (`scan_memory`: a `RawAddr` local, every borrowed
local of a function converting a reference into a raw pointer, every place
behind a reference in a function touching raw memory).  Iteration: a
priority worklist in reverse postorder; non-header entry states are the
join of their incoming edges, a header's accumulate (2 plain joins of
back-edge changes, then widening to the type bounds); a loop is narrowed
(`narrow_loop`: 2 descending sweeps over its natural loop, `find_loops`)
as soon as none of its blocks is queued, before its exits flow on; a final
pass transfers every block once and reports.  States are pruned to the
successor's live locals on every edge (`liveness`, `dying`); the per-local
maps are copy-on-write (`State.owned`).  Cost (D-118): states with the
same `State.anchor` descend from one state and record what changed since
in `vdirty` / `pdirty` / `sdirty`, so their join (`join_near`), widening,
narrowing and comparison visit only that; `FunctionRanges.mentions` /
`same_index` map a local to the pred keys / copy links that may mention it,
so a kill or a prune visits those, not every live pred; a state takes a new
anchor once 32 entries are dirty.  A loop is narrowed only when a widening
jumped one of its header's bounds (or an inner loop's narrowing fed it).
The work is the number of blocks times about (loop nesting depth + 2),
each visit costing what it changes (`PerformanceTests`).  Each `cir.OpSite` operation is
checked there: P001 when the exact result's interval leaves the type, P002
when the divisor's contains 0, P003 for signed MIN / -1, P004 when the
amount is outside `[0, bits)`, each at `OpSite.span` with a note giving the
intervals and a help (`OpSite.help` for a compound assignment), once per
(code, span) (a `defer` body is lowered at each exit).  A proven integer
`add` / `sub` / `mul` / negation or in-range shift gets `Assign.proven`
(codegen: `nsw` / `nuw`, no mask; D-117), also for operations without a
site.  Blocks no feasible edge reaches are not checked.
Phase 3b (D-119..D-121): a `Range(T, lo, hi)` place has the bounds `[lo,
hi - 1]` (`type_bounds`).  **Relational facts**: the key `p.key +
(REL_MARK, t.local) + t.key` under `p`'s local holds the interval of `t -
p` (`rel_key`, `rel_target`; `bounds` of such a key is the difference of
the two places' bounds), so joins, widening, narrowing, preds and pruning
treat it as an ordinary fact; comparisons of two tracked places create
them (`eval_compare`), `dest = src +/- c` shifts them (`shift_rel_facts`),
a copy link dropped by a join becomes a difference `[0, 0]` joined with the
other side's (`join_same`), `a - b` meets its interval with one
(`difference`).  Killing or pruning either place forgets the fact
(`kill_rel_targets`, through `rel_owners`), after moving it to another
member of the place's copy class if one stays (`rehome_rels`); locals that
never took part in one skip the bookkeeping (`rel_holders`).  Obligations:
an `IndexRef` with a site needs `0 <= index` and `index + 1 <= len`, a
`MakeSlice` with a site `0 <= start <= end <= len` (P005; its `len` operand
was computed by a wrapping `end -% start`, so no fact of that subtraction
can prove `start <= end`), a `Cast` with a
site into a `Range` the operand inside its bounds (P008); `proves_le` tries
the intervals, a difference between copies of both sides (`class_of`,
`rel_between`), then one difference through a third place bounded by its
interval (`rel_facts_of`).  Every proven `IndexRef`, `TakeElem` and
`MakeSlice` (also without a site) gets `Assign.proven` (codegen:
`inbounds`, D-123).

**callgraph.py** (spec 5.5, 7.1, 8.1 steps 6 and 8; decisions D-127,
D-130, phase 3d; run-time roots and reachability, phase 4i, D-207):
`run_time_roots(prog)` lists the functions run time starts from, in
program order: `main` and every `@export` function (`Function.is_export`),
and -- only in a program without `main` (`charmc check` of a library, the
language server on a library module) -- every `Function.is_pub` (a `pub`
function or method the program declares: lowering sets it for no generic
instance, member of a constructed type or closure, which are reached
through their callers) and every function a `pub` constant's value holds
(`Program.pub_const_fns`, lowered from `HProgram.pub_const_fns`, which
sema collects from the frozen values, `sema.const_fns`; D-209); phase
5a's test entries -- every checked test (`Function.test_name`) and the
runner `Program.test_main` -- are roots too (D-211, D-212, D-215), and
phase 6's thread entries will join it.  `mark_reachable(prog, roots)` sets `Function.reachable` /
`VTable.reachable` to the closure of the roots: a reachable function
reaches every `Call.func`, every function a `Const` in it holds (an
address taken counts as reachable without a visible call; frozen static
data holds no function values, D-140), and the tables of its `MakeView`s
with their `embeds` (`reach_table`: their methods and the functions their
constants hold).  `build(prog)` marks reachability, then makes a
`CallGraph` of the reachable functions only: `functions` in program
order, `edges[i]` one `Edge` per callee of `functions[i]` (its first call
and first call outside `unsafe` blocks as `CallSite`s, `has_unsafe`), in
the order of first calls in block-id order; a `Call` with `func` set (or a
constant `callee`) is a direct edge, an indirect one an edge to every
`AddressTaken` function (a `Const` of a `Function` in a reachable
function or a reachable table: an operand of an instruction or
terminator; taken at the `Const`'s span, else the instruction's) whose
`fn` type equals the callee's, a call through a view an edge to its slot
in every reachable table of the interface.  So P006 and P007 see what
runs at run time: a function only comptime code calls (`const F =
fib(10)`) is outside the graph (the interpreter's 1,000-frame depth, C002,
bounds it), and indirect calls have fewer candidates.  linearity.py,
borrow.py and ranges.py still check every lowered function.
`sccs(n, succ)` is Tarjan's algorithm, iterative, components in reverse
topological order.  `check_recursion` (P006) runs it on the graph without
breakers (`is_breaker`: an `unsafe fn` or an `@recursive` function) and
without calls in `unsafe` blocks; per cyclic component (in order of its
first function), `find_cycle` gives the shortest cycle through the first
function by a breadth-first search, reported at its closing call.
`compute_bounds(g, frames)` gives each function's `Bound` over the
condensation: a non-recursive function's frame (`frame_table`: LLVM's
size, a derived symbol `f.x` counting for `f`, plus `FRAME_OVERHEAD`) plus
its deepest callee (an extern: `@stack_hint` or `DEFAULT_EXTERN_STACK`); a
recursive component's (`recursion_bounds`): `rest_depths` gives `deep[v]`
for each function that is not `@recursive`, the deepest stack through
calls among those only (over the condensation of that subgraph; a cyclic
part of it -- recursion through an `unsafe fn` or an `unsafe` block alone --
by `unchecked_depths`: pieces from its breakers through its other
functions, each counted once); each `@recursive` function heads
`max_depth` pieces of its frame plus the deepest `deep` of its callees;
a function's bound is its own `deep` (0 for an `@recursive` one) + the sum
of the pieces + the larger of the rejected frames and the deepest call
leaving the component.  `check_stack_bounds` adds `LEAF_RESERVE` and
reports P007 with the path the `Bound`s record (`exit`, `recursion`),
showing at most `MAX_PATH_STEPS` steps (`shown_steps`: the first ones, a
count of those left out, the last `PATH_TAIL_STEPS`); P006 caps its cycle
the same way.

### FFI in the checkers (phase 6a, D-331..D-336)

* borrow: a place through a union member conflicts with the whole union (`union_alias`); `packed_field_on` finds
  a packed field on a projection chain and `check_packed_ref` reports T051 where a `Ref` / raw address of it is
  made.
* ranges: no facts are kept for a key through a union (`through_union`); a union `MakeStruct` records nothing.
* callgraph: a call through a C fn pointer is an edge to the synthetic `C_POINTER` extern (stack as an extern
  without `@stack_hint`); C-ABI functions are roots; `c_entry_extra` adds the deepest C entry's bound (plus
  `C_ENTRY_FRAME`) to every extern call outside the C entries, and the driver's stack stage checks each reachable
  `c_abi` function against `FOREIGN_STACK` (P007).

### Vectors in the checkers (phase 5.3, D-319, D-326)

linearity, borrow and callgraph treat `cir.VectorOp` as `cir.Intrinsic`
(operands are reads).  ranges.py gives vector values no interval and checks
two obligations in `check_vector_op`: P005 for a lane index (`BoundsSite`)
and P004 for a scalar shift amount (`OpSite`).  linearity's terminator check
accepts an `Unreachable` with `hint` (the `unsafe` `hint.unreachable`).

### Phase 5f in the borrow checker (D-264)

`BorrowChecker.call_stores` stores a loan of a place that owns raw memory
into a reference-holding target only when an argument carrying the loan
reaches raw memory itself or the target can point into a type reachable
through such an argument (`carriers_may_point`).

D-265: a target held through a `dyn I` argument receives a store only if
`borrow.view_may_store` -- the target's type can hold a reference to a type
reachable in a parameter of one of I's view-callable methods
(`types.ViewLayout.ref_params`, recorded by `sema.view_layout` with
`ref_returns` for a method returning reference-holding memory).  So
`worker(&gpa, w)` with `w = dyn io.Writer(&mut stdout)` leaves `gpa`
unborrowed.  The "target can point into the stored place" test of a
mutable target uses `any_can_point` (D-245's place-inside-a-local rule).

D-266: for a `dyn I` argument the same filter applies to outside memory
(EXTERNAL targets: the holder types are narrowed by `view_may_store`), and
the stored loans are narrowed by `borrow.view_may_receive` -- a loan is
stored behind the view only if one of `ref_params` can point into its place
(or the place owns raw memory, or the loan is the view's own referent).  So
`work(&mut f, w)` with `w: dyn io.Writer` leaves `f: File` unborrowed even
when some Writer implementer holds a `&mut File`.

### Phase 5b in the checkers (D-220, D-222, D-229)

* `cir.projected_type` of `ProjDeref` on a slice is its element type, so a
  loan `Ref(*s)` on a slice place conflicts with any later use of `s`
  (linearity, borrow and ranges see it as a borrow of `s`); the range
  analysis copies `s`'s facts (its `len`) into the reborrow.
* `cir.Intrinsic`: linearity uses its operands (moves consume, so
  `mem.leak` consumes its operand); the borrow checker checks them as
  reads / moves and gives the result no loans; the range analysis treats it
  as an opaque value.
* Borrow `call_stores` uses `writable_pointees` (D-229): memory behind only
  shared references / views is no store target.
* Sealed views (D-232): `types.ViewLayout.accepts_refs` (set by
  `sema.view_layout`) is False when no view-callable method takes a
  reference-holding parameter or returns a reference / a pointer to
  reference-holding memory (`types.exposes_ref_memory`).  For such a `dyn`
  (`dyn &RawAllocator`) `borrow.sealed_view` holds: `writable_pointees`,
  `ref_pointees(store=True)` / `can_point_into(store=True)` (store targets)
  and `_reaches` (raw / `&mut` reach) do not look behind it.
* Std owners (D-233): `types.StructType.owner` is set by sema for a
  `linear struct` in a std module declaring `OWNS_POINTEE` (`Box(T)`);
  `borrow.owned_field` makes each raw pointer field count as its pointee
  stored inline in `ref_pointees`, `writable_pointees`, `has_component`
  and `_reaches`.
* The single-parameter view rule (D-231) ignored linear by-value
  parameters (`collect_returned`); the rule is gone (decisions
  view-many-params).
* Ranges (review fix): `FunctionRanges.reborrowed` maps a temporary
  assigned `&mut *s` of a slice to `s`, and `length_of` reads `s.len` for
  it, so `s[a..s.len]` of a `[]mut` is proven like a `[]T`'s.
* `types.MAX_OBJECT_SIZE` is 2^61 - 1 (D-234): LLVM counts type sizes in
  bits in 64 bits.

### Phase 5i: worklists, one copy per visit, kind caches (D-283, D-284)

The dataflow fixpoints run over a worklist, `linearity.RoundQueue`: a heap
of (round, position) pairs over the blocks' positions in the visiting
order (reverse postorder forward, its reverse backward), each position
queued at most once.  It starts with every block in round 0; when a
block's out-state (`linearity`, borrow's may-hold) or live-in set (both
`liveness` functions) changes, its successors (forward) or predecessors
(backward) are queued -- in the current round if the visit has not
reached them yet, else in the next.  So the queue makes exactly the visits
of the old round-robin sweep that can change a state, in the sweep's order:
the states, and the join errors linearity reports while iterating (L003 /
L004, `always=True`), are the sweep's by construction.  The guard is
`MAX_ROUNDS * blocks` visits.  `CHARMI_DATAFLOW_CHECK=1` also runs the old
sweeps (`_FnChecker.sweep` on a checker with scratch diagnostics,
`borrow.may_hold_sweep` / `liveness_sweep`, `ranges.liveness_sweep`) and
raises if any result differs (moved-at spans included).  The reporting
passes of linearity and borrow are unchanged (one transfer per block in
RPO); ranges.py's own priority worklist (`WIDEN_DELAY`, narrowing) is
untouched (its check pass is folded into it, below).  Visits per
block on the profile sample: linearity 2.18 -> 1.15, borrow may-hold
2.08 -> 1.05, borrow liveness 2.37 -> 1.15, range liveness 2.15 -> 1.10.
Loops still cost a second visit of what their back edges change (eight
nested loops: about one more visit per enclosing loop whose state
changes, D-283).

`linearity._FnChecker.transfer_block` transfers the state it is given in
place: every caller passes a fresh one from `block_in` (`join` copies
for one edge, builds a new state for several, `init.copy()` for none), so
one `FnState.copy` is made per visit.  The copy is copy-on-write (D-288):
it shares the per-local rows (`status[ti]`, `moved_at[ti]`), `owned[ti]`
says whether a row is the state's own, and `own(ti)` copies a shared row
before the first write -- the only writers are `set_conflict`, `reset`,
`set_nodes` and `mark_moved`, which also skip writes that change nothing.
`join` keeps a row shared when every incoming state brings that very row
and none is in conflict.  `Tracked`'s path queries are memoized per path
(their lists are shared and read only).

Borrow (D-288): liveness uses each block's composed `(gen, kill)`
(`block_gen_kill`) and the instructions' memoized uses / defs
(`block_ud`, also read by the check pass).  The type queries (`pointees`,
`compatible`, `reaches_raw`, `may_own`, `holds_raw_ref_memory`,
`writable_of`, `raw_pointees_of`, `point_into`, `has_part`, `view_stores`,
`view_receives`) are memoized in one `TypeMemos` shared by every function
of a `check_program`: they depend on types only, and types are final after
sema.

Ranges (D-288): `FunctionRanges.run` has no separate check pass any more.
Every transfer of the worklist runs with `checking` on and records, in the
block's `pending` list, the `Assign.proven` values (`set_proven`) and the
`report` / `report_at` calls it would make, replacing what the block's
previous transfer recorded, with the entry state it started from
(`checked_from`).  After the worklist the blocks are walked in reverse
postorder and each list is applied in order (`apply_checks`: the
`reported` dedup and D-161's iteration notes run there, as before).  A
block's last transfer starts from its final entry state, so this is what a
check pass would do; a block whose final state is another object is
transferred again (`ranges_rechecks`, 0 on the corpus).  The worklist itself
(`WIDEN_DELAY`, narrowing) is unchanged.

`types.is_linear` / `contains_ref` / `contains_mut_ref` answer leaves
(primitives, references, slices, views, pointers) without a walk and cache
a struct's or enum's answer in its `kind_cache` ("linear", "ref",
"mut_ref") when the query saw only final things.  `kind_complete` marks a
nominal whose fields are final: sema sets it when `create_struct` /
`create_enum` finish (the type left `defining`; never on a
`precheck_only` type), `make_option` / `make_result` at once; error sets,
closure structs and types made by reflection or macros stay unmarked.  A
walk that reaches an unmarked nominal, a `ParamType` (its `linear` is per
pre-check) or an `ErasedType` (its view types grow) is *tainted* and
stores nothing; a marked nominal reached inside a walk returns its cached
answer.  Only top-level answers are stored: an inner False may be partial
(cut off by `visiting`).

## Codegen (CIR -> LLVM IR via llvmlite)

* What is emitted (phase 4i, D-207): `generate` takes
  `emitted_program(prog)`, the functions and function tables the call graph
  marked reachable at run time (`Function.reachable`, `VTable.reachable`;
  both default to True for a program the call graph never saw, such as a
  hand-built one), so a function only comptime code calls, or that no
  root reaches, has no symbol in `--emit-llvm` or the object, and the trap
  audit covers exactly what is emitted.  `--dump-cir` still prints every
  lowered function and function table, an unreachable one after a `; not
  reachable at run time` line (`cir.format_program`; tables: D-209).
* Every local is an `alloca` in the entry block; run `mem2reg`/`sroa` (new
  pass manager) at all levels but `-O0 -g`, which runs no pass so every
  statement keeps its line-table row (D-099); `-O2` runs the full O2 pipeline, `-Os` the
  O2 pipeline on `optsize` functions with a smaller inline threshold and
  no unrolling or vectorization (D-029); every run test and example is
  verified at each level, with and without `-g` (D-098).
* All functions `nounwind`; never `mustprogress`; no landing pads.
* Frame sizes (phase 3d, D-130): every defined function carries
  `"warn-stack-size"="0"` (`FrameSizeAttributes`), so LLVM's
  prologue/epilogue inserter reports each non-empty frame through the
  default diagnostic handler on standard error; `emit_object` emits in a
  child process (`emit_capturing_stderr`, `os.fork`) whose file descriptor
  2 is a temporary file, collects the sizes (`parse_frame_sizes`,
  `FRAME_SIZE_RE`) into its `frames` argument and writes anything else LLVM
  printed back to standard error; a child that LLVM ended (a fatal error
  aborts, an error diagnostic exits) is a `CodegenError` with what it
  printed (D002).  `init_llvm` turns off x86's call-frame optimization
  (`-no-x86-call-frame-opt`), whose `push`ed arguments would lie outside
  the reported frames.
* `@recursive` functions (phase 3d, D-129): `EnterRecursion` loads the
  function's thread-local count `@"charmi:depth:<symbol>"`, stores it plus 1
  and is `count < N and stacksave() >= @"charmi:stack_limit"` (both
  thread-local `i64`s, `ModuleGen.thread_local_i64`); every `ret` of the
  function stores the count minus 1 (`leave_recursion`); the start-up's
  thread entry sets the limit to its stack pointer minus
  `Options.main_stack` when the program has an `@recursive` function
  (nothing of this is emitted otherwise).
* The start-up (phase 3d, D-132; `StartupGen`): the Charmi `main` is the
  internal, `noinline` `@"charmi:main"` (`MAIN_SYMBOL`, `llvm_symbol`);
  the C `@main` maps a stack of `thread_stack_size(Options.main_stack)`
  (the main thread's stack + `STACK_RESERVE` + `THREAD_SLACK`) above a
  `STACK_ROUND` `PROT_NONE` guard (`mmap`, `mprotect`; D-458, on every
  target), gives it to a POSIX thread with `pthread_attr_setstack`, joins
  it and returns its result; the thread starts at `@"charmi:start"`
  (`START_SYMBOL`), which takes the stack's lowest address from context
  slot 7, measures the room below its stack pointer and either reports the
  deficit (`main` unmaps the stack and maps a larger one, `START_TRIES` in
  all) or sets the limit and calls `@"charmi:main"`.  With no thread: a line on standard
  error, exit status `START_FAILED` (71).  With `-g` both get an artificial
  `DISubprogram` (`DebugInfo.startup_subprogram`).  The driver links with
  `-pthread`.
* The test start-up (phase 5a, D-215; `StartupGen(.., tests)` when
  `Program.test_main` is set): the C `@main(i32, ptr)` takes exactly one
  decimal argument below `Program.test_count` (`parse_test_index`; else a
  usage line on standard error and status `TEST_USAGE`, 2), stores it in
  the context's fourth slot, and the thread calls the internal, `noinline`
  `@"charmi:test_main"(i32 index)` instead of the Charmi `main` (which is
  then an ordinary internal function nothing calls).  P007's entry is
  `charmi:test_main` (`driver.program_entry`).
* Integer `add`/`sub`/`mul` and negation get `nsw` (signed) / `nuw`
  (unsigned) exactly when the range analysis proved them
  (`cir.Assign.proven`), else they are plain; a shift amount is brought to
  the shifted value's width and masked to `bits - 1` unless proven in
  range; divisions never get `exact`; no `llvm.assume` (decisions D-117).
  Phase 3b (D-123): GEPs are `inbounds` for constant array elements and
  for `IndexRef` / `TakeElem` / `MakeSlice` the range analysis proved
  (`elem_gep(..., inbounds)`); loads of a `Range(T, lo, hi)` place carry
  `!range !{T lo, T hi}` (`load_place`, `ModuleGen.range_metadata`; none
  for a range covering all of `T`).  A `RangeType` is its base integer
  everywhere else (`mem_type`, constants, casts, comparisons, DWARF); a
  `MakeSlice` whose `ptr` is a slice uses its data pointer.  No index or
  slicing ever emits a runtime check or a trap.
* Integers: `iN`; `bool`: `i1`; `f32`/`f64`: `float`/`double` (plain IEEE
  ops, ordered compares except `!=` = `une`, no fast-math flags, D-056);
  `void`: `{}` in memory, no value in signatures (void functions return
  `void`); `never` returns are followed by `unreachable`, and every call
  whose result type is `never` is a `noreturn` call site (also an indirect
  one, whose callee is a value; D-125).
* Phase 4b (D-147): `emit_object` parses each module into a fresh LLVM
  context (`parse_and_verify(text, context)`), so identified struct types
  are never renamed by what the process compiled before; struct and
  function names of instances and constructed types (`Pair(i32, u8)`,
  `charmi.max(i32)`) are quoted LLVM names; an instance's `DISubprogram`
  name is `cir.Function.debug_name` (`max(i32)`).
* Static data (phase 4a, D-140): a `cir.Const` whose value is a
  `comptime.MemObject` is a pointer to `ModuleGen.static_global(obj)` --
  `.static.N` in order of first use, private, constant, *not*
  `unnamed_addr` (each has its own address at every optimization level,
  D-144),
  aligned like `obj.ty`, its initializer `comptime.static_image(obj)`: the
  bytes of the value in the type's layout (little endian, zero padding) as
  `[size x i8]`, or a packed struct of byte runs and `ptr` relocations (to
  other static objects or string literals); a `[]T` constant is `{ptr,
  len}` over the object's whole array.
* Views (phase 4h, D-202): a `DynType` is the literal struct `{ ptr, ptr
  }` (reference, table).  `ModuleGen.declare_vtables` emits every
  `cir.VTable` as a `private unnamed_addr constant` global named after it
  (`vtable.File.Writer`, `.k` for a repeated spelling) in
  `Program.vtables` order, typed `vtable_type(I)` -- the literal struct of
  `I.view_layout`: a `ptr` per method slot, the constant slots, a `ptr`
  per embedded interface -- its initializer the functions' addresses, the
  constants (`ModuleGen.const_value`, shared with operands) and the
  embedded tables' addresses.  `MakeView` is two `insertvalue`s; a view
  call (`FunctionGen.view_call`) extracts the table, loads the slot
  (`table_slot`, an `inbounds` GEP) as a pointer to `charmi_fn_type` of the
  member's signature with an opaque `ptr` receiver, and calls it with the
  extracted reference first (the concrete method itself: no thunk);
  `ViewConst` loads a constant slot, `Upcast` one embedded-table pointer
  per level; `Ref(*w)` is the view value itself (`view_of_deref`); a
  `Cast` between views is no code.  `debuginfo.py`: a struct with `data`
  and `vtable` pointer members.
* References and raw pointers (also `?*T`, null = `ptr null`): opaque `ptr`.
  String literals (`&[N]u8`, D-055): private constant arrays of N bytes plus
  a NUL; the operand value is a pointer to the first byte.
* Tuples: literal structs in declaration order; arrays: `[N x T]`;
  `ProjIndex(i)` is a GEP `[0, i]` (`inbounds`, D-123); slices: `{ptr, i64}` (`ProjField` 0/1).
  `MakeAggregate` is an `insertvalue` chain; `RepeatArray` a store loop into
  the destination (no code for a zero-sized element); `MakeSlice` a GEP by
  `start` elements plus two `insertvalue`s; `BitCast` stores the source
  bits into the destination's memory at the destination's alignment
  (D-061); `ptr_add`/`ptr_sub` are GEPs by elements, never `inbounds`
  (spec 8.3: flags only for proven facts, D-123). `TakeElem` loads
  (or, for an element over 64 bytes, copies) the element at a GEP
  `[0, index]` into its destination; `IterEnd` emits nothing. Layout
  (`types.align_of` / `size_of` / `struct_field_order`) is shared with sema.
* Aggregates (arrays, structs, tuples, enums) larger than `codegen.INDIRECT_BYTES` (64) are never
  first-class values (D-065): copies are `llvm.memmove`, literals are
  stored per element, parameters are passed as a `ptr` the callee copies
  from on entry, results go through a leading `sret` pointer argument.
* Enums (D-067): the literal struct `{ iTAG, [n x iUNIT] }` of
  `types.enum_layout` (`{ iTAG }` without payload bytes); niche enums
  (`?&T`, `?&mut T`) and `?*T` are one `ptr`, null = `None`.  `MakeEnum`
  stores the tag and the payload into the destination (a scratch slot if
  the destination is behind a reference), `Discriminant` loads the tag (for
  a niche: `zext (icmp eq p, null)`), `ProjVariant` is a GEP to the payload
  area (the pointer itself for a niche).  `IndexRef` is a GEP into the
  array / slice data; `OverflowOp` calls `llvm.{s,u}{add,sub,mul}.with.
  overflow.iN`, whose `{iN, i1}` result is the `(T, bool)` tuple.
  A payload that is itself a pointer (`E!&T`, `??&T`, `P(*u8)`) is stored
  through the payload area addressed as `i8**` (`FunctionGen.typed_ptr`):
  llvmlite cannot spell a typed pointer to the opaque `ptr`.
* Structs: LLVM identified struct types named `struct.<Name>.<N>` (`N`: position in `Program.structs`, so the IR does not depend on what else the process compiled), fields
  reordered by descending alignment (stable) unless `repr_c` (decisions D-010);
  `ProjField(i)` maps through the reordering.
* Layout (`types.layout_of`: size and alignment in one pass) is cached on
  each struct (`StructType.layout_info`: field order, size, alignment) and
  enum (`EnumType.layout_cache`) the first time it is asked for, which sema
  does only once every type is complete (`layout_ready`, after T019), so
  layouts cost linear time even for `?`^80 `T` or struct chains whose
  fields share a type at every level.  The kind queries (`is_linear`,
  `contains_ref`, `contains_mut_ref`) visit each nominal type once per
  query for the same reason.
* Function values (D-090): `FnType` is an opaque `ptr`; a function constant
  is the opaque constant `ptr @f` (`ir.values.FormattedConstant`, so it
  stores into any pointer slot); one LLVM function type per `(params, ret)`
  (`ModuleGen.charmi_fn_type`, also used by `declare_function`); an
  indirect call loads the callee as a typed function pointer
  (`FunctionGen.indirect_callee`; a constant callee is a direct call) and
  passes arguments exactly like a direct Charmi call (`sret`, large
  parameters by pointer).  Closure structs are ordinary identified structs
  (`%"struct.{closure@f.charmi:3:9}.N"`), their call functions ordinary
  internal functions (`@"charmi.main.{closure#1}"`).
* Symbols: `main` and `is_export` functions have external linkage; all other
  Charmi functions are `internal` with the `symbol` given by lowering
  (`charmi.<qualified name>` in the entry module, `charmi.<module>:<module>.<qualified
  name>` in another one, e.g. `@"charmi.util:util.Point.new"`, D-085).
  Externs are declared with their C name, once per name across modules
  (sema guarantees identical signatures up to raw pointers' pointees, which
  are all one `ptr`, T026, D-375; a mismatch here is a
  `CodegenInternalError`, D-030/D-089).
* Variadic extern calls: integer arguments narrower than 32 bits are
  sign/zero-extended to `i32`, `f32` to `double` (C default promotions).
* `codegen.Options`: `opt_level` (0 or 2, also "s"), `target_triple`
  (default host; only little-endian targets with 64-bit pointers, else
  D002, decisions D-052, D-144), `emit_llvm_path`, `debug` (`-g`),
  `main_stack` (bytes, D-129, D-131), `target` (phase 5.3, D-324: the
  build's `targets.TargetInfo`; `create_target_machine` passes its
  `llvm_cpu` / `llvm_features`; None is the generic CPU).
* Float constants: a NaN is written as the hex of the double that holds it
  (`ir.FormattedConstant`), so an f32 signalling NaN (its payload at the
  top of the double's mantissa, `comptime.f32_from_bits`) keeps its bits
  (llvmlite's own formatting would quiet it; D-144).
* Debug information (`-g`, decisions D-098; `charmi0/debuginfo.py`, an
  extra module beside codegen): `ModuleGen.dbg` is a `debuginfo.DebugInfo`
  (None without `-g`) holding the compile unit, the `DIFile`s and the type
  nodes; `FunctionGen.run` creates the function's `DISubprogram`
  (`debuginfo.Subprogram`), gives the entry block the function's line,
  emits `llvm.dbg.declare` for parameters and named user locals after the
  allocas, and sets `IRBuilder.debug_metadata` from every CIR
  instruction's and terminator's span before generating it
  (`FunctionGen.set_location`; no span keeps the current location), so
  every LLVM instruction has a `!dbg` location (an `unreachable` is a
  `codegen.LocatedUnreachable`, which prints it; llvmlite's does not).
  Metadata nodes are uniqued by `DebugInfo.node` / `tuple` (child nodes by
  identity), not by llvmlite's recursive hashing; `DILocalVariable`s are
  distinct.  The compile unit has `nameTableKind: None` (no
  `.debug_names`), `fn` types name their signature's types through the
  forward-declaration guard of pointees, and sizes / offsets beyond 64 bits
  are left out (D-099).

### Intrinsics (phase 5b, D-222)

`FnCodegen.intrinsic` emits a `cir.Intrinsic` per name: `mem.leak` /
`mem.uninit` no code; `mem.copy` `llvm.memcpy(dst, src, n * T.size)`;
`mem.set` `llvm.memset`; `heap.process_state` stores the address of the
module's `.charmi.process_state` global (`PROCESS_STATE_SIZE` = 1024 bytes,
zero-initialized, internal, aligned to 16).  A slice reborrow `Ref(*s)` is a
copy of the slice (`view_of_deref`).  Phase 6f's `crypto.secure_zero`
(D-370; operand a `[]mut u8` slice) is `llvm.memset(ptr, 0, len,
isvolatile = true)`, which dead-store elimination keeps.

### Math intrinsics (phase 5g, D-270)

`FnCodegen.math_intrinsic` emits the LLVM intrinsic named after the
operation at the operand's width (`ModuleGen.llvm_intrinsic` declares it
once): `math.count_ones` `llvm.ctpop.iN`, `leading_zeros` / `trailing_zeros`
`llvm.ctlz.iN` / `llvm.cttz.iN` with `i1 false` (defined for 0), `byte_swap`
`llvm.bswap.iN` (the identity for 8 bits), `reverse_bits`
`llvm.bitreverse.iN`; the counts are widened or truncated to the `u32`
result.  `float.*` map to `llvm.sqrt`, `floor`, `ceil`, `trunc`, `round`,
`roundeven`, `fabs`, `copysign`, `minimum`, `maximum`, `fma` at `.f32` /
`.f64`, with no fast-math flags.  `cast` also emits `fptosi` / `fptoui` for
a float-to-integer `Cast` (only lowered after a range test).

### The C ABI, exports and callbacks (phase 6a, D-334..D-336)

* charmi0/cabi.py: `classify(params, ret, triple) -> FnABI` over `CType` trees (built by
  `ModuleGen.c_type` from Charmi types) with x86-64 SysV and AAPCS64 classifiers; `ArgABI.kind` is `ignore`,
  `direct`, `pair`, `byval`, `ref` or `sret`, plus `ext` (`zeroext` / `signext`) and `alignstack` (an AAPCS64
  Linux HFA argument; none on Apple arm64, whose stack arguments are packed, D-390).  `FnABI.text()`
  prints the clang-style signature tests/unit/test_cabi.py compares.  `cabi.flat` lists an aggregate's scalars
  with an explicit work list (no recursion: any nesting depth is fine, D-390).
* `ModuleGen.c_sig(params, ret, variadic) -> CSig` (memoized) gives the LLVM function type and `CArgAttributes`
  (raw `byval(T)`, `sret(T)`, `align N`, `alignstack(8)`; `apply_c_attrs`).  Extern declarations
  (`declare_extern`), calls to externs and through C pointers (`FunctionGen.c_call`: arguments and results coerced
  through scratch slots, `bytes_slot`, `value_address`) use it.  A slot is `coerce_bytes(size, abi)` bytes: the
  value's size or its ABI parts', at least 16, rounded to 16 (an AArch64 HFA of four `f64` needs 32; phase 6h,
  D-386 -- the 16-byte slots lost its last members).
* C entries: `ModuleGen.c_entry(fn)` declares the wrapper -- `@sym` (external) for an export, internal
  `@"charmi:c:<name>"` for a callback -- and `CEntryGen` fills it: `charmi:foreign_limit` when the program has
  `@recursive` functions, rebuild the Charmi arguments, call the internal Charmi function, return the C way.  A
  C-ABI function's Charmi body is always internal.  A constant `Function` / `ExternFn` of C fn type is its C entry
  / declaration.
* Layout: `struct_layout` builds packed LLVM structs for `packed`, an array of alignment-sized integer units
  (`[size/align x iN]`) for a union; `FunctionGen.builder` is an `AlignBuilder`, which gives loads and stores through a pointer
  it marked (a packed field's address) `align 1`.  debuginfo describes packed and union members at their C offsets.

### Vectors and target features (phase 5.3, D-319, D-325..D-327)

* `mem_type(VectorType)` is `ir.VectorType` (`<N x i1>` for masks).
  `FnCodegen.vector_op` emits every `VectorOp`: lane-wise instructions,
  `vec_reduction` (`llvm.vector.reduce.*`; float add / mul start at `-0.0` /
  `1.0`, no `reassoc`), `vec_saturating_mul`, `vec_convert` /
  `vec_convert_ok`, `shufflevector` with constant masks, loads and stores
  through `vec_elem_ptr` / `byte_gep` with the element's alignment.  The
  lifted math uses `VEC_FLOAT_INTRINSICS` / `vector_suffix` (`.v4f32`).
  `vector_constant` writes a `Const` whose value is a lane tuple.
* `FeatureAttributes` (a subclass of the frame-size attributes) adds
  `"target-features"="+a,+b,..."` (`targets.fn_features_attr`) to a function
  with `target_features`; `emitted_program` skips `foreign_target` functions
  (a function-table slot for one is null: sema allows such a table only in
  code that is not lowered, D-329).
* `by_pointer(ty)` (D-329): a parameter or result holding a vector wider
  than 16 bytes (a mask of more than 16 lanes), directly or in a struct /
  tuple / array field (`holds_wide_vector`), crosses a Charmi call through a
  pointer like a large aggregate (`arg_address` spills a first-class value),
  because its register convention depends on the CPU features.  An enum's
  payload unit past `i128` is `<k x i64>` (LLVM aligns it to its size, as
  `layout_of` does).  With `-g` a mask is an unsigned integer of its bytes.
* The driver links libm (`needs_libm`) when the IR declares an intrinsic
  LLVM may expand into libm calls (`llvm.round.*`, `llvm.fma.*`, ...).
* `arch_intrinsic` emits std.arch's intrinsics (`llvm.x86.ssse3.pshuf.b.128`,
  `llvm.x86.sse42.crc32.*`, `llvm.aarch64.neon.tbl1`, `llvm.aarch64.crc32*`).
* `cpu_has`: `cpu_features_global` (`.charmi.cpu_features`, an `i64`),
  `cpu_detect` (`charmi:cpu_detect`: x86 `cpuid` / `xgetbv` as `ir.InlineAsm`
  mapped by `X86_CPUID_BITS`, AArch64 `getauxval(AT_HWCAP)` by
  `AARCH64_HWCAP`), called from the start-up's `main` or registered with
  `add_constructor` (`llvm.global_ctors`) in a library build.  `init_llvm`
  calls `initialize_native_asmparser` (only the host's parser exists).
* `hint.unreachable` is a `LocatedUnreachable` with `!charmi.hint` metadata
  (the trap audit's tag).  debuginfo.py: a vector is `DW_TAG_array_type` with
  `DIFlagVector`.

### `linear dyn` (phase 5c, D-237)

* `mem_type(LinearDynType)` is `{ ptr, Allocator, ptr }`.
  `make_view` builds it from a `MakeLinearDyn` (the box's `ptr` / `alloc`
  fields by their LLVM indices, then the table) and reads `{ data, vtable
  }` through the reference of a `LinearDynView`.  A table with consuming
  entries is `ldyn_table_type(iface)`: 4h's `vtable_type` plus one `ptr`
  per consumer.  `consumer_callee` loads slot `consumer_field(k)` typed
  `charmi_fn_type((*mut u8, Allocator, params..), ret)`; `view_call` then
  passes the data pointer and the allocator (by pointer when it is
  indirect).  DWARF: a struct with `data`, `alloc` and `vtable`.

## The charmi command

`charmi` is charmc's binary under the language's name (D-2018; `argv[0]` decides nothing).  cli.run dispatches the
tool's own commands first: the overview, `help CMD` (cli.help_for), `--version` (`--json`: cli.version_json),
`new` / `init` (scaffold.charmi), `add` / `remove` / `tree` / `clean` (pkgcmd.charmi, editing charmi.toml with
manifest_edit.charmi), then the compiler's (`fmt`, `audit`, `fix`, `lsp`, `bindgen`, `cache`, `fetch` / `update`,
and `build|run|check|test` through parse_args).  usage.charmi holds the texts: OVERVIEW and one per build command
(BUILD_USAGE, RUN_USAGE, CHECK_USAGE, TEST_USAGE; usage_of / usage_line); a usage error prints the error and
cli.usage_hint (the usage line and ``run `charmi help CMD` ``).  A package's build passes a `Unit` (name, version,
`target/` path) down run_file / cmd_build / cmd_run / cmd_check to compile_with, which writes the status lines
(D-2023: `Compiling` when the `build_hits` counter did not move, `Finished`; only when cli.shows_status: not
`-q` or `--json`, and stderr a terminal (sys.is_terminal) or `-v`) or, with `--json`, the events of
events.charmi (`diagnostic` from the `Diagnostics` accessors in the human renderer's order, `artifact`,
`finished`) on stdout instead of rendering.  The caches are below `$XDG_CACHE_HOME/charmi` (buildcache.root_dir;
deps.package_cache_dir is its `pkg/`).  tests/charmc/wasm_build.py links `build/bin/charmi` and `build/bin/charmc`
to HEAD's binary; driver.default_stdlib finds `std/` above the executable's real path.

Profiles (D-2027): project.read_profiles reads the root manifest's `[profile.NAME]` tables into
`Manifest.profiles` (`ProfileSpec`: only the settings written; a dependency's are skipped) and checks every
`inherits`; project.resolve_profile walks the `inherits` chain to a built-in (`builtin_profile`: dev, release, small)
and applies the tables from there outward.  cli.apply_profile (run_args, before any compile; not with `--variants`)
picks the name (`--profile` / `--release`, else `-O2` release / `-Os` small, else dev), reads the manifest around
FILE or the working directory on diagnostics of its own, and writes the profile's settings into the CliArgs flags
that were not given (`level_given`, `debug_given`, `static_given`, `profile_leak`), so the driver and the build
cache see only flags; `profile_of` names `target/<profile>/`, the `Finished` line and the `--json` events.
`tree --json` (D-2026) is pkgcmd.tree's `json` mode: package_event / package_event_rest per node.

Workspaces (D-2034..D-2037): project.read_workspace_table reads `[workspace] members` / `exclude` into
`Manifest.ws_members` / `ws_exclude` (`is_workspace`); a dependency's table is skipped.  project.read_manifest of a
root manifest (not a dependency's) sets `Manifest.workspace`: its own directory for a root, else
project.find_workspace (workspace_above: walk up to the first `charmi.toml` with `[workspace]`, parse just that table
with workspace_patterns, match the package's path with member_matches / glob_segment; the reads go through
inputs.isfile / read_text so the build cache's input log sees them).  project.lock_dir (workspace ?? dir) is where
deps.charmi reads and writes `charmi.lock` (lockdir; path sources relative to it; keep_other_entries keeps the other
members' entries), where cli.target_path puts `target/`, and what driver.build_inputs and the language server list.
workspace.charmi turns a start directory into a `Workspace` (load: the root, the members in order, `here`; D004 /
D008 for bad members; a package on its own is a workspace of one) and answers `find`, `unknown_package` and
`is_program`.  cli.run_members (build / run / check / test without FILE) keeps today's path (one_member on ".")
unless `-p` / `--workspace` / `--exclude` were given or it runs at a virtual root, then runs run_package (start
directory = the member's) or cmd_test (the member's directory as `test DIR`) per member on diagnostics of its own,
with the test summary at the end.  cli.apply_profile reads the root manifest's profiles for a member.  pkgcmd.tree
loops tree_of over the selected members; pkgcmd.clean removes the root's `target/` (clean_members for `-p`).
scaffold.join_workspace appends a new package to the first `[workspace]` above with manifest_edit.add_member.

## charmi doc and doc examples

`charmi doc` (charmc/src/docgen.charmi, D-2082) lexes and parses each module of the package and of std (driver.read_source
and driver.parse_into; no sema), walks the module's items and the members of types (also the type a `fn ... type`
returns), and copies names, signatures (source text up to the body, dedented), `///` texts (fields and variants:
scraped from the lines above, as the language server does) and line numbers into one byte pool (`Site`).  Only
when the pool is complete are pages rendered from views of it: docmd.render turns the Markdown into escaped HTML,
`LinkSet` gives each page its links (the module's own items, then full paths, then unique type names), and the
site is written to target/doc.  Doc examples (D-2083): when a test runner is compiled, driver.doc_test_scope sets
`Diagnostics.doc_tests`; driver.read_source (the entry) and resolve.load_module (a module of the tested scope) run
doctest.rewrite on the text before parsing, mark the file (`mark_doc_file`), and the parser lifts a `test` found in
a member list of a marked file to module level (`lift_doc_test`).  The rewrite keeps every line and column.

Features (D-2042..D-2046): features.charmi.  project.read_doc hands `[features]` to features.read_features_table
(`Manifest.features`, one `FeatureSpec` per entry, its items `,`-joined in one pool text) and a dependency entry's
`optional` / `features` / `default-features` to read_dep_feature_key (`DepSpec`); features.check_features then checks
the manifest (D015: unknown items, `dep:` rules, cycles; W004). driver.stage_project calls features.resolve after the
search path is built: a work list over the packages from the root (`--features` / `--no-default-features` /
`--all-features` as `features.Selection`), the requests of every built package to its dependencies repeated until
nothing changes (Cargo's union), written to `PackageInfo.features_on` / `features_declared`.  sema copies them into
`state.EmbedPkg` (embed_check.set_search_path); reflect_body's `build.feature` finds the calling package through the
call's file (module -> root -> package, as `@embed_file` does) and folds to a `bool` literal or reports D015.
buildstore.build_key adds the canonical selection (features.canonical: sorted, deduplicated) and the two flags.

`charmi watch` (D-2067, D-2068) is watch.charmi, dispatched from cli.run before the compiler's commands.  It
spawns this executable again (sys.exe_path_into) with CMD and its arguments, and polls the root (the manifest's
directory made absolute, so a removed package is a failed `stat`): watch.fingerprint walks it with sys.list_dir and
sys.stat_ids (lstat) and folds path, inode, size and mtime into an order-independent sum (`ignored` names the
skipped entries).  watch_loop starts a run once `State.last_change` is DEBOUNCE_MS old; supervise polls the child
(`try_wait`) and the tree, and for `run` / `test` stops the child on a change (watch.stop: SIGTERM through
sys.signal_pid to the child and the descendants read from /proc/PID/task/*/children, SIGKILL after
KILL_AFTER_MS).  poll keeps the interval at max(POLL_MIN_MS, POLL_FACTOR x the last walk).  Tests:
tests/charmc/test_watch.py.

## Driver and CLI

```
charmc build [FILE...] [-o OUT] [-O0|-O2|-Os] [-g|-g0] [--emit-llvm[=PATH]] [--emit-deps PATH] [--target TRIPLE] [--main-stack SIZE] [--leak-check] [--error-format=human|short] [--stdlib DIR] [-I DIR]... [--no-cache]   # --no-cache: phase 7c (D-440..), build/run/check/test
charmc run [FILE...] [build flags] [-- program args]   # build to a temp dir, exec, forward exit status
charmc check [FILE...] [--dump-cir] [--emit-deps PATH] [--error-format=...] [--stdlib DIR] [-I DIR]...  # front end + CIR checks, no codegen
charmc test [FILE...|DIR] [--filter TEXT]... [--exact] [--timeout SECS] [--no-run] [build flags but -o]   # phase 5a (D-216, D-219); --target / --no-run phase 6h (D-387)
charmc fmt [--check] [--error-format=human|short] [FILE|DIR|-]...   # phase 5.2 (D-309); see "Formatter"
charmc audit [FILE|DIR|std] [--format=human|json] [--target TRIPLE] [--deny-unsafe] [--require-safety] [--no-tests] [--include-std] [--stdlib DIR] [-I DIR]... [--link-arg FLAG]...   # phase 7b (D-430..D-438); see "Audit"
charmc cache dir|stats|clean   # phase 7c (D-440..); see "Phase times and the build cache"
```

`cache` is dispatched like `fmt`, before `parse_args`, to
`buildcache.cache_main`; exit status 2 for a missing, unknown or extra
argument.  `--no-cache` (parsed with the build flags; `CHARMI_NO_CACHE=1`
does the same) makes the process neither read nor write the cache
(`buildcache.disable`).

`fmt` is dispatched by `__main__.main_inner` to `fmt.cli.main` before
`parse_args` (it takes no build flags); `__main__` imports `driver` and
`cir` -- and so codegen and llvmlite -- only inside the functions that
compile (`compile_with`, `build_front`, `cmd_build_variants`, `cmd_run`), so
`charmc fmt` starts without them (D-309).

`bench` (phase 12i, D-2069..D-2071) is `test` with `Options.bench`: the parser makes a `bench "x" { .. }` a
`TestDecl` with `is_bench` and `measure { .. }` an `ast.Measure` (S010 for none or two); `sema.tests.collect_mods`
keeps only the benches in bench mode and skips them in test mode; `control.check_measure` checks the block as
`while std.bench.measure_next() { .. }` (`tests.measure_next_call`; the driver loads std.bench implicitly).
`testrun.run_benches` runs each with `CHARMI_BENCH="BUDGET_NS SAMPLES"` (`run_one_in`), splits the `sample` records
off the verdict (`benchrun.split_record`) and reports, saves and compares with `benchrun` (statistics on the
records, no clock).  The intrinsics `bench.state` (a 1 KiB zeroed global) and `bench.keep_addr` (an empty `asm`
with a memory clobber) are std.bench's.

`test` (`charmi0/testrun.py`; `__main__.cmd_test`, `check_test_args`):
`select_targets` turns the arguments into executables (`testrun.Target`:
a FILE; the package around the working directory, or a DIR with
`charmi.toml` -- every file of its own roots and of `tests/`, the entry its
entry module if any, `package_target`; the standard library's directory,
`std_target`); `test_target` compiles each with `driver.Options(tests=True,
test_runner=True, test_scope=..., test_files=...)` into a temporary
directory (compile errors: status 1, no test runs), filters
`HProgram.tests` (`selected`: `--filter` substrings of `module: name`,
`--exact` equality with the name or `module: name`), runs each selected
test in its own process (`run_one`: argument the index, fd 3 a pipe moved
there in the child, stdout / stderr captured; `verdict_of` reads the
record: `ok`, `fail <description>`, `error NAME`; a signal or an exit
without a record fails; a process still running after `--timeout SECS`,
default `__main__.DEFAULT_TEST_TIMEOUT` = 60, 0 for none, is killed and
fails, D-219) and prints the report (`test <module>: "<name>"
... ok|FAILED`, the failures' descriptions and captured output, `test
result: ...`; `write_failures`, `write_summary`).  Exit status 0 when every
selected test passed, 1 for a failure or compile errors, 2 for usage /
internal errors.  `check` sets `Options.tests` (the entry FILE's tests, or
without FILE those of the package's loaded own-root modules); `build` /
`run` do not.

FILE is the entry module of a program; the modules it imports are found
on its search path (spec 7.6; D-100): the source roots of the package
enclosing FILE (the `charmi.toml` at or above its directory, `[source]
roots`, default `src`; without one, FILE's directory), the `[source] path`
entries, the `-I DIR` / `--path DIR` roots (`driver.Options.search_paths`,
repeatable), and the standard library, `--stdlib DIR`
(`driver.Options.stdlib`, default `<repo>/std`,
`project.default_stdlib`), as package `std`.  Without FILE, the package
around the working directory is built from its entry module (`[package]
main`, default `main`; `__main__.find_package_entry`, D-107), the manifest
passed on as `driver.Options.manifest`; the default executable is named
after `[package] name`.  A `-I` / `--path` / `--stdlib` that is not a
directory is a usage error (`__main__.check_search_dirs`), and `link`
reports an output path that is a directory as D002 before running the
linker (an output starting with `-` is passed as `./-x`; D-109).  `-g` adds DWARF debug information at any
optimization level; it is off by default (`-g0` turns it off again;
`check` rejects it; D-098).  The driver's first stage, `project`, builds
the search path (`res.search`; a D004 stops there); the `parse` stage
parses the entry file; the `resolve` stage reads and parses the imported
ones, so their syntax errors stop the pipeline after resolve.
`driver.Options.entry_main` False checks the entry as a library module
(its `main` is not checked; the language server, D-107).  After the CIR
checkers (`callgraph` last, P006) the back end runs `codegen` (which first
chooses the main thread's stack, `choose_main_stack`: `--main-stack SIZE` =
`driver.Options.main_stack`, else `[package] main-stack` of the program's
`charmi.toml` = `project.Manifest.main_stack`, else 8 MiB; sizes by
`project.parse_size`, D-131) and the `stack` stage (P007 for
`program_entry`, `main`, with `Result.frame_sizes`; `Result.stack_bound`);
no executable is linked when it fails.

`--emit-deps PATH` / `--emit-deps=PATH` (phase 4d, D-166;
`driver.Options.emit_deps_path`) makes `compile_file` write a Make-style
depfile once the compile succeeded (`driver.write_depfile`, atomically
through `embed.write_atomic`; D002 when it cannot be written; nothing when
the compile failed): `TARGET: DEP...` from `embed.depfile_text` -- the
target is `Options.output` (`-o`, or the default executable), for `check`
the entry FILE; the dependencies (`driver.build_inputs`) are every module
file of `scope.graph.modules` (std included), the `charmi.toml` and every
file of `HProgram.embedded_files`, as printed, sorted, deduplicated, with
`\ ` / `\<TAB>` for a space / tab, `\#` for `#`, `\:` for `:` and `$$`
for `$` (`embed.make_escape`); a path with a newline or carriage return is
D002 and nothing is written (`embed.depfile_problem`, D-169).  Paths are
written back as their bytes (surrogate escapes).  It needs a single FILE
and is a usage error with `run`.  `driver.Options.embed_cache` (an
`embed.FileCache`) is passed to the sema stage's `embed.EmbedSession`
(`Result.embeds`).

Several FILEs (`run tests/run/*.charmi`, spec 10) are processed one after
another, each under a `==> FILE <==` line on stdout (decisions D-046).

Exit status: 0 success; 1 compile errors (diagnostics on stderr); 2 usage /
internal errors. Linking: `cc` (clang preferred: use `$CC`, else `clang` if on
PATH, else `cc`) with `-no-pie` not required; pass collected `@link` libs.

### `main(env: Env)`, the start-up and the leak checks (phase 5f, D-255, D-262)

* **`main` forms.** D-016's `pub fn main() i32` / `void` keep their
  start-up (the user's `main` has link name `main`).  `pub fn main(env:
  Env) R` (`R` = `void`, `!void`, `E!void`) is an ordinary function:
  `Checker.build_env_start` generates HIR `charmi:env_start(argc: i32,
  argv: usize, envp: usize) i32` with link name `main` that calls std.env's
  private `from_os` and the user's `main`, then `start_ok(leak_check)` or,
  per `Err` variant, `start_err("Variant")` (`error: Variant` on fd 2, exit
  1 through `_exit`).  `Env` is a soft built-in name: the parser sets
  `ast.Module.names_env` when a file has the identifier, and resolve loads
  `std.env` (`ENV_MODULE`).
* **C start-up.** `StartupGen.gen_main` is `i32 @main(i32, ptr, ptr)` for
  every program; the context is `[8 x i64]` (slots 4-6: argc, argv, envp)
  and `gen_start` passes them to a start-up that takes them
  (`StartupGen.takes_os`: an `Env` program's `main`, or a test runner).
  Those programs ignore SIGPIPE (`signal(13, SIG_IGN)`) before the thread
  is created.
* **`--leak-check`** (`CliArgs.leak_check`, `driver.Options.leak_check`,
  `driver.choose_leak_check`: the flag, else `[build] leak_check` of
  charmi.toml via `project.read_build_table`) is passed to
  `sema.check(..., leak_check)`, which bakes it into the `start_ok` call:
  after `Ok` the process allocator must have no live allocation, else
  `error: N allocations (B bytes) still live at exit` and status 1.  Phase
  7h (D-519): sema also folds the typed intrinsic `heap.leak_checked` to
  that setting (`True` or `"all"` is true), so std.heap's
  `ProcessAllocator` compiles to the platform `malloc` path or to the
  process Gpa, never both; the setting is already in the build-cache key.
* **The platform allocator** (phase 7h, D-519, D-520): `heap.c_free(p, n)`
  is a codegen call of `free_sized` or `free` (`ModuleGen.c_free_fn`, through
  `declare_extern`, so it shares std's own `free` extern and cexport's
  `@export("free")`), `heap.c_max_align()` a constant, both from
  `cheaders.malloc_facts` (kind "malloc": <stdlib.h>'s declarations and
  `_Alignof(max_align_t)` compiled to assembly, `MALLOC_PROBE`; cached like
  the other facts, CACHE_VERSION 4; D013 when unknown).  `heap.tls_stripe`
  is a thread-local word (`charmi:heap_stripe`) holding the thread's stripe
  (1 + a round-robin index) for the counters and the Gpa's heaps.  Layout of
  `heap.process_state` (16 KiB): std.os.signal's self-pipe and busy words at
  992/996 (D-2641), std.testing's fuzz SIGINT words at 1000/1004, std.llvm's words at 1008/1012, std.sys's
  descriptor lock at 1020, the parking lot from 1024, the next stripe at
  10176, 16 counter stripes of 64 bytes at 10240, the reported peak at
  11264, the process Gpa from 11392.  `heap.c_state` is 4096 bytes.
* **Tests.** `test "t" (env: Env, alloc: Allocator)`: `charmi:test_main`
  takes `(index, argc, argv, envp)`; `Checker.test_args` builds `from_os(..)`
  for an `Env` parameter and `heap.process()` for an `Allocator`
  (`test_param_kinds`; T037 otherwise).  std.testing's `runner_pass`
  writes `leak N B` instead of `ok` when the process allocator has live
  blocks after a passing test; `testrun.verdict_of` reports `leaked N
  allocations (B bytes)`.

### Linking and `--emit-obj` (phase 6a, D-337, D-338)

`Options.link_args` (`--link-arg FLAG`, repeatable; `--link-arg=FLAG` in a `--variants` set, `Variant.link_args`)
and `[build] link_args` (`project.read_build_table`; `driver.manifest_link_args`) are joined by `link_args_of` --
manifest first -- and passed to `cc` after the objects and before the `-l` libraries (`HProgram.link_libs`, unique,
first-seen order).  `Options.emit_obj_path` (`--emit-obj PATH`) adds the "object" stage (`write_object`): the
module's object, with the start-up only when the program has `main`; given alone, no executable is linked.

### Static executables (phase 7d, D-447..D-457)

charmi0/staticlink.py (stdlib only) is the shared module: the LLVM-libc directory (`find_libc`: `--llvm-libc` /
`[build] llvm-libc`, `$CHARMI_LLVM_LIBC`, else the newest complete entry of `cache_root()` for the architecture (charmc:
the one the most vendored dependencies were built against, the newest on a tie, so a newer libc built alone does not
hide aws-lc's; the builders take the newest); the
layout is `lib/{libc.a,libm.a,crt1.o,crti.o,crtn.o,libclang_rt.builtins-<arch>.a}`, `include/`, `VERSION`,
`COMPLETE`), `static_link_command`, `link_flags` (the `@link` libraries a static build maps to nothing or refuses),
the ELF `.symtab` and `ar` readers (`elf_symbols`, `ar_members`, `archive_symbols`) and `missing_symbols`.
`targets.TargetInfo.static` (`make_static`: the triple's environment becomes `llvm`, `target_supported` accepts `-gnu`,
none and, on Linux, `-llvm`; `-musl` is D005 with the help "use `--static`") is set by `driver.settle_static`, which
`compile_file`, `compile_front` and `cached_variant` call before anything reads the target: it combines `--static` /
`--no-static`, `[build] static` (`project.Manifest.static`, `llvm_libc`) and an `-llvm` `--target`, and rewrites
`Options.target_info` / `target_triple` (D012 for macOS and Windows).  The build-cache keys include `static`
(`buildcache.target_parts`, `OPTION_KEYED`); `llvm_libc` reaches only the link, which a hit repeats.

No import check runs after `resolve` any more (phase 7d's `check_static_imports` is gone, D-459): `std.crypto` is available
in static builds.  The link stage first reports D012 for the `@link` libraries a static build refuses
(`refused_static_libs`: `dl`, `ssl`), resolves the libc directory (D012 "no LLVM-libc for ..." with the build
command; D012 "cannot be used" when `staticlink.check_archives` finds `libc.a` or the builtins unreadable), drops `crypto` from the
libraries when the object and the link arguments need nothing LLVM-libc lacks (`driver.unused_crypto`: an imported but unused
`std.crypto.aes`, D-460; a `-lcrypto` link argument always stays), resolves the OpenSSL
directory when the program links `crypto` (`driver.static_openssl`, `staticlink.find_openssl`: `--openssl` /
`[build] openssl`, `$CHARMI_OPENSSL`, else the newest complete `openssl-*-<arch>-*` entry whose `VERSION` says it was built against
the libc recipe in use; D012 "no OpenSSL for ..." with the build command; D012 "cannot be used for <triple>" when
`staticlink.check_openssl_archive` finds `lib/libcrypto.a` no ELF archive with symbols or built for another architecture, by
the members' `e_machine`, D-460), runs
`check_static_symbols` (every undefined symbol of the object and of the `--link-arg` objects/archives
that no `libc.a`, builtins or object defines is D012 at its `extern` declaration, with `staticlink.REPLACEMENTS`'
help; `libcrypto.a` is one of those archives; the span comes from `Result.extern_spans`, kept in the build cache, and is used
only for a name the program's own object needs, so a same-named `extern` elsewhere is never blamed for an archive's need; a
name the object needs that the cache's OpenSSL entry defines gets the help to put it in an `@link("crypto")` block,
`driver.libcrypto_names`, D-460) and calls
`link(.., libc_dir, openssl_dir)`, i.e.
`driver.static_link`: `CC [--target=T] -static -nostdlib -nostartfiles -o OUT crt1.o crti.o OBJ LINK_ARGS [-LSSL/lib] -LDIR/lib
-lLIB.. DIR/lib/libc.a DIR/lib/libm.a BUILTINS crtn.o` (the archives by path: `zig cc` reads `-lc` as its own libc;
`-static` alone gives `ET_EXEC`, D-455; `-lcrypto`, only when the program's libs hold `crypto`, stands before libc.a).  A `$CC` that is not clang is D012; a failed cross link gets
`cross_link_hint`'s `zig cc -target <arch>-linux-none`.  `--target` with the `llvm` environment on another OS or an
unknown architecture is D012 in `settle_static`.  `charmc test std --static` runs every std module, the crypto ones included.

**Static-PIE (phase 7f, D-501..D-506).**  `Options.pie` (`--pie` / `--no-pie`, else `[build] pie`, else on; settled in
`settle_static`) chooses the link only: it is in `buildcache.OPTION_EXCLUDED`, since the object is the same for both kinds.
Every object is PIC (`create_target_machine`: `reloc="pic"`, amending D-454), and a static build's thread-locals
(`ModuleGen.thread_local_i64`: `charmi:depth:*`, `charmi:stack_limit`, `charmi:fiber_slot`) are
`thread_local(localexec)`, so the object has `R_X86_64_TPOFF32` / `R_AARCH64_TLSLE_*` only and never calls
`__tls_get_addr`; a dynamic build keeps general-dynamic.  The static-PIE link is `CC [--target=T] -static-pie -nostdlib
-nostartfiles -Wl,-e,__charmi_rstart -o OUT rstart.o crt1.o ...` (`zig cc`: `-static -pie`, since it reads `-static-pie`
as a non-PIE link); `rstart.o` is `codegen.self_relocation_object(triple)`, written next to `main.o` by
`driver.static_link`.  Why it exists: LLVM-libc (22.1.2 and the pinned main commit alike) has no `rcrt1.o` and its
`do_start` applies only `IRELATIVE` from `__rela_iplt_*` (which a PIE does not have), never `R_*_RELATIVE`.
`self_relocation_ir` is plain IR: `charmi:self_relocate` walks `_DYNAMIC` (`DT_RELA`/`DT_RELASZ`, `DT_RELR`/`DT_RELRSZ`)
relative to `__ehdr_start` -- both `external hidden`, NOT weak: a weak one is loaded from the GOT, which is not yet
relocated -- applies `RELATIVE` entries and RELR words, skips `NONE`, and calls `charmi:rstart_fail` (machine code in
`.text` like the fiber switch: `write(2, ..)` and `exit_group(127)`, D-391's reason) for anything else;
`__charmi_rstart` (`"stackrealign"` on x86-64: the ELF entry has `rsp` 16-aligned and no return address) calls it and
`musttail`-calls `_start`, which finds `argc` where the kernel left it.  The object has only PC-relative and branch
relocations.  After the link, `staticlink.check_static_pie` (stdlib ELF reader) requires `ET_DYN`, no `PT_INTERP`, a
`PT_DYNAMIC` with no `DT_NEEDED` / `DT_TEXTREL`, and only `RELATIVE` / `NONE` in `DT_RELA` and `DT_JMPREL`, else D012
"the static-pie executable needs the relocation `R_..`" (the output is removed; help "build with `--no-pie`").  A
link that fails with the linker's "recompile with -fPIE" gets D002's help to rebuild that input with `-fPIE`.  RELRO:
`StartupGen.protect_relro` (static builds, both kinds) reads the program headers at `__ehdr_start + e_phoff` (GNU ld's
static-PIE has no `PT_PHDR`), takes the load bias from the `PT_LOAD` at file offset 0 and `mprotect`s the whole pages
of `PT_GNU_RELRO` `PROT_READ`; a failure is the start-up failure line and status 71.  `.init_array` callbacks run
before it (in LLVM-libc's `_start`), with RELRO still writable.  `staticlink.elf_relocations` /
`position_dependent_relocations` are the reader `tools/llvm_libc_probe.py --pic DIR` uses (0 non-PIC members in libc.a,
libm.a, the builtins, the crt files and libcrypto.a on both architectures).

tools/openssl_build.py (D-459; stdlib + `staticlink`) builds the OpenSSL entry: it extracts the pinned tarball under
`<cache>/src/`, runs `perl Configure` (`-nostdinc`, the clang resource headers and the libc entry's headers, nothing else:
no shim; what LLVM-libc 22.1.2 lacked the pinned main commit has, D-460, D-500)
out of tree with the option table `OPTIONS` (one comment per option), then `make build_generated` and `make libcrypto.a` (two
runs: one `make` with both targets compiled the asn1 files before the generated headers existed), audits the archive
(`archive_audit`: what it needs and does not define, minus `libc.a`, `libm.a` and the builtins, must be empty; the list is the
entry's `UNDEFINED` file), checks `configuration.h` seeds from `getrandom` only (`staticlink.rand_seed_problem`) and writes
`lib/libcrypto.a`, `include/openssl/`, `LICENSE.txt`, `VERSION`, `UNDEFINED`, `COMPLETE` (last).  The recipe hash covers the version, the
tarball sha256, the architecture, the option table, `clang --version` and the libc recipe; not
`--jobs` or the cache location, and the libc include path is relative to the build directory, so the archive's
bytes do not either (D-460); `<cache>/.<entry>.lock` (`flock`) makes a second build of one entry wait.  tests/unit/test_openssl.py tests it with fake `perl` / `make` / `clang` scripts and a fake
tarball; its `RealOpensslTests` need the built entries.

`std.target.is_static()` is the typed intrinsic `target.is_static` (`sema.TYPED_INTRINSICS`, an `HBoolLit`).  std has no
static-only C paths: the LLVM-libc cache entry is built with third_party/patches/llvm-libc (D-456), so the start-up, std.sys
and std.net call the same functions as a glibc build.  A static object is compiled with the `static` relocation model
(`create_target_machine`, D-454): local-exec thread-locals, no `__tls_get_addr`.
tools/llvm_libc_probe.py `--program OBJ --entrypoints tests/data/llvm_libc_entrypoints/<arch>.txt` is the per-program
coverage check (`test_static.ProgramCoverageTests` adds the entrypoint lines of the patch series to the upstream lists;
compiler-rt builtins are counted apart).

`errno` (D-457): std.sys.errno_slot declares the run-time intrinsic `sys.errno_location` (`fn _() *mut i32`,
`sema.RUNTIME_INTRINSICS`), the only way std reads or sets `errno`.  Codegen (`ModuleGen.errno_location`) declares and
calls `ptr NAME()`, NAME from `codegen.Options.c_fact("errno")`, which the driver sets to `driver.c_fact_for`:
charmi0/cheaders.py (stdlib only) preprocesses `#include <errno.h>` plus a marker and `errno` with the target's headers
(`preprocessor_commands`: for a static build the LLVM-libc entry's `include/` and clang's resource directory with
`-nostdinc`; otherwise the link's C compiler with `--target=`, then `zig cc -target` as the fallback for a cross target
whose headers the compiler lacks) and parses the expansion (`errno_function_of_tokens`: `(*NAME())` under parentheses,
casts, attributes, `__extension__`).  The answer is cached in `<build cache>/cheaders/<sha>.json` with the size and
mtime of every header the line markers name and of the compiler executable.  D013 when no command gives an answer
(codegen gets the placeholder `charmi.errno.unresolved`; the compile fails).  A static build's libc is resolved once
per compile (`driver.static_libc`, kept in `Options` for the same `Diagnostics`), so D012 for a missing libc is
reported once, at code generation.  The call graph counts the intrinsic as an extern call of `callgraph.ERRNO_STACK`
(2048) bytes (`callgraph.ERRNO_FN`).

The same machinery gives two more facts (D-458), each its own `cheaders.answer` kind and cache file:
`sys.spawn_addchdir` (`unsafe fn(fa: *mut u8, path: *u8) i32`, declared in std/sys.charmi as
`posix_spawn_file_actions_addchdir`) is lowered by `ModuleGen.spawn_chdir` to a call of the file action the
preprocessed `<spawn.h>` declares (`spawn_chdir_of_text`: the POSIX.1-2024 name, else `_np`; the call graph counts
it as `callgraph.SPAWN_CHDIR_FN`, 16384 bytes), and `sys.c_layout` (`fn() *usize`) is the address of the private
constant `@".charmi.c_layout"` (`ModuleGen.c_layout_global`, `codegen.C_LAYOUT_FIELDS`: the offsets of
`st_mode`, `st_size`, `st_mtim.tv_sec`, `.tv_nsec`, the sizes of `pthread_mutex_t`, `pthread_cond_t`).  The layout
comes from compiling `cheaders.LAYOUT_PROBE` to assembly (`compiled_asm`: the preprocessor command with `-S -o FILE`)
and reading the array back (`layout_of_asm`: `.quad` / `.xword` / `.8byte` after the label, `_`-prefixed on
Mach-O); `layout_problem` refuses what std's 256-byte buffer and 64-byte parking-lot halves cannot hold.  D013 is
reported once per compile (`driver.C_FACT_WHAT` names the first fact that failed).

tools/llvm_libc_probe.py lists what static builds need (std's `extern "c"` blocks, `staticlink.STARTUP_C_FUNCTIONS`,
`COMPILER_EMITTED`, and for an entry directory its `errno` function) and compares it with an archive or an upstream
`entrypoints.txt`; tools/llvm_libc_build.py builds the cache (the pristine tree copied to `src/x-patched-<hash>` and
the patch series applied with `git apply`, its contents in the recipe hash; two `runtimes` builds: libc with scudo as
its `malloc`, then the compiler-rt builtins against the libc's headers; zig's lld and kernel headers; D-455, D-456;
`--source DIR` builds a developer's tree incrementally into `<version>-<arch>-dev`); tools/ci_static.sh is ci.sh's `static` stage; tests/unit/test_static.py (fake libc directories made with clang,
a `$CC` script that records its arguments) and the cache-gated RealLibcTests are the tests.

### `--c-malloc=charmi` (phase 7g, D-507..D-513)

`Options.c_malloc` / `Manifest.c_malloc` ("scudo" | "charmi", settled in `driver.settle_static` after
`settle_target`; D014 for `charmi` without a static target and for `--leak-check=all` without `charmi`).
`driver.uses_c_malloc` adds `std.heap.cexport` to the `resolve` stage's implicit modules (the language server's
`lsp/analysis.c_malloc_charmi` likewise); `testrun.std_target(tests_only=True)` leaves the file out.  cexport's
`@export`s are exempt from N002's extern and C-library checks (`sema.is_c_malloc_export`, `check_c_malloc_extern`:
T026 for an `extern` of a family name with another C signature), and `ModuleGen.declare_extern` returns the export's
C entry (`exports_by_symbol`) for such an extern.  std.heap.cmalloc's state is the intrinsic `heap.c_state`
(`ModuleGen.c_state_global`, `C_STATE_SIZE` = 1024 bytes, `.charmi.c_state`, emitted on first use): a `GpaState`
and, at byte 1016, the lock.  Scudo stays in the one LLVM-libc entry; the link is unchanged (the object precedes
`libc.a`); `driver.check_c_malloc_family` runs `staticlink.c_malloc_missing` (the WEAK C names of `libc.a`'s
`MALLOC_MEMBER`, `wrappers_c.cpp.o`, read by `libc_malloc_family` / `weak_definitions`) before the link, and
`driver.duplicate_malloc` turns the linker's duplicate-definition message into the D002 help.  `--leak-check=all`
makes sema's `build_env_start` call std.env's `start_ok_all` (`env_start_all`) instead of `start_ok(true)`.

### `charmc bindgen` (phase 6b, D-340, D-341)

`charmi0/bindgen/` turns a C header into a Charmi module through libclang; it shares no stage with the compiler
(it imports only `targets`, `diagnostics`, `lexer` / `resolve` for the reserved names, and `fmt`).  The command
is dispatched in `__main__.main_inner` before `parse_args`, like `fmt`.

Pipeline (`bindgen.generate`):

1. **`clang_env.py`** -- `load()` imports `clang.cindex` (the `bindgen` uv group: the PyPI `libclang==18.1.1`
   wheel; `uv sync --group bindgen` verified on the reference host, which also has `libclang-21.so.1`) and
   chooses the library: `CHARMI_LIBCLANG`, the wheel's `clang/native/libclang.so`, `ctypes.util.find_library
   ("clang")`, `/usr/lib/llvm-*/lib/libclang*.so*` and `/usr/lib/*/libclang-*.so.*` newest first
   (`system_candidates`, `version_key`); once per process (`LOADED`), `EnvError` -> D006 otherwise.
   `include_args(cross)` gives `-resource-dir` (`clang -print-resource-dir`, else `cc -E -v`) and, for a host
   build, `cc -E -v`'s search list as `-isystem`.  `Extra` declares, with ctypes, the libclang calls the
   bindings lack: `clang_Cursor_Evaluate` and the `clang_EvalResult_*` getters, `clang_Cursor_isFunctionInlined`,
   `clang_Cursor_isMacroFunctionLike`, `clang_Type_getNullability` / `clang_Type_getModifiedType`
   (`strip_attributed`), and `arg_types` / `kind_id` / `known_kind`, which read type kinds without the bindings'
   `TypeKind.from_id` (it raises ValueError for attributed types and `_Float16`; an unknown kind is a skip, and
   `Walker.analyze` turns any ValueError left into a skip, never I001).
2. **`walk.py`** -- `Walker.parse()` (`-x c -std=gnu17`, `-target`, the include arguments, `--clang-arg`s;
   `PARSE_DETAILED_PROCESSING_RECORD` for macros, `CXTranslationUnit_IncludeAttributedTypes` for `_Nonnull`);
   errors become `ClangError`s -> D007.  `run()` walks the
   translation unit's top-level cursors once, in order: roots (`in_scope`: HEADER's own declarations, or with
   `--allow` a full match of the C name, the header path or its base name) are `reach`ed -- a `Decl` keyed by
   USR (location for the rare cursor without one) put on a FIFO worklist once (`decls` is the visited map);
   `--block` marks a decl "blocked" instead.  A function reached again (`redeclared`) takes a prototype over a
   K&R declaration and records an `__asm__` label (`asm_label`; such a function is skipped).  `analyze` maps each worklist decl's types (`types.Mapper`), which
   `reach`es every record, enum and typedef it names and records the uses (`Use(key, by_value)`); nothing
   recurses over declarations, so self-referential records, cycles, chains and repeated inclusion are linear.
   Records: fields from `Type.get_fields()` (C11 anonymous members included, named `anonN`), offsets from
   `get_field_offsetof`, `layout_problem` recomputes Charmi's C layout (D-330/D-332) and compares it with
   clang's size, alignment and offsets.  `propagate()` is a second worklist over the reverse use edges
   (skipped / blocked / `value_opaque`, D-340).  `eval_macros` builds the second translation unit
   (`__charmi_bindgen_macros.c`, unsaved, beside the header, the header through `-include`; a `sizeof` per macro
   tells an embedded NUL) and keeps integer, float and narrow string results; `dynamic_use` (a worklist over
   `macro_defs`, every macro of the TU) skips macros reaching `__FILE__`, `__LINE__`, `__DATE__`, ....
   Decls are returned sorted by `order` = (file's first-include index, offset, name).
3. **`types.py`** -- `Mapper.map(t, pos)` returns a `CType` tree ("prim", "ptr", "array", "fn", "named" by key);
   `Skip(reason)` for what Charmi cannot express.  An attributed type is unwrapped, its outermost nullability
   deciding the pointer under it.  Positions (`PARAM`, `RESULT`, `FIELD`, `POINTEE`, `ALIAS`,
   `ELEM`, `CB_PARAM`, `CB_RESULT`) decide nullability; `KNOWN_TYPEDEFS` maps `size_t`, `intN_t`, ... by name.
   The loop over one type is bounded by the C type expression (`MAX_TYPE_DEPTH`).
4. **`emit.py`** -- `assign_names` (ordinary names, then tags, anonymous records `Parent_field`, macros;
   `is_reserved` = keywords, built-in types and variants, `_`, `Self`, `Range`, `Vector`, `Option`, `Result`;
   trailing `_` with a `// renamed:` comment; `charmi_ident` replaces characters a Charmi identifier cannot hold
   by `_`; an extern needing a rename is skipped).  `Emitter.render` writes the header lines, the types and
   constants in order (`emission_order`: source order, a typedef deferred until the records and typedefs it
   names are written, with counts so it is linear) (each struct and union followed by its `comptime` layout
   block of `comptime if T.size != N { @compile_error(..) }` lines), `@link`, and one extern block.  The text
   is then formatted with `fmt.format_source`; output is written atomically (`write_atomic`) or to stdout.

Mapping table and skip reasons: D-340.  Skip reasons in the output: `long double`, `_Complex`, `__int128`,
`wchar_t`, a C type the bindings do not know (`_Float16`), an `__asm__` label, a name that is not a Charmi
identifier (for a function), an empty struct or incomplete enum (opaque), a macro using `__FILE__` / `__LINE__` /
..., a wide or NUL-holding string macro, non-UTF-8 tokens, a flexible / zero-length / unknown-length array, a bitfield, a field not at a byte offset, a layout
Charmi cannot express (attribute or pragma), a packed union, a `static` or `inline` function, a global variable,
a function-like macro, a macro that is not an integer, float or string constant, a name an extern cannot be
renamed from, and the uses of any of these (by value for an opaque record).  Tests: tests/unit/test_bindgen.py
(goldens in tests/bindgen for x86-64 and aarch64, each `charmc check`ed for its target; committed bindings
current; CLI; robustness and @performance scaling), the `c-bindgen` run tests (bindgen_clib, bindgen_zlib,
bindgen_pkg, bindgen_regress, tests/test/bindgen_tests), the rejects c011_bindgen_layout, n007_bindgen_not_pub,
p005_bindgen_const_len, n001_bindgen_skipped, and tests/lsp `BindgenFeatureTest`; the review regressions are the
golden tests/bindgen/regressions.h and `ReviewTests`.

### The build target (phase 5.3, D-324)

charmi0/targets.py: `FEATURES` / `IMPLIES` / `CPUS` per architecture,
`resolve_target(triple, cpu, features) -> TargetInfo` (`TargetError` on a bad
name), `closure`, `minimal`, `implied_by`, `known_anywhere`, `arch_knows`,
`feature_index` (a feature's bit for `cpu_has`), `fn_features_attr`,
`native_cpu` (the only LLVM use).  `__main__.resolve_target_args` reads
`--target` / `--cpu` / `--target-features` (usage error, exit 2);
`driver.Options(target_info=)` carries the result and `Options.target()`
resolves the default lazily.  Phase 6h (D-383): `parse_triple` (never raises;
"" for an unknown arch / OS), `target_supported` over `SUPPORTED`,
`llvm_triple` (a darwin triple becomes `arm64-apple-macosx11.0.0`, used by
`codegen.target_triple`), `MACOS_MIN`; the linker gets
`-mmacosx-version-min=11.0` for darwin; the sema stage reports a `TargetError` as D002
and passes it to `sema.check`; `codegen_options` passes it to `codegen.Options.target`.  testrun.py passes it through to the test build.

Phase 12j (`targetcmd.charmi`, `project.charmi`, `csources.charmi`, `testrun.charmi`, D-2430..D-2432):
`charmi target list|add|remove` queries and manages cached LLVM-libc / OpenSSL (`tools/llvm_libc_build.py`,
`tools/openssl_build.py`) and WASI SDK (`tools/wasi_sdk.py`) installs; cross builds auto-install missing
runtimes in `driver.find_static_libc` / `driver.wasi_link` unless `CHARMI_NO_AUTO_TARGET=1` (`D028`).
`project.Manifest.targets` holds `[targets."TRIPLE"]` (`c_flags`, `link_args`, `static`, `runner`),
merged by `driver.settle_target`, `driver.package_link_args_for`, `csources.manifest_words_for`, and `cli.charmi` /
`testrun.charmi` (wrapping test/fuzz/bench/run processes via `runner` or `qemu-<arch>`).
`charmi fuzz` runs N worker processes (`-j N`) with deterministic per-worker seeds, Ctrl-C stopping via
`std.testing.fuzz_sigint_*`, shrunk counterexample persistence (`CHRMFUZ1` files in `fuzz/corpus/<target>/<hash>.bin`),
and replay-before-PRNG execution.

### D005 (phase 5b)

After `resolve`, `driver.check_std_target` reports D005 when the module
graph holds `std.sys` and `targets.target_supported(--target or host
triple)` is false: the supported (arch, OS) pairs are `targets.SUPPORTED`
(x86-64 and aarch64 Linux, aarch64 macOS; phase 6h, D-383).  The note names
`targets.SUPPORTED_TRIPLES`.  `targets.parse_triple` never raises (an
unknown arch or OS is ""); `std.target`'s `os` / `arch` of such a target is
D005 at the use.

### The remote build cache (phase 12l, D-2090..D-2093)

charmc/src/remotecache.charmi.  `buildcache.load` asks the remote after a local miss (`remotecache.fetch`), checks
the bytes with `buildcache.open_entry` (the same check as a local entry: header, namespace, format, key, sha256) and
only then writes them locally by the usual temporary-file rename; `buildcache.store` uploads after the local write
when writes are on (`remotecache.upload`).  `load_here` / `store_here` never touch the remote: a checkout's own
`build` key (buildstore.local_key) and a failing compile's entry.  The settings travel in `driver.Options.remote`
(`remotecache.Settings`: the manifest URL and the two flags; the environment is read at each use and wins);
`remotecache.none()` is the default, so the language server and anything not built by cli.flags_to_options never
use the network.  `validate` runs before a compile (cli.run_args) and again at each use (`live`), so a bad URL
from any path is never contacted.  HTTP is one `curl -q --globoff` per request: credentials on its stdin (`-H @-`),
the body on its stdout with the status appended (`-w "\n%{http_code}"`), killed past the 256 MiB cap.  Per-command
counts (failures, hits, misses, bytes down / up) are `<cache>/remote-state` (`PID` and five numbers), which turns
the remote off after two failures and feeds `charmi cache stats`.  Unit 2 (D-2130..D-2132): the line is `PID COUNTS...
NONCE`, the nonce being `Settings.nonce` (the clock's nanoseconds, made once in cli.run_args), so a command that
reuses a pid does not inherit the failure count of the last.  Every remote hit is appended to `<cache>/remote-hits`
(`cmd TAB CWD TAB ARGS...` once per command, `hit TAB NS TAB KEY` per entry; a `build` or `check` command only is
recorded for a rebuild; the file is dropped at 256 KiB): `charmi cache verify` (charmc/src/cacheverify.charmi) runs a
random sample of those commands again with an empty `XDG_CACHE_HOME` below the cache root, no remote and the
executable at a temporary `-o`, and compares each hit entry with the rebuild's byte for byte.  A `build` entry is
compared from the part after its input log (`buildcache.build_tail`): the log probes every parent directory's
charmi.toml, so its bytes depend on how deep the checkout is.  `build --variants` reads `[cache] remote` too
(cli.manifest_remote); `-v` prints `Downloaded N cache entries (SIZE)` before `Finished`.  tests/run_tests.py
`--cache-twice` builds one case in 16 (`--cache-twice-remote N`) also with a writer and a reader of a `file://`
remote, each with an empty local cache.

Unit 3 (D-2255, D-2256): `remotecache.upload` only appends to `<cache>/remote-pending/<pid>-<nonce>`;
`buildcache.flush_uploads` (end of `driver.compile_file_tests` and of `build --variants`) sends the journal side by
side (one `curl --parallel --parallel-immediate`; a `file://` remote entry by entry).  `buildcache.prefetch` fetches
the `build` entry's two keys together (`remotecache.fetch_many`, downloads land in `<cache>/remote-tmp`).
Unit 4 (D-2440): `driver.stage_link` runs `buildcache.begin_uploads` (`remotecache.flush_begin`) before linking and
`buildcache.end_uploads` (`remotecache.flush_end`) after, so `obj` and `check` entries upload in the background while
the linker runs; the `build` entry stored after `stage_link` uploads in `buildcache.flush_uploads`.

### Phase times and the build cache (phase 5i, D-282, D-286; phase 7c, D-440)

`CHARMI_PHASE_TIMES=<file>` (charmc/src/phases.charmi, wired into the driver by D-1870): `driver.compile_file_tests`
reads it (`start_phases`; unset: no timers at all), `driver.run_stage` times each pipeline stage as `stage_<name>`
(`phases.begin` / `end`, exclusive: a nested stage pauses its parent) and the compile appends one JSON line,
`{"argv", "counters", "stages"}`, keys sorted.  The times are seconds of the monotonic clock (wall time, not CPU: std
has no CPU clock, D-1040), so time a loaded host's runs with `/usr/bin/time` too.  Stages: `imports` (always 0.0),
`stage_project`, `stage_parse` (lexing and parsing every source file, whichever stage reached it: the entry file
in its own stage, the modules an import reaches during `stage_resolve`, whose time `driver.phase_end` moves to
`stage_parse`, D-2010), `stage_resolve` (name resolution only), `stage_sema`, `stage_lower`, `stage_linearity`,
`stage_borrow`, `stage_ranges`, `stage_callgraph`, then for a build `stage_codegen`, `stage_stack`, `stage_object`,
`stage_link`.  `counters` (`diagnostics.COUNTER_NAMES`, slots `BUILD_HITS` ... `PARSED_FILES`): the build cache's
`build_hits`, `build_misses`, `obj_hits` and `obj_misses` (D-2000) and `parsed_files`, the files lexed and parsed
(none on a `build` hit); a counter that is 0 is left out.  charmi0's other counters (the checkers' fixpoint visits,
D-288) have no `phases.count` call in charmc.  A self-check of charmc (D-1870, 2026-11-11):

```
cd charmc && CHARMI_PHASE_TIMES=/tmp/pt.jsonl charmc check src/main.charmi
```

**Stack** (D-3230).  `CHARMI_STACK_REPORT=1` prints the program entry's static stack bound (P007) on stderr: every
note of its deepest path, none left out (each recursion's pieces: `max_depth` times the deepest path back into the
recursion, per `@recursive` function), then the 60 largest frames.  The wasm seed's bound is held under tests/unit/test_wasm.py's `STACK_BUDGET`.

**Memory** (D-1964).  `CHARMI_MEM_STATS=1` prints `charmc mem: STAGE live N MiB, peak N MiB` on stderr after each
stage (the process allocator's counters; the wasm seed prints them too).  A compile that goes past the checkers frees
the front end once `lower` has made the CIR (`driver.release_front_end`: the syntax trees, the tokens and the HIR's
bodies; not for check-only compiles, which the language server reads afterwards), then gives the CIR's instruction
list exact room for the checkers' additions (`Cir.make_check_room`); `--emit-llvm-raw` with `--stop-after=irbuild`
writes the IR as it is made (`llvmir.Module.write_spilling`).  Compiling charmc itself peaks at the end of `lower`
(about 1.75 GiB allocated).

The equivalence oracle of a performance change: every corpus file's `check` output and every buildable one's
`--emit-llvm` sha256, before and after (D-1870 lists the files), plus the bootstrap's stage 2 == stage 3.

**Profiling charmc** (D-1871).  charmc's functions carry neither frame pointers nor unwind tables (`nounwind`, no
`uwtable`), so `perf record -g` and `--call-graph dwarf` stop at the first charmc frame and show self time only.  For
call graphs build a profiling copy from charmc's own IR: `charmc build src/main.charmi -O0 --emit-llvm=c.ll ...`, add
`"frame-pointer"="all" uwtable` to the function attribute groups (`sed -E '/^attributes #[0-9]+ = \{ (noreturn
|noinline )*nounwind( "warn-stack-size"="0")? \}/ s/\{ /{ "frame-pointer"="all" uwtable /'`), compile it with the
pinned LLVM's `llc -O0 -filetype=obj --relocation-model=static` and link as `driver.link_in` does (`clang c.o -o
charmc-fp -pthread -Wl,-z,now -no-pie` plus the chain's `--link-arg` words without the prefix).  Then `perf record
-F 499 -g charmc-fp check ...` gives full stacks (a self-check: about 50,000 samples, 18 MB).  The copy runs the same
code as an -O0 build, slightly slower.  The chain's HEAD charmc is -O2 since D-1872: a plain `perf record` of it
still names functions (symbols are kept) but folds inlined callees into their callers; profile the frame-pointer
copy to see where -O0-level code spends its time, and compare against the -O2 binary for what users pay.

**Build cache** (charmc, phase 12a, D-2000; relocatable entries 12a2, D-2006; spec 8.7; the `ast` and `check` namespaces and the checked std of
charmi0's phase 7c, D-440..D-446, are 12b's: `git show charmi0-seed-1:charmi0/buildcache.py`, `checkcache.py`).
Below `$XDG_CACHE_HOME/charmi/` (default `~/.cache/charmi/`; `charmc/` before D-2023): `obj/` and `build/`, `compiler/` (the memoized
identity), `cheaders/` (the C header facts), `pkg/` (the package cache, never touched); `ast/`, `check/` and
`std-ast/` are counted and cleaned only.

* **Store** (charmc/src/buildcache.charmi).  An entry is `<ns>/<key[:2]>/<key>.entry`: `charmc-cache NUL ns NUL
  format NUL key NUL`, the payload's sha256 (hex) and a NUL, then the payload (little-endian records, `w_*` / `Rd`).
  `key_of(ns, compiler, parts)` is the sha256 of the namespace, its format word, `compiler_id` (the sha256 of
  `/proc/self/exe`, memoized in `compiler/<digest of path, device, inode, size, mtime, ctime>`; sys.charmi
  `stat_ids` knows `struct stat` on Linux x86-64 / AArch64 and macOS AArch64, elsewhere there is no cache) and the
  parts.  `load` is a miss for a missing, short, misfiled, other-format or corrupt (sha256) entry, and refreshes the
  mtime of a hit once an hour; `store` writes `<entry>.tmp-<pid>` and renames.  Directories are 0700 (`usable`: an
  own root is chmod'ed, another user's is never used, a symlinked root only when its target is not group- or
  other-writable).  `--no-cache` / `CHARMI_NO_CACHE=1` clear `Options.use_cache`; `CHARMI_CACHE_ONLY=a,b` (tests)
  limits the namespaces (`active`).
* **Limit** (`limit`, `evict`, `maybe_evict`).  `CHARMI_CACHE_MAX` (default 1 GiB, `0` none; a value that is not a
  size is the default and `cache stats` says so).  After each store: when `.evict-stamp` is older than 30 s or holds
  this process's id, under `.evict-lock` (created exclusively; stale after 10 minutes), `evict` removes the oldest
  entries of `ast`..`build` to 75 %.
* **`obj`** (driver.stage_codegen): key = the IR text, triple, CPU, features, `-O`, `-g`, whether the IR is wanted
  (`--emit-llvm`); payload = the frame sizes (P007), the object and the module text when wanted.
* **`build`** (charmc/src/buildstore.charmi; driver.compile_cached for every compile without a dump; not `--static`,
  not `--variants`): `build_key` = the entry path as given, the working directory, the front end's and the back end's
  flags (`--target`, `--cpu` and for `native` the host's CPU and features, `--target-features`, `--stdlib` and std's
  directory, the `-I` roots, the package cache, `--main-stack`, `--leak-check`, `--c-malloc`, `--pie`, check / test
  flags and test files, `-O`, `-g`, the debug prefix maps, whether there is an output), the anchors' order
  (`order_words`), the C compiler by the program `PATH` finds (`tool_words`: real path and size) and `ENV_NAMES`
  (`CHARMI_MAX_NESTING`, `CHARMI_STDLIB`, `PKG_CONFIG_PATH`, the C compiler's include-path variables), each path
  word tokenized (below).  `begin` starts the input
  log; `store` writes, when the compile may be stored (spec 8.7's exclusions), the deduplicated log, the diagnostics
  (`Diagnostics.export_from`), success, the `obj` key, `@link` libraries, libm, the package link arguments, the
  `--emit-deps` list (asked with the log on) and the test names.  `replay` loads, replays the log
  (`inputs.replay`: every question asked again, any other answer is a miss), loads the `obj` entry when an output
  is wanted (one without the module text is a miss under `--emit-llvm`), imports the diagnostics
  (`import_from`) and finishes (`driver.finish_cached`: `--emit-llvm`, `--emit-obj`, the link, `--emit-deps`).
* **Relocation** (phase 12a2, D-2006).  `buildstore.anchors_of` finds the anchors (`P` package root, `W` repository,
  `S` std, `C` package cache, `H` `$HOME`; lower case: the real path when it differs); `buildcache.tokenize` /
  `expand` turn an anchor directory that starts a path into byte 1 and the letter and back (a 1 of the text is
  doubled); `mentions` finds an anchor directory anywhere.  The key words, the stored log (`relocate_log`, after
  `dedupe`) and the `--emit-deps` list are tokenized; `inputs.replay` expands each argument, asks it and compares
  the tokenized answer.  A compile is pinned (`pin` = the sha256 of its anchors list; a replay under other anchors
  misses) when its diagnostics, link arguments, libraries, IR or object name an anchor directory, when a source
  file's value path does (`files_mention`: `span.file` of an absolute path), or when a file it read does
  (`inputs.note_content` sets `InputLog.pinned` against `InputLog.anchors`, set by `log_start_at`).  Each entry is
  stored under the shared key and under `local_key` (the key and the anchors); `replay` tries the local one first.
  `build` format 3.
* **The input log** (charmc/src/inputs.charmi, `Diagnostics.log`: `InputLog`).  `project`, `resolve`, `embed`, `deps`,
  `csyms` and the codegen stage ask through `inputs.isfile` / `isdir` / `exists` / `islink` / `realpath` /
  `readlink` / `listdir` / `read_text` with the compile's `Diagnostics`; whole questions `embed`, `tree`, `csyms`,
  `cfacts` (`answer_now` recomputes each); `log_pause` around a whole question's own reads, `log_taint` when git ran.
  cheaders' cache (`cheaders/<sha>.json`) keys a fact by the command, the C compiler's include-path variables and the
  stamps of the user's include directories (`search_inputs`), so a header created where the compiler looks first is
  a new key.
* **Counters.**  `CHARMI_PHASE_TIMES=FILE`: each compile's line (D-1870's stage times; `driver.flush_phases`) also
  counts `build_hits`, `build_misses`, `obj_hits` and `obj_misses` (`InputLog.counts`); a command whose compiles
  wrote no line through its own `Diagnostics` (`test`, `build --variants`) ends with a line of the sums
  (phases.write_counters).  tests/unit/
  test_incremental.py reads them; `test_buildcache.py` judges hits by the entries alone.

./ci.sh points `XDG_CACHE_HOME` at its own temporary directory (`UV_CACHE_DIR` keeps uv's cache; the VS Code stage
gets the caller's) and runs the corpus once more with `tests/run_tests.py --cache-twice` (each case three times: the
second from `build`, the third with `CHARMI_CACHE_ONLY=ast,check,obj`, so the front end runs and LLVM's output comes
from `obj`); every unit-test process gets a cache of its own
(tests/unit/__init__.py).

The driver imports `codegen` (and llvmlite) only in the build paths
(`do_stage("codegen")`, `Options.codegen_options`): `check`, the reject
path and the language server never load LLVM.  `CodegenError` lives in
diagnostics.py, the default main stack is `callgraph.DEFAULT_MAIN_STACK`,
and D005's host check asks LLVM for its triple only off Linux.

## Audit (phase 7b, `charmi0/audit.py`; D-430..D-439)

`charmc audit [FILE|DIR|std]` is dispatched by `__main__.main_inner` to
`audit.main` before `parse_args` (its own flags, like `fmt`); it imports no
LLVM (`driver` is import-light, `codegen` and `lower` are never run: a test
runs it with `targets.native_cpu` replaced by a bomb and checks that
`llvmlite` and `charmi0.codegen` were not imported).

**Collection** (`audit.Collector`).  The program is chosen like
`charmc test`'s (`testrun.select_targets`: a FILE, the package around the
working directory or a DIR with `charmi.toml` -- own roots and `tests/` --,
or the word `std`, which is `testrun.std_target`: `test_scope == "std"`,
every std module loaded, `drop_file_root`), and compiled by
`driver.compile_file` with `Options.front_only` (D-432): project, parse,
resolve, sema, and then stop -- no lowering, no checkers, no `main` needed
(so no T013), `tests=True` unless `--no-tests` (the `test` blocks are checked
as `charmc check` does; `test_runner` is off, so `std.testing` is not loaded
for the runner and the std counts do not depend on it; `--no-tests` also drops
the files of `tests/` from the loaded set).  A compile error is printed as
usual, the exit status is 1 (2 for I001) and `--format=json` still writes a
complete document: `{"version": 1, "ok": false, "groups": [], "sites": [],
"ffi": [], "violations": []}`.  The HIR is never cached (the AST cache
holds parser output only); if a later slice caches sema, its entry must carry
`HFunction.unsafe_blocks`, `macro_origin`, `HProgram.link_uses`,
`send_overrides` and `exports`, or the audit bypasses it.

*Sites.*  `hir.unsafe_sites(prog)` walks `functions`, then `prechecks`, then
`comptime_fns`, and merges sightings by `hir.unsafe_site_key` (kind, file,
range, macro, macro definition, call): one `UnsafeSite` with `instances` =
the number of run-time `HFunction`s (closure call functions included) holding
it (0 for a site only the generic pre-check or a comptime-only function saw)
and `comptime` (only comptime-only functions saw it).  `function` is the
declared name: the audit walks each loaded module's AST once
(`index_module`, iterative, each node once, `macros.child_nodes` plus a
`RawGroup`'s parsed block) recording *scopes* (function, test, constant,
module-level `comptime` item or `comptime` block, named by the declaration
nesting: `Ticket.redeem`, `List.push`, `test "adds"`) and every `unsafe`
block / `unsafe fn`; a site's function, `test` and lexical `comptime` come
from the innermost scope at its position (a macro-made site: at its call).
An AST `unsafe` the HIR never saw is added with `checked: false` -- an
uninstantiated generic, an untaken `comptime if` -- except in a module-level
`comptime` item or constant initializer, which the compiler always evaluates
(`checked: true, comptime: true`).  Nodes with an expansion link or a
`macro_origin` are skipped (the HIR has them).  An `unsafe` written in a
`quote` that no expansion of this program contains is listed as an unchecked
macro-made site at its keyword (`Template`).  Macro-made sites are listed at
`MacroOrigin.call` (the outermost caller-written call), attributed to
`MacroOrigin.macro` / `def_span` and to the *defining* module and group; an
`unsafe` the caller wrote inside a macro argument keeps origin None (the
caller's), and when `outer`'s quote passes its own `unsafe` through `inner`
the keyword is `outer`'s (D-190).  `MacroOrigin.keyword` (set by
`macros.keyword_at` from the expansion's token slot, new field
`ast.Block.macro_keyword` / `FnDecl.macro_keyword`) is the `unsafe` token's
real span in the quote.  Review fixes (D-439): a constant initializer's macro-made
`unsafe` block, which no function holds, is in `HProgram.const_unsafe_blocks` and
joins `unsafe_sites` (`comptime`, named after the macro); `UnsafeSite.copies` is the
most blocks one function made at one key (a repeated `$( unsafe {..} )*`: same span);
`const T = struct/enum/union/interface {..}` is a non-comptime scope; a bodiless interface
`unsafe fn` is no site; each `AstSite` carries its innermost statement's start, which
`Collector.finish_groups` tries for the SAFETY window after the keyword's own line.

*FFI.*  `HProgram.externs` (link name, abi, variadic, span), the new
`HProgram.link_uses` (each valid `@link`, from `Checker.link_attr`;
`link_libs` is unchanged), `exports` (each `@export`) and `send_overrides`
(each std `@send(cond)` / `@sync(cond)`, once per attribute, with the
condition's source text); the `[build] link_args` of every package
(`project.key_span` of the key) and `--link-arg` (`"source": "cli"`, no
file).  An entry whose span has an `ExpansionLink` (a macro made it) gets a `macro` object and the
module and group of the link's origin (`Collector.ffi_at`).  A module whose first line is `// generated by charmc bindgen` marks
its entries `generated: "bindgen"`.  `// c-source:` (D-338) is test tooling
and is not audited.

*Groups* (`Group`): `root` (own roots, the file's directory, `tests/`),
`path` (`[source] path`), `cli` (`-I`), `dep:NAME` (one per package of the
build, with version, source, locked commit and hash from `PackageInfo`) and
`std`, in that order; counts of blocks, fns, macro-made, unchecked, externs,
links, exports, overrides, link args and missing SAFETY.  A shadowed module
(N013) is not loaded, so not audited.  Sites and FFI entries sort by (group,
file, line, column, kind, name); everything is built from lists and dicts in
insertion order, so the output does not depend on `PYTHONHASHSEED`.

*SAFETY* (`Comments`): the file is lexed again with a `TriviaSink` (the AST
cache keeps no comments and the trivia is never cached); a site's `safety` is
a `SAFETY:` comment on the keyword's line, on one of the three lines before
it, or in the run of own-line comments directly above it (the rule of the
text scan `tests/unit/test_std.py` used to apply).  The keyword is the
`unsafe` token, for a macro-made site the one in the `quote`.

*Policy* (`apply_policy`): `[audit] allow_unsafe` of the root's
`charmi.toml` (`project.read_audit_table`; D004 for an unknown key or a bad
value; default `["std"]`; a dependency's table is ignored); an entry is a
dependency name (`std` included), a module path or `prefix.*`
(`entry_allows`).  `--deny-unsafe`: a site whose group / module the list does
not allow is D010; `--require-safety` (the default when the subject is `std`)
makes a site with no SAFETY comment D011.  Both are reported in the
document's `violations` (code, file, line, column, message, group, module,
function) and in the human output after the table; there is no stderr
diagnostic and `run_tests.py` has no audit cases (tests/unit/test_audit.py
and tests/audit/ hold them).  The standard library's own sites and FFI
entries are only counted unless `--include-std` (always listed for `audit
std`).  Exit status 0 clean, 1 compile errors or violations, 2 usage or
internal errors.

*Output.*  JSON (`report_json`): `{"version", "ok", "groups", "sites", "ffi",
"violations"}`; a site is `{kind, file, line, col, function, module, group,
macro: {name, def_file, def_line, call_line} | null, safety, instances,
checked, test, comptime}`; an FFI entry `{kind: extern | link | export |
link_arg | send_override | sync_override, file, line, col, name, module,
group, generated, ...}` with `abi` / `variadic` (extern), `source` (`manifest`
or `cli`; link args) or `attribute` (overrides).  Human (`report_human`):
`FILE:LINE:COL: unsafe block in FUNCTION` / `unsafe fn NAME` with bracketed
notes (macro, unchecked, instances, test, comptime, no SAFETY comment), the
FFI lines, the group table, then the violations.

*Language server* (D-437): `Index.unsafe_total` / `unsafe_macro` /
`macro_unsafe` are filled from `hir.unsafe_sites` by `HirLinker.link_unsafe`;
`features.code_lenses` adds "N unsafe (M macro-made)" (`charmi.audit`) and
`macro_hover` names what a macro call made unsafe.

## Standard library (phase 5b, D-222)

* **Layout.** `std/` is a source root (`project.make_search_path` appends
  `SourceRoot(stdlib, ["std"], "std")`; default `<repo>/std` from
  `project.default_stdlib`, else `--stdlib DIR`).  Modules: `std.meta`
  (4e), `std.testing` (5a), `std.mem` (helpers, `Deinit` / `disposable` /
  `dispose`, `RawAllocator`, `Allocator`, `Box(T)`), `std.heap` (`page()`,
  `Arena`, `FixedBuffer`, `Gpa`, the process allocator) and `std.sys` (Linux
  `mmap` / `munmap` / `getpagesize`, all `pub(package)`).  Phase 5f
  (D-255..D-260) adds `std.env` (`Env`, `Caps`, the start-up's `from_os`
  / `start_ok` / `start_err`), `std.io`'s concrete streams (`StdioToken`,
  `Stdin` / `Stdout` / `Stderr`, `BufWriter`, `BufReader`, `copy`,
  `read_to_end`, `ErrorKind`), `std.fs` (`Fs`, `File`, `Dir`, `DirEntry`,
  `Metadata`, `OpenOptions`, `SeekFrom`) with `std.fs.path`, `std.process`
  (`exit`, `abort`, `id`, `Args`, `Vars`, `Command`, `Spawner`, `Child`
  and its pipe ends, `Waited`, `ExitStatus`), `std.time` (`Duration`,
  `Instant`, `SystemTime`, `Clock`), and the private OS layer: `std.sys`
  (libc declarations, Linux constants, `exit_now`) and `std.os` (the
  `IoError`-reporting wrappers, kept out of std.sys so that std.heap does
  not import std.io).
* **Owners and `?`.** Phase 5f split code that holds handles or
  containers into an owner, which created and released them, and a
  worker, which borrowed them and used `?` (D-071).  Phase 5.1's
  `errdefer` (D-290) removed those splits from std and the examples: an
  owner declares `errdefer v.release()` after making `v` and uses `?`;
  `main` is `errdefer env.finish()`, `run(&env)?`, `env.finish()`.  The
  user-facing guide is docs/std.md.

### std on Linux and macOS (phase 5f, D-256; phase 6h, D-383..D-388)

std's OS layer is three modules: std/sys.charmi (`std.sys`, the facade every
other std module imports), std/sys/linux.charmi (`std.sys.linux`) and
std/sys/macos.charmi (`std.sys.macos`).  Both per-OS modules always exist and
type-check on every host (D-208); the facade declares what the two share and
selects the rest with `match target.os { .Macos => macos.X, .Linux =>
linux.X, .Windows => linux.X }`, which folds, so only the taken arm is
lowered and an extern of the other OS is never a symbol of the object.
Windows (and x86-64 macOS) is D005 whenever std.sys is in the module graph.
Only std.event imports the per-OS modules itself (its two backends).

D-256's list, resolved:

| Fact | Linux (`std.sys.linux`) | macOS (`std.sys.macos`) |
| --- | --- | --- |
| errno | `__errno_location()` | `__error()` |
| `O_*`, errno above 34, `CLOCK_MONOTONIC`, `_SC_*`, socket constants, `EAI_*` | generic / asm-generic values | BSD values (probed against the SDK headers) |
| metadata | POSIX `stat` / `fstat`, offsets from the headers (`sys.c_layout`, D-458; glibc x86-64 mode 24, mtime 88 / 96; LLVM-libc 16, 72 / 80) | `stat` / `fstat`, offsets from the headers (mode 4, mtime 48 / 56, size 96) |
| `struct dirent` | `d_type` 18, `d_name` 19 | `d_namlen` 18, `d_type` 20, `d_name` 21 |
| close-on-exec pipe | `pipe2(O_CLOEXEC)` | `pipe` + `fcntl(FD_CLOEXEC)` under std.sys's descriptor lock, which spawns hold too; no `POSIX_SPAWN_CLOEXEC_DEFAULT` or `addinherit_np` (D-458) |
| accepted socket | `accept4(SOCK_CLOEXEC)` (never inherits `O_NONBLOCK`) | `poll` outside the descriptor lock, then `accept` + `fcntl` close-on-exec and `O_NONBLOCK` cleared under it (BSD copies it from the listener) |
| sleep | `clock_nanosleep` (relative; absolute for `sleep_until`) | `nanosleep`; `sleep_until` recomputes what is left from the clock |
| `File.sync` | `fsync` | `fcntl(F_FULLFSYNC)`, else `fsync` |
| `addchdir` file action | what `<spawn.h>` declares (`sys.spawn_addchdir`): glibc 2.29+ `_np`, LLVM-libc the POSIX.1-2024 name | `_np` (macOS 10.15, below the minimum, 11) |
| start-up stack | mapped by the start-up (`mmap`, guard, `pthread_attr_setstack`) | the same |
| SIGPIPE | `MSG_NOSIGNAL` on every send | `SO_NOSIGPIPE` on every socket, send flags 0 |
| sockets | `SOCK_CLOEXEC` / `SOCK_NONBLOCK`, `accept4` | `socket` / `accept` + `fcntl`; `sin_len` before a one-byte family; `addrinfo`'s `ai_canonname` before `ai_addr` |
| anonymous pages | `MAP_ANONYMOUS` = 32 | `MAP_ANON` = 0x1000 |
| futex pair | std.sys's parking lot (`pthread_mutex_*`, `pthread_cond_*`, D-458) | `__ulock_wait2` / `__ulock_wake` |
| event loop | epoll + eventfd | kqueue + `EVFILT_USER` (`KEvent`, 32 bytes) |
| OS random bytes | `getrandom` | `getentropy` (256 bytes per call) |
| page size | 4 KiB (x86-64), up to 64 KiB (aarch64) | 16 KiB |
| `cpu_has` (codegen) | `getauxval(AT_HWCAP)` | `sysctlbyname("hw.optional...")` |

`open` is declared variadic (Apple's arm64 ABI passes variadic arguments on
the stack).  The per-OS bodies are `pub(package)` functions of the same
signature in both modules: `errno`, `set_errno`, `futex_wait`, `futex_wake`,
`pipe_cloexec`, `socket_fd`, `accept_fd`, `send_flags`, `sockaddr_head`,
`sockaddr_family`, `stat_raw`, `full_sync`, `sleep_rel`, `sleep_until`,
`random_bytes`, `spawn_flags`.

**Verification (D-386).**  Every check runs on the x86-64 Linux host:
tests/unit/test_cross.py (IR facts, object symbols, executable headers,
`_Static_assert` probes of every std.sys constant and hand-built layout
against each triple's C headers via `zig cc -c`, `@repr(c)` layouts against
C, std's tests built for macOS and run for aarch64 Linux under qemu, the
determinism of a macOS build), the `cross` stage of ./ci.sh (every run
program linked for aarch64 Linux and macOS with `zig cc`, the aarch64 Linux
ones run under qemu-user), and examples/check.py's cross builds.  Cross
links use `$CC` (`zig cc -target aarch64-macos`, `zig cc -target aarch64-linux-gnu.2.35`, link only: there is no
aarch64 glibc sysroot to run against) and stub libcrypto / libz; the aarch64 Linux programs that run under qemu are
the static ones (LLVM-libc, see "Static executables").  macOS code has not
run on a Mac: tools/target_smoke.sh is the native run of the corpus, the
examples and std's tests for whoever has one.

* **Intrinsics.** Std-only body-less `@intrinsic("name")` declarations:
  the comptime ones of 4e (`meta.*`, `HMeta`) and the run-time ones of
  `sema.RUNTIME_INTRINSICS` (`HIntrinsicCall` -> `cir.Intrinsic` -> codegen
  above).
* **Rules** (tests/unit/test_std.py): a `// SAFETY:` comment before every
  `unsafe { }` / `unsafe fn` (three lines, or the comment block directly
  above); no `abort` / `exit` / `_exit` / `@recursive` outside
  std/sys.charmi's `extern` block; no module-level `var`; every module has
  `test` blocks (tests/unit/test_std_tests.py), run by `charmc test std`.
* **Allocators** call their backing inside `unsafe { }` (a view call is a
  callee of every `alloc_bytes`, D-224 (f)); the depth bound is 15 layers.
  Stack bound of a chain (D-280): the call cycle counts once
  (`unchecked_depths`), so 14 activations of a layer's deepest chain
  (`Allocator.bytes` + `Arena.alloc_bytes`, or + `Gpa.alloc_bytes` +
  `gpa_alloc`: 288 B at -O0, 56 B at -O2) are unchecked and stay under
  4 KiB (tests/unit/test_phase5h.py).
  `Allocator.of` is `unsafe` (D-230); std's own depth-0 allocators use the
  `pub(package)` `Allocator.trusted`.

* **Containers** (phase 5d, D-241..D-243): `std.collections` (List,
  Deque, Slab, PriorityQueue, Map, Set).  Each `X(T)` constructor returns a
  `linear struct` with private fields, the read-only `pub alloc:
  Allocator` stored at `init(alloc)` / `with_capacity(alloc, n)` (no other
  method takes one), `pub const DISPOSABLE = mem.disposable(T)` and D-233's
  `OWNS_POINTEE`; storage is the `pub(package)` `Buf(T)` (`ptr`, `cap`;
  `resize` / `free` take the allocator), shared with 5e's `String`.
  Ownership pairs: a plain form guarded by `comptime if not
  mem.disposable(T) { @compile_error(..) }` that disposes what it cannot
  store, and a `try_` form handing it back.  `clear` / `truncate` /
  `deinit` are guarded likewise and dispose what they discard (deep
  deinit); other linear elements leave through `drain()` -> `Drain.next` ->
  `Step.Item` / `Step.Done(Empty)` -> `Empty.free_empty()` (made by the
  private `DrainOf` / `StepOf` / `EmptyOf`; each container has a private
  `drain_take(at)` and `release()`).  Sorting (`sort`, `sort_by`: merge
  sort with scratch from `alloc`; `sort_unstable[_by]`: heapsort) and
  PriorityQueue order by `Ordered.less` or `<` (`orderable`,
  `less_than`); Map / Set hash with `hash_key` / `keys_equal` (`Hashable`
  or the built-in key kinds).  Copy-only methods are guarded on
  `T.copyable`.
* **Hashing** (phase 5d, D-242): `std.hash.fxhash` (`std/hash/fxhash.charmi`):
  `FxHasher` (`init`, `update`, `update_u64`, `finish`) and `fxhash`, the
  first file of 5g's `std.hash`.

### std.math and std.hash (phase 5g, D-267..D-277)

* `std/math.charmi` (integer helpers, `Unsigned` / `Signed`, `min` / `max` /
  `clamp`, rotations, counts, byte swaps, byte order, the float constants),
  `std/math/float.charmi` (`pub import`ed by `std.math`: the `float.*`
  intrinsic wrappers, classification, the libm wrappers, the constants) and
  the package-private `std/math/libm.charmi` (`@link("m")` and the `extern
  "c"` block).  `std/hash.charmi` re-exports `std/hash/{hasher, fxhash, siphash,
  crc32, sha1, sha256, md5}.charmi` with type aliases (`Hasher` lives in
  `std/hash/hasher.charmi` since 5.1c, D-294) and defines `to_hex`.  All of std.hash is pure safe Charmi (grep-tested); only the
  libm wrappers contain `unsafe`, each with a `// SAFETY:` comment.
* Compile-time costs: the first use of `std.math` / `std.hash` adds under 3 s
  to `check`; the CRC table is built once (a constant global); a `const`
  digest runs in the interpreter (about 1 s for 1 KiB).
* Run-time `@intrinsic` call path: declaration in std (`@intrinsic("name")`
  on a body-less `fn`) -> `declare_runtime_intrinsic` -> a call becomes
  `HIntrinsicCall` -> `cir.Intrinsic` -> `FnCodegen.intrinsic` (5b) or
  `math_intrinsic` (5g); at comptime the interpreter evaluates the math names
  (`comptime.MF_INT_NAMES`, `MF_FLOAT_NAMES`) and raises C008 for the others.

### std.net and std.event (phase 6c, D-343..D-348)

* `std/netcap.charmi` (module `std.netcap`): the `Net` capability token
  alone, with its `pub(package)` `make_net` / `retire_net` (std.env's,
  like `fs.Fs`).  std.env imports this module, not std.net, so a program
  that takes `Env` but never imports std.net or std.event does not
  type-check them (D-349); diagnostics and hovers name the type
  `std.netcap.Net`.
* `std/net.charmi` (module `std.net`): the alias `Net = netcap.Net`, the address types and their
  parser (`Cursor`) and printer (`Text`, a 64-byte buffer), then the "OS
  layer" -- the `@repr(c)` `SockaddrIn` / `SockaddrIn6` (port and address
  as big-endian byte arrays), `to_c` / `from_c`, `open_socket`,
  `send_flags`, the `setsockopt` / `fcntl` / `connect` / `recv` / `send`
  helpers -- then `TcpListener`, `TcpStream`, `UdpSocket` (each `linear
  struct { fd: i32 }`) and `resolve` over the `@repr(c)` `AddrInfo`.
  Nothing allocates except `resolve`'s list, which stores the caller's
  allocator.  The address code is safe Charmi and runs in the comptime
  interpreter.
* `std/event.charmi` (module `std.event`): `Interest`, `Token`, `Source`,
  `Event`, `Events(N)` (a `[N]EpollEvent` and a length), `Poller`, `Waker`,
  then the backend (`backend_init` / `backend_ctl` / `backend_wait`,
  `waker_init` / `waker_wake` / `waker_reset`).  `EpollEvent` is chosen per
  architecture by `epoll_event_type()` (`@repr(c, packed)` on x86-64,
  `@repr(c)` on aarch64).
* Per-OS constants: std.sys holds Linux's (socket families and flags,
  `SOL_SOCKET` options, `MSG_NOSIGNAL`, `F_GETFL` / `F_SETFL` /
  `O_NONBLOCK`, glibc's `EAI_*`, `EPOLL*`, `EFD_*`, the network errnos);
  all are the same on x86-64 and aarch64 Linux.  std.net and std.event read
  them only in their OS-layer / backend functions (the D-348 seam,
  checked by tests/unit/test_phase6c.py), which is what Phase 6h replaces
  for macOS (`sin_len`, `SO_NOSIGPIPE`, kqueue).  `env.net()` adds the
  `net_tok` field to `Env` and `net` to `Caps`.

### std.thread, std.sync and `Send` / `Sync` (phase 6d, D-350..D-360)

* **Send / Sync** (`types.is_send` / `is_sync`, `send_sync_problem` for the
  reason): a walk over the parts with a visited set keyed by (uid, query)
  -- a nominal reached again or still being defined counts as `Send` --
  cached per nominal in `kind_cache` ("send" / "sync") when untainted
  (D-284's rule), depth-limited by `MAX_SEND_DEPTH`.  Raw pointers, `dyn`
  views and `ParamType`s are neither; `&T` / `[]T` ask `T.sync`, `&mut T`
  / `[]mut T` ask `T.send`; a linear type is `Sync` only by an override.
  `StructType` / `EnumType` carry `not_send` and the std overrides
  `send_attr` / `sync_attr` ("" / "true" / "false" / "pending").  Sema
  (`send_sync_attrs`) queues each `@send(cond)` / `@sync(cond)` when the
  type's fields are final; `resolve_pending_send` evaluates them (with
  `send_cond_depth` set, so `T.sync` is the reflection even when `T` has
  a method `sync`) in passes until nothing changes: a "no" or an
  untainted "yes" is final (the conditions are monotone); then, with no
  type being defined (or before sema returns the HIR), the rest all said
  "yes" assuming one another and become "yes" -- the greatest fixpoint
  (D-359), so the CIR checkers never see "pending".  `send_problem`
  answers "no" for a query outside a condition that still rests on a
  pending one (`taint_out[1]`).  `strict` (the borrow
  checker, through parameters) does not trust an override on a type that
  holds a reference.  Reflection: `T.send`, `T.sync`, `T.result`
  (`reflect.result_type`; a type in type position, like `T.child`).
* **Spawn checks**: `check_template_call` binds a left-out `comptime F:
  type` to a closure literal's type (`closure_type_args`, D-351); for a std
  function marked `@thread_spawn[(scoped)]` (`spawn_attr`),
  `check_spawn_closure` reports C011 at the closure (no parameters, `Send`
  captures, a `Send` result holding no reference and not `never`, D-360)
  and appends
  `(stack_size, closure span)` to the closure's call
  `HFunction.thread_entries` -> `cir.Function.thread_entries`.
  `HFunction.thread_spawn` / `cir.Function.thread_spawn` mark the spawn
  functions themselves; for "thread" the borrow checker's
  `check_spawn_loans` refuses a closure argument holding any loan (C011
  at the call naming the borrowed place, D-360: a container from
  `heap.page()` holds none); for "scoped" its
  `check_thread_loans` checks the owner of every loan the closure argument
  holds (`Sync` for a shared loan, `Send` for a mutable one; an EXTERNAL
  loan by its parameter's type, strict) and silences later errors on the
  refused locals (`thread_refused`).  The loans a scoped closure holds are
  collected before the check pass (`collect_thread_loans`); while a live
  value holds one, a call or assignment storing a loan into its owner
  (`check_thread_inflow`, replayed on a copy of the state with the owners
  emptied) must store only loans a scoped closure could hold, else C011 at
  the first such instruction per loan (`report_inflows`, D-410).
* **The trampoline and P007**: std.thread's one `@thread_start extern "c"
  fn thread_main` is a C entry (D-336: it sets the thread's `@recursive`
  limit via `charmi:foreign_limit`) that calls `Start.run(packet)` through
  a `fn` pointer.  `thread_start` exempts it from the driver's 64 KiB
  C-caller check and from `callgraph.c_entry_extra`.  The driver checks
  each `thread_entries` pair with `check_stack_bounds(.., thread_site=..)`:
  the closure's deepest path + `THREAD_ENTRY_FRAME` + `LEAF_RESERVE` +
  `thread_body_frames` (the trampoline's frame and that of the
  `Packet(F).run` calling the closure, which holds the closure and its
  result, D-360) must fit `stack_size`; closures with entries are
  run-time roots.
* **Atomics**: `atomic.*` run-time intrinsics (`RUNTIME_INTRINSICS`, comptime
  `order` / `fail` operands checked by `comptime_u8` into `HIntLit`s, so the
  CIR operands are `Const`s) -> `codegen.atomic_intrinsic`: `load atomic`,
  a hand-made `StoreAtomicInstr` (llvmlite's builder wants typed
  pointers), `atomicrmw` (xchg / add / sub / and / or / xor / max / min /
  umax / umin), `cmpxchg` (old value extracted; weak emitted strong),
  `fence` (none for Relaxed); `bool` through its byte.  The interpreter
  (`Evaluator.ev_atomic`) performs them on the cell a `VPtr` reaches.
* **The futex layer** (std.sys): `futex_wait` / `futex_wake` -- on Linux
  since D-458 a parking lot of 64 POSIX mutex / condition-variable buckets
  from byte 1024 of `heap.process_state` (16 KiB), made on first use; before,
  `syscall(SYS_futex, FUTEX_*_PRIVATE)` -- the only futex users
  (tests/unit/test_phase6d.py), and the three-state lock
  word `lock_word` / `try_lock_word` / `unlock_word` used by `Mutex`,
  `Channel` and the Gpa's per-heap locks (phase 7h; before, one process
  Gpa lock at byte 1016 of `heap.process_state`).
  Phase 6h replaces the two bodies for macOS (D-356).
* **Handles**: a `JoinHandle(R)` / `ScopedHandle(R)` is `{ tid, start: *mut
  Start, result: usize }` (the slot's address, D-360); `Start` (in the packet) holds the `run`
  pointer, the packet address, the `Allocator`, size and alignment.
  Because the handle reaches raw memory holding a reference, the borrow
  checker gives a spawn's result every loan of its arguments (D-099); the
  spawn functions launder the packet address through a `usize` so their
  own returns hold no loan (B004).  `collections.drain_take_raw` lets a
  drain hand out such elements without keeping the container borrowed.

### std.fiber: the switch, the stacks and the loop (phase 6i, D-391..D-400)

* **The switch** (the only compiler piece, D-391): run-time intrinsics
  `fiber.switch(from, to)` (unsafe) and `fiber.tls_slot()` in
  `sema.RUNTIME_INTRINSICS` -> `cir.Intrinsic` -> `FunctionGen.fiber_switch`
  / `ModuleGen.fiber_slot`.  A switch site loads `charmi:stack_limit` and
  every `charmi:depth:<sym>` (`ModuleGen.recursive_functions`, by symbol)
  into values, calls `charmi:fiber_switch(from, to, @"charmi:fiber_entry")`
  -- the target's machine code (`fiber_switch_code`; the listing it encodes
  is `FIBER_SWITCH_X86_64` / `FIBER_SWITCH_AARCH64`, the saved registers
  `FIBER_SAVED_*`) in an internal constant global in the text section,
  called through its address -- and stores the values back.  The contexts
  are std.fiber's `@repr(c) Context`, read by the `FIBER_CTX_*` offsets: a
  context whose `fresh` word is set is started on its stack instead of
  resumed (sp = its top, a zero return address / zero x29-x30, a jump to
  `charmi:fiber_entry(ctx)`, which clears `fresh`, sets the limit, zeroes
  the counts and calls `ctx.run(ctx.arg)`, a `never` function).
  `charmi:fiber_slot` is one internal thread-local word.
* **Stacks and P007** (D-393): a fiber's mapping is a guard page
  (`sys.protect_none`), `stack_size - FIBER_RESERVE` of stack (the region
  P007 checks; its bottom is the `@recursive` limit), and the 16 KiB
  reserve holding the fiber's record.  `@thread_spawn(fiber, stack_size,
  f)` (`sema.spawn_attr_form`, shared with std.thread's
  `@thread_spawn(thread|scoped, stack_size, f)`) makes
  `check_spawn_closure` -> `check_fiber_closure` check the closure (C011:
  no parameters, a stack size in [32 KiB, 1 GiB], a result holding no
  reference and not `never`) and append `(size, span, "fiber")` to the
  closure's `thread_entries`; the driver's `stack` stage calls
  `check_stack_bounds(.., fiber=True)`: the bound of the
  `std.fiber.Packet(F).run` that calls the closure (`fiber_runs`) +
  `FIBER_ENTRY_FRAME` + `LEAF_RESERVE` against `stack_size -
  FIBER_RESERVE`.  `CallGraph.switches` marks the functions with a
  `fiber.switch`; `StackBounds.frame` adds `FIBER_SWITCH_FRAME` to theirs
  and the P007 path notes them (`switch_note`).  std's I/O externs carry
  `@stack_hint(2048)` and the driver links Linux programs with `-z now`,
  so no lazy binding runs on a fiber's stack.
* **Borrows** (D-394): `Scheduler.state` and `JoinHandle.header` are raw
  pointers to `Anchor { pin: &Pin }`: reference-holding memory, so the
  results of `init` and `spawn` carry every loan of their arguments, but of
  a type no caller reference fits, so no call stores a loan there.
  `borrow.collect_returned` did not count a by-value closure parameter as
  a source of the single-parameter view rule (gone since decisions
  view-many-params), and `check_fiber_result`
  reports B004 when a fiber entry's call function returns a value holding
  a loan on its captures' own storage (replayed without the receiver's
  `StorageDead`, which would fold those loans into the receiver's
  pseudo-loan); `check_fiber_store` reports B003 when such a loan reaches
  SINK.  `Anchor` (and std.thread's `Start`) declare `SEALED_FIELDS`, so
  `reaches_open_raw` skips them in D-240's target rule (D-400).
* **Handles stored whole** (D-400): `call_stores` collects the arguments
  whose loans their types cannot place (`opaque_args`: a value reaching a
  raw pointer to reference-holding memory, not itself a reference) and
  stores all of an argument's loans into a holder whose memory can contain
  its type (`opaque_fits`; outside memory: `opaque_fits_ext`, by the
  parameter's pointee types).  A std struct declaring `INTERIOR_MUT`
  (`types.StructType.interior`: `sync.Channel`, `sync.Mutex`,
  `sync.RwLock`, `fiber.Inbox`) is writable behind a `&`
  (`writable_pointees`, `interior_mut`), and a shared loan of one is a
  store target when the argument reaches it, or memory inside it
  (`reaches_inside`: a guard's value), that way; such a target receives
  the other arguments' loans, not those of the argument's own path (D-410).
* **The loop** (std/fiber.charmi `drive`, on the stack of `run`'s caller):
  run the fibers queued at the start of the round (`resume`: switch from
  the loop's `main` context to the fiber's; after the switch back release
  a finished fiber's stack to the cache), then `poll` the scheduler's
  `Poller` (timeout 0 with fibers queued, else until the earliest timer,
  else none), re-queue each fiber whose I/O token arrived (the token is the
  fiber record's address, registered only while it waits) and, on the
  waker's token 0, every fiber parked on an `Inbox`, then the expired
  timers of the indexed heap (deadline, spawn order).  Parks
  (`yield_now`, `sleep`, an I/O wait, `join`, `Inbox.recv`) record the
  wait and switch to `main`; the run-queue ring and the timer heap have a
  slot per live fiber, reserved at spawn (`reserve`).  An off-fiber `join`
  drives until its packet's header says done; `close` drives until no
  fiber is live.  At compile time a fiber intrinsic is C008 at the call
  into std.fiber (`comptime.fail_fiber`, D-398).

### std.compress (phase 6e, D-361..D-367)

Pure, safe Charmi (no `extern`, no `unsafe`; a grep test): std/compress.charmi
(module `std.compress`, `pub import`s and aliases) over
std/compress/{inflate,deflate,zlib,gzip,adler32}.charmi.  Nothing recurses
(P006 is never needed) and every index is masked (`& WMASK`, `& WIN_MASK`,
`% 288`) or tested, so no proof needs `unsafe`.

* **Inflate state.** `Inflater` holds a `mem.Box(State)`: the 32 KiB window
  `win`, `produced` / `flushed` (bytes of this member made and appended to
  `out`; the window holds the `produced - flushed <= WSIZE` unflushed ones),
  `total` (the stream's output, for `limit`), the bit buffer `bits` / `cnt`
  (LSB first), the current block's codes `lit` / `dist` (a `Huff`: a
  1024-entry `fast` table of `sym | len << 9` for codes up to 10 bits, and
  RFC 1951's `count` / `sym` for the canonical walk of longer ones), the
  dynamic header's `lens`, the container's header / trailer bytes and the
  running Adler-32 or CRC-32 `check` (folded in as the window is flushed),
  and the sticky `err`.
* **The state machine** (`run`): modes `HEADER` (zlib's 2 bytes; gzip's
  sub-steps `FIXED`, `XLEN`, `EXTRA`, `NAME`, `COMMENT`, `HCRC`), `BLOCK`
  (3 bits), `STORED_LEN` (align, 4 bytes), `STORED` (bytes straight from the
  input), `DYN_COUNTS` (14 bits), `DYN_CLENS` (3 bits each), `DYN_LENS`
  (code-length symbols with their repeats), `CODES` (`code_step`: one
  literal, end of block, or length + distance pair), `TRAILER` (after the
  window is flushed, so `check` is final) and `DONE`.  Each step is atomic:
  it pulls input bytes into the bit buffer until it has the bits it needs
  (`need`, `peek_symbol`) and changes nothing else when the input runs out,
  so the next `feed` repeats it; each completed step consumes input or
  produces output, so `run` terminates.  Pulling only on demand keeps fewer
  than 8 bits buffered at every step boundary, so `Done` reports the exact
  bytes used.  Before a `CODES` step the window keeps room for a 258-byte
  match (`make_room` flushes); the match copy is a byte loop with masked
  indices and no call (tests/unit/test_std_perf.py checks the IR).  `stop`
  (only `ZlibReader`, through `feed_until`) ends a call once `total`
  reaches it.  The fixed codes and the length / distance tables are built
  at compile time by the same `build` (comptime `const`s).
* **Deflate state.** `Deflater` holds a `mem.Box(DState)`: the 64 KiB window
  (`strstart`, `lookahead`), `head` / `prev` hash chains (`u16`, 0 = none),
  the block's symbol buffer (`sym_lit`, `sym_dist`, 16,384 entries) and
  frequencies, `block_start` / `block_bytes` (the input the block covers,
  for a stored block), the lazy-match state, a 16 KiB output stage `obuf`
  with the bit buffer, and three work trees.  `absorb` copies input into
  the window and runs `fast` (levels 1-3) or `lazy` (4-9) down to 262 bytes
  of lookahead (all of it when flushing); a full window ends the block and
  `slide`s by 32 KiB.  `end_block` computes the stored, fixed and dynamic
  sizes (`build_lengths`: Moffat's in-place construction, then miniz's
  length limit; `cl_runs` for the code-length RLE) and sends the smallest.
  Room for all the output a call can cause is reserved in `out` first
  (`reserve_for`), so the bit writer never fails.
* **Made in place (slice 6.1a, D-408).**  Both states are boxed with
  `mem.Box(T).new_zeroed(alloc)` (`pub(package)`; C011 unless `T` is plain
  data -- booleans, integers, floats, arrays and structs of them -- so zero
  bytes are a valid `T`, and std.compress stays free of `unsafe`), then the few non-zero fields
  are set (`fresh` / `fresh_state` stay as the reference the tests compare
  with).  `Box.deinit` of a free `T` frees the block without moving the
  value out (`unbox`).  So neither the 340 KiB encoder nor the 38 KiB
  decoder is ever a stack value, and a 64 KiB fiber can compress
  (P007 bounded `zlib.compress` at about 1 MiB before;
  tests/run/compress_in_fiber.charmi).
* **Containers.** zlib and gzip framing live in the inflater's `HEADER` /
  `TRAILER` modes (so `ZlibReader` streams them) and in
  `zlib.compress` / `gzip.compress` around `deflate.compress`.
  `zlib.ZlibReader` feeds 4 KiB input chunks to its `Inflater` with
  `feed_until` and serves `read` from a pending `List(u8)`; after `Done`
  it checks what follows by the decoder's `format()` (zlib: nothing; gzip:
  more members or zero padding; raw: stop), and a decoding error clears
  `pending` and is kept in `failed` for every later `read` (D-367);
  `zlib.ZlibWriter` stages a `Deflater`'s output and writes it to the inner
  writer after each call.  The constructors take the `Inflater` /
  `Deflater` by value (B004's single-parameter rule, D-366; lifted by decisions view-many-params).

### std.json (phase 6g, D-376..D-381)

* **Files.** std/json.charmi (the model and the parser, D-376, D-377), std/json/write.charmi (the writer,
  `stringify`, `ListWriter`, D-378), std/json/derive.charmi (reflection-derived encode and decode, D-379).
  The facade `std.json` `pub import`s `write` and `derive` and declares `encode` (a thin generic) and `decode` (a
  macro).  No `extern`, and `unsafe` only in derive's comptime string building (`cat`, three lines) and one `leak`
  in `drop` that is unreachable in a program that compiles.
* **DOM layout.** `Document { alloc, nodes: List(Node), bytes: List(u8) }`; `Node { kind: NodeKind, start, end, count,
  next }` in preorder.  A scalar's `next` is its index + 1; a container's `next` is written when its closer is read
  (`Parser.close`) and `count` is incremented as each element (an object's: each key) starts (`Parser.bump`).
  An object `{"a":1,"b":[2]}` is `[Object(count 2, next 6), String "a", Number 1, String "b", Array(count 1, next 6),
  Number 2]`.  Strings are appended to `bytes` unescaped (one `extend_from_slice` per run of ordinary bytes, escapes
  one `put` each); numbers' source text too.  `JsonRef.at(i)` walks `next` links, `get(key)` walks the members.
* **Parser state machine.** `Parser { pos, tok, opts, nodes, bytes, stack: List(Frame { node, obj }) }` (no slice of the
  input: it is a parameter `t` of every method, so `Parser` is not a view, D-376).  `run` is one loop over two
  states: *value* (skip whitespace; `{` / `[` call `open` -- depth check, node, frame, `pos+1` -- then either close at
  once for `{}` / `[]` or read the first key / element; `"` `string`; `t f n` `literal`; `-` or a digit `number`;
  else `UnexpectedByte`) and *after a value* (empty stack: only whitespace may remain, else `TrailingData`; a `,`
  bumps the top container and, in an object, reads the next key and its `:`; the matching closer `close`s; else
  `UnexpectedByte`).  `string` scans a run of ordinary bytes (ASCII fast path, `utf8.decode` for the rest), then an
  escape (`escape`: simple escapes, `\uXXXX` with a mandatory low surrogate after a high one) or the closing quote.
  Every error returns through `Parser.discard`, which frees all three lists.
* **Writer.** `Writer { out: dyn io.Writer, stack: [128]u8, depth, done, indent }`; the five container states are
  `S_ARR_EMPTY` .. `S_OBJ_VALUE`; `value_begin` checks legality and writes the separator, `value_end` updates the
  enclosing state; `close` checks the top state and the opener kind.  `stringify` walks the nodes once with a
  `[128]usize` of container ends and uses `expecting_key()` to tell a key from a string value.
* **Derive generator.** `encode_at(T, x, w, path, seen)`: a `comptime if` chain on `T.kind_of` (helpers `is_bytes`,
  `is_option`, `is_list`, `is_text`, `is_text_map` recognise `[]u8`, `?T`, `List`, `Str` / `String` and `Map` by name
  or type); `path` and `seen` are comptime `[]u8` built with `cat` (`@comptime_alloc`).  `seen` is `"|A|B|"`, the names
  of the types on the current path: a struct or enum already in it is C011 "recursive type".  `Dec.at(T, id, path,
  seen, owned)` is the decoder's equivalent; for a struct, tuple or enum with payloads it calls the macros
  `gen_struct` / `gen_tuple` / `gen_enum` (`gen_fields`), which expand per instance inside the generic function: the
  macro runs with `T` bound, builds `Tokens` with `quote` / `concat` / `meta.ident("T")` (the generic function's own
  names, so hygiene lets the expansion see them) / `meta.gensym("g")` (one local per field) and the literal.
  `decode` is a macro too so that the one `Dec` parameter is made at the call site (B004, D-379).
* **Borrow-checker interactions found on the way** (decisions D-376, D-378, D-379): a function returning an owner built
  from a call with two loan-carrying arguments is B004, a type holding a `&mut List(u8)` that satisfies `io.Writer`
  makes the program-wide `dyn io.Writer` analysis too coarse for std.compress, and a writer that outlives an
  `errdefer`/`?` on the list it borrows is L008 (so the tests write through an owning `ListWriter`).

### std.crypto (phase 6f, D-368..D-374)

std/crypto.charmi (module `std.crypto`: `pub import`s of `aes`, `ct`,
`random`, `rsa` and aliases of their main types) over
std/crypto/{random,ct,aes,rsa,openssl}.charmi.  Nothing recurses.

* **OS and library layers.** `random` calls std.os's `getrandom_into`
  (getrandom(2) flags 0, EINTR retried, count checked) over std.sys's
  `getrandom` extern; it has no `@link` and no `unsafe`.  `openssl` is
  private (every item `pub(package)`): opaque `@repr(c) struct {}` types,
  the `#define` constants, and one hand-written `@link("crypto") extern
  "c"` block of 28 OpenSSL 3 EVP / ERR functions (parameters std passes as
  NULL are `?*`); `take_error` reads and clears the thread's error queue,
  `version_num` is `OpenSSL_version_num`.  The `@link` reaches the link
  line (`-lcrypto`) only when std.crypto.aes or std.crypto.rsa is in the
  module graph; std.env imports only std.crypto.random.  The declarations
  are checked against the host headers by `charmc bindgen` in
  tests/unit/test_std_crypto.py.
* **Visibility.** std.crypto is a subpackage, so it reaches std.sys /
  std.os, and std.env reaches `random.make_random` / `retire_random`,
  through D-368's rule that all std modules are one package for
  `pub(package)` (`resolve.same_package` / `is_std_module`; N007 / N008
  name the package `std`).
* **Handles.** Each cipher / key is a `linear struct` whose private field
  is the OpenSSL object's address as a `usize` (`ctx_at` / `key_at` turn
  it into a pointer at each `unsafe` call): a raw-pointer field would make
  every constructor's result keep its arguments' loans (D-240, D-371).
  Constructors `errdefer x.deinit()` once the value exists; `deinit`
  destructures and frees (`EVP_CIPHER_CTX_free` / `EVP_PKEY_free`).
* **AES.** `aes.stream` feeds `EVP_CipherUpdate` in calls of at most
  2^30 bytes and requires each output count to equal its input (CFB8 and
  GCM are stream modes; in place allowed).  GCM re-initializes per message
  (cipher + direction, `SET_IVLEN` 12, key + nonce), feeds the AAD with a
  NULL output, and checks the tag in `EVP_CipherFinal_ex`; `open` wipes
  `out` with `ct.zero` on every `Err`.
* **RSA.** Buffers crossing the ABI are fixed stack arrays (keys are
  1024..4096 bits: 512-byte ciphertexts, a 2 KiB DER buffer) appended to
  the caller's `List(u8)` afterwards; `from_der` checks that `d2i_PUBKEY`
  consumed every byte, the key type and the size.
* **ct.** `eq` ORs XORs into one accumulator (no data-dependent branch:
  an -O2 IR check), `zero` is the `crypto.secure_zero` intrinsic
  (`sema.RUNTIME_INTRINSICS`, codegen above).
### Vendored dependencies and std.awslc (decision awslc-vendor)

`third_party/deps.toml` lists every vendored third-party source, one table per dependency: `version`, `url`,
`sha256` and an optional `build` hint (`"cmake"`, `"c-sources"`).  `./x deps fetch [NAME] [--link DIR]`
(tools/deps.py, stdlib only) downloads an archive once, **fails closed** on a sha256 mismatch (nothing is
unpacked), unpacks it to `~/.cache/charmi/deps/<name>-<sha256[:12]>/tree/` (`$CHARMI_DEPS_CACHE`) and prints the
tree's root (the archive's single top-level directory).  A tool names the dependency, never a path:
`deps.fetch(name, deps.manifest())`.  A package's `[build] c_sources` / `c_include` are relative to its
`charmi.toml`, so `./x deps fetch NAME --link DIR` makes `DIR` a symbolic link to the root (git-ignored);
`c_sources = ["DIR/x.c"]` then reaches the fetched tree.

aws-lc is the first entry and the only crypto library of Charmi.  `tools/awslc_build.py` builds `libcrypto.a`
with cmake and ninja (`BUILD_TESTING=OFF`, `DISABLE_GO=ON`; Perl optional, else the pregenerated assembly) against
the target's LLVM-libc into `<cache>/awslc-<version>-<arch>-<recipe>/` (`--host`: with the system compiler and C
library, `awslc-<version>-host-<recipe>/`), in the layout of an OpenSSL entry (`lib/libcrypto.a`,
`include/openssl/`) plus `lib/libssl.a` (std.crypto.tls), whose C++ is compiled `-fno-exceptions -fno-rtti` against
libc++'s headers and needs no C++ runtime.  OpenSSL itself is gone: aws-lc is the only TLS and crypto library.

The C++ runtime is a vendored entry too: `tools/libcxx_build.py` builds libc++, libc++abi and libunwind (static
only, compiler-rt, no localization or filesystem; `--profile llvm` turns localization on) from the pinned llvm-project commit's runtimes against the
target's LLVM-libc into `<cache>/libcxx-<commit12>-<arch>[-lto]-<recipe>/` (`lib/libc++.a`, `lib/libc++abi.a`,
`lib/libunwind.a`, `include/c++/v1/`); `--lto` makes the full-LTO (`-flto=full`) bitcode entry of the release
link.  It is what a static charmc (LLVM, clang and lld are C++) links; tests/unit/test_libcxx_build.py links a C++
program that throws and catches into a static executable with it.  charmc itself is fully static (CLAUDE.md, Fully
static): `tools/llvm_static_build.py` builds LLVM, clang and lld (`LLVM_ENABLE_PIC=OFF`, `LLVM_ENABLE_LIBCXX=ON`, the
X86, AArch64 and WebAssembly back ends, tools off) from the same pinned commit against the LLVM-libc entry (its
kernel headers too) and the `--profile llvm` libc++ entry, following https://libc.llvm.org/complete_runtimes_build.html,
into `<cache>/llvm-static-<commit12>-<arch>[-lto]-<recipe>/` (`bin/llvm-config`, `lib/*.a`, `include/`); its
tablegens and llvm-config are linked `-static -nostdlib` against those archives, so the toolchain is proven on the
build host.  `--lto` is the release's full-LTO entry.  `tools/llvm_config.py` takes its llvm-config on Linux:
`--link static` is charmc's `--link-arg=` words (the archives and libc++), `--link cc` adds LLVM-libc's start files
and archives for a clang driver link (the bootstrap's stage 1).  No Linux link is dynamic (there is no
`CHARMI_HOST_GLIBC_LINK` any more).  `std/awslc.charmi` is the raw, unsafe binding of every `openssl/*.h` declaration, generated by
`tools/gen_std_awslc.sh` with `charmc bindgen`; `std.crypto` is to hold the safe wrappers.  Tests:
tests/unit/test_awslc.py (known-answer tests and an in-memory TLS 1.3 handshake, client against server over a BIO
pair with a certificate made in the test, in the package tests/awslc; no `DT_NEEDED` and no `INTERP` in the
binary, which runs the handshake).

**Linking a vendored dependency (decision charmc-link-deps).**  A program that imports `std.awslc` (`@link("crypto")`),
`std.crypto`, `std.sqlite3` or `std.db.sqlite` (`@link("sqlite3")`) needs no flag: charmc links the static archive of
the dependency's cache entry for the current target, statically, on every target.  The entries live where the
LLVM-libc entries do, `<cache>` = `$CHARMI_LLVM_LIBC_CACHE`, else `$XDG_CACHE_HOME/charmc/llvm-libc`, else
`~/.cache/charmc/llvm-libc` (staticlink `cache_root`), and are found the same way: the newest complete entry
`<prefix>-<version>-<target>-<recipe>` (`staticlink.VENDORED`: `awslc-`, `sqlite-`, `blake2-`).  `<target>` is the architecture
of a `--static` link, whose entry must be built against the LLVM-libc in use (its `VERSION` names that recipe), or
`host` for a dynamic link on the host (`charmc run`, `charmc test`).  charmc adds `-L<entry>/lib` ahead of the system
directories, so `-lsqlite3` / `-lcrypto` take the static archive and the binary has no `NEEDED` entry for it.  A missing entry is D012 with the one command that builds
it, e.g. `./x run -- uv run python tools/cdep_build.py sqlite --arch aarch64` or `tools/awslc_build.py --host`.  charmc
does not build it on demand: aws-lc needs cmake, ninja, the network once and minutes of CPU, which a compile must
not start unasked (the builders take the entry's lock, so concurrent builds are safe).  Cross builds work wherever
the target's LLVM-libc entry exists: aarch64 is built and run under qemu by tests/unit/test_vendored_link.py.

### Embedded vendored libraries (decision embed-vendored)

A release charmc carries the cache entries above for every target (x86_64-linux, aarch64-linux, aarch64-macos,
wasm32-wasi): `tools/embed_vendored.py pack OUT` packs the entries `make vendored-all` built (LLVM-libc, aws-lc, SQLite,
libc++, zlib/zstd; not charmc's own LLVM, the wasi-sdk or the seed) into `OUT/<target>/<entry>.cvp.<NNN>`, one zlib
stream per entry cut into 15 MiB chunks (`@embed_dir`'s 16 MiB file and 64 MiB call limits); `stage PACK...` copies
packs into `charmc/embedded-vendored/<target>/`, which `charmc/src/vendored_embed.charmi` embeds with one `@embed_dir`
each, and writes `MANIFEST.txt`, which keys the head build (scripts/chain_hash.py).  A dev build embeds the empty
directories.  When `staticlink.entries` finds no complete entry of a kind for an architecture, or `find_vendored` none
built against the LLVM-libc in use, the embedded ones are extracted into the cache as the builders write theirs
(tools/cache_entry.py): under `<entry>.lock`, into `<entry>.stage-<pid>`, renamed into place; a cache hit reads
nothing embedded.  Host entries are taken only from the host's own macOS pack.  `$CHARMI_VENDORED_PACK` names a pack
directory read instead of the embedded one (tests/charmc/test_embed_vendored.py).  The stream is DEFLATE (std.compress)
rather than zstd: std has no zstd decoder yet, and charmc links no C library for it.  The release workflow builds the
packs in a `vendored` job per build OS and stages all of them in every native build job.

#### Adding a static library: 3 steps

A C library built from plain sources (no configure step) needs no script of its own: `tools/cdep_build.py` builds
any `build = "c-sources"` entry of `third_party/deps.toml` against LLVM-libc for each Linux architecture, with the
system C library for `host`, and with the wasi-sdk for `wasm32`.  SQLite, BLAKE2, zlib and zstd are built this
way; aws-lc (cmake) and libc++ keep their builders.

1. **Pin it.**  `./x deps add NAME URL --license SPDX` downloads the release archive once, hashes it and appends
   `[NAME]` (`version` from the url, `url`, `sha256`, `license`, `build = "c-sources"`) to `third_party/deps.toml`.
   Fill in `sources` (globs in the unpacked tree), `include`, `headers`, `defines`, `targets` (`linux`, `macos`,
   `wasm32`), `std` (the raw module's name) and `confine` (the only directories that may import it); the keys are
   documented at the top of tools/cdep_build.py.  `./x run -- uv run python tools/cdep_build.py NAME --arch all`
   builds every entry; `make vendored` and `./x doctor` now build and list it too.
2. **Bind it.**  Write the module doc `tools/<std>_doc.txt` (unsafe, which safe module to use instead), then
   `./x deps bind NAME` writes `std/<std>.charmi` with `charmc bindgen` over `headers` (`@link("<lib>")`).
   tests/unit/test_vendored_libs.py checks every entry: the bindings exist and link their archive, and only the
   `confine` directories import them.
3. **Register and wrap it.**  Add one row to `VENDORED` in charmc/src/staticlink.charmi (`lib`, `prefix: "NAME-"`,
   `builder: "tools/cdep_build.py NAME"`), so charmc finds the entry, adds its `lib` directory to the link and
   names the build command in its D012; then write the safe API over the raw module (std.crypto.hash over
   `std.blake2_raw`) with known-answer tests.

#### Patching a vendored library

Any `third_party/deps.toml` entry may carry `patches = "third_party/patches/<name>/"` (or a list of directories):
git-format patches, `NNNN-topic.patch`, applied in order (each directory's files by name, the directories in list
order) with `git apply` to a copy of the pristine fetched tree before the build (tools/dep_patches.py).  Every
patch's name and contents are part of the entry's recipe hash, so a changed patch makes a new cache entry; an entry
with no patches keeps the key it had.  A patch that does not apply stops the build, naming the patch and the
upstream version (`0003-x.patch does not apply to llvm 24.0.0git (c42928e0fdd9)`); rebase it as below.

1. `./x deps patch NAME` makes `build/deps-patch/NAME/`, a git checkout of the pristine tree (commit `upstream`)
   with one commit per patch, and prints it.  An open checkout is kept, edits and all.
2. Edit there and commit, one commit per patch (`git rebase -i upstream` to reorder, squash or reword).
3. `./x deps patch NAME --save` writes the commits after `upstream` back as the patch files (`git format-patch
   --zero-commit --no-signature --no-numbered`, replacing the old `*.patch`; other files such as a README stay)
   and adds `patches = "third_party/patches/NAME/"` to an entry that had none.  The next build applies them.

LLVM-libc, libc++ and charmc's static LLVM (`[llvm-libc]`, `[libcxx]`, `[llvm-static]`) are regular entries built
from the `[llvm]` tree (`source = "llvm"`) by a hook script (`build = "cmake-runtimes"`, `hook = "tools/*_build.py"`;
`./x deps build NAME --arch A` runs it); the hook's `pristine_source()` is the tree `deps patch` opens.
LLVM-libc's series is `third_party/patches/llvm-libc/` (its README: what each patch adds, upstream status).


### std.llvm: the LLVM-C API for the self-hosted compiler (phase 8a, D-470..D-480)

* **Modules.**  `std.llvm` (std/llvm.charmi: `init`, `set_fatal_hook`; `pub import`s the three below) and the
  package std/llvm/: `std.llvm.c` (raw bindings, generated, `pub(package)`), `std.llvm.heavy` (hand-declared
  calls with `@stack_hint(2097152)`, D-476), `std.llvm.ir` (`Context`, `MemoryBuffer`, `Module`, `Builder`, the
  free views `Type` / `Function` / `Value` / `Block`, `parse_ir`, `LlvmError`), `std.llvm.target`
  (`TargetMachine`, `OptLevel`, `emit` -> `Emitted`, `host_cpu`, `default_triple`) and `std.llvm.passes`
  (`PassBuilderOptions`, `pipeline`, `run`, `run_passes`).
* **Ownership and disposers.**  Every owner is linear, `DISPOSABLE`, released by `deinit`; `Module` and `Builder`
  are linear views of `&Context`.  Handles are stored as `usize` addresses (D-371, D-474).  LLVM strings are copied
  into `str.String` and freed at once with their own disposer (`LLVMDisposeMessage`, `LLVMDisposeErrorMessage`,
  `LLVMDisposeMemoryBuffer`; the table at the top of ir.charmi).  Error text goes to the caller's `&mut String`,
  except `parse_ir`'s, which the context keeps (`take_message`).
* **The handler.**  Each context's boxed `Sink` receives LLVM's diagnostics (`diag_handler`, a C entry) as raw
  records in a buffer of C's `realloc` (no `Allocator` is called from the C entry, so no program allocator counts
  toward its 64 KiB, D-480); `target.emit` drains it with the context's allocator: remarks dropped, frame-size
  warnings into `frames` (`ir.frame_report` = charmi0's FRAME_SIZE_RE), the rest as lines (D-475).
* **No crash from safe code** (D-480).  `emit` and `run_passes` verify the module first (`VerifyFailed`), since
  LLVM's code generator and passes assume valid IR; `Module.set_data_layout` checks the string with LLVM's IR
  parser (`target datalayout = "..."` in a scratch module) before `LLVMSetDataLayout`, which aborts on a bad one;
  `MemoryBuffer` hands out no view of its bytes (`to_list` copies).  LLVM's fatal-error path ends the process
  with `abort()` (SIGABRT), after the hook.
* **init.**  Once per process under std.heap's `llvm_init_words` lock: X86 + AArch64 initializers, the options
  `-no-x86-call-frame-opt -vectorize-slp=false`, the default fatal handler (D-472, D-477).
* **Linking.**  No `@link`: `tools/llvm_config.py --link static|dynamic` prints the `--link-arg=` words (D-473).
  `charmc test std` leaves std.llvm out (`testrun.without_std_llvm`); its tests are the package tests/llvm and
  tests/unit/test_std_llvm.py, run by ci.sh's `llvm` stage (tools/ci_llvm.sh, D-479).
* **Regeneration.**  `tools/gen_std_llvm.sh [OUT]` rewrites std/llvm/c.charmi from std/llvm/llvm_c.h and the pinned
  LLVM's headers; `RegenTests` fails when the file is stale.

### std.simd, std.arch, std.target, std.hint (phase 5.3, D-324..D-328)

std/target.charmi (`arch`, `os`, `cpu`, `has_feature`, ...), std/arch.charmi
(`cpu_has`; `pub import`s `arch.x86` and `arch.aarch64`, whose intrinsics
carry `@target_features`), std/hint.charmi and std/simd.charmi.  The
intrinsics are sema `TYPED_INTRINSICS`; their compile-time folds live in
comptime.py (`ev_arch_intrinsic`) over simdfold.py.  The comptime
interpreter's vectors: `comptime.VVector(ty, lanes)` (immutable; `ev_vector_op`,
`vector_load` / `vector_store`; images in `value_bytes` / `bytes_value`
with bit-packed masks) and charmi0/simdfold.py (`lane_op`, `reduce`,
`shuffle`, `overflows`, `div_ok`, `try_lane`, `pshufb`, `tbl1`,
`crc_step`), which reuses mathfold.py's scalar rules.

### std.str (phase 5e, D-247)

* `std/str.charmi` (`std.str`: `Str`, `String`, `StrBuf(N)`, `CharError`,
  the iterators, `fmt`, `Format` and the forwarders), `std/str/utf8.charmi`
  (validation, `decode`, `encode`, `lossy`), `std/str/num.charmi` (integer
  and float text), `std/str/parse.charmi` (integer / float / bool parsing,
  ASCII helpers), `std/str/format.charmi` (fmt's machinery).
* The UTF-8 invariant: `Str.b` and `String.bytes` are private, and every
  path that sets them validates (`from_utf8`, `from_list`, `lit` at
  compile time) or appends whole encoded scalars / other `Str`s.
* No P-obligations and no `extern`; `unsafe` only for fmt's comptime cell
  writes (the float bit casts are the safe `x.bit_cast(U)`, D-268): every byte is read through `.get(i) ??`
  / `.slice(a, b) ??`, divisors are proven nonzero by an explicit range
  test, wrapping operators carry a comment proving their bound, and
  `String` grows through `List(u8)`'s API (tests/unit/test_std_str.py
  greps for `extern`, `printf`, `@bit_cast` and `unsafe`).
* `Map` / `Set` borrowed-key methods live in std/collections (`find_str`
  is the probe loop comparing with `String.eql_str`), guarded by
  `K != str.String` (C011); `Map.take_slot` moves an entry out of a found
  slot, so `Set.remove` / `remove_str` return a key that borrows nothing
  of the lookup key (D-252).
* Floats (D-251): `std/str/num.charmi`'s `Decimal` (an exact
  800-digit decimal; shifts by powers of two, half-even rounding,
  `round_shortest`) formats, and `std/str/parse.charmi`'s `parse_bits` /
  `float_bits` parse with it; the only run-time `unsafe` of std/str are the
  float bit casts there.  std.testing renders floats with `std.str.num`.
* `fmt` (D-252, D-253, D-293): the macro (std/str.charmi; `comptime args:
  ..Ast(.Expr)`, three statements, as it is instantiated per call) quotes
  `{ let args = TUP  comptime if not format.check(F, @type_of(args)) {
  @compile_error(format.why(..)) }  format.Formatted(F,
  @type_of(args)).new(args) }`, TUP `( $( $args, )* )` or `{}` for no
  argument.
  `std/str/format.charmi` holds `parsed(f)` (no template: one pass,
  `parse_into`, memoized per string because its result holds a `type`;
  the layout `[]Slot`, the text pieces, the placeholder columns and the
  first error), `check(F, A) bool` (`comptime { verdict(F, A).0 == 0 }`;
  `verdict(f, A)` is one instance per argument types, memoized per
  string: `check_codes` over the layout and `codes_of(A)`), `why` (the
  message, comptime-only cell writes), and `Formatted(F, A)` -- one type
  per string, with thin members: `write_to`, `len` and `append_to` call
  `write_shaped(A, SHAPE, &args, TEXTS, W, w)`, one instance per layout
  (`Slot`s carry the spec without its column) and argument types, shared
  by every string with that layout; text pieces are read from the
  per-string `TEXTS` at run time.  Every writer takes `comptime W: type,
  w: &mut W` (`w.write_all(b)`): at run time `W` is `Out` (a `dyn
  io.Writer` -- the caller's or a `Counter`'s), so one set of instances
  serves `write_to`, `len` and padding, and `StringSink` (a `&mut String`,
  no `Writer`) for `append_to` / `to_string`, whose user `format`
  arguments write to a `dyn io.Writer` over `FmtSink`, which reaches the
  string only through the sealed `dyn Appender` (D-254); `Formatted.text()` (comptime-only)
  runs them with `Counter` and `CtText` (a `@comptime_alloc` block), as
  no `dyn` view exists at compile time.  Every `comptime if` there that
  returns has an `else` (code after a taken branch is still checked for
  that `T`).

## Formatter (phase 5.2, `charmi0/fmt/`; D-296..D-317, docs/style.md)

```
charmi0/fmt/
  __init__.py   format_source, FormatResult, normalize, has_ignore_directive, the safety net
  trivia.py     the token cursor (Cursor): comment attachment, tok / skip / verbatim, FmtError
  doc.py        the document IR and its iterative printer (render), the merge guard (would_merge)
  printer.py    ast.Module -> Doc through the token cursor (Fmt)
  equiv.py      equivalent(a, b): the structural AST comparison
  cli.py        charmi0 fmt: arguments, file walk, --check diffs, atomic writes
```

`format_source(text, path)` is pure and is the whole formatter; the CLI,
the language server (`lsp.features.format_document` / `format_range`) and
the tests call it.  It never runs resolve, sema or the CIR.

1. **Ignore directive and normalization.**  `has_ignore_directive` scans the
   text (line 1, a line of the leading comment block after a blank line, or
   the last non-empty line, D-308): status `SKIPPED`.  `normalize` drops a
   BOM and turns `\r\n` into `\n`; a remaining lone `\r` is `LONE_CR` (D-307).
   Every offset below is in the normalized text.
2. **Trivia lexing and parsing.**  `lexer.lex(src, diags, TriviaSink())`
   then `parser.Parser(...).parse_module()`; any error diagnostic is
   `SYNTAX` (the diagnostics in `FormatResult.diags`).  `relex_group`,
   `nest_groups` and macro lexing build their own `Lexer` and never fill a
   sink: only the file's own text has trivia, and a comment inside a raw
   group or `quote` body is part of that verbatim region.
3. **The token cursor** (`trivia.Cursor`) holds the tokens of
   `parser.flatten_groups` (raw groups opened into their braces and inner
   tokens, as the parser reads them; no `eof`) and the comments.
   `tok(text)` emits the pending trailing comment, the own-line comments
   before the next token (each `NL` + text, then a hardline), checks the
   token's text (a mismatch is `FmtError`, so I001) and returns its `TEXT`
   doc (`src` = its offset); the comment after it on its line becomes
   pending, and the printer places it at the next separator (`trailing()`,
   called after openers, operators, commas and at statement ends) as a
   `SUFFIX`.  `leading(allow_blank)` emits own-line comments at a statement /
   item / member boundary (with kept blank lines), `leading(.., dangling=True)`
   those before a closer at the inner indentation.  `synth` texts, `tok_if_break`
   and `skip` are the only divergences (D-296).  `verbatim(start, end)` emits
   a raw group or `quote` body as one `TEXT` (`verbatim`, its inner token and
   comment offsets in `inner`), `raw_string()` a `\\` string re-indented
   line by line with a `FORCE_NL` after it.  Sorted imports are emitted out
   of order by moving the cursor (`pos`, `cpos` and the limits
   `tok_limit` / `com_limit`) to each import's token and comment range and
   checking it was consumed exactly (`Fmt.import_run`); at the end
   `check_all_used` asserts that every token and comment was emitted
   exactly once.
4. **The printer** (`printer.Fmt`) walks the AST (recursively, under the
   raised recursion limit `format_source` sets, as the parser does) and
   builds the document: blocks (`block`, the one-line rule `one_line_ok`,
   `if` chains as one group), comma lists (`bracket_list`, `brace_list`, the
   trailing-comma rules), the last-argument hug (`call_args`, a conditional
   group), binary chains (`binary`, break after the operator, before for
   `|>` / `??`), postfix chains (`postfix_chain`), type bodies
   (`member_body`), patterns, items.
5. **The document** (`doc.Doc`; kinds `TEXT`, `LINE`, `SOFT`, `HARD`, `NL`,
   `BLANK`, `GROUP` (with `states`: a conditional group), `INDENT`,
   `IFBREAK`, `SUFFIX`, `FORCE_NL`, `BREAK_PARENT`, `CONCAT`) is printed by
   `doc.render`: `propagate_breaks` marks groups holding a hard break
   (iteratively; a conditional group stops the propagation and a subdocument
   its states share is walked once), then the Prettier-style command-stack
   printer decides each group flat or broken with `fits` (which measures up
   to the first possible newline, the rest commands included, never counting
   a `SUFFIX`).  Newlines are lazy (`nl_pending`), so no line ends in blanks
   (a raw string line's own trailing blanks are protected) and kept blank
   lines never pile up.  The merge guard prints a space between two tokens
   whose concatenation lexes differently (`would_merge`, cached).  The printer
   also fills `offset_map` (each `TEXT` / `SUFFIX` with a `src`, and every
   inner offset of a verbatim region).
6. **The safety net** (D-297): the output is lexed and parsed again; it
   must parse, be `equiv.equivalent` (fields ignored by annotated type --
   `Span`, `Span | None`, `list[Span]` -- plus `IGNORED_FIELDS`; tokens by
   `(kind, text, nl_before)`, a `StructLit.raw` by its `(kind, text)`
   sequence (D-318); import runs as multisets; an iterative walk)
   and hold the same comments.  Otherwise I001 and the input is returned.
   The cycle collector is off while a file is formatted (D-312).

The CLI (`fmt/cli.py`, D-309, D-310) parses its own arguments, walks
directories (sorted, no dot-directories, `node_modules` or symlinked
directories, deduplicated by real path) or the package of the working
directory (`project.find_manifest`: `[source] roots` and `tests/`), and
writes a changed file atomically (`write_atomic`: real path, `os.access`,
`mkstemp` in the target's directory, write, `fsync`, `copymode`,
`replace_file` -- a separate function so a test can fail it).

The relocation script (`tests/fmt_relocate.py`, D-316) formats the
repository's trees and keeps the test expectations true: it runs each
test that names lines with run_tests.py's own command on the unformatted
tree, maps every diagnostic's start through its file's `offset_map` (the
nearest mapped offset at or before it, plus the source newlines between),
rewrites the `expect-error` / `expect-warning` headers (also `in <std>/..`
ones) and moves each `// <- CODE` marker that did not land on its
diagnostic's line; the result must be a fixed point, and a position that
maps nowhere or two expectations meeting on one line stop it before it
writes anything.  ci.sh then checks every tree with `fmt --check`.

## charmc support (phase 8c; D-600..D-607)

Generic primitives in charmc/src/support/, one module each, that the ported stages build on; each mirrors a
Python behaviour charmi0 relies on and is checked against goldens that were written from charmi0's Python
(charmc/testdata/support/, plain files now).

| module | mirrors |
|---|---|
| `bigint` | Python `int`: exact `comptime_int` folds (D-025), floor `//` `%`, `>>`, two's-complement bit ops, `bit_length`, `pow`, `isqrt`, `gcd`, `int(text, base)`, `str()` / `format(x)`, `float(int)` with OverflowError |
| `rational` | `fractions.Fraction`: from decimal text and from a float, `+ - * /`, compare, `float(Fraction)` correctly rounded; exact int == float |
| `fbits` | comptime.py `f32_bits` / `f32_from_bits` / `f64_bits` / `quiet_nan`, `round_f32` (Keep) and macros `f32_round` (Quiet) |
| `pyfloat` | `repr(float)`, `format(v, ".Ne")`, `float(text)` |
| `pyrepr` | `repr` of `str` / `bytes` / `bool`, `json.dumps(str)` (`ensure_ascii`); `unitab` is the generated `isprintable` table |
| `pyfmt` | `format(int, "08x")` and friends, `hashlib.sha256(..).hexdigest()[:n]` |
| `omap` | `dict` / dict-as-ordered-set insertion order (`OrderedMap`, `OrderedSet`), `BitSet` for `seen` sets |
| `sort` | `sorted` / `list.sort` (stable, keys through a context) |
| `intern` | names to dense ids in first-seen order (FxHash, D-604) |
| `golden` | test helper: reading the goldens |

## The package graph (phase 12m; D-2094..D-2097, D-2180..D-2183, D-2450..D-2454)

`charmc/src/workspace.charmi` loads workspace members in a single manifest read per member (`has_graph`, `deps`, `extra_roots`, `is_program_member`), caches parsed metadata in the `"build"` cache (`wsmeta1`, validated by root sha256, expanded member list, and per-member manifest `stat` with sha256 fallback), supports lazy `-p NAME` matching (`load_for_package`) without scanning unrelated members, and skips missing member directories outside an active `git sparse-checkout` cone (`sparse_skipped`, emitted as `note:` via `write_sparse_notes`).  `charmc/src/affected.charmi` consumes `ws.deps` / `ws.extra_roots` directly when `ws.has_graph` is true, reading only non-member path dependency manifests (memoized in `sp.manifests`): the nodes are `workspace.Workspace.members`, the edges (`Edge`, in declaration order) are their `path` dependencies, and `closure`, `cycle` (iterative DFS, dev-dependencies excluded) and `classify` (changed files from `deps.run_git` to flags, then dependents to a fixpoint) are the shared graph API used by `charmi query` (`query.charmi`) and `--affected` (`cli.charmi`), while `pkgcmd.why_report` (`charmi tree --why`) walks resolved `SearchPath` package edges (and root `dev_deps`) and reads each parent manifest's `DepSpec` per edge.  Nothing below a package directory is guessed: a package owns its whole directory; `Root.dev` marks directories reached only through dev-dependencies (counted for `test` alone), and `classify` also matches a member's lexical directory (a symlinked member) and `-I` directories (everything).

For parallel `build`/`check`/`test` (`-j N|auto`, `CHARMI_JOBS`), `charmc/src/testjobs.charmi` runs a dynamic `poll()` FIFO worker pool integrated with a GNU make `fifo:` jobserver (`MAKEFLAGS=--jobserver-auth=fifo:...`), stops launching new members after a failure unless `--keep-going` is set, and prints results in member order.  For clean workspace `charmi check`, `charmc/src/fastcheck.charmi` validates cached `fchk1` input-log stat + realpath snapshots through a per-command `StatMemo` (so shared files such as `std` are `stat`-ed once per command) and skips unchanged members without spawning a compile, composing with `-j` and `--affected`.

## Seed tag (phase 8za, D-1366..D-1370; charmi0 deleted, D-1477)

* The tag `charmi0-seed-1` names the seed tree (`charmi0/`, `charmc/`, `std/`), kept as history: the audit chain it
  rooted is retired and the wasm seed is the only seed (D-3353).  The freeze rules of 8za (`Seed-fix` / `Tooling-fix` commit trailers, `tools/check_frozen.py`)
  ended with charmi0's deletion from HEAD; nothing checks them any more.
* `// expect-compiler: charmc` (tests/run_tests.py): a case only charmc passes; `--lint` rejects the directive in std/
  and charmc/ (they stay in the language the wasm seed's commit accepts) and any value other than `charmc`.  The `fmt`
  stage leaves such files out.

## Bootstrap (phase 8z; D-1361, D-1363..D-1365; user guide: docs/bootstrap.md)

* Stages. Stage 1 is HEAD's charmc built from the wasm seed (`tests/charmc/wasm_build.py`, `build/wasm-bin/<hash>/charmc`, -O2 since D-1872). Stage 2
  is charmc built by stage 1, stage 3 charmc built by stage 2, both by `scripts/bootstrap.sh` into
  `build/bootstrap/stage{2,3}` (`--out DIR` elsewhere), each with its pre-opt `charmc.ll` written by the same run
  (`--emit-llvm=`). The script exits 0 only when `cmp` finds stage 2 and stage 3 identical, both the executables
  and the pre-opt IR (D-1872: at -O2 LLVM could hide a difference in charmc's own output).
* Levels. `--level O0|O2|Os` (default O2) applies to stages 2 and 3; stage 1's level does not matter, since a
  deterministic charmc's output cannot depend on the level it was built at (the -O0 pair is built by an -O2
  stage 1). `-g` adds debug info.
* Controls. Stages 2 and 3 run under `env -i PATH HOME TMPDIR CC LC_ALL=C TZ=UTC` inside a MemoryMax=8G scope
  (`CHARMI_BOOTSTRAP_SCOPE`), with a `timeout`; the generic CPU (`readelf -n` shows `x86-64-baseline`); the static
  LLVM words of `tools/llvm_config.py --link static` (its version goes to `report.txt`); `charmc/charmi.toml`
  `[build] link_args = ["-Wl,--build-id=none"]` (the script warns when a build-id note appears).
* Prefix map. `charmc build -g --debug-prefix-map OLD=NEW` rewrites DIFile directories (longest prefix at a `/`
  wins); `-g` stages pass `$ROOT/std=<std>` and `$ROOT=.`, so a checkout at another path gives the same bytes.
* Diagnosis. `tools/bootstrap_diff.py STAGE_A STAGE_B` prints the first differing pre-opt IR function with
  context, the first differing executable offset and its section, a build-id note, and `/tmp/` or checkout-path
  strings.
* CI. `./ci.sh --bootstrap`: the -O2 pair (the level of the chain's HEAD charmc, which stage 2 must equal; D-1872), then tests/run, tests/reject and tests/test under the stage-2 charmc
  (`tests/charmc/bootstrap_corpus.py`; failures must equal `tests/known_failures.txt` (D-1374), which only
  shrinks). `./ci.sh --bootstrap --charmc-full` adds the -O0 and -O0 -g pairs.

## Tests

`tests/run_tests.py` discovers:

* `tests/run/**/*.charmi` -- must compile and run. Header comments:
  ```
  // expect-output:
  // Hello, Charmi!
  // 42
  // expect-exit: 0        (optional, default 0)
  ```
  The expected stdout is the `//` lines following `// expect-output:` up to
  the first line that is not a `//` comment or is another directive (such as
  the `// expect-exit:` above; decisions D-032), each with the leading `// `
  (or `//` for empty lines) removed, joined with `\n`, plus a final newline.
  A file with no `expect-output` block expects empty stdout.
  Phase 5f (D-263) adds `// run-args: a b c` (the program's arguments),
  a `// run-stdin:` block (its standard input; /dev/null without one),
  repeatable `// run-env: KEY=VALUE` lines and an `// expect-stderr:`
  block (matched exactly when present).
  Phase 6a (D-338) adds repeatable `// c-source: FILE.c` lines: the harness
  compiles each file beside the test with `cc -c -fPIC` at the variant's `-O`
  level (and `-g`) into the build directory and links the object through
  `--link-arg` (`Expectations.c_sources`, `c_objects`).
  Phase 6b (D-341) adds repeatable `// c-bindgen: HEADER [FLAGS...] -o
  MODULE.charmi` lines (run, reject and `tests/test` cases): the harness runs
  `charmc bindgen` first (`bindgen_modules`; HEADER relative to the test
  unless absolute), writes MODULE (a relative module path, `c/zlib.charmi`)
  below a temporary root and builds with `-I ROOT`; under
  `CHARMI_SKIP_BINDGEN=1` such a case passes as "skipped".
* `tests/reject/**/*.charmi` -- must fail to compile with exactly the listed
  errors (set equality on (file, code, line); the file is the test itself
  unless `in FILE` is given, see multi-file tests below):
  ```
  // expect-error: L001 at line 12
  ```
  Offending lines should also carry a trailing marker comment `// <- L001` so
  humans can see them; the harness cross-checks that every marker line is in
  the expected set (and vice versa) and flags mismatches as test bugs.
* Package tests (decisions D-088, D-108): a directory below `tests/run`
  or `tests/reject` containing `charmi.toml` is one test, a package; the
  harness runs the compiler in that directory without FILE (so it builds
  the package's entry module, `src/main.charmi` or `[package] main`),
  with the repository on `PYTHONPATH`.  Every `.charmi` file in that
  directory tree belongs to it, never a test of its own (a file elsewhere
  is a single-file test only if it has an `// expect-*` directive: a file
  without one is a helper module that tests import, e.g.
  `tests/run/shared/answer.charmi`, unless it declares `pub fn main(`,
  which is a TEST BUG; D-089).  Directives go in the entry module's file;
  an error in another file of the test is expected with
  ```
  // expect-error: L007 at line 5 in src/util.charmi
  ```
  (`FILE` relative to the test directory), and the offending line in that
  file carries the `// <- L007` marker.  Matching is on (file, code, line)
  with the diagnostic's file taken relative to the test directory.  A
  `std` subdirectory of the test directory is passed as `--stdlib std`.
  Examples: `tests/run/modules_basic/` (charmi.toml, src/main.charmi,
  src/util.charmi, src/geo.charmi, src/lib/shapes.charmi, src/clib.charmi),
  `tests/run/pkg_imports/` (every import form), `tests/run/pkg_entry_main/`
  (`main = "app.cli"`, two roots), `tests/run/pkg_search_path/` (`[source]
  path`, N013), `tests/run/pkg_overlap_roots/` (overlapping roots, D-109).
* Files that tests embed with `@embed_file` (phase 4d, D-168) sit next to
  them -- `tests/run/embed_data/`, `tests/reject/embed_data/`, a package
  test's `src/data/` -- inside the test's source root; only `.charmi`
  files are tests or modules.  Files a test must not commit (symbolic
  links, FIFOs, unreadable or huge files) are made by
  `tests/unit/test_embed.py` in temporary directories.
* `// expect-error: CODE at fn NAME in <std>/FILE` (phase 4e, D-178; also in
  single-file tests) expects an error in a file of the repository's
  standard library, e.g. `std.meta.assert(false)`'s C011 at the
  `@compile_error` of std/meta.charmi: `C011 at fn assert in
  <std>/meta.charmi`; std files carry no markers.  The anchor (D-1482) is
  the function whose body reports it, not its line, so an edit above it in
  std moves no test: the harness maps a reported std line to the chain of
  functions (and named types) around it, `Box.new` for `fn new` in the
  struct `fn Box` returns, `Str.lit` for `fn lit` in `const Str = struct`.
  NAME is that chain or a dotted suffix naming one function of the file
  (`at fn push` is a TEST BUG when `List.push` and `PriorityQueue.push`
  both exist).  `at line N in <std>/FILE` remains only for a line outside
  every function; a pinned line inside one is a TEST BUG whose message
  gives the anchored form.  Two errors with one code in one function are one
  expectation; tell them apart with `expect-message` lines.  After merging a
  branch that adds pinned std lines, `uv run python
  tests/anchor_std_expectations.py --base MERGE_BASE` rewrites them (with
  the std they were written against) and `--check` lists them.
* `// expect-warning: N013 at line 4 [in FILE]` (run and reject tests,
  D-106): the reported warnings must equal the expected set (run tests are
  built with `--error-format=short`); warning lines carry `// <- N013`
  markers like errors.
* `// expect-message: CODE at line N [in FILE]: TEXT` (run and reject tests,
  D-1601; `CODE at fn NAME in <std>/FILE: TEXT` for std, D-1482): the wording.  After the case passes, one more `charmc check` (or
  `build`, for a backend error) prints the human format, and TEXT must be a
  substring of the diagnostic with that code at that line (message, label,
  note or help).  Several per case; each needs a matching expect-error or
  expect-warning.  Later slices test their error texts this way
  (tests/reject/t022_non_exhaustive.charmi, w001_beside_errors.charmi).
* `tests/unit/test_*.py` -- `unittest` modules for individual stages.
  `tests/unit/test_trap_audit.py` is the trap audit (D-125): it compiles
  every `tests/run` program and example in-process and fails on any
  `llvm.trap` / `llvm.debugtrap` / `llvm.ubsantrap`, or an `unreachable`
  that is neither directly after a `noreturn` call nor in a block without
  predecessors, in codegen's IR and after the `-O0` and `-O2` pipelines.

`run_tests.py` uses `charmc check --error-format=short` for reject
tests -- `build` to a temporary executable for one expecting a code of
`BACKEND_CODES` (P007, reported after codegen; D-131) -- and `build` +
executing the binary for run tests, runs tests in
parallel, prints a summary, and exits non-zero on any failure. Options:
`-k SUBSTR` to filter, `-v` for details, `--unit` to also run unit tests,
`--variants "-O2;-Os;-g"` to build every run test once per set of extra
build flags, each of which must print the expected output (D-098).
`--also-variants "-O2;-Os;-g"` to build every run/test case with those
flag sets too, from the front end of its default build, reported as a
second list with its own count (what a separate `-k run/ -k test/
--variants` run reports).  With several flag sets a case is compiled once:
`charmc build|test FILE --variants "FLAGS;FLAGS..." -o DIR` runs the
front end (parse through the CIR checkers, `driver.compile_front`) once
and the back end per set (`driver.compile_variant`: codegen, stack check,
link, on copies of the result and the diagnostics), writing `DIR/K.stdout`,
`DIR/K.stderr`, `DIR/K.status` (last, by rename) and the executable
`DIR/K/<stem>`: exactly what a compile with only set K's flags prints and
exits with; `tests/unit/test_variants.py` checks over the corpus that the
back end leaves the CIR, HIR and call graph unchanged at every set (only
the layout memos of `types`, recomputed and compared, may be filled in)
and that each set's output equals its own compile's
(`--no-shared-front-end` compiles every set separately).  Each compile is a `charmc`
process (tests/compiler.py) in its own process group, with its own working
directory, `/dev/null` as input and its output in files, killed with its
process group at the compile timeout (with several flag sets: the timeout
times their number).  (charmi0's fork server, `tests/forkserver.py`, was
deleted with it.)
`./ci.sh` (the full tier, before every commit) runs everything (`uv run
python tests/run_tests.py --unit --also-variants "-O2;-Os;-g;-O2 -g;-Os
-g"`: the corpus, the run and test-block tests at those flag sets, and
tests/unit; then `charmc test std` and `charmc test std -O2
-g`, then `examples/check.py`, which builds each example at `-O0`, `-O2`,
`-Os`, `-g` and `-O2 -g` (one front end per example), and runs `charmc
test` on each example with `test` blocks at those levels, which must exit
0 and print its `// expect-test-output:` block; then `tests/run_lsp.py` and
the VS Code extension tests).  The stages are independent and run
concurrently, each into its own log; ci.sh prints the logs in that fixed
order.  Its unit tests run with `CHARMI_PERF=skip`, which skips the tests
marked `@performance` (`tests/procs.py`: they time the compiler, and
contention with the other stages made them fail spuriously); once every
parallel stage has finished, a last, serial stage, `performance` (`uv run
python tests/run_tests.py --perf`: only the performance-marked tests of
tests/unit, found by their `charmi_tier` attribute, one process per module
and one at a time), runs them alone.  ci.sh then prints a PASS/FAIL table
(one row per stage, the performance stage included) and exits with the
first failing stage's status.  `./ci.sh --quick` (the inner loop, about
a minute) runs the corpus at `-O0`, tests/unit with `CHARMI_QUICK=1` --
which skips the tests marked `@corpus_wide` or `@performance`
(`tests/procs.py`) -- and `charmc test std`, and says that it is the
quick tier.  `--unit` and `tests/run_lsp.py` run each unittest module as
its own process (`CHARMI_UNIT_JOBS`, `CHARMI_LSP_JOBS`, default min(8,
CPUs/2), longest first by the measured `UNIT_WEIGHTS` / `LSP_WEIGHTS`,
one TMPDIR each; the `SPLIT_MODULES` one process per class or test
method) and print unittest's summary for the whole run; the corpus-wide tests
(`TrapAuditTests`, `test_lower`'s corpus test, `test_variants`, the LSP
`PipelineCorpusTest`, whose two tests share one analysis per file) check
their programs in `CHARMI_TEST_PROCS` worker processes (`tests/procs.py`,
default 4) with their subtests and assertions unchanged; `examples/check.py` checks
`CHARMI_EXAMPLES_JOBS` examples at a time.  The full tier runs those
stages under a job server (`tests/jobserver.py`): `CHARMI_CI_JOBS` tokens in
a named pipe, one taken by every corpus case, test shard, corpus-wide item,
cross build, example and tests/minecraft's server build while it runs
(the shards and corpus-wide items -- the long chains -- first, the corpus,
cross and example builds when a token is free), so the stages share the
CPUs and the memory cap instead of each running its own full parallelism
at once.  Two corpus-wide unit checks run
inside the corpus stage's own `--variants` compiles instead of compiling
every program again (`tests/corpus_hooks.py`, installed in the compile
process by `tests/forkserver.py`): `--check-front-unchanged`
(`tests/front_digest.py`: the front end's CIR/HIR/call-graph digest before
and after every flag set's back end, `CodegenUnchangedTests`' check, which
`CHARMI_FRONT_DIGESTS=corpus` then skips) and `--trap-audit`
(`tests/trap_audit_hook.py`: the trap audit of the -O0 IR of the single-file
run programs, which `test_every_program` then leaves out under
`CHARMI_TRAP_AUDIT=corpus`; `tests/run_tests.py` drops either variable, so
that the unit test checks everything again, when a `-k` filter narrows the
corpus or the check cannot run there: `--no-shared-front-end`, `--compiler`).
A run program that builds at -O0 but leaves no audit record fails, and each
check wants more than 100 programs.  A long corpus-wide test can run as N shards
(`SLICED_SHARDS`; `CHARMI_CORPUS_SLICE=K/N` limits `each_result` to every
N-th item), the cross stage builds over one compile server from threads,
and zig's global cache is the caller's (`ZIG_GLOBAL_CACHE_DIR`), not
rebuilt per run.  `CHARMI_SHARD_TIMES=FILE` records the seconds of every
shard, corpus case, compile, cross build and example (where the weight
tables come from).
`CHARMI_CI_JOBS` (default: the CPU count) scales all of it down.  Timing
assertions in the unit and LSP tests measure CPU time (`time.process_time`,
`os.times` for children, `LspClient.server_cpu_time` for the server), never
wall-clock time, so the parallel run does not make them flaky.

Phase 5a (D-217):

* `tests/test/**/*.charmi` (and package directories under `tests/test`,
  directives in `src/main.charmi`) -- `test` blocks: run with `charmc
  test FILE --error-format=short` (a package: `charmc test` in its
  directory, with `--stdlib std` when it has one) and matched on `//
  expect-output:` (exactly the report on stdout) and `// expect-exit:`
  (default 0); `// expect-error:` / `// expect-warning:` lines with `// <-`
  markers are matched against the diagnostics (a compile error means exit
  1 and an empty report).  `--variants` builds them at each set of flags.
  Examples: `tests/test/mixed.charmi` (every failure description),
  `tests/test/pkg_tests/` (a package with a `tests/` root and N013),
  `tests/test/early_exit.charmi` (`exit` and a signal).
* The std test policy: every module under `std/` has `test` blocks
  covering its `pub` functions, error paths included
  (`tests/unit/test_std_tests.py`); `./ci.sh` runs `charmc test std`.
* `tests/unit/test_trap_audit.py` also audits the test executables of the
  `tests/test` corpus and of `charmc test std`.

Phase 7b (D-430..D-438): `tests/unit/test_audit.py` -- the goldens of
`tests/audit/<case>/` (`cmd` = the command-line arguments, optional `exit`,
`audit.json` and `audit.txt`, the case's absolute path removed;
`CHARMI_AUDIT_REGEN=1 uv run python -m unittest tests.unit.test_audit`
rewrites them), the site / macro / generic / target / test / embed / cache /
dependency (path and offline git, `tests/gitrepo.py`) interactions, the
`[audit]` D004 cases, D010 / D011 (run_tests.py drives build / check / test
and has no audit cases), two hash seeds, a corpus-wide test (every
`tests/run` program audits without I001 and its checked sites contain the HIR
sites, equal to them without comptime-only and pre-check sites), and the
performance tests (`audit std` within 1.2 x the front end of `charmc test
std`; 100 and 1,000 sites, memory-capped); `tests/unit/test_std.py` checks
std's SAFETY comments with `audit std`; `examples/packages/audit_demo` has
`audit.expected.txt` (examples/check.py); tests/lsp/test_features.py
`UnsafeAuditFeatureTest` covers the lens and the hover.

Phase 7a (D-424..D-428): `tests/unit/test_deps.py` holds the D004 / D008 / D009
cases (manifest, lock, resolution, views, collisions, interactions, scaling)
and the git tests, which build bare repositories offline with
`tests/gitrepo.py` (`make_bare_repo`, `Repo`, `rmtree_force`: `file://` URLs,
the clean git environment, a private cache; skipped without `git`; 7b reuses
it); package tests below `tests/run` / `tests/reject` / `tests/test` may hold
path dependencies in a subdirectory with their own `charmi.toml`
(`tests/run/dep_path`, `dep_linear`, `tests/test/dep_tests`, the `n007` /
`n008` / `n009` / `l001` `dep_*` reject packages); tests/lsp/test_packages.py's
`DependencyPackageTest` covers the language server.

### charmc's dumps and goldens (phase 8b, D-482..D-490; M4, D-1475/D-1476)

charmc (charmc/, the compiler in Charmi; conventions in charmc/CONVENTIONS.md) was compared with charmi0 case by case
by a differential harness (`tests/charmc/harness.py`, the reference runs, the parity and divergence ratchets,
`port_map.txt`, `check_port.py`, `PORTED.md`, the reached-stages log, the fork server); all of it was deleted with
the Python compiler.  What replaced it is `tests/charmc/golden.py`: the dumps below of about 40 chosen
corpus cases as readable text, tests/charmc/goldens/dumps/MODE/CASE.txt, so a change in what charmc emits shows as a
diff in review (it began as one digest per case over the corpus and std; w23 cut that to the curated set: 2,023
cases x 4 digests nobody read, regenerated by every train).  Updated by `golden.py --update` in the lane that changes
the output.  `tests/charmc/wasm_build.py` builds HEAD's charmc from the wasm seed; `tests/compiler.py` names it.

* **Dumps** (`charmc check`; stdout, then the diagnostics as usual; several
  FILEs each after a `== PATH` line in argv's spelling, one FILE or package
  mode none). `--emit-tokens` lexes only (stage `lex`): one line per token,
  `line:col kind text [value=..] [suffix=..] [byte] [raw] [escaped]
  [invalid] [deferred=CODE].. [nl] [doc=..]`; a raw group is `line:col group
  N tokens [unterminated] [nl]`, its tokens indented two spaces, then its
  closing brace's line with ` end-group`. `--emit-ast` parses only and prints
  `parser.dump(module, spans=True)`: lists `(head@line:col child ...)` in
  `node_tree`'s order, optional children `_`, flags as words (`pub`,
  `line-start`, `value-next-line`, `nl`, `names-env`, `doc="..."`), broken
  over lines past 100 columns. Scalars: text and doc comments as JSON strings
  (`lexer.dump_str`, `json.dumps(ensure_ascii=False)`), byte strings the same
  when UTF-8 else `b"..\xHH.."` (`dump_bytes`), integers in decimal, floats as
  `float.__repr__`; never Python's `repr` or `id()`. `to_tree`,
  `format_flat` and `format_pretty` are iterative (a work list; `FlatTree`
  holds the tree as arrays), so any nesting the parser accepts dumps.
  Every ast.py field is dumped or listed with a reason in
  tests/charmc/ast_exclude.txt (tests/unit/test_dumps.py checks it).
  `--dump-modules` runs through resolve: per module in load order `module
  NAME path=P roots=[KIND:DIR[@PREFIX], ...] imports=[IMPORT->TARGET, ...]`
  (`|`-joined targets for a package `.*`, `?` for a failed one) and ` extra`
  / ` implicit` for the test runner's extra files and std.testing; `test
  --dump-modules` shows the test executable's graph. Paths are `$STD/...`
  below the standard library and `$ROOT/...` below the working directory
  (`resolve.dump_path`). `--dump-hir` (phase 8g, D-680) runs through sema
  and prints `hir.format_program`: one pretty-printed list per top-level
  entry in `HProgram` order (functions, externs, structs, main, link_libs,
  enums, prechecks, vtables, tests, ...); a node is `(Kind@line:col TYPE
  required-fields... (field value)...)` -- the class name without `H`, the
  type for an expression or pattern, defaulted fields only when not at their
  default; locals `name#id` (a function's `locals` in full), `fn:NAME` /
  `extern:NAME` / `vtable:NAME`, `Kind@line:col` for a reference to a node
  printed elsewhere (`break` targets, unsafe blocks), `#Class` for comptime
  objects. Goldens: tests/charmc/goldens/ and goldens/dumps/MODE/CASE.txt (tests/charmc/golden.py).



## C sources and system libraries (phase 12h unit 1, D-2058..D-2065)

`project.read_c_key` reads `[build] c_sources | c_include | c_flags` into `Manifest` (`system_libs` was removed for static linking: `project.removed_system_libs` reports D004) (`c_flag_ok` is the
checked flag list).  `csources.manifest_words` appends marker words (first byte 1) to a package's link arguments
(`driver.package_link_args_of`), only when the package has `c_sources`; the `build` entry stores and
replays them like any link argument.  `driver.stage_link` sees `csources.has_native`, makes a temp directory and calls
`csources.resolve`, which per package runs `pkg-config` (its `-I`/`-D` into the C flags, the rest into the link
words), expands the globs (`inside` refuses `..` and absolute paths), and per file `compile_one`: the key (`obj`
namespace, word `csrc`: path, sha256, flags, target, `-O`/`-g`, `buildstore.tool_words`), `from_cache` (re-hashes
the headers of the entry's `-MMD` list), else the compile (`driver.run_tool`) and `to_cache`.  `link_with` is the
old rest of `stage_link`, given the resolved words; `remove_made` deletes the temp files.


## Generators (phase 12h unit 2, D-2266..D-2269)

`project.read_generators` reads `[[build.generate]]` into `Manifest.generators` (`Generator`, its globs in
`generator_inputs`).  `generate.run_all` is called by `driver.stage_project` after the features resolve: per
generator `run_one` expands the input globs (`csources.expand`, shared with C sources), makes the key (`gen`
namespace: name, module, quota, input hashes), asks `from_cache` (entry = outputs + the files the run read, each
hashed), else `run_child`: it writes `target/gen/NAME/_run.charmi` (`runner_text`: the inputs as `@embed_file`s,
`generate` called in a `comptime` block), runs `env -i ... charmc check --no-cache --emit-deps` on it with
`CHARMI_GEN_OUT` / `_NAME` / `_INPUTS` / `_STEPS` set, reads the outputs the child wrote and the deps list, and
`restore` writes the outputs under `target/gen/NAME/`; `project.add_generated_root` makes that directory a source
root (kind package).  Inside the child `cli` calls `generate.child_setup` (`Diagnostics.gen_inputs`, `gen_quota`)
before the compile and `generate.child_flush` after it; `ct.eval.allocator.ev_gen_write` (the intrinsic
`build.gen_write` of std/build/gen.charmi) appends to `Diagnostics.gen_outputs`; `sema.embed_check.gen_may_read`
refuses any other file; `sema.fnbody.run_comptime` applies `gen_quota`.  In the child (`CHARMI_GEN_NAME` set)
`run_all` only adds the roots of the generators before it.
