## Sema (resolve + sema)

* **Source roots and the search path** (`project.py`, phase 2.1, D-100,
  D-101).  `find_manifest` walks up from a directory to the nearest
  `charmi.toml`; `read_manifest` reads it with `tomllib` into a `Manifest`
  (`name`, `version`, `main`, `roots`, `path_entries`; K0001 for bad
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
  (for N0202 / N0201 helps); `entry_module_file` the file of `[package]
  main` (or a message naming the files that do not exist),
  `entry_module_help` / `entry_module_span` its N0201's help and location
  in `charmi.toml`; `is_file_name` checks `[package] name` (K0001, D-109).
* **Packages and dependencies** (phase 7a, D-424..D-428; `deps.py`).
  `read_manifest` also reads `[dependencies]` / `[dev-dependencies]`
  into `DepSpec`s (`Manifest.dependencies`, `dev_dependencies`; K0001 for
  unknown keys, wrong types, `path`+`git`, a bad ref, URL or key).
  `deps.Resolver` (breadth first from the root; modes "build": the lock
  and the cache, no network; "fetch": also git) produces a `Graph` of
  `project.PackageInfo` (name, dir, manifest, `deps`, `dev_deps`,
  `dev_only`, `spec`, `chain`, `source`, `url`, `commit`, `hash`,
  `subdir`, `checkout`, `roots`) and reports K0101 (resolution) / K0201
  (lock, cache, git).  `project.search_path_with_deps` is
  `make_search_path` plus the graph: `Graph.install` adds a `SourceRoot`
  of kind `"dep"` (prefix `[name]`, `package`) per source root of each
  package after the `-I` roots and before `std`, and
  `deps.check_roots` reports the K0101 name collisions and root
  overlaps.  `SearchPath.view_for(package, tests)` is the list of
  `(root, import prefix)` a module's imports search: its own package's
  roots unprefixed, the direct dependencies' under both their local manifest
  keys (`DepMount.prefix`) and derived reverse-DNS repository `id`
  (`mvs.reverse_dns_id`: `github.com/foo/http` -> `com.github.foo.http`,
  sharing the package's global `ModId` and cache unit; `resolve.warn_id_prefix_shadow`
  emits `warning[N0205]` when a local module shadows a reverse-DNS prefix) (the
  root's dev-dependencies from the `tests/` root only), then `std`;
  `module_entries(segs, view)` / `module_files` / `package_dirs` /
  `odd_module_paths` / `describe` take the view (None: global paths,
  which `by_module_path` and `locate` use), `hidden_package` names the
  package of an N0201's "add `x` to `[dependencies]`" help.
  `ModuleScope` has `package` (`PackageInfo`), `local_segs`,
  `local_package_path` (what `check_package_decl` compares), `view()`
  and `in_dependency()`; `segs`, `module_path`, `display_name` and
  `link_prefix` stay global (`http.client`).  A dependency file's
  `SourceFile.value_path` is `name/rel.charmi`.  **The lock** is
  `charmi.lock` (`LOCK_VERSION = 2`; `serialize_lock` / `parse_lock` read v1 and v2 with optional `aliases`, reserved `id` and `key_fingerprint` fields, and `fetch_here` notes v1-to-v2 upgrades on stderr; `verify_locked_graph` checks `--locked` on `build`/`check`/`test`/`run`/`tree`):
  `fetch_graph` (`charmi fetch` / `update`, `deps.main`) writes it,
  `load_for_build` only reads it.  `vsel` (`mvs.canonical_repo_url`) unifies multiple dependency keys and URL spellings naming one repository under one resolved version (diagnosing conflicting majors with `K0102`) and follows transitive semver requirements behind pinned (`rev`/`tag`/`branch`) git dependencies.  `make_package` emits `warning[K0005]` when `[package] id` disagrees with the repository URL's reverse-DNS id (forks/mirrors keep working), and `audit.allowed_group` matches `[audit] allow_unsafe` against short name, derived `id`, or `[package] id`.  **Vendoring** (`pkgcmd.vendor`): copies resolved git dependencies into `DIR` (default `vendor/` beside the workspace lock directory, skipping `.charmi-pkg`) and writes `charmi-vendor.txt`; `git_locked` and `git_fetch` call `vendor_resolve` to verify that `charmi-vendor.txt` matches the locked URL/commit/hash and hash-check `vendor/<name>` (`content_matches`, `K0201`).  `update_mirror` applies `CHARMI_GIT_PROTOCOL` (`ssh`/`git`/`http`) to `https://` remote fetch URLs while keeping canonical mirror keys and lock sources; `resolve_request` emits `warning[K0106]` for `branch` dependencies on non-root edges; `project.read_fetch_limit` and `deps.fetch_max` share the MiB `[workspace] fetch-limit` cap.  **The cache** (`--package-cache`,
  default `$XDG_CACHE_HOME/charmi/pkg`): `git/db/<sha256(url)[:16]>.git`
  bare mirrors under `flock`, `git/src/<name>-<commit[:12]>/` read-only
  trees with a `.charmi-pkg` marker (`url`, `commit`, `hash`) made from
  `git ls-tree` / `cat-file` in a temporary directory and `os.replace`d;
  git runs with a clean environment (`git_env`); a `rev` is looked up
  among objects only (`commit_with_prefix`), tree entries are checked by
  `unsafe_tree_path` (a top-level `.charmi-pkg` is reserved), cache
  `OSError`s are `CacheError`, refused trees `TreeRefused` (both K0201).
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
  `check_package_decl` (N0202) and `plan_import` per `import` (an
  `ImportPlan`: "module", "item", "star-module", "star-package", or ""
  after N0201 / I0002), loading the modules it names (`find_module` ->
  `load_module`, keyed by module path and real path; a loaded file's
  module path is always its `locate` path, whichever import reached it;
  N0205 via `warn_shadowed`, which says so when the shadowed file is the
  entry; K0301 for an unreadable file; `overlay` texts replace files).
  `ModuleGraph.add` registers a module under its module path only if no
  earlier root has another file for it (`first_on_search_path`: an entry
  file in a later root is not what `import` names).  Once every module is
  loaded, `assign_display_names` chooses the display names (they qualify
  symbol names), `define_module_names` defines each module's declarations
  (one symbol per top-level `const` / `fn` / extern fn, N0002), and the
  names are bound:
  `bind_module_import` (an `ImportSymbol` in `symbols`, N0203 / N0002),
  `bind_item_import` (an `ItemImportSymbol` in `item_imports`, N0001 /
  N0101 / N0203; each offending import is reported once,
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
  graph in phases (all constants, then T0502/T0504, then all signatures, then
  all bodies).  `Checker.scope` is the *current module*; `eval_const`,
  `declare_fn`, `declare_extern` and `check_fn_body` switch to the symbol's
  module (`enter`/`leave`).  Every unqualified module-level name goes
  through `Checker.lookup_name(name, span)` (phase 2.1, D-105:
  `resolve.lookup_unqualified`; N0204 once per use of an ambiguous
  on-demand name, which is then an `ErrorSymbol` that every site treats
  as already reported, like a failed single-item import; as the base of a
  path, `import_of` treats it as an unresolved import, so `util.T` is
  silently ERR; a bare pattern whose ambiguous candidates include a
  constant is N0204, `BodyChecker.pattern_name_is_error`, D-109).
  `import_of(e)` recognizes a module path (`util`, `m.sub` through a `pub
  import`, a module supplied by `import pkg.*`), `module_member` looks an
  item up in
  it (N0001, N0101), and every name position handles `util.x`: values and
  calls (`symbol_value`, `check_module_call`), types (`type_path`,
  `eval_type`, `symbol_type`; a module as a type or value is N0007),
  constant patterns (`check_module_const_pat`).  Visibility (D-086,
  D-104): `visible(sym)` (`resolve.visible_from`: `pub`, or
  `pub(package)` in the same package directory -- `resolve.same_package`;
  every standard-library module is one package, `resolve.is_std_module`,
  D-368), `check_assoc_visible`
  (associated items, methods),
  `field_visible` (N0102 for field reads, patterns, struct literals with
  a private field, or a literal of a field-less struct of another
  module; a `pub(package)` field is visible in its package); fields of a
  linear struct of another module are read-only
  (`BodyChecker.place_mutability`: T0601/T0602; a binding inside its struct
  pattern matched through `&mut` is T0602, `BodyChecker.pat_readonly`).  A
  struct or enum is `exported` (`types.StructType/EnumType.exported`, set
  by `create_struct` / `create_enum` / `mark_exported`) when a `pub` const
  of its module names it, and `package_exported` (`mark_package_exported`)
  when a `pub` or `pub(package)` one does; a `.Variant` shorthand of an
  enum of another module that the current module cannot name is N0101
  (`check_variant_visible`).  Externs of
  different modules naming one C function must have identical signatures,
  raw pointers of any pointee agreeing (`check_extern_names`,
  `types.same_c_abi_type`: F0105; an extern `main` is N0002; D-089, D-375).  L0103 (D-087,
  D-104): `BodyChecker.owns(t)` is "the current module defines `t`, or `t`
  is `pub destructure`, or `t` is `pub(package) destructure` and the
  current module is in its package" (`types.StructType/EnumType.module`
  is the defining `ModuleScope`).  Only the entry module's `main` is
  checked as `main`, and only if `graph.entry_main` (D-107); a
  single-item import binding `main` in the entry module is T0501 (D-109).
  An executable built from an entry module without `main` is T0501 too,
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
  reachability (T0202, T0203, refutable `let`) come from `patterns.py`, a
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
  only evaluates the head (D-063).  Sema reports L0201 (linear values in a
  defer body; places behind a reference are not mentions, a folded
  `ts.len` is reported when it is folded, D-082), T0803 (control flow out
  of one) and T0804 (a `break` / `continue` inside a defer body leaving a
  block with a pending nested defer: `BodyChecker.block_defers` holds the
  latest `defer` per open block, `LoopCtx.block_base` the blocks a jump
  leaves, D-082).  `hir.expr_children` / `hir.stmt_children` enumerate
  sub-expressions for HIR walks (lowering's `_may_exit`, sema's L0201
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
  enclosing local (T0104).  A capture denotes `(*self).x` / `*(*self).x`,
  or for a linear closure a local the body's prologue
  (`let Closure { .. } = self`) binds; capture places are read-only
  (`place_mutability`: T0601 / T0602).  `closure_to_fn` is the spec 3.3
  coercion (L0105 for a linear capture); `check_map` desugars `map` /
  `map_err` into an `HMatch` (`call_hir` builds the call;
  `map_receiver_error` checks its receiver adjustment up front in terms
  of the argument; a `never`-typed function still evaluates the receiver
  first).  `ClosureInfo.has_error` marks a closure whose capture or
  signature failed to check (no cascading T0001).  A call or `fn` coercion
  of a closure without captures evaluates the closure expression (an
  `HExprStmt` reading the place) before the `HCall` / `HFnRef`, unless it
  is the literal itself (D-096).  `(s.f)(x)` -- a parenthesized field
  callee -- reads the field (`check_field`) and calls the value.
  Value-entry checks in name lookups use `is_value_entry` (locals,
  captures, uncaptured locals).
* Phase 2f (D-097): struct fields and user enum payloads may hold
  references (view types, `types.is_view` / `contains_view`); T0503 is only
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
  L0002, are there), like `?` (D-071).  Neither operand sees the `??`'s own
  expected type, so an annotation never changes what it computes.  The left
  operand must be a `?T` (also `?*T`; T0901 otherwise,
  `report_coalesce_operand`; an untyped `None` / `null` / `.V` there is T0002,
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
  coerces to `T` is coerced; otherwise T0001 (`report_coalesce_alt`, with a
  precedence help for a comparison / `and` / `or` on the right) and the `??`
  is an error expression, so its uses report nothing more.  A
  non-copyable left place is moved out (`check_move_out`, L0106 / L0103).  A
  failed or diverging left operand still checks the right-hand side
  (`check_unreached_alt`: no T0002 for an untyped `None` there).
* Phase 2.3 (D-133): `lhs |> rhs` (`BodyChecker.check_pipeline`) checks
  `lhs` with no expected type and binds it like a call argument
  (`pipe_operand`: a `&mut` place reborrowed as `HAddrOf(HDeref(place),
  mut=True)`, T0602 when not unique; anything else `use_value` +
  `materialize`) to a fresh `HLocal` named `_` with `topic` set, then
  checks `rhs` with the pipeline's expected type while a `TopicCtx` for it
  is on `BodyChecker.topics`; the result is `HBlock { let _ = lhs; rhs }`
  whose `end_span` is the `|>` token, the tail handled like a block's.  A
  literal `lhs` (`is_literal_topic`: an `HIntLit` / `HFloatLit` /
  `HBoolLit`, also a folded constant) makes no local: every `_` read is
  `copy_literal` of it and the result is `rhs` itself (so pipelines fold
  in constants; any other left operand there is I0002), recorded in
  `Checker.literal_topics` (`HProgram.literal_topics`, for tools).  A
  borrow `&_` / `&mut _` of a literal topic (`check_borrow`) makes the
  hidden local after all (`literal_topic_place`: typed by the expected
  pointee, its `HLet` first in the block), and a place-shaped `rhs` or a
  made local turns the result into the block (never a place, D-134).
  Array lengths and `Range` bounds in a type written in a right-hand side
  see its topics: `eval_type` / `type_path` lend `topics` /
  `closure_topic` to the checker (`lend_type_topics`), whose constant
  checkers for a body's types take them (`see_type_topics`; a literal
  folds, another topic is I0002, D-134).  `_` in an
  expression is never looked up: `check_name` (and `check_call` for a
  callee `_`) go to `topic_ref` -- the innermost `TopicCtx` (an
  `HLocalRef`, a literal copy, or an error expression after a failed /
  diverging `lhs`, which makes the pipeline `never`), else T0107 when
  `closure_topic` is set (a closure written in a right-hand side:
  `check_closure` passes `enclosing_topic()` to the body's checker), else
  T0106; `check_capture` sends a capture `_` to `report_topic_capture`.
  Each `_` counts in `TopicCtx.uses`; a right-hand side with none is T0105
  (`report_unused_topic`) unless checking it reported another error.
  `_ = e` stays the discard (`check_assign`), `_ op= e` in a right-hand side
  is T0601 about the topic; `place_mutability` / `mutability_help` explain
  that the topic is immutable.  Parameters named `_` (functions, closures)
  and `var _` are not defined in the scope and never clash (N0002); an item
  named `_` is N0008 and `Checker.lookup_name("_")` is None (D-134).  The
  L0201 walk skips the `HLocalRef`s of topics made in the `defer` body
  (`topic_depth` at least the body's depth: their left operand is
  reported), not those of a pipeline around the `defer` (D-134).
* A `while` condition is checked with `while_cond_base` = the number of
  enclosing loops, so a `break` / `continue` in it that is not inside a
  loop of its own is T0805 (D-112); the `while`'s `LoopCtx` is pushed only
  for the body.
* Call arguments go through `arg_to` (D-006, D-096): a place holding a
  `&mut T` passed for a `&mut T` parameter is left as the place (lowering
  reborrows it), with T0602 when it is reached through a shared reference
  (`unique_reason`); `expr_to` (every coercion site) skips the move-out
  check for a `&mut` place that `coerce` reborrows shared
  (`shared_reborrow`: `&mut T` to `&T`, `&mut [N]T` to `[]T`, D-027).
* Desugaring locals (`$map_value`, `$map_fn`, `$ok`, ...) have names
  starting with `$` (`hir.is_internal_local`); no message may show them.
* Output is `hir.HProgram` (see `hir.py`, which documents the invariants;
  `literal_topics` lists the constant pipeline topics for the language
  server, D-134).
  Sema is responsible for: types of every expression, literal ranges (T0401),
  type sizes (T0504, D-066), mutability (T0601/T0602, including `&mut`s held
  behind a `&`, D-014), method resolution and receiver adjustment, auto-deref
  for field access, unsafe checking (F0001), constant folding and the
  arithmetic obligations no range can discharge (P0102 for a constant zero
  divisor, P0103 for constant `MIN / -1`, P0104 for a constant shift amount
  outside `[0, bits)`; decisions D-114 -- the range analysis on CIR
  handles every other P0101-P0104), constant-index proofs (P0001, D-057),
  L0103 and L0106.  Phase 3a: an arithmetic `HBinary` keeps its `op_span`,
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
  value may leave the target's bounds: P0002 on CIR); `BodyChecker.decay`
  turns a `Range` value into its integer (`HCoerce` to the base type) in
  `operand_value` -- every operator, method argument, index, `as`, `for`
  bound -- and for method receivers, variadic arguments, compound
  assignments and un-annotated `var`s; `as` from a `Range` is lossless when
  the target holds all its values (`range_source`), never to one (T0402);
  integer patterns accept `Range` types (`int_pattern`).  `check_index`
  makes `HIndex` for any `usize` index into an array or slice (P0001 only for
  a constant past an array's end, `HIndex.reported`); `check_slice` makes
  `HMakeSlice` for constant array bounds and `hir.HSubslice` otherwise.
  Runtime-indexed places: `runtime_index_on_path` (no move out: I0002; no
  linear overwrite: L0003; a constant index past the end is
  `reported_index_on_path` instead: no second error, `Checker.lowerable`
  cleared), `slice_elem_on_path` (L0106, T0601, T0602 through
  `place_mutability` / `unique_reason`), `simple_place` accepts a local
  index for `op=`.  `check_for_range` gives constant-bound counters the
  type `Range(T, lo, hi)` (`HFor.var_ty`).
* Phase 3c (D-124): inferred error sets.  `declare_fn_in_module` gives a
  `!T` return type `Result(T, f.Error)` (`inferred_result_type`); the set
  is `Checker.get_error_set(sym)` -- an `EnumType` with `error_set` =
  `types.ErrorSetInfo` (owner `FnSymbol`, `sources`, `resolved`,
  `has_error`), made on first use, kept on `FnSymbol.error_set` and in
  `Checker.error_sets` / `enums`.  `eval_type` makes `!T` elsewhere I0002;
  `f.Error` is `eval_error_set_type` (`path_fn_symbol` finds `parse`,
  `util.parse`, `Parser.next`; N0004 for a fn without `!T`; I0002 outside
  signatures and bodies, `error_set_nameable`: also in every constant
  evaluated before `Checker.sigs_declared`, and in extern declarations,
  `in_extern_sig`), `type_path` returns it too (after the same check).  The body adds to its
  own set (`BodyChecker.own_error_set`): `check_try` widens the operand's
  error, `coerce` widens an error enum or set into the own set
  (`widens_into`) and an `E!T` into `S!T` (`widens_result_into`) --
  `widen_error` records the source (`ErrorSetInfo.add_source`), checks N0101
  for an enum whose variants are not visible here and L0103 for a linear
  foreign enum, and builds `hir.HErrWiden`; `error.Name`
  (`is_error_name`: no local or item `error` in scope; `check_error_name`)
  and `.Name` against the own set (`check_dot_variant`) build
  `hir.HErrorName`; patterns `error.Name` are `check_error_name_pat`.
  Bodies are checked in `fn_order`, but every use of a set first resolves
  it (`Checker.ensure_error_sets`: the callee signature in
  `BodyChecker.ensure_signature_sets` from `finish_fn_call` / `fn_value`,
  parameters and -- without T0903 -- the result type at a body's start,
  types from `BodyChecker.eval_type` / `type_path`, `sets_checkable`
  before exhaustiveness and irrefutability, `set_unknown` before a variant
  pattern, `error.Name` or `.Name` looks a variant up):
  `try_resolve` checks the bodies of the set and its unresolved sources
  first (`Checker.check_fn_body(sym, need, need_at)`, guarded by
  `FnSymbol.body_state`; it asserts the signature exists, and keeps the
  stack of bodies being checked and why in `checking_fns` /
  `checking_needs` / `checking_needed_at`), then
  flattens each (`flatten_error_set`, `add_set_variant`: T0902) -- the
  fixpoint of a cycle -- unless a body of the group is being checked: then
  only `BodyChecker.pending_call` (the call operand of a `?`, a call
  checked against the own `!T` result type) may use it, anything else is
  T0903 (`report_t0903`, from the chain `try_resolve` leaves in
  `block_chain` / `block_via`); after a T0903 the call's arguments are
  checked against no type, and a `loop` / `match` whose value had an error
  has an error type (no cascade).  `resolve_all_error_sets` resolves what is left after every body
  and checks the signatures' sizes (T0504).  Sets of functions whose body
  had errors (`has_error`) report no N0004 / T0202 / T0203 / T0201 (no
  cascade); `as` of a set is T0402.  Messages print a set with its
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
  `HFunction.max_depth` / `recursive_span` (0 after a T0707).
  `declare_extern_in_module` reads `@stack_hint(N)` (`stack_hint_attr`) into
  `HExtern.stack_hint` (-1 when absent; 0 is a hint).  An attribute argument
  whose folding reported an error (`attr_int`: the error count grew) reports
  nothing more; a `max_depth` that failed so counts as 1, so the call graph
  sees a breaker (no cascading P0201).  `HFunction.name_span` is the declared
  name.
* Phase 4a (comptime, D-135..D-143; `charmi0/comptime.py`, spec 8.1 step 4,
  8.4).  **The interpreter** (`comptime.Evaluator`) walks sema's typed HIR
  with an explicit frame stack (`Frame`: bound locals, a stack of live
  objects and pending `defer`s); control flow and failures are
  `Evaluator.flow` values (`FLOW_*`), dispatch is `expr_table` /
  `binop_table` / `meta_table` (the module-level `EXPR_TABLE` /
  `BINOP_TABLE` / `META_TABLE` of unbound methods, called `f(self, ..)`,
  built once rather than per evaluation, D-253); every `hir` class is evaluated (`EVALUATED_STMTS`,
  `EVALUATED_PATTERNS`) or is C0003.  **Values**: Python ints (every
  integer width, `Range`, `comptime_int`), floats, bools, `VOID`, `VAgg`,
  `VEnum`, `VFn`, and handles `VRef` / `VSlice` / `VPtr` into
  `MemObject`s -- frame (dead at its block's or call's end), static
  (read-only: a string literal's bytes, or frozen data) and heap.
  `comptime.Memory` counts live cells (bound `MAX_CELLS`) and is the
  comptime allocator (`alloc` / `free`) under `@comptime_alloc` /
  `@comptime_free` / `@comptime_slice` (`hir.HComptimeBuiltin`, only in
  comptime code, D-138).  Every obligation the CIR checkers prove at run
  time is checked on the values (C0004), an extern call or a linear value
  is C0001, the quota (`DEFAULT_QUOTA` back edges and calls, and copying or
  creating aggregates at `WORK_CELLS` work per unit, `charge` / `work_of`;
  raised by `@set_eval_quota`), the call depth, the nesting depth
  (`MAX_EVAL_DEPTH`) and the memory bound (frames, the heap and held
  temporaries, `hold`) are C0002; a `@recursive(max_depth = N)` function's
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
  interpreter's host interface (bodies checked on demand, T0002 for one
  being checked; phase 4b adds `memoized` / `memo_entry` / `memo_start` /
  `memo_finish` / `make_nominal`, and D-153 `option_of` / `result_of` for
  `HTypeOp` and `dyn_instance` for `HDynCall`).  A constant's value is a `resolve.ConstValue` (kind
  "value" for aggregates, references, slices, `fn` values;
  `Checker.const_value_hir` makes an aggregate's uses the place
  `HDeref(HStatic(&T))` over one static object per constant).  A comptime
  block's value becomes run-time HIR through `Checker.value_hir`
  (`comptime.to_hir`; I0002 for a reference to static data holding a `fn`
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
  `const_to_expr` report C0003 for a type that holds a comptime-only type
  other than a bare `comptime_int` / `comptime_float` (whose values become
  literals; a `comptime` block's bare literal value is returned unwrapped
  so it coerces like any constant).  A run-time `@set_eval_quota(n)` stays
  an `HComptimeBuiltin` with `n` as an `HIntLit` (it raises the quota when
  comptime code calls the function).  Instance comptime parameters are
  `ConstValue`s with `is_param` (a pattern name shadows them).
  `Checker.sig_param_spans` (beside `sig_params`, None outside a signature
  and while a constant is evaluated) gives C0003 for an earlier run-time
  parameter in a signature's type.
* Phase 4b (generics; D-145..D-152).  **Types as values**: a type in
  comptime code is `hir.HTypeValue` (`BodyChecker.type_value`,
  `check_type_expr`, the `&T` / tuple / `Range` cases of `check_unary`,
  `check_tuple`, `check_call`), a `struct` / `enum` expression
  `hir.HTypeExpr` (`type_expr_value`: the scope and the visible locals);
  in run-time code C0003.  `comptime.VType` holds a type in the interpreter;
  `ConstValue` kind "type" in constants and comptime parameters (`const X:
  type = u8`, `type_annotation_ok`); `==` / `!=` on types in `compare_op`.
  A struct with a `type` field is `comptime_only` (`holds_only_types`).
  **Type parameters**: `comptime T: type` is an ordinary comptime parameter
  (`check_template_call`: `type_arg` for a `type` parameter, T0001 "expected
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
  construction (`MemoEntry.partial`), and checks T0502 / T0504 once no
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
  (T0304).  **Instances**: `instantiate` (one chain `instantiating` of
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
  (`type_arg_site`).  **Bounds**: `bounded_type` / `type_too_large` (C0002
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
  N0004 / T0002 unless quiet; `hides_reflection` (a variant or associated item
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
  `BodyChecker.static_hir` turns such a value into HIR (C0003 for a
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
  name the walk cannot find is no N0001 (`after_macro`; D-209).  The codes
  follow the taken branch's: N0006 for `!a`, T0201 for a bare enum-pattern
  name, N0005 for a comptime local type named in its own initializer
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
  `BodyChecker.unrolled` counts against `reflect.MAX_UNROLLED` (I0102).
  **Builtins** (`check_builtin_call`, `KNOWN_BUILTINS`, `LATER_BUILTINS`):
  `check_this` / `Checker.this_type` (`@This()`: the owner, like `Self`),
  `check_compile_error` (C0005, then `ct_stopped`: `check_expr` and
  `check_block` check nothing more of this body; in the pre-check, on a
  known path, `unavailable_linear` -> `HFunction.unavailable_linear`, which
  `precheck_body` turns into "report nothing, check nothing on CIR"),
  `comptime_bytes` (a comptime-known `[]u8`).  For tools:
  `HProgram.reflect_uses`, `this_uses`, `compile_errors`.
* Phase 4c review (D-161).  `Checker.reflect` answers `linear` / `view` of
  a type being defined only when final (`reflect.defining_part`, else
  T0002), and reports T0504 (`report_too_large`) for a type larger than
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
  `comptime for` iterable (C0003).  `HUnrolled.bindings` carries the loop
  pattern's names and types for tools.
* Phase 4d (`@embed_file`, D-162..D-166, D-169; `charmi0/embed.py`).
  `BodyChecker.check_embed_file` (dispatched by `check_builtin_call`; T0101
  for another number of arguments or a keyword argument, C0201 for a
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
  read; C0201 / I0102 come back as `embed.EmbedRead`s, worded per call by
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
  parses; C0002 when over the quota); `display` makes only a prefix of the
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
  `code_callee` / `report_splice_later` give I0002 for code used at run time.
  **`quote`** (`BodyChecker.check_quote`): only in comptime code (C0003
  elsewhere); `quote_parts` builds `hir.HQuote`'s template -- `HQuoteTok`
  (a `macros.MTok` made once, with `hygiene_ctx()`), `HQuoteGroup`,
  `HQuoteSplice` (`splice_kind`: "tokens", "token", "group", "tree", "ast";
  `report_bad_splice` M0004), `HQuoteRepeat` (`quote_repeat`:
  `collect_splice_roots`, `quiet_slice_elem`; each driving root rebound in an
  inner scope to an element local, `new_local`; M0004 without one).  **API**
  (`check_meta_method`, `check_meta_field`, `meta_method_type`): `hir.HMeta`
  with an `op` name (`tokens.*`, `token.*`, `group.*`, `span.*`, `ast.*`);
  `push` adjusts the receiver to `&mut` (`adjust_receiver`), `parse`'s `K`
  is a comptime argument (`parse_kind_arg`), the result types come from
  `option_of` / `result_of`.  `for t in toks` is `HFor` kind "tokens"
  (`check_for_each`).  **Intrinsics** (`intrinsic_attr`, `in_stdlib`,
  `declare_intrinsic`, `check_intrinsic_call`; `INTRINSICS`): a body-less
  std declaration whose calls are `HMeta` named after it; `anytype`
  parameters are `types.ANY_VALUE`; `check_intrinsic_sig` compares the
  declaration with `INTRINSIC_SIGS` (T0001, then `body_errors`).  **Review
  rules (D-179)**: in the body of a comptime-only function that is no
  template instance (`BodyChecker.late_ct`) `@compile_error` becomes an
  `HComptimeBuiltin` with its message as an argument, reported by the
  interpreter, and `plain_select` checks a `comptime if` / `for` naming a
  parameter as the plain form; `push` needs a mutable place
  (`code_readonly_reason`); a comptime-only function whose signature has an
  error gets `body_errors` (`declare_fn`); a code parameter of a definition
  check is an `HOpaque` of its type (`const_value_hir`); `note_soft_shadows`
  notes an on-demand import that has an item named like a built-in of
  macros; `type_origin` tells apart two types spelled alike in T0001.  **Full module paths**: `import_of`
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
  interfaces; N0005 for a non-interface, T0002 "embeds itself" for an
  interface still being built: a cycle) and builds its
  member table (`build_members`, `add_member`: embedded tables first, a
  diamond member once, then the own members; T0301 for conflicts,
  `check_own_member` for a missing receiver, a `comptime` parameter, an
  untyped constant, `default_const_value` for a default constant, T0302 for
  `Self` in it).  `eval_type` reports N0005 for an interface in any value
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
  `ParamType`; `require_satisfies` reports T0301 (real even in a definition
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
  `run_definition_check` (on `precheck_body`: T0302 / T0301 kept, C003s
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
  `HOpaque`, the C0003 of `check_template_call`), which are dropped (the CIR
  is then not checked).  **Closed parameters**: `types.is_closed_param` --
  a constrained `ParamType` or an opaque `W.Item` (`item_param`, linear
  unless `free_items` holds it: a leading `comptime assert_free(W.Item)`,
  `note_free_items`) -- is never duck-typed: `constrained_misuse` reports
  T0302 for operators (also `unify_operands`), fields, literals, patterns,
  casts, indexing, `?`, `??`, `*w`, `w(x)`, `for x in w` and member calls
  of an item; `BodyChecker.closed_mismatch` (from `coerce` and
  `index_operand`) reports T0302 for a value that would coerce to another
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
  N0004's help.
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
  `reflect_dynamic` report T0002 through `unbuilt_interface` for a
  constraint or satisfaction question on it, and `satisfies` asserts it is
  built --, N0005 for anything else, I0002 for
  `linear dyn`, None after an interface error); `dyn I` (mutable, affine)
  coerces to `dyn &I` of the same interface (`coerce` -> `HCoerce(kind=
  "view_shared")`; `shared_reborrow` keeps a view place usable), other
  view mismatches are T0001 with `view_mismatch_help`.  **Conversions**:
  `BodyChecker.check_dyn_convert` -> `make_view` (`&T` / `&mut T`, also
  `&V` for a view type `V` that satisfies `I`, an all-default interface:
  a view of the view, D-205; T0301 through `require_satisfies` unless `T`
  is itself an unconstrained type parameter -- a type built from
  parameters, `Wrap(T)`, is checked at the definition, D-205; a `&mut`
  place is reborrowed, T0602 when not unique; `hir.HMakeView` with the
  table `Checker.vtable_for` made, None in a pre-check or definition
  check) or `check_upcast` (`Checker.embed_path`, linear: a failed
  interface is not searched twice; `hir.HUpcast`), `report_dyn_arg` for
  anything else (T0001; the help names an upcast only when one exists).  A
  diverging argument makes `HCoerce(dyn I, "never")` (D-205).
  **Calls and constants**: `check_method_call` / `check_field` send a
  view-typed receiver (after auto-deref) to `check_view_call` ->
  `hir.HCallView` (the slot, the member's parameter types and result with
  `Self` the interface's opaque `Self`; `view_operand` checks the unique
  path of a mutable view a `&mut Self` call reborrows) and
  `check_view_const` -> `hir.HViewConst` (wrapped in `HDeref` for a
  constant whose slot points to static data); `report_t0303`; C0003 in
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
  an error that does not stop lowering (a default's L0006 or folded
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
  else T0001; a block, an `if` with `else` or a `match` tail passes the
  result on, `check_if` / `check_else` / `check_match(.., test_result=..)`,
  so each branch is a test tail of its own, D-219).  **After the
  bodies**: `check_test_sets` reports X0003 for a resolved set holding a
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
  (`comptime_int`, `reflect.int_member`) and `signed` (`bool`), N0004 where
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
  (F0001 for the unsafe ones) and makes an `hir.HIntrinsicCall(name, args,
  type_arg)`.  Their symbols are not lowered (`check` skips them when it
  collects the program's functions).  Phase 6f adds the safe
  `crypto.secure_zero(buf: []mut u8) void` (std.crypto.ct, D-370).

### Phase 5g: numeric members, conversions and math intrinsics (D-267..D-271)

* **Reflection members.**  `reflect.MEMBERS` gained `INF`, `NAN`, `EPSILON`
  and `MIN_POSITIVE` (`FLOAT_ONLY_MEMBERS`); `MAX` is shared with the
  integers (`FLOAT_MEMBERS` lists the five).  `reflect.float_member` gives
  the Python float, `applies` says N0004 for any other type (and names the
  float constants for an integer's `MIN` ...).  `Checker.reflect` answers a
  float member with a *typed* value (`Reflected("ok", float, t)`, so
  `f32.EPSILON` is an `f32`); the three consumers (`static_hir`,
  `reflect_dynamic`, the language server) need no change.  `member_type`
  says `f64` for the dynamic path.
* **`x.bit_cast(U)`** is `BodyChecker.check_bit_cast_method`, dispatched
  from `check_method_call` before the pointer / meta methods (a user method
  of the same name wins): it makes the same `hir.HBitCast` as `@bit_cast`
  (so lowering, the interpreter and codegen are shared) after restricting
  both sides to integer / float types of one size (T0402 otherwise; a
  `Range` receiver is checked against the *undecayed* receiver type).
* **`U.try_from(x)` / `F.round_from(x)`** are `BodyChecker.check_try_from`
  (called from `check_assoc_call` for an integer, float or `bool` type and
  for any `round_from`): integer to integer stays `hir.HIntConvert`; every
  pair with a float is `hir.HNumConvert(kind="try_from" | "round_from")`
  (T0001 for the wrong target); a constant integer argument is folded in sema
  (`comptime.num_try_from` / `int_to_float`).
* **Math intrinsics.**  `sema.MATH_INT_INTRINSICS` / `MATH_FLOAT_INTRINSICS`
  are in `RUNTIME_INTRINSICS` (and `INTRINSICS`): `math.count_ones`,
  `leading_zeros`, `trailing_zeros` (u32), `byte_swap`, `reverse_bits`
  (`comptime T: type, x: T`, `T` an integer type) and `float.sqrt`, `floor`,
  `ceil`, `trunc`, `round`, `round_even`, `abs`, `copysign`, `minimum`,
  `maximum`, `fma`.  The float ones are declared with real types
  (`pub fn sqrt(x: f64) f64`, `sqrt_f32(x: f32) f32`): `declare_runtime_intrinsic`
  reads them into the `HFunction` (a parameter or result that is not one
  float type is T0001) and `check_runtime_intrinsic` checks the arguments
  against them.  They stay `hir.HIntrinsicCall`; unlike the 5b ones the
  interpreter evaluates them (`comptime.ev_intrinsic_call` ->
  `charmi0/mathfold.py`).

### Phase 5.3: vectors and target features (D-319..D-328)

* **Types.**  `types.VectorType(lanes, elem)` (frozen, structural; `is_vector`,
  `vector_shape_error(n, elem)` -> the T1001 rule text or "", `lane_bits`) with
  an explicit `layout_of` rule (numeric N·size, masks ceil(N/8)).
  `sema.is_vector_ctor` recognizes `Vector(N, T)` where no user declaration
  shadows it, `eval_vector_type` evaluates it in type and comptime-value
  positions.  reflect.py: `T.lanes` (`VECTOR_MEMBERS`), `TypeKind.Vector`
  (last, not numeric), the value-member tables (`vector_value_members`).
* **Expressions.**  Every vector operation is one `hir.HVectorOp(ty, span, op,
  args, extra, site)` (`BodyChecker.vec_op`): operators from `binary_op`
  (`vector_binary`, `vector_shift`, `vec_mismatch`), `check_unary`, lane reads
  from `check_index` (`check_vector_index`, site = the index span for P0001),
  lane writes from `check_assign` (`check_lane_assign`), methods from
  `check_method_call` (`check_vector_method`; arity table `VEC_METHOD_ARGS`),
  associated functions from `check_assoc_call` (`check_vector_assoc`), `as`
  from `check_cast_value` (`vector_cast`; the scalar path is
  `check_scalar_cast`).  Conditions (`cond_value`) give T1002 / T1003, `for` /
  `match` T1004, `&v[i]` T1009 (`check_borrow`), FFI types F0102
  (`check_ffi_type`).  A constant vector is `HVectorOp("const", extra=lanes)`.
* **Target features.**  `Checker.target` is the build's `TargetInfo`.
  `fn_target_features(sym)` validates `@target_features` once (T1007 / T0703;
  `FnSymbol.tf_names`, `tf_foreign`); `fn_extra_features` is what codegen
  adds.  `BodyChecker.features` is the set the body is compiled with,
  `callee_features_ok` the call rule (F0001 / T1006; a fn value always needs
  `unsafe`, D-329), `table_features_ok` the same for the methods a `dyn` /
  `linear dyn` conversion puts in a function table, `Checker.foreign_value_ok`
  (from `value_hir`) T1006 for a comptime value holding a function never
  emitted (`comptime.foreign_fn_in`), `inherit_features` the set a generic
  instance made here inherits (closures do not: they are fn values, D-329;
  `check_main` refuses the attribute on `main`, T0703)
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
  serves both.  `union_member_ok` (T0503), `union_lit` (T0404: exactly one member; `HStructLit.union_member`),
  `check_field` (F0001 for a read unless the field expression is `union_write_target`, set by `check_assign` for
  `u.m = x`), `check_struct_pattern` (T0201), equality (T0006).
* **Attributes.** `check_attrs` accepts `repr` only on a type expression (`repr_attr`), `export` only on a
  function with a body; `link_attr` validates and deduplicates into `link_libs`.
* **FFI safety.** `check_ffi_type(ty, span, is_ret)` -> bool reports through `ffi_problem(ty, as_field,
  visiting)` (code, message, help) and `struct_ffi_problem`, memoized per struct uid in `ffi_memo` once layouts
  are final (`layout_ready`, `kind_complete`).  Extern declarations, `@export` functions, item-level `extern "c"
  fn`s and `eval_fn_type` for a C fn type all use it.
* **C entries.** `c_entry_attrs(sym, hfn, d)` (from `declare_fn`): an item-level `extern "c" fn` (parsed as an
  `FnDecl` with `abi = "c"`, `is_extern = False`) or an `@export` function sets `HFunction.c_abi`, and an export
  `c_symbol` and `is_export`; `check_export_names` (called by `check_extern_names`) is N0002, also for a symbol the
  program already uses (charmi0/csyms.py `reserved_reason(name, link_libs, host)`: fixed lists of the start-up's
  C functions and LLVM libcalls, C's `__x` / `_X` names, and on a Linux host the defined dynamic symbols of
  `libc`, `libm`, `libpthread` and each `@link` library, read by a small ELF64 reader from the file
  `cc -print-file-name=libX.so` finds, linker scripts followed; cached per process; D-339).  Naming an extern
  function as a value is `HExternRef`; naming a C-ABI function gives a `FnType` with `c_abi`.  Calls through a C fn
  value require `unsafe` (F0001) and promote variadic arguments (D-009).
* **Comptime.** `comptime.ev_extern_ref` gives a `VFn` holding the `HExtern` (a link-time constant, turned back into an `HExternRef` by `to_hir`); calling it at comptime (`ev_call_indirect`) and a union literal / member read are C0001 (D-339); `field_offsets` reports the C
  offsets for `repr_c` / packed / union structs.  `reflect.kind_name` gives `Union`.

### Phase 5c: `linear dyn I` (D-235..D-238)

* `types.LinearDynType(iface, alloc)`: compared by interface only;
  `alloc` is std.mem's `Allocator` struct, which every type walk treats
  the value as (it carries the erased box's allocator loans; `is_view`,
  `contains_ref`, `exposes_ref_memory` are true; always linear).  Layout
  `{ data, alloc, vtable }`.  `TypeKind.LinearDyn`.
* The `Box` lang item: `Checker.std_mem()` (std.mem in the program, else
  N0201 through `ldyn_alloc`), `Checker.box_elem(t)` (`T` of a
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
  `ldyn_has_consumer` reports T0303.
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
  (`check_type_of`) it is `HTypeValue` in comptime code and C0003 in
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
  LLVM symbol is one line in LLVM's frame-size report (P0202).

### Phase 5.1c: `@satisfies` and variadic macro parameters (D-292..D-294)

* `ast.Param.rest` (`comptime args: ..T`, `ty` the element type);
  `resolve.FnSymbol.rest_error` after an M0006 (`Checker.check_rest_params`).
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
  checks the form (`satisfies_attr_form`, T0704); `create_struct` /
  `create_enum` queue each well-formed attribute (`queue_satisfies`:
  type, attribute, module, environment, outermost instantiating call),
  skipping pre-check-only types; `drain_satisfies` runs the queue after
  step 3's signatures, after each outermost `run_comptime` (`ct_runs`) and
  after the bodies; `satisfies_first` runs a type's pending checks before
  `require_satisfies` answers for it.  `check_declared_satisfies` evaluates
  each argument with `eval_constraint_type` in the type's environment and
  module, checks `satisfies(t, I, module)` plus `visibility_mismatches`,
  reports through `report_unsatisfied` (T0301) and records
  `declared_failed`; it runs as real work (`begin_real`), never as a
  generic pre-check's, and records each (type, interface) listing in
  `satisfies_listed` (a second listing, in any attribute, is T0704; D-295).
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
  `for_protocol_kind`) before T0001: a type (or `&mut` place, reborrowed)
  with `next(self: &mut Self) ?X` is `HFor` kind `"iter"`; a by-value type
  whose `next(self: Self)` returns an enum `Item(X, Self)` / `Done(D)` is
  kind `"drain"` with `ty` `D`.  The iterable goes into `HFor.hidden` (a
  `var` named `FOR_HIDDEN`, unspellable), and `HFor.step` is the HIR
  `match` on `hidden.next()` (checked from a synthesized `ast.Call`) whose
  first arm binds the loop pattern and runs the body (drain: `hidden =
  rest` first) and whose second arm breaks (drain: with the `Done`
  payload).  `HFor.body` is an empty block.  `check_break` reports L0001
  for a value-less `break` out of a drain `for`.  The comptime interpreter
  refuses both kinds (C0001).
* `T.copyable` (`reflect.MEMBERS`): `types.is_copyable`; `false` for any
  linear type, an opaque linear pre-check `T` included, "unknown" for other
  opaque types.

