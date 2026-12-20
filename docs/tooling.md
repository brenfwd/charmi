# Tooling

## fmt plugins

A project adds its own checks and rewrites to `charmi fmt` with plugins: Charmi modules that list rules, in the
manner of clang-tidy matchers, clippy lints and semgrep's `fix`.

### A plugin

```
// lint/rules.charmi
import std.syntax.Rule

pub const rules = [
    Rule {
        name: "no-page-alloc",
        on: .Call("std.heap.page"),
        action: .Forbid,
        message: "the page allocator outside tests",
        help: "take an `Allocator` parameter",
        skip_tests: true,
    },
    Rule { name: "no-exit", on: .Call("std.process.exit"), action: .Lint, message: "`exit` skips every `defer`" },
    Rule {
        name: "println-method",
        on: .Call("std.io.println"),
        args: 2,
        action: .Rewrite,
        message: "call `println` on the writer",
        rewrite: "$1.println($2)",
    },
]
```

A rule (`std.syntax.Rule`) is:

| Field | Meaning |
|---|---|
| `name` | its name in findings, `[lints]` and `// fmt-allow:`; kebab-case (`a-z`, `0-9`, `-`) |
| `on` | the matcher (`std.syntax.Match`, below) |
| `action` | `.Lint` (a warning), `.Forbid` (an error: `charmi fmt` exits 1, with or without `--check`), `.Rewrite` (the match is replaced) |
| `message`, `help` | what the finding says, and how to fix it (`help` is optional) |
| `rewrite` | for `.Rewrite`: the replacement; `$0` the matched code, `$1`..`$9` the arguments, `$args` all of them, `$recv` the method's receiver (a field read's base for `.Field`), `$name` / `$..name` a hole of a `.Code` pattern or a `.Bind`, `$$` a `$`; `;` a line break at the match's indentation (a statement that is only an empty run is left out); a receiver or argument followed by `.` is parenthesized when it needs it (`f(a + b, 1)` with `$1.g($2)` gives `(a + b).g(1)`) |
| `args` | optional: match a call only with this many arguments (with `.Call`, `.Method`, `.MethodOn`, or an `.All` holding one) |
| `skip_tests` | optional: match nothing inside `test` blocks |
| `examples` | optional: `&[("before", "after")]`, whole programs; `charmi fmt --examples` lists them (`RULE`, `BEFORE`, `AFTER`, tab-separated, escaped) and the rule harness checks each (below) |

The matchers (`on:`); a path is written in full, a type in full or by its last segment (`"Option"`, `"List"`):

| Matcher | Matches |
|---|---|
| `.Call("std.heap.page")` | a call of that function (`heap.page()` after `import std.heap`; not when a parameter or local named `heap` hides the import); under `charmi check`, sema's callee: a method too (`.Call("util.Thing.go")` matches `t.go()`) |
| `.Method("unwrap")` | a method call by name on any receiver (not a module function) |
| `.MethodOn("Option", "unwrap")` | a method call on a receiver of that type: under `charmi check` any receiver (sema's type); in `charmi fmt` one the file declares of that type: a parameter or `let`/`var` with a type (`x: ?i32`, `l: List(u8)`), `let x = Some(..)` / `P { .. }`, `self.field` of the enclosing struct |
| `.Literal(.Str)` | a literal of the kind (`.Int`, `.Float`, `.Str`, `.Char`, `.Bool`, `.Null`) |
| `.Import("std.process")` | an import of the module or of something in it |
| `.StructLit("Point")` | a struct literal of the type |
| `.Field("len")` | a field read by name (`p.len`; not a method call, not a module path) |
| `.MatchOn("Shape")` | a `match` whose arms name the type's variants (`Shape.Circle`; `Some`/`None` for `Option`, `Ok`/`Err` for `Result`) or whose scrutinee is declared of the type |
| `.For(.Index)` | a `for` loop: `.Index` (`for i in 0..xs.len`, from 0), `.Range` (`a..b`), `.Each` (`for x in xs`), `.Any` |
| `.Attr("inline")` | a declaration (function, constant, test, field, parameter, variant) with that `@` attribute |
| `.Fn("main")` | a function declaration with the name |
| `.InTest` | anything inside a `test` block (to narrow another matcher) |
| `.All(&[..])`, `.Any(&[..])` | code every one / one of the matchers matches |
| `.Not(&m)`, `.Inside(&m)` | code `m` does not match; code inside something `m` matches (to narrow another matcher); `.HasAncestor(&m)` is `.Inside(&m)` |
| `.Has(&m)`, `.HasParent(&m)` | code with something inside it that `m` matches; code whose parent `m` matches (to narrow) |
| `.Code("$xs.size()")` | code written as a pattern with holes (below) |
| `.Bind("name", &m)` | what `m` matches, bound to `$name` for `rewrite` |

A `.Code` pattern is Charmi code on one line with holes.  `$x` is one expression, statement, pattern, type or
name, and the same name twice must be the same code (`.Code("$a == $a")`); `$x: T` is one whose type is `T`
(`($xs: List(_)).size()`: parentheses in a pattern only group, and a type's arguments are not compared in `fmt`);
after `var`, `let`, `const` or `mut`, `: T` is the declaration's own type.  `$..xs` is a run of statements,
arguments or elements, possibly empty (`log($level, $..rest)`), one per list, each name once.  `;` separates
statements, which match consecutive statements of one block:

```
Rule {
    name: "defer-let",
    on: .Code("var $x = $init; $..between; defer $x.deinit()"),
    action: .Rewrite,
    message: "bind and schedule the release together",
    rewrite: "defer let $x = $init; $..between",
}
```

A statement sequence starts and ends with a statement and has at most one run, which matches as few statements as
it can; it does not match when the run assigns or declares again a name another hole is bound to.  The code of a
hole or a run is copied as written, comments too.  A `rewrite` naming a hole its matcher does not bind is an error
that lists the holes it does bind.

For example `on: .All(&[.MethodOn("Option", "unwrap"), .Not(&.InTest), .Inside(&.Fn("main"))])`.  `.Not`,
`.Inside` and `.InTest` only narrow: a rule whose matcher has no matcher of the code (`on: .Not(&.InTest)`) would
match every node, and is an error.  Put a narrow matcher first in `.All`: the rest are tried only where it
matches.  A finding is reported at the method's name for `.Method`, `.MethodOn`, `.Field` (and an `.All` holding
one, an `.Any` of only them), elsewhere at the code's start.

Except for `where` and `fix` (below), the rules are read as constant data, not run: every field is a literal (a string,
an integer, a bool, an enum
shorthand) written in the `Rule { ... }` itself, so a plugin cannot do I/O and its result depends only on the
source.  A `const`, a helper function or `++` is not followed (each is an error naming the field): repeat the
text.  A plugin is ordinary Charmi that imports `std.syntax.Rule`: `charmi check lint/rules.charmi`
type-checks it, and the editor completes `Rule` and its fields.

`charmi fmt` matches one file at a time, without running the type checker (`charmi check` adds sema's types,
below): `.Call` sees through the file's imports
(`import std.heap as h` then `h.page()`, or `import std.heap.page` then `page()`) and its local bindings (a
parameter `heap` makes `heap.page()` a method call), and a name that is not imported matches only when written in
full.  `.Method` does not know types: it skips calls on an imported module but matches any receiver; use
`.MethodOn` to name the receiver's type, which counts only types the file declares, so it can miss: in
`let a = make()` the type of `a` is not written, and `a.unwrap()` is not matched.  Where a miss matters, use
`.Method("unwrap")` (every receiver) and silence the exceptions.  A binding counts from the end of its `let`
inside its block, so `let x = x.unwrap()` and a block's own `x` do not confuse it.  `.Literal` matches every literal of
its kind, in tests too (add `skip_tests: true` or
`.Not(&.InTest)`).

### Code: `where` and `fix`

When a matcher cannot say it, a rule adds code: `where` keeps only the matches it returns true for, and a
`.Rewrite` rule's `fix` writes the replacement instead of a `rewrite` template.  Both take the match as a
`std.syntax.Node`: its `kind`, its `text` as written, its `name` (a call's function, a method's or field's name), its
`line` and `col`, and `arg(k)`, `arg_count()`, `recv()`, `kid(k)`, `kid_count()`, `any(f)` (`f` holds for it or
for a node inside it), `parent()` and `inside(kind)` (a node of that kind holds it).  charmi sends the outermost
function around the match, so `parent()` goes up to that function (or to the match's top-level item outside
functions) and is `.Absent` above it; `kid` goes down.  A node
that is not there (`arg(5)` of a call with two) is `.Absent`, with an empty `text`.

```
// lint/rules.charmi
import std.syntax.Node
import std.syntax.Rule

fn zero_size(n: &Node) bool { n.arg(0).text == "0" }

pub const rules = [
    Rule { name: "reserve-zero", on: .Method("reserve"), where: zero_size, action: .Lint, message: "reserves nothing" },
    Rule { name: "push-in-loop", on: .Method("push"), where: fn (n) { n.inside(.For) }, action: .Lint, message: "reserve before the loop" },
    Rule {
        name: "size-is-len",
        on: .Method("size"),
        where: fn (n) { n.arg_count() == 0 },
        action: .Rewrite,
        message: "`size()` is `len()`",
        fix: fn (n, out) {
            out.add(n.recv().text)
            out.add(".len()")
        },
    },
]
```

The matchers still choose the candidates; the code runs only on their matches.  `where` and `fix` are a function
of the plugin (with `fn (n: &Node) bool` / `fn (n: &Node, out: &mut Text) void`) or a closure; the rest of the rule
stays constant data.  A plugin with code is built into a program (`charmi build`, cached under
`~/.cache/charmi/fmt-plugin/` by the plugin's text, the `.charmi` files next to it (its own modules), the standard
library's files and charmi's version, so only the first run after a change pays for the build), which charmi starts
once per run and asks about each match over a pipe.  When every rule with code is `allow`ed in `[lints]`, nothing
is built.  The code may import std and the plugin's own modules (`import helpers` next to the plugin), loop and
allocate, but it sees only the match: no file system is promised to it.  When the code crashes, or does not answer
within 10 s (`CHARMI_FMT_PLUGIN_TIMEOUT=SECONDS`, 0 for no limit), the finding is an error naming the rule and
the match (`charmi fmt` exits 1), the program's own message is printed above it, and the rules with code are
skipped for the rest of the run, in every file; a note at the end names them and the later files they were skipped
in.  A `fix` replaces the match with what it writes, so a `fix` that
writes nothing deletes it: leave out the matches it cannot fix with `where`.  A plugin whose code does not compile is
reported with the compiler's messages, pointing into the plugin;
a syntax error inside a rule (a `;` in a closure) is reported where it is.

### Using plugins

```
# charmi.toml
[fmt]
plugins = ["lint/rules.charmi"]   # relative to charmi.toml

[lints]
no-exit = "forbid"                     # "allow" (off), "lint" or "forbid": overrides the rule's action
```

`charmi fmt` (and `--check`) inside the package runs the rules on every file before formatting it: findings go to
stderr as `path:LINE:COL: warning[NAME]: message` (`error[...]` for a forbidden match, `note[...]` with the
replacement for a rewrite), sorted by position; rewrites are applied and then formatted with the rest, so
`--check` shows them in the file's diff.  A method call is reported at its name (`x.unwrap()` at `unwrap`).
A rewrite whose result does not parse is an error naming the rule and leaves the file alone.  When two rewrites
overlap (`f(f(1))`), the outer one is applied and the inner one is reported "run again".  A file with
`// fmt: ignore-file` is left to itself by the plugins too.  Mistakes in `[fmt]` name their line,
`charmi.toml:7: error: ...`, and a misspelt rule name gets a "did you mean".  `[lints]` also takes clippy's
`"warn"` (`"lint"`) and `"deny"` (`"forbid"`).  While writing a plugin, `charmi fmt --rule FILE --check` shows its
findings alone, without the formatter's diffs.

### In every command

`charmi check` (and `check --tests`), `build`, `run` and `test` (and so `package`, which builds) run the package's
built-in rules and its `.Lint` and `.Forbid` plugin rules, once the code checks without errors, at the levels of
`[lints]` (below: "Lint levels"); a `forbid` finding fails the command and the findings are the same in each.  The pass
sees the type checker's answers, with the
type checker's answers: `.MethodOn("Option", "is_some")` matches `util.maybe().is_some()` and `t.v.is_some()`
where `t` is a struct of another module, `.MatchOn` reads the scrutinee's type, and `.Call` compares the function
sema resolved (an import, an alias or a method call: `.Call("util.Thing.go")` matches `t.go()`).  A type is named
as sema names it, in full (`util.Thing`) or by its last segment; `?T` is `Option`.  Findings are diagnostics:

```
warning[X0102]: is_some on an option
 --> src/main.charmi:4:26
  |
4 |     let a = util.maybe().is_some()
  |                          ^^^^^^^^^
  = note: fmt plugin rule `opt-some`; `// fmt-allow: opt-some` silences it here, `[lints] opt-some = "allow"` everywhere
```

a `.Lint` is warning X0102, a `.Forbid` error X0101 (exit 1); `[fmt.rules]` and `// fmt-allow:` apply as in `charmi
fmt`.  `.Rewrite` rules are left to `charmi fmt` and `charmi code fix` (below).  Every file of the package is checked
(not the standard library
or dependencies).  Where sema has no answer for an expression (an intrinsic, code it rewrote, a type with no declaration
such as a
slice), the `charmi fmt` rules above apply.  Tools read the same findings from `fmt.plugins.findings` (the language
server).

### In `charmi code fix`: typed rewrites, verified, to a fixed point

`charmi code fix [FILE|DIR...]` applies the package's `.Rewrite` rules with the type checker's answers, as `charmi
check` matches its lints, then checks the result.  A rewrite that would not type-check is undone **at that site
only** (the sites of every file are bisected together, one analysis per program and step) and listed:

```
src/main.charmi:6:18: skipped `list-len`: the result would not type-check; rolled back: src/main.charmi:6:18: T0001 mismatched types: expected `i32`, found `u32`
charmi code fix: 411 rewrites in 12 of 40 files (list-len 411); skipped 1 site (listed above)
```

Every write verb of `charmi code` is one transaction: the plan is made on the files as read, each file is compared with
that text right before writing (a file that changed since: exit 4, nothing written), the pre-images go to
`target/charmi-code/txn/ID/`, then the files are written one by one through a temporary file and a rename; a failed
write restores the others.  `charmi code undo [ID]` restores the pre-images of the last (or of that) transaction and
leaves, and lists, a file that changed since.  A dirty git or jj tree is never refused: the journal is the protection.
A journal left `pending` by a killed process is rolled back at the next write.

The passes repeat until one applies nothing (at most 8): overlapping matches keep the outer one, and the next pass
rewrites the inner one.  A file that comes back to an earlier text is a cycle: the rules that undo each other are
named and the run stops.  A rewrite that would drop a comment inside its match is refused.

| Option | Effect |
|---|---|
| `--rule FILE` | that plugin alone (`builtin:NAME` a built-in rule, `builtin:option-chain` T0909's `x?.f` -> `(x?).f`); the compiler's own fixes are skipped |
| `--progress` | a line on standard error as each analysis and file starts (the default when standard error is a terminal) |
| `-e 'PATTERN => REPLACEMENT'` | a one-off rewrite without a rule file, a `.Code` pattern and its template (fmt plugins, above): `charmi code fix -e '($xs: List(_)).size() => $xs.len()'`; typed holes use sema's types; repeatable; alone (beside `--rule`'s plugins), no compiler fixes |
| `--typed` | a program that does not type-check stops the run (exit 1); else it is matched file by file, as `charmi fmt` does, with a note, and a rewrite may add no error to it |
| `--dry-run` (`--full`), `--check` | print the unified diff (its first 12 KiB; `--full`: all) instead of writing, for every mode (a package or workspace, `--rule`, `builtin:` rules, `-e`, compiler fixes; exit 0); `--check` is the same and exits 1 when something is pending |
| `-v`, `--verbose` | also list the files without fixes (by default only files with fixes get an `applied N fixes to PATH` line, then one `charmi code fix: ...` summary line per kind: rewrites by rule, compiler fixes) |
| `--verify=parse` | each file alone, its passes only parsed, files in parallel on the native workers |
| `--stats` | the counted work: `fix-stats: files= prefiltered= parses= passes= analyses= fix_analyses= rewrites= rolled_back= cycles= parallel=` |

Files named on the command line without any of the rules' required words are neither analyzed nor parsed (the
prefilter).

The stages after the typed rewrites need no analysis per file:

* the built-in rules' fixes (`charmi code fix`'s, at any level) are applied file by file, parsed only, in parallel;
* one analysis per program (its entry module first, the other inputs as overlays) finds the T0909 sites that
  `--rule builtin:option-chain` parenthesizes (the edit keeps today's meaning, so it is not re-checked) and which
  files have a compiler diagnostic: only those get the compiler fixes, each of which re-analyzes the program.

T0909 is not a `charmi fmt` built-in: whether `x?` unwraps an option or an error union is sema's answer, and fmt
reads one file without types.

For work on Charmi itself: the engine is `compiler/src/lint/rewrite.charmi`, the driver `compiler/src/cli/code.charmi`:

| API | What it does |
|---|---|
| `Plan.init(alloc)`, `add_root(path)`, `add_roots(env, ds, files, &mut plan)` | the roots to analyze: the entry module of each package around `files` |
| `collect(env, &mut set, only, &mut plan, problems)` | the next pass: one analysis per root (the passes before as overlays); every `.Rewrite` finding of `set` (`fmt.plugins.Set`) with sema's facts is a `Site` (file, rule, `start..end`, line, col, replacement); `only`: those files alone; `plan.typed` false when a root has errors |
| `verify(env, &mut plan)` | analyzes again with the sites applied; rolls back each site that adds an error (`kept` false, `plan.why(&site)` the message) |
| `fix_point(env, &mut set, only, typed_only, &mut plan, problems)` | `collect` and `verify` to a fixed point; `plan.applied` the rewrites per rule |
| `fix_inputs(env, ds, &mut set, files, given, typed_only, &mut plan, problems)` | the command's typed pass: prefilter, roots, `fix_point` |
| `plan.render(file, &mut out)` | a file's text with every pass applied; `plan.path(file)`, `plan.original(file)` |
| `notes(&plan, &set, &mut out)` | the rolled-back sites, refused finds, a cycle or the pass limit |
| `plan.stats` | the counted work (`fmt.fixpoint.Stats`, for the budget test) |

### One-off migrations: `charmi code fix` with an inline rule

A change that breaks code (a rename, a moved module) is migrated by a rule written inline and run once: nothing
needs to be checked in.  The rule is typed and verified as above, `--dry-run` previews it, and `--rule -` reads the
plugin from standard input.
Copy-paste form; `on: .Code(..)` matches an expression, a type or an `import` line, `$t` is a
hole, and a rule with no `fix`/`where` code needs no build:

```
charmi code fix --rule - --dry-run <<'EOF'
import std.syntax.Rule

pub const rules = [
    Rule { name: "import-counter", on: .Code("import util.Counter"), action: .Rewrite, message: "moved", rewrite: "import shapes.Counter" },
    Rule { name: "counter-len", on: .Code("Counter.size($c)"), action: .Rewrite, message: "now len", rewrite: "Counter.len($c)" },
]
EOF
```

Drop `--dry-run` to write.  For one pattern, no plugin: `charmi code fix -e 'Counter.size($c) => Counter.len($c)'
--dry-run`.

After a rename the code no longer type-checks (`N0004 no associated function named `make` in `util.Counter``): that is
the case these rules exist for.  `charmi code fix` then matches the rules by syntax, without types, keeps each rewrite
that adds no error, and says whether the program type-checks afterwards; `--typed` refuses instead.  Every module of
the package is matched, also those only tests reach.  A rename of an associated function takes two rules per type,
the bare and the qualified name:

```
charmi code fix --rule - --dry-run <<'EOF'
import std.syntax.Rule

pub const rules = [
    Rule { name: "counter", on: .Code("Counter.make($..a)"), action: .Rewrite, message: "now init", rewrite: "Counter.init($..a)" },
    Rule { name: "counter-m", on: .Code("$m.Counter.make($..a)"), action: .Rewrite, message: "now init", rewrite: "$m.Counter.init($..a)" },
    // A call through a local alias (`const C = util.Counter`) is matched by the alias's name.
    Rule { name: "counter-alias", on: .Code("C.make($..a)"), action: .Rewrite, message: "now init", rewrite: "C.init($..a)" },
]
EOF
```

Syntax matching does not follow an alias: a call left behind shows as the same `N0004` in `charmi check`, and the
note says so.

### Migrating to a new charmi

1. Nothing to prepare: a dirty tree is fine, and `charmi code undo` restores the last write.
2. Write the inline rule for each breaking change (above).
3. Run each rule with `--dry-run`, read it, then without `--dry-run`; a site that would not type-check is skipped and
   listed: fix those by hand.
4. `charmi code fix` (no options): the compiler's machine-applicable fixes and the package's `[fmt] plugins` rewrites,
   among them T0909 (`x?.f` on an option becomes `(x?).f`; a `Result` receiver is left alone).
5. `charmi code fix` also applies the built-in lints' fixes (`--rule builtin:NAME` takes one rule's alone); `charmi fmt`
   then formats.  A second run changes nothing.
6. `charmi check` and `charmi test`; commit.

### Plugins from dependencies

A package publishes plugins for its dependents in its own charmi.toml, and a dependent names them with `dep:`:

```
# lintlib/charmi.toml                  # app/charmi.toml
[fmt]                                  [dependencies]
export = ["fmt/rules.charmi"]          lintlib = { path = "../lintlib" }

                                       [fmt]
                                       plugins = ["dep:lintlib"]   # or "dep:lintlib/fmt/rules.charmi"
```

`dep:NAME` loads every plugin NAME exports; `dep:NAME/path.charmi` one file of NAME (paths stay inside the
package).  NAME is a `[dependencies]` key (or package name), found the way `charmi build` finds it: a path
dependency, or a git or registry dependency from `charmi.lock` and the package cache (`charmi fetch` first; no
network).  `[lints]` overrides a dependency's rules like the package's own.

Silence a finding with a `// fmt-allow: NAME` comment at the end of its line, alone on the line above it, or alone
on the line above anything holding it that starts a line (an item, a method, a statement).  The comment is
`// fmt-allow: NAME, NAME reason`: names separated by commas, and the list ends at the first name not followed by a
comma, so a reason may follow (`// fmt-allow: unwrap checked above`).  A string holding the text does not count.
A name in `// fmt-allow:` that no plugin defines is a warning (`warning[fmt-allow]`), so a misspelling does not
silently silence nothing; `--rule FILE` does not warn, since the package's other plugins are not loaded then.

### In the editor

The language server (`charmi lsp`) runs the package's plugins on each open file when it publishes the file's
diagnostics: every lint, forbid and rewrite finding is a diagnostic with source `charmi-fmt` and the rule's name as
its code, an error for a forbidden match, a warning for a lint and an information for a rewrite (after
`[lints]`), shown from where `charmi fmt` reports it to the end of the match on that line.  Its quick fixes:

* *Apply fmt rule `NAME`* (a rewrite rule, preferred): the match replaced by the rule's `rewrite`, as `charmi fmt`
  would write it (before formatting);
* *Allow `NAME` on this line (// fmt-allow)*: `// fmt-allow: NAME` on a new line above the finding's line with
  its indentation, or `NAME,` added to the `// fmt-allow:` comment already alone on that line.

The findings of a text are cached in the build cache (`$XDG_CACHE_HOME/charmi/fmt/`, `charmi cache stats` and
`clean` count it; `CHARMI_NO_CACHE` turns it off), keyed by the text, the loaded rules (the plugins and
`[lints]`) and the compiler, so reopening or reanalyzing a text does not match the rules again.  A mistake in
`[fmt]` or a plugin goes to the server's log (in VS Code, the *Charmi Language Server* output) as `charmi fmt`
prints it; the rules that loaded still run.  The program of rules with `where` / `fix` code is started once and
kept while the plugins stay the same.  The
`fmtPlugins: false` initialization option turns the findings off; in VS Code, the setting
`charmi.fmtPlugins.enable`.

### One-shot rules

`charmi fmt --rule FILE [--check] PATHS` runs only FILE's rules (not the charmi.toml plugins) and does not
reformat.  From the repository, `./x fmt-try` takes the rules on stdin:

```
./x fmt-try compiler/src/fmt <<'EOF'
import std.syntax.Rule

pub const rules = [Rule { name: "no-exit", on: .Call("std.process.exit"), action: .Lint, message: "exit" }]
EOF
```

prints the findings (each rewrite as a `rewrite:` line) and the diff of the rewritten files; `--rewrite` writes
the rewrites.  The rules are kept under `build/fmt-try/` (the first output line names the file, which mistakes in
the rules point at), ready to move to `lint/`.

### Testing a rule

A rewrite rule (a plugin's or a built-in one) states its `examples` beside it: whole programs, `before` and
`after`.  For work on Charmi itself, the harness (`tests/fix_harness/`, run over the built-in rules) checks each example against four promises:

| Promise | Fails when |
|---|---|
| the rewrite matches | one `charmi code fix --rule FILE` of `before` is not `after` |
| a second run is a no-op | the result of the first run changes again |
| comments survive | a `//` comment of `before` is missing from the result |
| the result type-checks | `charmi check` rejects `before` or `after` |

Large cases are file pairs, `NAME.in.charmi` and `NAME.out.charmi`, in a rule's directory (`check_fixtures`);
`expect_rewrite(test, rule_args, before, after)` runs one example from a test of one's own.  A rule file runs all
its rules on an example, so keep one rule's examples free of the others' matches.

Exit status: 0 nothing to report beyond lints; 1 a forbidden match, a rewrite pending under `--check`, or a
rewrite that failed; 2 a usage error or a mistake in a plugin or in `[fmt]`.

## Built-in rules

charmi ships lint rules of its own, on in every package (a directory with a
`charmi.toml`) without a setting: `charmi fmt` (and `--check`), `charmi check` and the language server report
them as they report a plugin's rules, and `[lints]` and `// fmt-allow:` turn them off.  Code outside a
package (a lone file, the compiler's test corpus) is not linted.  They read the syntax only, so `charmi fmt` and
`charmi check` find the same things.

They come in clippy's groups.  `correctness`, `style` and `complexity` are on (a warning each, X0102 under
`charmi check`); `pedantic` and `restriction` are opt-in:

```
# charmi.toml
[fmt]
groups = ["pedantic"]                 # turn a whole opt-in group on (as "lint")

[lints]
needless-return = "allow"             # one rule off
style = "allow"                       # a group off: group names work where rule names do
heap-page = "forbid"                  # an opt-in rule on, as an error
compound-assign = "fix"               # `charmi fmt` applies its fix every time
```

A rule's own setting wins over its group's, whatever their order.  `"fix"` applies the rule's fix whenever
`charmi fmt` runs (what the rule cannot fix it still reports); it is an error for a rule without fixes.
`charmi code fix` applies the fixes of every rule that is on, once; the editor offers each as the quick fix
*Apply fmt rule `NAME`*, and `charmi fmt` prints a one-line fix under its finding (`  fix: x += 1`).
`charmi fmt --list` lists every rule of the package (built-in and plugins) with its level, group, whether it
fixes what it finds, and its message; `charmi fmt --rule builtin --check PATHS` runs the built-in rules alone
over any files (`--rule builtin:pedantic,manual-try` runs exactly the groups and rules listed), as `--rule
FILE` runs a plugin.  A
plugin rule with a built-in rule's name takes its place.

| Rule | Group | Finds | Fix |
|---|---|---|---|
| `unformatted` | style | a file `charmi fmt` would change (shows the diff) | - (`charmi fmt` formats it) |
| `self-assign` | correctness | `x = x` | removes it |
| `option-release` | correctness | `errdefer if x is Some(v) { v.deinit() }` (also `defer`; rejected, T0806) | `errdefer x.deinit()` |
| `sort-with` | correctness | `xs.sort_by(less)` (also `sort_by_ctx`, `sort_unstable_by`, `sort_unstable_by_ctx`): renamed `sort_with*`; `sort_by(.field)` is the key-path sort | the method renamed |
| `abort-for-fatal` | style | `unsafe { process.abort() }` alone in a block | `process.fatal("unreachable")`: safe, `never`, prints the location |
| `errdefer-discard` | style | `errdefer _ = x.m()` | `errdefer x.m()` |
| `compound-assign` | style | `x = x + y` (also `-`, `*`, `&`, `\|`, `^`, `+%`, `-%`, `*%`) | `x += y` |
| `bool-compare` | style | `c == true`, `c != false`, `c == false` | `c`, `not c` |
| `needless-return` | style | `return v` (or a bare `return`) ending a function | `v` |
| `collapsible-else-if` | style | `else { if .. }` | `else if ..` |
| `empty-else` | style | `else {}` | removes it |
| `unused-import` | style | an `import` whose name (the alias or last segment) the file never writes again, not in code, a `test` block, a string or a comment; `pub import` and `.*` imports are kept | deletes the line |
| `needless-parens` | style | `if (c)`, `while (c)`, `match (x)`, `return (v)`, `= (v)` | drops them |
| `explicit-array-length` | style | `let a: [3]u8 = [1, 2, 3]` | `[_]u8` |
| `let-and-return` | style | `let v = e` then `v` as the block's value | `e` |
| `ok-unit` | style | `Ok({})` | `Ok()` (one spelling for the unit success value) |
| `lent-env` | style | `main` or a test taking `env: Env` only to `defer env.finish()`, every other use `env.x` | `env: &Env`, the `defer` removed |
| `needless-bool` | complexity | `if c { true } else { false }` | `c` (`not c`) |
| `manual-unwrap-or` | complexity | `match x { Some(v) => v, None => d }`, `if x is Some(v) { v } else { d }` | `x ?? d` |
| `single-arm-match` | complexity | `match x { Some(v) => body, None => {} }` (`_`, `Err(_)` too) | `if x is Some(v) { body }` |
| `manual-try` | complexity | `match e { Ok(v) => v, Err(err) => return Err(F(err)) }` | `e.map_err(F)?` (`e?`) |
| `too-long-fn` | complexity | a function body over 60 lines, blank and comment-only lines not counted, a dispatch `match` (6+ arms, each simple) counted as 3 (`[fmt.limits] fn-lines`) | - |
| `cognitive-complexity` | complexity | a function scoring over 25: +1 per `if`, `else`, loop, `match` and `and`/`or` run, +1 more per level of nesting (`[fmt.limits] cognitive-complexity`) | - |
| `manual-range-loop` | complexity | `var i = 0` + `while i < n { ..; i += 1 }`, `i` unused after | `for i in 0..n { .. }` |
| `manual-let-else` | pedantic | `let x = match e { Ok(v) => v, Err(err) => { ..; return .. } }` | `let x = e else \|err\| { ..; return .. }` |
| `if-not-else` | pedantic | `if not c { a } else { b }`, `if x != y` with an `else` | the branches swapped |
| `missing-docs` | pedantic | a `pub` function or constant without `///` | - |
| `throwaway-name` | pedantic | `s3`, `h8_20`: a letter or two and a number (not `x1`, `y2`) | - |
| `naming-verbs` | style | a `pub fn new` / `of` / `create` (`File.create` aside) or a `pub` type named `*Failure` (std naming rule) | - |
| `allocator-first` | pedantic | an `Allocator` parameter after others (receiver or state handle, `comptime`, `&Env`/`&Fs`/`&Net` aside) | - |
| `needless-ok` | pedantic | `Ok()` / `Ok({})` ending an `E!void` function or a test (kept after a call that would become the tail) | removes it |
| `too-long-file` | restriction | no finding of its own: it names `[lints] max_file_lines` (next section) so that `// fmt-allow: too-long-file REASON` is a known name | - |
| `heap-page` | restriction | `heap.page()` outside `main` and tests | - |
| `todo-owner` | restriction | `TODO` / `FIXME` in a comment without `(owner)` | - |
| `process-in-library` | restriction | `import std.process` / `std.net` in a module without `main` | - |
| `undocumented-unsafe-deref` | restriction | a safe `pub fn` dereferencing in `unsafe { }` without a `// SAFETY:` comment (on the line above or inside; spec 7.1) | a `// SAFETY: TODO(owner): ..` line to fill in |

`too-long-fn` and `cognitive-complexity` measure a function: the finding sits on its name and says the measure and
the limit ("this function is 87 lines long (the limit is 60)").  They have no fix, since a split is a design
choice.  The limits are per package:

```toml
[fmt.limits]
fn-lines = 80
cognitive-complexity = 30
```

A dispatch `match` is exempt by itself: for `too-long-fn`, a `match` of at least 6 arms that are all simple (no
`if`, loop, closure or nested `match`, and one expression or at most 3 statements) counts 3 lines, however long;
one heavy arm makes it count in full.  `cognitive-complexity` scores any `match` +1 in all, as Sonar scores a
`switch`; branching inside an arm counts with its nesting.  A genuine exception (a generated table) takes `// fmt-allow:
too-long-fn REASON` above the
function; without the reason the comment silences nothing.  In Charmi's own std and compiler/src the rules run in `./x lint`, and a finding is fixed.

A rule matches only the shapes its fix keeps the meaning of: `compound-assign` and `self-assign` only places
without calls (`x`, `a.b`, `a[i]`); `manual-range-loop` only a loop whose bound cannot change inside (a literal,
a path the body does not write, `xs.len()` of a list the body only reads, the sum of two such), since a `for`
evaluates its bound once; nothing whose rewrite would drop a comment.  The rules without a fix (`-`) need a
decision only a person can make (a name, a doc comment, where to split, who owns the work, a new parameter);
their help says what to do.

Not rules, because the compiler already warns: an unused `E!T` (T0905), a local shadowing an import (N0009), a
variant constructor named alone (T0108), a `defer` that never runs (L0204); and a narrowing `as` is an error
(T0402).  A `defer x.close()` whose `close` returns `E!T` drops the error silently; no rule reports it yet, since
a linear `x` has no way to drop the error on purpose inside `defer`.

### Writing rules

Every rule, built-in or a plugin's, ships a fix unless a fix makes no sense: a `.Rewrite` with `rewrite` or
`fix` for a plugin, a replacement for a built-in rule.  A report-only rule is one whose fix needs a person's
decision (a name, a doc comment, a split, an owner); its `help` then says exactly what to write.  A rule
matches only the shapes whose fix keeps the meaning, and runs twice to the same result (its fix is not matched
again).

## `charmi code`: semantic queries

`charmi code help` (or `charmi code` alone) lists the verbs and targets.  `charmi code VERB TARGET...` answers
from the language server's engine (the same code as the editor), one-shot and in process, or through the build
daemon (`charmi daemon start`, below and docs/design/agent-lsp-cli.md "Build daemon") with the same output.  The
verbs (the write verbs are described below; `charmi code mcp` serves them all as tools, last section):

<!-- code-verbs -->
| Verb | Kind | Arguments | What it does |
| --- | --- | --- | --- |
| `find` | read | `TARGET...` | definition range, signature, doc and where it is used |
| `refs` | read | `TARGET... [--in PATH]` | uses grouped by file and declaration |
| `hover` | read | `TARGET...` | type, signature and value of the names |
| `doc` | read | `TARGET...` | the full doc comment and signature |
| `members` | read | `TARGET` | what a type has, or (FILE:LINE:'value.') what can be called on a value |
| `outline` | read | `FILE... [-k PAT] [--pub]` | declarations with start-end |
| `symbols` | read | `QUERY [PATH...] [--kind K]` | declarations whose name contains QUERY's letters in order (reads text, no analysis) |
| `diag` | read | `[PATH...] [--code C] [--severity S]` | compiler diagnostics (exit status 1 when there are errors) |
| `actions` | read | `TARGET` | refactors and fixes offered at the place |
| `status` | read |  | what answers: one-shot in process, or the daemon, and the standard library |
| `q` | cli |  | one verb per stdin line, one session |
| `fix` | write | `[PATH...] [--rule R] [-e 'P => R'] [--dry-run] [--check] [--full]` | compiler fixes and built-in lint fixes, per-site rollback |
| `imports` | write | `[PATH...] [--dry-run] [--check] [--full]` | add the imports the program is missing |
| `rename` | write | `TARGET NEW [PATH...] [--dry-run] [--check] [--full]` | a symbol and every reference (all or nothing) |
| `move` | write | `[FROM] [TO] [PATH...] [--batch FILE] [--keep-forwarders] [--dry-run] [--check] [--full]` | a declaration to another module, or a module file to a new path |
| `apply` | cli |  | `rename TARGET NEW` / `move DECL DEST` lines from stdin, planned together |
| `undo` | write | `[ID]` | restore a transaction's pre-images (default: the last) |
| `mcp` | cli |  | serve these verbs as Model Context Protocol tools on stdio |
| `verbs` | cli |  | print this table as Markdown |
<!-- /code-verbs -->

The table is `charmi code verbs`: one list in `compiler/src/code/verbs.charmi` (a verb's name, one line, its
parameters, whether it edits files) gives `charmi code help`, the argument parsing of the read verbs, the MCP tools'
schemas and this table (`tests/lsp/test_code_mcp.py` compares them); a new verb is one entry there plus its
implementation.  In the Charmi repository, `./x hover|def|sig|check FILE` forward to the verbs (`code
hover|find|doc|diag`).

```
charmi code find std.fs.Fs.write_file             # MODULE.NAME[.MEMBER]: definition range, signature, doc, uses by file
charmi code refs src/util.charmi:Point.x --in src # FILE:NAME[.MEMBER]: uses by file and declaration (20, then counts)
charmi code hover src/main.charmi:12:helper#2     # FILE:LINE:WORD, #N: the second `helper` on the line
charmi code hover src/main.charmi:12:'a + b'      # FILE:LINE:'text': a quoted expression, matched once on the line
charmi code hover src/main.charmi:12              # FILE:LINE (FILE:A-B): every name on the line; FILE:LINE:COL: a byte column
charmi code outline src/util.charmi --pub -k Pt   # declarations with start-end; symbols QUERY [--kind K] [PATH...]
charmi code diag src --code T0001 --json          # compiler diagnostics; exit 1 when there are errors
```

A bare `NAME` names a declaration under the working directory; several candidates exit 2 and are listed
(`path:line:name`).  Text output is grep-shaped: the path once, then `  LINE [decl A-B] source`; every printed
`path` + `LINE` is a TARGET again.  `--json` prints versioned NDJSON
(`{"v":1,"t":"ref","path":..,"line":..,"at":"path:line:word",...}`,
the last record `{"t":"summary"}`).  A truncated answer ends with the flag that gives the rest (`+17 refs: --in DIR`).
`--stats` (after the verb) prints the counted work on stderr (`analyses= docs= bytes_out=`).  Exit codes: 0 answered, 1
findings, 2 usage
or an unknown or ambiguous target, 5 no semantic answer (the file does not analyze).  `refs` and `find` analyze every
package file that spells the name (in the std tree: every std file), so a first one over the compiler's own tree
takes about as long as a `charmi check`; through the daemon the next ones reuse the indexes.  `symbols` reads
declaration lines from the text alone (formatted code), every `.charmi` file under the PATHs, no analysis.  `status`
prints the standard library that answers.  The write verbs always run in process (`--daemon` is accepted and
ignored); `fix` with no PATH needs a `charmi.toml` here or above.

The daemon (opt in with `[daemon] enabled = true` in `$XDG_CONFIG_HOME/charmi/config.toml`, or `--daemon` on one
command) keeps each workspace's analyses and reference indexes warm.  An edited file keeps that state (its open
documents are re-read, the analyses that read it are redone); an added, removed or renamed `.charmi` file or a changed
`charmi.toml` starts the workspace afresh.  `charmi daemon status` counts both (`fresh states`, `states kept across an
edit`).  Its socket is in `$XDG_RUNTIME_DIR/charmi/` when that path is short enough for a unix socket (about 60
bytes), else in `/tmp/charmi-<uid as 16 hex digits>/`.

### `charmi code mcp`: the verbs as MCP tools

`charmi code mcp` is a [Model Context Protocol](https://modelcontextprotocol.io) server on stdio, so an agent harness
can call `find`, `refs`, `hover`, `doc`, `members`, `outline`, `symbols`, `diag`, `actions`, `status` and the write
verbs `fix`, `imports`, `rename`, `move` and `undo` without shelling out.  Register it in the project's directory
(paths are relative to the server's working directory), either with the harness's command (Claude Code):

```
claude mcp add --scope project charmi -- charmi code mcp
```

or with a `.mcp.json` entry:

```json
{"mcpServers": {"charmi": {"command": "charmi", "args": ["code", "mcp"]}}}
```

It speaks protocol revision 2026-07-28 (stateless: every request names the revision in `_meta`; `server/discover`
lists the versions) and, after an `initialize`, the earlier revisions 2025-11-25, 2025-06-18, 2025-03-26 and
2024-11-05.  A call runs the verb exactly as the command line does: the text content is the CLI's stdout (its stderr
follows as a second block), and a read verb also returns its `--json` records as `structuredContent`
(`{"status": 0, "records": [...]}`).  What the CLI exits 2 or more for (usage, unknown or ambiguous target, no
semantic answer) is a tool error with the CLI's message; a malformed call or an unknown tool is a JSON-RPC error.  A
tool's arguments are its table's parameters by name (`targets`, `in`, `dry_run`, ...; a `Words` parameter takes a
string or an array of strings); `stats: true` adds the counted work.  The write verbs edit files, as the CLI's do:
one transaction each, `dry_run` previews, `undo` restores; they say so in their description, and a harness should ask
before calling them.  `apply` and `q` read a script from stdin, which carries the protocol here, so they are not
tools.

The process keeps its analyses between calls and checks the disk before each: an edited file keeps the state (the
daemon's rule above), an added or removed `.charmi` file starts it afresh.  When the daemon is enabled and running the
calls go to it, as the command line's do.  The server exits when stdin closes.

## Lint levels: `[lints]`

`[lints]` of charmi.toml is the one place that sets how strict a package is.  Every command that analyzes the package
(`check`, `check --tests`, `build`, `run`, `test`, `package`'s builds, the language server and `charmi code diag`)
runs the built-in rules and the plugins' rules at these levels and fails on a `forbid` finding; none skips them.
Formatting is a lint: the built-in rule `unformatted` (group `style`, a warning by default) finds a file that `charmi
fmt`
would change, shows the diff and is fixed by `charmi fmt` (in the editor, by its quick fix).

```toml
[lints]
level = "forbid"             # every lint that is on is an error: the one-line "strict" switch
needless-return = "allow"    # a rule off ("allow"), a warning ("warn") or an error ("forbid" / "deny")
unformatted = "forbid"       # an unformatted file fails check, build, run and test (implied by level = "forbid")
pedantic = "warn"            # a group: opt-in groups are turned on this way
```

A rule's own setting wins over its group's, which wins over `level`.  `level` takes "warn" or "forbid"; it moves the
rules that are on (a rule that is off stays off).  Findings are warning X0102 or error X0101, identical in every
command;
`// fmt-allow: NAME` silences one place, `// fmt: ignore-file` a whole file (formatting included).  A misspelt name is
error X0104 with a "did you mean".  There is no other table for this (`[fmt]` keeps `plugins`,
`export`, `groups` and `limits`; `[fmt.rules]` is error X0104).

A clean file is remembered by its content (the build cache, namespace `fmt`, keyed by the text, the loaded rules and the
compiler; `CHARMI_NO_CACHE` turns it off), so a repeated build re-lints only the files that changed.  The formatter runs
once
per changed file.

## Lints in charmi.toml: file size and `unsafe`

Two package rules (in the `[lints]` and `[audit]` tables) run on **every** `charmi check`, `build`, `run` and `test`,
and in the language server, as errors.  Neither is on in a package that does not ask: `charmi new` / `charmi init` write
both.
Cargo's `[lints]` and `cargo deny` are the nearest tools; `go vet` has no such limit.

```toml
[lints]
max_file_lines = 1000        # a source file of the package over 1000 lines is an error

[audit]
deny_unsafe = true           # an `unsafe` block or `unsafe fn` outside `allow_unsafe` is an error
allow_unsafe = ["ffi", "net.http.*"]   # optional: dependencies and modules where it is fine (std always is)
```

`max_file_lines` (X0103) reports on the file's first line: "this file is 1,203 lines long; `[lints] max_file_lines`
of charmi.toml is 1000", with the help to split it into modules.  A generated table that cannot shrink takes
`// fmt-allow: too-long-file REASON` anywhere in the file; without the reason the comment silences nothing.  Only the
root package's own files count (not dependencies, not std).

`deny_unsafe` (F0002) names each site: "an `unsafe` block in module `main` is outside `[audit] allow_unsafe`", at the
`unsafe` keyword.  It is `charmi audit --deny-unsafe` run on every compile, with the same detection and the same
`allow_unsafe` entries (spec 7.6, "Audit policy"); std is always allowed, and so is a dependency or module listed.  A
`max_file_lines` that is not a whole number from 1, a `deny_unsafe` that is not `true` or `false`, or a `[lints]`
value that is not a string (other than `max_file_lines`) is `K0001`.

## Renames and moves

`charmi code rename` and `charmi code move` are the language server's rename and reference index behind a command, over
every
module file and Markdown ```` ```charmi ```` block under the given paths (default: the workspace or package here):

```
charmi code rename std.fs.Fs.write_file put_file      # MODULE.NAME[.MEMBER]: through an import
charmi code rename src/util.charmi:Point.x px         # FILE:NAME[.MEMBER]: a declaration of FILE's module
charmi code rename src/util.charmi:12:8 helper2       # FILE:LINE:COL: the symbol there
charmi code apply - <<'EOF'                           # many at once, planned together (one analysis per package)
rename std.fs.Fs.write_file put_file
rename std.fs.Fs.read_file get_file
EOF
charmi code move src/lexer.charmi src/front/lexer.charmi
charmi code move src/util.charmi:next src/shapes.charmi   # a declaration to another module
charmi code move --batch moves.tsv                         # many at once: DECL<TAB>DEST.charmi per line (or `apply -`)
charmi code move --keep-forwarders src/util.charmi:next src/shapes.charmi   # users untouched
```

- **Exact.**  Each file that spells the name is analyzed, and only occurrences that refer to the def are edited: a
  same-named other symbol is left alone; a shorthand field `P { x }` becomes `P { px: x }`.  A Markdown block is
  analyzed as a module beside its file; a block that mentions the name but does not analyze is listed, not edited.
- **Refused, nothing written**: the editor's checks (a keyword, a built-in type name, an extern function, a name in
  a macro's raw tokens), and a new name that is taken or would hide the def in any file that uses it.
- **One transaction**: `--dry-run` prints the diff (`--full`: all of it), `--check` exits 1 when edits are pending, a
  commit is compare-and-swap (a file that changed while planning: exit 4), and `charmi code undo` restores it.  The
  report counts the errors of the checked modules before and after (`errors 0 -> 0`) and names the transaction.
- **Verified before writing** (a rename): each analysis the plan came from is repeated in memory with the new
  texts as overlays (the same check `charmi code fix` makes), all at once; one with more errors than before
  refuses the rename and names the first new error, exit 1, nothing written.  A declaration move is verified the
  same way; a module move is checked after the commit and its transaction rolled back.  Verification is not optional.
- **Members of a constructed type** are found by the constructor's name (`std.collections.List.init_like`,
  `mem.Box.try_init`) and linked through every instance (`List(u8).init(..)`, `xs.init_like()`, `mem.Box(T).init`).
  A variant written `.Name` or through an inferred error set (`Fs.read_file.Error.Short`, the source type's
  variant) is linked too; a type's `Self` and a file naming it only through its module (`sdb.Error`, beside its
  own `DbError`) do not refuse the rename.
- **Not yet**: a name spelled in a macro's `quote` template (`fmt`'s `format.Formatted(..).init(args)`): the
  index does not link template tokens, so verification refuses the rename.  Edit the template by hand first,
  then rename: the expansions' errors that edit makes are gone after the rename, so the check passes.
- **Batch** (`charmi code apply -`, `rename TARGET NEW` and `move DECL DEST` lines on standard input; consecutive lines
  of one verb are planned and verified together, each run is one transaction): a line that names no def, or a NEW that
  is not beside OLD (a move), refuses the whole run with every such line.
- **`move`** rewrites each import of the module and of its items (`import lexer.Token` becomes `import
  front.lexer.Token`); when the last segment changes, the uses of the name a plain import binds are renamed too.
  A relative import of the module is refused.
- **`move DECL DEST.charmi`** (DECL as `rename` takes it: `charmi code move src/util.charmi:next src/shapes.charmi`)
  cuts
  the declaration with the comment (`///` and `//`) and `@attribute` lines right above it (not the file's leading
  comment), appends it to DEST (`pub(package)` added after its attributes when it was private; `pub` when DEST is in
  another package), and gives DEST the source's imports it uses and an `import` of each source item it uses (made
  `pub(package)` likewise, reported; a generic fn made visible gets the generic linear pre-check, and the report
  says so).  A fn of an `extern` block goes into an `extern` block of the same ABI at DEST (one per ABI and DEST);
  the source's block goes when its last fn does.  A name DEST declares already refuses the move and names the
  `charmi code rename` that clears it.  Each
  reference elsewhere imports it from DEST: `import src.mod.next` is rewritten, a qualified `util.next` becomes
  `dest.next` (a full path `a.util.next` becomes `a.dest.next`) and the file gets `import a.dest`, so no bare
  name can clash; a bare use gets `import a.dest.next`.  A DEST that does not exist is created (and removed again
  on a dry run or a refusal).  Markdown blocks are not edited by a declaration move.
- **`--keep-forwarders`** (a declaration move, or a batch): the source keeps `const NAME = dest.NAME` (with its
  docs and visibility; a fn with comptime or default parameters gets a wrapper fn that calls `dest.NAME`) and an
  `import dest`, and no user is rewritten: a split of a module that keeps its API.
- **`move --batch FILE`**: each line `DECL<TAB>DEST.charmi` (`#` comments), planned together against the files as
  they are and verified once.  Declarations that move together keep working: a moved one that uses another is
  given an import of it only when they go to different modules, and a reference inside a moved text is edited
  there.  A bad line refuses the whole batch with every such `FILE:LINE`.  Cost: one analysis per package, not per
  move; a file outside the source's package is looked at only when it mentions the source module's name.
- Not yet: `charmi.toml` paths, a file's `package` line, `workspace/willRenameFiles`.
- In the editor, rename edits the package's other files with the same occurrences (`maxReferenceFiles` bounds it;
  past the bound it refuses and names `charmi code rename`).
- Cost: one analysis per package that has a file spelling a name, from its entry module (every module whose `test`
  blocks it checks is indexed from it), one for the standard library's files (a document importing each), one per
  file no such analysis reached (a test file in no package), and as many again to verify; the summary counts
  them.
- **The tree's std**: the library is the `std` above the first PATH (else the working directory), as charmi
  finds its own above the working directory; `CHARMI_STDLIB` still wins.  So a rename in a worktree edits that
  worktree's `std`, whichever charmi runs it.

## Typed SQL in the editor

Inside std.db.orm's statement macros (`db.query { SELECT .. }` and the others) the language server completes and
explains SQL from the schema the macros check against: tables after `FROM` / `JOIN` / `INTO` / `UPDATE`, a table's
columns after `t.`, `$` parameters from the locals in scope, the functions the translator accepts and the keywords;
hover on a column, a table or a `$x`.  VS Code highlights the SQL with an injection grammar
(`editors/vscode/syntaxes/charmi-orm-sql.tmLanguage.json`, generated by `editors/vscode/scripts/gen_orm_sql_grammar.py`
from the server's lists; `tests/unit/test_orm_sql_lists.py` keeps both in step with the translator).  Details:
docs/std/30-typed-sql.md "Editor support".

## Fuzzing the front end

For work on Charmi itself.  `tools/fuzz/front.py` is a mutation fuzzer for charmi's lexer, parser, checker, formatter
and language server.  It
takes the Charmi files under `tests/run`, `docs/by-example` and `examples`, and mutates and recombines them: token
deletion and duplication, lines spliced in from another file or swapped, literals and operators swapped, a token
wrapped in thousands of parentheses, blocks or unary operators, unicode in strings, identifiers and comments, and
truncation.  Each input runs against four oracles:

| Oracle | Holds when |
|---|---|
| `check` | `charmi check` and `charmi fmt -` exit 0 or 1: no internal error (I0001, exit 2), no signal, no timeout |
| `idem` | on an input `fmt` accepts, `fmt(fmt(x)) == fmt(x)` |
| `same` | `fmt`'s output still parses and checks with the same diagnostic codes as the input |
| `lsp` | `charmi lsp --stdio` publishes diagnostics for the opened input and answers `textDocument/documentSymbol` |

```
./x build
./x run -- uv run python -u tools/fuzz/front.py --seed 1 --count 2000      # a campaign; exit 1 on a finding
uv run python tools/fuzz/front.py --seed 1 --print 40 > in.charmi          # input 40 of seed 1
./x run -- uv run python tools/fuzz/front.py --replay in.charmi            # the oracles on one file
```

Input N of seed S is always the same text, so `--seed S --start N --count 1` replays one input of a campaign.
Findings are deduplicated by signature (the oracle and the first failure line with numbers, names and paths
taken out); the first input with a new signature is shrunk by delta debugging (lines, then tokens) to a minimal
input with the same signature, and both go to `build/fuzz/front/<hash>/` (`input.charmi`, `min.charmi`,
`info.json`).  It uses `build/bin/charmi` (`--charmi` or `$CHARMI` choose another).  Each charmi
child has a 30 s timeout; run campaigns in chunks of a few thousand.

`tests/unit/test_fuzz_front.py` runs a fixed-seed campaign (100 inputs, 30 in the quick tier); a regression it finds
replays with
`--seed 20261116 --print INDEX`.

## Fuzzing the SQL parser

For work on Charmi itself.  The SQL parser and checker of `std.db.orm` run at compile time on macro tokens, so
`tools/fuzz/sql.py` feeds them
through the conformance runner (`tools/sqlconf`): a seeded grammar generator of valid SQLite (CTEs, windows, upsert,
RETURNING, every join, CASE, collations, deep nesting), token soup, and mutations of the generated and
`tests/sql` statements (delete, swap, duplicate, truncate, unbalanced quotes, huge literals).  Each statement is
checked against Python's sqlite3: a false accept is a bug, a false reject a gap (`--gaps`); an internal error or a
hung compile is a bug too.  Findings are minimized into `build/fuzz/sql/*.test`, ready for `tests/sql`.

```
./x run -- uv run python -u tools/fuzz/sql.py --seed 1 --count 200 --kind all     # input N of seed S replays
```

## Build steps: making what the program embeds

A program that embeds a directory another tool makes (a Vite or esbuild front end, generated assets) says how it
is made at the embed, and every command that compiles (`charmi check`, `build`, `run`, `test`, `package`) makes it
first, only when needed:

```
const WEB = @embed_dir("../web/dist", build = "bun run build")
```

Without it, a Makefile runs `make web` before `charmi build`, and a stale `dist` is embedded silently.  With it, `charmi
build` is enough.

- The command runs with `sh -c` in the directory's parent (`web/`), with the compiler's environment, and prints
  `Building web/dist (bun run build)` on standard error when it runs.
- It runs when its inputs changed or its output is missing or empty.  Inputs default to the files git tracks or
  would track in `web/` (so `.gitignore`d files never count; without git, every file but `.git`); the output,
  `node_modules` and a top-level `target/` never count.  `inputs = ["src", "index.html", "*.config.ts"]` names
  them instead (paths and globs below `web/`; a git-ignored file named there counts).  `env = ["VITE_API"]`
  adds variables whose values the output depends on.  The program's `--version` and the command itself are part
  of the key too.  Contents are hashed; modification times are never read.
- The key it last ran with is kept in the build cache (namespace `step`); `CHARMI_NO_CACHE=1` runs every step on
  every compile.
- `charmi watch run` reruns the command when a file in the package changes; the step runs again only if its key
  changed.
- Root package and workspace-member steps run automatically.  External dependencies' build steps (both
  `[[build.step]]` and `@embed_dir(..., build = ...)`) are refused by default with `K0206` unless explicitly
  allowlisted in the root manifest's `[build] allow_dep_steps = ["dep_name"]` (or `[workspace.build]
  allow_dep_steps = ["dep_name"]` in a workspace root).  All build-step output and input paths are confined to
  the owning package directory (rejecting `..` escapes and external symlinks).  A generator's child compile
  (`[[build.generate]]`) runs no steps.
- Errors (`K0206`) point at the `@embed_dir` call: a failing command with the end of its error output, a
  program not on `PATH` with how to install it (`bun`: https://bun.sh), an output the command did not make.
- The language server never runs a step; it shows a note at an embed whose step would run.
- A step no embed consumes goes in charmi.toml, on the same engine:

  Its default inputs are the package's files (git's view), so name `inputs` to keep a `.charmi` edit from
  running it again.

  ```toml
  [[build.step]]
  run = "./scripts/version.sh"   # run in the package's directory
  out = "gen/version.txt"        # relative to charmi.toml
  inputs = ["scripts", "VERSION"]
  env = ["GIT_SHA"]
  ```

**Cached, not sandboxed.**  A step can read and write anything and use the network; only its declared inputs and
variables decide whether it runs again.  Undeclared dependencies (a global tool upgrade other than the program's
`--version`, a program under `node_modules`, a file outside its directory) are not seen: name them in `inputs` or
`env`.  A step is stopped after
30 minutes.

## Generators and fetched inputs

A `[[build.generate]]` generator turns data files into Charmi modules at build time, in the comptime evaluator
(spec 7.6 "Generators" has the full rules):

```toml
[[build.generate]]
name = "words"
module = "gen.words"              # a module of the package with `pub fn generate(comptime input: GenInput) void`
inputs = ["tags/**/*.json"]       # only what the generator enumerates
```

```charmi
// src/gen/words.charmi
import std.build.gen
import std.meta.text

pub fn generate(comptime input: gen.GenInput) void {
    comptime {
        var total: usize = input.read("data/words.txt").len     // any file of the package, by name
        for f in input.files { total += f.data.len }             // the files `inputs` matched
        gen.write("sizes.charmi", text.fmt("pub const TOTAL_BYTES: usize = {}\n", total))
    }
}
```

The program then says `import sizes` and reads `sizes.TOTAL_BYTES`.

**Reads are tracked, not listed.**  `input.read("data/x.json")` reads any file of the package (below `charmi.toml`'s
directory, never outside it), as does a plain `@embed_file` in the generator's modules, and every file a run reads is
recorded with its hash in the cache entry, as every `.charmi` file it imports is: an edit to one runs the generator
again, an edit to anything else does not.  `inputs` is needed only for the files a generator enumerates
(`for f in input.files`, globs such as `tags/**/*.json`); adding or removing a matching file runs it again.

**Fetched inputs: `[[build.fetch]]`.**  A large file a program needs at build time (a data set, a vendor's release
archive) is named by URL and SHA-256 instead of being checked in:

```toml
[[build.fetch]]
name = "dataset"
url = "https://example.com/releases/data.zip"
sha256 = "..."
```

- Every compiling command streams it to a temporary file in the fetch cache while hashing with
  `std.crypto.hash` (SHA-256), verifies the digest, and atomically renames it to
  `$XDG_CACHE_HOME/charmi/fetch/<sha256>`.  Subsequent builds never use the network for it again; a mismatch or
  interrupted download removes the temporary file and fails (`K0207`) without leaving a cache entry.
  `--offline` and the language server never download: a missing or corrupt entry fails with `K0207` naming the
  command that fetches it.
- A generator reads it with `input.fetched("dataset")`; `@embed_file(fetch = "dataset")` embeds it.  The hash is
  the key, so a cached build is deterministic and offline, and changing `sha256` re-runs the generator.
- Downloads use `std.http.client` (`http://` and `https://`) with a default size limit of 500 MiB (configured via
  `CHARMI_FETCH_MAX`, `[build] fetch-limit`, or `[workspace] fetch-limit` in MiB; `0` disables the limit).
- By default, private, loopback, and link-local addresses are denied for the initial URL and every redirect (SSRF
  protection).  For a local mirror, pass `--allow-host HOST` (repeatable) or set `CHARMI_ALLOW_HOSTS=HOST,...`;
  this grants only the IP addresses that `HOST` resolves to (not loopback plus the whole LAN; cloud metadata
  endpoints remain blocked).

**Large embeds.**  `@embed_file` has no size cap (the bytes are streamed into the pool once and indexing does not
copy them), so a generator can read a large archive itself instead of a staged subset.  The comptime evaluator has a
4 GiB memory cap (C0002) and native `json.parse`, inflate and zip central-directory helpers.

## `charmi.lock` and the toolchain

`web = "toolchain"` means "follow the toolchain's copy".  Every first-party package (`errors`, `image`, `linalg`,
`pdf`, `wasm`, `web`) is shipped this way: `pdf = "toolchain"`, `charmi add pdf`; any other `"toolchain"` name is
`K0001`.
Unlike Go's standard library (implicit imports with no manifest entry or lock) or Cargo (crates fetched from a
registry),
toolchain dependencies appear explicitly in `[dependencies]` and resolve from the installed `charmi` without fetching,
avoiding version skew with `std` while still letting `[patch]` override them locally.  After a compiler install the lock
names the old
toolchain; every command (`check`, `build`, `run`, `test`, `package`, ...) re-records the entry's `toolchain`
(the compiler's first 12 digits) and prints `note: charmi.lock: web now follows toolchain <id>`.  Commit the
changed lock.  Nothing else in the lock changes, so it stays deterministic.  `charmi package --locked` (what CI
uses, like Cargo's `--locked`) refuses instead: `K0101`, naming the recorded and the running toolchain, lock
untouched.  Pinned git and path dependencies are never re-recorded: `charmi fetch --locked` fails with `K0202`
when the lock would change.

The first-party packages in the charmi repository (`pkg/NAME`) commit their own `charmi.lock`, written by
`charmi pkg fetch --manifest-dir pkg/NAME`: it lists their toolchain dependencies (`errors` needs `web`), and the
landing gate runs `charmi pkg verify` on each.  An app never reads those locks: it depends on `pdf = "toolchain"`
(`charmi add pdf`), its own `charmi.lock` records the toolchain, and the package's sources come with the installed
compiler.

## Where the time goes: `--timings`

`charmi check --timings` (also `build`, `run`, `test`) prints, on stderr, where each compile's time went: the
stages slowest first, in seconds and percent of the whole, then `sema`'s steps, its ten slowest function bodies
and its ten slowest modules.  A body's time includes what it checks on demand: the generic instances it makes,
the comptime calls it evaluates and the callee bodies sema needs first.

```
$ charmi check --timings --no-cache
timings (wall clock):
  sema                                                80.540 s  75.9 %
  borrow                                               2.583 s   2.4 %
  parse                                                1.235 s   1.2 %
  ...
  total                                              106.122 s 100.0 %
  sema, by step:
    bodies                                            71.902 s  67.8 %
    ...
  sema, the slowest function bodies (with what they check on demand):
    api.handle                                         9.120 s   8.6 %
  sema, the slowest modules (their functions' bodies):
    api                                               20.311 s  19.1 %
```

A cache hit compiles nothing, so its table is the replay alone: add `--no-cache` to time a compile.  The times are
wall clock, so a loaded machine inflates them; compare runs on the same machine.  `CHARMI_PHASE_TIMES=FILE` is the
machine-readable form (a JSON line per compile with the stage times and the cache and work counters, `=-` a raw
table), for scripts and the compiler's own tests.

## How much stack each entry needs: `--stack-report`

`charmi build --stack-report` (also `run`, `test`) prints, on stderr, the static worst-case stack bound that
P0202 checks, for every entry: `main` (shown as its start-up entry, `charmi:env_start`), and each thread or fiber spawn
site with the closure it starts.  Each row
gives the bound (the frames of the object LLVM emitted along the call graph's deepest path, plus the reserves
of spec 5.5), the stack the entry gets (`--main-stack`, the spawn's `stack_size`) and the deepest path, naming
each recursion (bounded by its `@recursive` count) and the extern it ends in.  An indirect call counts every
type-compatible address-taken function.  The report turns the build cache off: code generation makes it.

```
$ charmi build --stack-report app.charmi
stack report: each entry's worst-case stack bound, of the stack it gets, and its deepest path
  main `charmi:env_start`: 21440 bytes (about 21 KiB) of 8388608 bytes (8 MiB)
    path: charmi:env_start -> main -> std.thread.spawn(F = {closure@app.charmi:8:54}, stack_size = 65536) -> ... -> extern sysconf
  thread `{closure@app.charmi:8:54}` spawned at app.charmi:8:54: 5384 bytes (about 5 KiB) of 65536 bytes (64 KiB)
    path: {closure@app.charmi:8:54} -> mid -> leaf
```

Pick a spawn's `stack_size` from it: the bound plus headroom.

`charmi check` does not report P0202: frame sizes exist only after LLVM has generated machine code, and no sound
estimate is available before it (inlining, stack coloring and the optimization level change every frame).  To see
P0202 without linking, run `charmi build --emit-obj OUT.o` (code generation and the stack stage, no link); `test`
and `build` always report it.

## charmi explain

`charmi explain CODE|NAME...` says what a diagnostic code means: `charmi explain T0001` (any case), `charmi explain
type-mismatch`.  A code is a letter (the checker that reports it) and four digits (block, number); every code has a
kebab-case name.  It prints the code's name, severity, family and summary, then, for a code whose diagnostics end
with `= for more: charmi explain CODE`, the long explanation: what it means, an example, the fix and the spec
section.  Any other word lists the codes whose name or summary holds it (`charmi explain borrow`), and `charmi
explain` alone lists every code.  A word that matches nothing is an error that offers the codes it is nearest to,
by text or by name (`charmi explain t9001`, `charmi explain type-mismach`: `did you mean T0001 (type-mismatch)?`).
Exit status: 0, or 1 when a word matches nothing.

## The other commands

`charmi help` lists every command and `charmi help CMD [SUBCMD]` its options (the same as `charmi CMD --help`);
this is what the commands not covered elsewhere do.  Without a FILE a command works on the package around the current
directory (the nearest `charmi.toml`).

Every command reads its words with `std.cli` (docs/std/22-command-lines.md), from one struct per command: an
unknown command or option names the nearest known one, a usage error prints the error, the command's usage line and
`For more information, try `--help`.` and exits 2, `--help` exits 0.  The forms are the library's: `--flag VALUE`
or `--flag=VALUE`, `-O2`, `-O 2` or `--opt-level 2` (levels `0`..`3` and `s`), `--leak-check` or
`--leak-check=all` (the value only after `=`), a repeatable flag given once per value (`--link-arg`,
`--debug-prefix-map`, `--option`, `--features A,B`), and `run [FILE] [-- ARGS]...`: the program's arguments are
the words after `--`, and `charmi run -- ARGS` runs the package.  A built program names its source files without
the checkout's place, as Go's `-trimpath` does by default: `src/main.charmi` for the package's own files,
`std/diff.charmi` for the standard library's, `ID@VERSION/src/lib.charmi` for a dependency's (in trap messages and
`-g`'s debug information, whose compilation directory is `.`), so a build is the same bytes in any directory.
`--debug-prefix-map FROM=TO` rewrites those names as written, the last matching rule winning: `.=DIR` names the
package root `DIR` as the compilation directory, `std=/opt/charmi/std` the standard library's directory.  `charmi version`, `--version` and `-V` print
the version.

- **`charmi fmt [--check] [--list] [--rule FILE]... [--examples] [--error-format=human|short] [FILE|DIR|-]...`**
  formats files in place (`-`: standard input to standard output), or every `.charmi` file of the package.  `--check`
  writes nothing, prints a diff and exits 1 if a file would change; `--list` lists the rules; `--rule` and `--examples`
  are the plugin tools above.  A file with `// fmt: ignore-file` as its first or last line is skipped.  Exit status:
  0 formatted, 1 unformatted (`--check`) or a syntax error or a `forbid` finding, 2 usage, I/O or internal errors.
- **`charmi watch [CMD [ARGS...]]`** runs `charmi CMD ARGS` (`check` by default: `charmi watch test --filter
  parse`, `charmi watch run -- --port 8080`) again each time a file below the current directory changes, but not
  `target/`, hidden files and directories (`.git/`) or editors' backups (`*~`, `*.swp`); a burst of saves is one
  run.  Every word after `watch` is `CMD`'s, and the command line is checked before anything runs, so a typo is
  refused at once with the nearest command or flag.  A change while `run` or `test` runs stops it (and what it
  started) and starts it again; the other commands finish first.  On standard error it prints `[Running charmi
  CMD]`, `[Finished: ok]` (or `failed (exit N)`), `Waiting for changes...` and `[Run N, changed PATH]`.  Ctrl-C
  stops the run and the watch (status 130).  Idle, it costs nothing (inotify on Linux, kqueue on macOS).
- **`charmi fuzz [NAME] [FILE...|DIR] [--cases N] [--time SECS] [--seed S] [-j N] [--filter TEXT]... [--json]`**
  builds the program's `fuzz` blocks (`fuzz "name" (n: u32) { .. }`, with `import std.testing`) and runs them until a
  counterexample fails, `--cases` or `--time` is reached, or Ctrl-C.  Failing inputs are saved under
  `fuzz/corpus/NAME/HASH.bin` and replayed first.  It reports the cases, cases per second and the corpus size.
  `charmi test` also runs each `fuzz` block briefly (`--fuzz-cases N`, `--fuzz-time S`).
- **`charmi audit [FILE|DIR|std] [--format=human|json] [--deny-unsafe] [--deny-audited] [--require-safety]
  [--include-std] [--no-tests]`** lists every `unsafe` block and `unsafe fn` and the FFI surface (extern functions,
  `@link`, `@export`, `@audited` functions, linker arguments, C sources, system libraries, generators), per package;
  only the front end runs.  `--deny-unsafe` makes an `unsafe` outside `[audit] allow_unsafe` of `charmi.toml` an error
  (F0002), `--deny-audited` the same for an `@audited` function (F0004), `--require-safety` an `unsafe` without a
  `// SAFETY:` comment (F0003).  `--format=json` writes one JSON document (`version`, `ok`, `groups`, `sites`, `ffi`,
  `violations`).
- **`charmi doc [std|DIR] [--open] [--private] [--text] [-o DIR] [--stdlib DIR]`** writes the package's documentation and the standard
  library's as HTML into `target/doc/` (`index.html`): every public item with its signature and its `///` comment as
  Markdown, a module's doc being the file's leading `//` comment.  `--private` adds private items.  `--text` prints
  the same as text (signatures, then the comments) to standard output instead, for a terminal or an agent.  A link
  ``[`Name`]`` in a comment names an item of its module, an enclosing type or a full path; a link that names nothing and
  a code block that is never closed are warnings on standard error.  Output is ordered by item name and is the same
  bytes for the same sources.  Code blocks in
  `///` comments are compiled and run by `charmi test` (write ```` ```text ```` for one that is only shown).
- **`charmi man [CMD] [--raw]`** builds the package with `--emit-artifacts` and shows the man page the program
  generated (`std.cli.parse` in `main` emits it); `--raw`, or output that is not a terminal, prints the roff source.
  Without `std.cli.parse` it fails with that hint.
- **`charmi bindgen HEADER [-o OUT.charmi] [--target TRIPLE] [--clang-arg ARG]... [--allow REGEX]... [--block REGEX]...
  [--link LIB] [--pub]`** writes `extern "c"` declarations, `@repr(c)` types and constants for a C header through
  libclang (to `OUT`, else standard output).  Every type the bound declarations reach is bound too; what Charmi cannot
  express is skipped with a `// skipped:` comment.  The bindings are raw: every call is `unsafe`.
- **`charmi target list|add TARGET|remove TARGET`** manages cross-compilation targets: the C runtime and SDK of
  each (`x86_64-linux`, `aarch64-linux`, `aarch64-macos`, `wasm32-wasi`).  `--target` installs a missing one on first
  use; `CHARMI_NO_AUTO_TARGET=1` requires `charmi target add`.
- **`charmi cache dir|stats|verify|clean [--dry-run]`** shows, checks and empties the build cache
  (`$XDG_CACHE_HOME/charmi`; limit `CHARMI_CACHE_MAX`, default 10G).  `charmi clean [--dry-run]`, in the package's
  directory, removes `target/` and nothing else (`--dry-run` only says what would go).  `--no-cache` (or `CHARMI_NO_CACHE=1`) turns the cache off for one command and `--explain-cache` says why
  a compile missed.
- **`charmi tree`, `query`, `update`, `fetch`, `vendor`** work on dependencies.  `tree [-p NAME] [--depth N]
  [--features] [--outdated] [--why NAME] [--json]` prints the dependency tree from `charmi.lock` and the package cache
  (no network).  `query members|deps|rdeps NAME|why NAME|affected [REV]` prints the workspace's package graph, one name
  per line (`--json`); `build`, `check`, `run` and `test` take `--affected[=REV]` to work on the members a change
  reaches.  `update [NAME...]` moves tag and branch dependencies to their current commits (`--dry-run`), `fetch
  [--locked] [--offline] [--verify]` downloads them and writes `charmi.lock`, and `vendor [DIR]` copies them into
  `vendor/`, which builds then use without the network.
- **`charmi pkg fetch|update|verify|vendor|tree|add|remove`** is the same set under one command, with the security
  rules written down: a package is read from `git archive` into memory, its entries are checked (no absolute path,
  `..`, `.`, backslash or NUL in a name; no symbolic or hard link, device or FIFO; limits on files and bytes) and the
  `sha256:` hash of its files (sorted by path: name, executable bit, bytes) must equal the lock's before one byte is
  written, into a fresh directory renamed into place (files `0444`).  A tag that now names another commit than the
  lock records is an error (`update` re-pins); `--locked` fails when the lock is missing or would change, `--dry-run`
  writes nothing, and `verify` is `fetch --locked --offline --verify`: the lock and a rehash of every cached file
  must agree.  `--offline` fails closed on anything not in the package cache (`--package-cache DIR`, default
  `$XDG_CACHE_HOME/charmi/pkg`).  `git` is run with an argument vector (no shell), `--` before addresses, only the
  `file`, `https` and `ssh` transports (`--insecure-transports` adds `git` and `http`), no prompts, and a credential
  is never sent to another host after a redirect.  Only `fetch`, `update`, `add` and `remove` write `charmi.lock`
  (and only when its bytes change).  `add DEP` takes a directory, `REPO@VERSION`, or `REPO` with `--tag`, `--rev` or
  `--branch`; `REPO` alone takes the repository's newest release tag (`vX.Y.Z`, no pre-release) as a caret
  requirement, `REPO@vX.Y.Z` (or `tag = "vX.Y.Z"` for an address with a scheme), as `cargo add` does; `remove NAME`
  drops a one-line entry of `[dependencies]`.  A `rev` is a commit by its hash prefix, never a tag or branch spelled
  like it, and a `tag` or `branch` is looked up only as that kind of ref.  First-party dependencies record the
  running toolchain (`toolchain = "<12 hex digits>"`); a lock that differs only there is current, so `verify` and
  `fetch --locked` pass and print the note, and `fetch` writes the new identity.
- **`charmi toolchain show|pin`** prints this compiler's identity and the workspace's pin, or writes the identity as
  `toolchain = "..."` into the root `charmi.toml`.  A pin that is not the running compiler is a warning on every
  command, an error with `--locked-toolchain` or `CHARMI_LOCKED_TOOLCHAIN=1`.
- **`charmi debug WHAT [FILE...]`** prints the compiler's internal views of a file or package: `tokens`, `ast`,
  `modules`, `test-modules`, `hir`, `cir`, `cir-lowered`, `llvm-raw PATH`.
- **`charmi gdb`, `charmi lldb`** start the debugger with Charmi's pretty-printers loaded (docs/debugging.md).
- **`charmi new PATH`, `charmi init [PATH]` `[--lib] [--name NAME] [--no-git]`** make a package that builds, runs,
  tests, formats and lints clean as it is: `charmi.toml` (the name, `version = "0.1.0"`, `[lints] max_file_lines =
  1000`, `[audit] deny_unsafe = true`), `src/main.charmi` (a program and its test) or, with `--lib`,
  `src/NAME.charmi` (a library module and its test; `-` in NAME is `_`), `.gitignore` (`/target/`) and a git
  repository unless the directory is inside one already, git is missing or `--no-git` is given.  `new` makes the
  directory PATH and refuses one that exists; `init` works in an existing directory (`.` by default) and
  overwrites no file.  The name is the directory's unless `--name` says otherwise.
- **`charmi completions bash|zsh|fish`** prints the shell's completion script for every command and flag
  (`charmi completions bash >> ~/.bashrc`; zsh: into a file named `_charmi` on `$fpath`; fish: into
  `~/.config/fish/completions/charmi.fish`).
- **`charmi lsp [--stdio] [--log-file PATH]`** is the language server (docs/lsp.md); editors start it.

## Job budget

For work on Charmi itself.

- `CHARMI_CI_JOBS` is honored everywhere a `-j` or shard count is picked (`./x gate`, `run_tests.py`, shards);
  `-j` and `CHARMI_TEST_JOBS` still win.

## Checking the tests: `charmi check --tests`

`charmi check` checks the program; test files that nothing imports (`*_tests` files, `tests/`) are not in it, so a
rename that misses one passes.  `charmi check --tests` type-checks the whole package scope, tests included, in one
front-end pass: no CIR checks, no code generation, no link, so it is a fraction of `charmi test --no-run`'s time and
memory.  Its diagnostics are `test`'s (same codes and spans, `--error-format`, `--json`).  It does not report
linearity, borrow or range errors inside test bodies; `charmi test --no-run` does.  A workspace library member's
`charmi check` takes this path too.

## Model checking with TLA+

For work on Charmi itself.  Concurrency and protocol designs (std.sync channels and select, the dev build's
concurrency) have TLA+ specs in `specs/tla/<area>/`, each with a README mapping the spec to the code.

- Install (user-local, no sudo): `./x tla install` runs `tools/tla/install.sh`, which fetches pinned, sha256-checked
  tla2tools.jar v1.8.0 (TLC, SANY, PlusCal; MIT) and Apalache 0.63.0 (Apache-2.0) into `~/.local/opt/charmi-tla`,
  and a Temurin JDK 21 when no JDK 17+ is found.  These
  are developer tools: nothing is vendored into or linked by Charmi.
- Check: `./x tla check SPEC.tla [--cfg CFG] [--workers N] [--heap 4g] [--timeout S]` runs TLC on every
  `SPEC_*.cfg` next to the spec (or `--cfg`), 4 workers and a 4 GB heap by default; one verdict
  line per model, and on a violation the trace with only the variables each step changed.  `--apalache --length N`
  runs Apalache instead (it needs type annotations).  `./x tla sany SPEC` parses; `./x tla pcal SPEC` translates
  PlusCal.  Full output: `build/tla/<model>.log`.

## Git or jj: `tools/vcs.py`

For work on Charmi itself.  Every script reaches the version control through one helper, so it runs the same in a git
checkout and in a
colocated jj (Jujutsu) checkout: `tools/vcs.py` (Python: `import vcs`; CLI: `python3 tools/vcs.py [-C DIR] OP`) and
`tools/coord/vcs.sh` (shell: `. "$S/vcs.sh"`, then `vcs OP`).  It picks jj when the checkout root has `.jj/` and `jj`
is on PATH, else git; `CHARMI_VCS=git|jj` overrides.

- **Reads** (`rev`, `head`, `is-ancestor`, `merge-base`, `changed`, `show`, and `vcs git ARGS` for any other
  plumbing such as `cherry` or `merge-tree`) are git on the shared `.git`, which a colocated jj repo keeps.  In a jj
  workspace (no `.git` of its own) `HEAD` in an argument means the workspace's head commit.
- **Mutations** in jj mode are jj commands, used the jj way: `worktree-add` makes a workspace (`<repo>-ws-<name>`)
  whose change is described first; `commit` is `jj commit` plus `jj bookmark set`; `merge` is `jj new A B -m`, one
  two-parent merge per branch (a first-parent bisect then names the branch), touching no working copy; `rebase`; `push` sets
  one
  bookmark and runs `jj git push --bookmark` (never `--all`); `fast-forward` needs no clean tree and no stash.
  `undo` and `op-log` recover.  jj runs no git hooks, so `commit` and `merge` check the message themselves.
- **Conflicts** never abort in jj: a conflicted merge or rebase is kept and `vcs conflicts [REVSET]` lists it, to be
  resolved in place (`jj new <change>`, fix, `jj squash`).  git mode keeps git's behaviour: the merge or rebase is
  aborted and reported.
- Scratch checkouts a tool owns outright are git worktrees in both modes
  (`git_worktree_add`).

Tests: `tests/unit/test_vcs.py` runs every operation in a temp git repo and a temp colocated jj repo.

## Profiling

Every binary charmi builds is profiler-ready, in `dev` and `release` alike: each function keeps a frame pointer
(LLVM `"frame-pointer"="all"`, as LLVM-libc is built), carries unwind tables (`uwtable`, `.eh_frame`), and the
link keeps `.symtab` (readable names such as `charmi.parse` and `charmi.main.{closure#4}`; nothing is stripped
unless you pass `--strip-all` through the link arguments).  Stacks therefore cross fibers and the libc startup.

```
perf record -g ./target/release/app && perf report --no-children      # frame-pointer stacks, no flags needed
samply record ./target/release/app                                    # opens the Firefox Profiler
charmi build --release -g                                             # add DWARF: source lines in perf/samply
perf report --no-children -g caller,0.5,callee,function,percent,srcline
```

`-g` is full DWARF; without it you get function names but no lines.  `perf record --call-graph dwarf` also works
but is heavy; prefer `-g` (frame pointers).  Inlined functions show as their caller unless `-g` is given.  There
is no `charmi run --profile`: `perf`/`samply` already take the binary as an argument, and a wrapper would only hide
which tool and options were used.  Frame pointers cost a register and a push/pop per non-leaf function, the price
Go, Fedora and Ubuntu pay for working profiles by default.

## Packaging services: `charmi package`

`[package.service]` in `charmi.toml` makes `charmi package` write a hardened `Type=notify` systemd unit (`NAME.service`,
`Documentation=man:NAME(1)` followed by `[package] homepage` when set, `TimeoutStopSec=90s`, a dynamic user,
`StateDirectory=` and `LogsDirectory=`, `ConfigurationDirectory=<pkg>` when `[package.dist] etc` is non-empty, systemd
credentials; the full key table is in `compiler/src/dist/`).  A service that sets `listen` also gets
`NAME.socket`, which is how a redeploy drops no request:

- `NAME.socket` (`ListenStream=` the `listen` address; a bare port is `127.0.0.1:PORT`) owns the listening socket.
  `NAME.service` has `Requires=`/`After=NAME.socket`.  On macOS, `share/NAME/NAME.plist` emits `<key>Sockets</key>`
  with a `Listeners` socket entry from `listen` and `<key>ExitTimeOut</key>` from `stop_timeout`.  `std.http` (and
  `service.bind_tcp` / `svc.listen_tcp`) finds the socket systemd passes (`LISTEN_FDS`, `std.service.listen_fds`) or
  launchd passes (`launch_activate_socket("Listeners", ...)`, `std.service.launchd_sockets`) and serves on it instead of
  binding, with no app code.
- **Readiness, watchdog, restart policy, and graceful stop**: `[package.service]` defaults to `kind = "notify"` (opt
  out with `kind = "simple"` or `"oneshot"`).  `http.serve` (and `serve_with*`) sends `READY=1` after binding,
  `WATCHDOG=1` automatically when `WatchdogSec=` is set (`watchdog = "30s"`), and `STOPPING=1` on `SIGTERM`/`SIGINT`;
  custom servers use `app.service(&env)` (`std.service.Lifecycle`) for the same protocol plus `svc.extend_stop(dur)`
  (`EXTEND_TIMEOUT_USEC`) during long saves.  `stop_timeout` (default `"90s"`) sets `TimeoutStopSec=` on systemd and
  `ExitTimeOut` on macOS launchd; `restart_delay` (default `"5s"`) sets `RestartSec=` plus `StartLimitIntervalSec=60s`
  / `StartLimitBurst=5` on systemd, `ThrottleInterval` on launchd, and `sc.exe failure` delay on Windows so a bad
  config cannot crash-loop fast; `open_files` sets `LimitNOFILE=` on systemd and `NumberOfFiles` on launchd;
  `socket = false` omits `NAME@.socket` and its `After=` ordering for apps that do not use socket activation.
  Outside systemd (`$NOTIFY_SOCKET` unset: macOS, Windows, terminals), readiness, watchdog and extend-stop calls are
  no-ops.
- **Hardening defaults and opt-outs**: generated systemd units enable `DynamicUser=yes`, `NoNewPrivileges=yes`,
  `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `PrivateDevices=yes`, `ProtectKernel*`,
  `RestrictNamespaces=yes`, `RestrictRealtime=yes`, `RestrictSUIDSGID=yes`, `LockPersonality=yes`,
  `SystemCallArchitectures=native`, `CapabilityBoundingSet=`, `StateDirectory=`, and `LogsDirectory=` by default.
  Opt out per key in `[package.service]`: `hardening = false`, `user = "NAME"|"root"`, `state = false`, `logs = false`,
  `protect_system = "full"|"yes"|"no"`, `protect_home = "read-only"|"tmpfs"|"no"`, `private_tmp = false`,
  `private_devices = false`, `no_new_privileges = false`, `capabilities = ["CAP_NET_BIND_SERVICE"]`,
  `read_write_paths = ["/path"]`.
- **Man page, default config, `[package.dist] etc`, and completions**: `@cli.app` programs automatically emit
  `share/man/man1/NAME.1` (flags, environment variables, config layering and instances; referenced by
  `Documentation=man:NAME(1)`), `etc/NAME/FILE.toml` (every config field with its doc comment and commented-out
  default, a `%config(noreplace)` file in `.rpm`, in `.deb` a default under `usr/share/NAME/etc-defaults/` that
  `postinst` copies to `/etc` only when absent (never a dpkg conffile: an upgrade over an edited file must not prompt;
  `purge` removes it), and via `pkgetc.install` in Homebrew), and bash/zsh/fish
  completions.  `[package.dist] etc = [...]` stages additional conffiles under `etc/NAME/`, staging each string
  entry by its basename (e.g. `"data/dist/app.toml"` -> `etc/NAME/app.toml`) and accepting `{ src = "...", dst = "..."
  }`
  for an explicit destination below `etc/NAME/` (overriding a generated file at the same path when desired),
  and adds `ConfigurationDirectory=NAME` (or `[package.dist] name`) to the generated systemd unit when non-empty.
- **Inspecting staged files (`--show`, `--json`)**: `charmi package --show PATH` prints one staged manifest/generated
  file (such as `lib/systemd/system/NAME.service`) to stdout without building the binary; `charmi package --json`
  (also with `--dry-run`) emits NDJSON `staged` events (`target`, `path`, `size`, `source`, `kind`) for every staged
  file before `artifact` and `finished` events.
- **No hand-written service files**: `charmi package` refuses hand-written `.service`, `.socket`, `.target`, launchd
  `.plist`/`.plist.in`, and Windows `*-service.cmd` files in `[package.dist] include` or staged artifacts, and warns on
  checked-in copies under `deploy/`, `packaging/`, `systemd/`, etc., printing the equivalent `[package.service]` TOML.
- An upgrade (`dpkg -i`, `rpm -U`) restarts only the service.  The socket stays up, so connections made during the
  swap wait in the kernel's backlog and are served by the new version.  The first upgrade from a package without the
  socket stops the old service (it holds the port), enables and starts the socket, then starts the service.

### Instances: `[package.service] instances = true`

One program, several configurations (`NAME --instance I`).  The key replaces
`NAME.service` by a template and a target, and each platform gets its own backend:

| Target | Written | Install an instance |
|---|---|---|
| Linux (.deb, .rpm, tarball) | `lib/systemd/system/NAME@.service` (`ExecStart=` `--instance %i`, `StateDirectory=` and `LogsDirectory=` `NAME/%i`, `EnvironmentFile=` `NAME.env` and `%i.env`, `PartOf=NAME.target`), `NAME.target`, and `NAME@.socket` | `NAME service install I` (or `systemctl enable --now NAME@I`) |
| macOS | `share/NAME/NAME@.plist.in`: a LaunchDaemon with `INSTANCE` where the instance goes: `Label` `[LABEL.]NAME.INSTANCE`, `ProgramArguments` `NAME --instance INSTANCE`, `KeepAlive` (restart after a failed exit), logs in `/Library/Logs/NAME/INSTANCE/` | `NAME service install I` (writes the plist and runs `launchctl bootstrap`) |
| Windows (zip) | `share/NAME/NAME-service.cmd` around `sc.exe`: service `NAME-I` under the virtual account `NT SERVICE\NAME-I`, automatic start, restart 5 s after a crash twice and then every minute, state in `%ProgramData%\NAME\I` | `NAME service install I` (or `NAME-service.cmd install I`; `uninstall I` removes it) |

- The package enables nothing, the template and the target included.  An upgrade (`dpkg -i`, `rpm -U`) runs
  `systemctl try-restart NAME.target`, which restarts the running instances through `PartOf=` and starts none; removal
  stops `NAME@*.service` and `NAME@*.socket`.  `systemctl restart NAME.target` acts on all instances.
- `listen` (and `ports`) are refused with `instances = true`: one address cannot serve every instance.  Each instance
  sets its own in `/etc/NAME/I.toml`; for socket activation `NAME@.socket` is staged and `NAME service install I` writes
  the per-instance drop-in `NAME@I.socket.d/listen.conf` from the instance config's `listen`/`port` (and on macOS sets
  `<key>Sockets</key>` on the instance plist for `launch_activate_socket`).  The Windows SCM has no socket activation.
- `@cli.app` programs expose `NAME service install|uninstall|list [INSTANCE]` (`--instance I`, `--user`, `--system`,
  `--label PREFIX`, `--listen ADDR`, `--memory-max SIZE`, `--tasks-max N`, `--dry-run`; add `@cli.app(service)` or
  `label = "com.example"` to also list `service` in `--help`, the man page and completions).  On Linux it installs
  user or system units, per-instance socket (`listen.conf`) and resource-limit (`limits.conf`: `MemoryMax=`,
  `TasksMax=`) drop-ins, enables `NAME.target` (instance units also carry `WantedBy=NAME.target multi-user.target`),
  and runs `systemctl enable --now`; on macOS it writes the per-instance plist (including `ThrottleInterval`,
  `ExitTimeOut`, and `NumberOfProcesses` when `--tasks-max` is set) and runs `launchctl bootstrap`/`bootout`; on
  Windows it runs `sc.exe create`/`delete` from the packaged script's parameters.
- `systemd = 252`: `credentials = ["token"]` becomes `LoadCredential=NAME.%i.token:/etc/credstore/NAME.%i.token`.
  With the default `ImportCredential=NAME.*`, an instance reads `NAME.I.token`.
- `label = "com.example"` is the reverse-DNS prefix of the macOS `Label` (default: none, so `NAME.I`).
- A plain `[package.service]` (no `instances`) gets `NAME.service` (Linux), `share/NAME/NAME.plist` (macOS, a launch
  agent) or `share/NAME/NAME-service.cmd` installing the service `NAME` (Windows).  The Windows script needs a
  program that talks to the Service Control Manager (`std.service` on Windows) to report `RUNNING`.
- The OCI image (one image, no instance baked in) sets `XDG_CONFIG_HOME=/etc` and `XDG_STATE_HOME=/var/lib`, exposes
  no port and has no default `Cmd`: `docker run -v ...:/etc/NAME:ro NAME --instance I`.
- The brew formula has no `service do` (brew runs one service per formula); its caveats name the install command.
