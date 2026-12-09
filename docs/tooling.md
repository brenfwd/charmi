# Tooling

## fmt plugins

A project adds its own checks and rewrites to `charmc fmt` with plugins (decision fmt-plugins in
`docs/decisions/`): Charmi modules that list rules, in the manner of clang-tidy matchers, clippy lints and
semgrep's `fix`.

### A plugin

```
// tools/fmt/rules.charmi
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
| `action` | `.Lint` (a warning), `.Forbid` (an error: `charmc fmt` exits 1, with or without `--check`), `.Rewrite` (the match is replaced) |
| `message`, `help` | what the finding says, and how to fix it (`help` is optional) |
| `rewrite` | for `.Rewrite`: the replacement; `$0` the matched code, `$1`..`$9` the arguments, `$args` all of them, `$recv` the method's receiver (a field read's base for `.Field`), `$name` / `$..name` a hole of a `.Code` pattern or a `.Bind`, `$$` a `$`; `;` a line break at the match's indentation (a statement that is only an empty run is left out); a receiver or argument followed by `.` is parenthesized when it needs it (`f(a + b, 1)` with `$1.g($2)` gives `(a + b).g(1)`) |
| `args` | optional: match a call only with this many arguments (with `.Call`, `.Method`, `.MethodOn`, or an `.All` holding one) |
| `skip_tests` | optional: match nothing inside `test` blocks |
| `examples` | optional: `&[("before", "after")]`, whole programs; `charmc fmt --examples` lists them (`RULE`, `BEFORE`, `AFTER`, tab-separated, escaped) and the rule harness checks each (below) |

The matchers (`on:`); a path is written in full, a type in full or by its last segment (`"Option"`, `"List"`):

| Matcher | Matches |
|---|---|
| `.Call("std.heap.page")` | a call of that function (`heap.page()` after `import std.heap`; not when a parameter or local named `heap` hides the import); under `charmc check`, sema's callee: a method too (`.Call("util.Thing.go")` matches `t.go()`) |
| `.Method("unwrap")` | a method call by name on any receiver (not a module function) |
| `.MethodOn("Option", "unwrap")` | a method call on a receiver of that type: under `charmc check` any receiver (sema's type); in `charmc fmt` one the file declares of that type: a parameter or `let`/`var` with a type (`x: ?i32`, `l: List(u8)`), `let x = Some(..)` / `P { .. }`, `self.field` of the enclosing struct |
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

Except for `where` and `fix` (below), the rules are read as constant data, not run: every field is a literal (a string, an integer, a bool, an enum
shorthand) written in the `Rule { ... }` itself, so a plugin cannot do I/O and its result depends only on the
source.  A `const`, a helper function or `++` is not followed (each is an error naming the field): repeat the
text.  A plugin is ordinary Charmi that imports `std.syntax.Rule`: `charmc check tools/fmt/rules.charmi`
type-checks it, and the editor completes `Rule` and its fields.

`charmc fmt` matches one file at a time, without running the type checker (`charmc check` adds sema's types,
below): `.Call` sees through the file's imports
(`import std.heap as h` then `h.page()`, or `import std.heap.page` then `page()`) and its local bindings (a
parameter `heap` makes `heap.page()` a method call), and a name that is not imported matches only when written in
full.  `.Method` does not know types: it skips calls on an imported module but matches any receiver; use
`.MethodOn` to name the receiver's type, which counts only types the file declares, so it can miss: in
`let a = make()` the type of `a` is not written, and `a.unwrap()` is not matched.  Where a miss matters, use
`.Method("unwrap")` (every receiver) and silence the exceptions.  A binding counts from the end of its `let`
inside its block, so `let x = x.unwrap()` and a block's own `x` do not confuse it.  `.Literal` matches every literal of its kind, in tests too (add `skip_tests: true` or
`.Not(&.InTest)`).

### Code: `where` and `fix`

When a matcher cannot say it, a rule adds code: `where` keeps only the matches it returns true for, and a
`.Rewrite` rule's `fix` writes the replacement instead of a `rewrite` template.  Both take the match as a
`std.syntax.Node`: its `kind`, its `text` as written, its `name` (a call's function, a method's or field's name), its
`line` and `col`, and `arg(k)`, `arg_count()`, `recv()`, `kid(k)`, `kid_count()`, `any(f)` (`f` holds for it or
for a node inside it), `parent()` and `inside(kind)` (a node of that kind holds it).  charmc sends the outermost
function around the match, so `parent()` goes up to that function (or to the match's top-level item outside
functions) and is `.Absent` above it; `kid` goes down.  A node
that is not there (`arg(5)` of a call with two) is `.Absent`, with an empty `text`.

```
// tools/fmt/rules.charmi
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
stays constant data.  A plugin with code is built into a program (`charmc build`, cached under
`~/.cache/charmi/fmt-plugin/` by the plugin's text, the `.charmi` files next to it (its own modules), the standard
library's files and charmc's version, so only the first run after a change pays for the build), which charmc starts
once per run and asks about each match over a pipe.  When every rule with code is `allow`ed in `[lints]`, nothing
is built.  The code may import std and the plugin's own modules (`import helpers` next to the plugin), loop and
allocate, but it sees only the match: no file system is promised to it.  When the code crashes, or does not answer
within 10 s (`CHARMI_FMT_PLUGIN_TIMEOUT=SECONDS`, 0 for no limit), the finding is an error naming the rule and
the match (`charmc fmt` exits 1), the program's own message is printed above it, and the rules with code are
skipped for the rest of the run, in every file; a note at the end names them and the later files they were skipped
in.  A `fix` replaces the match with what it writes, so a `fix` that
writes nothing deletes it: leave out the matches it cannot fix with `where`.  A plugin whose code does not compile is reported with the compiler's messages, pointing into the plugin;
a syntax error inside a rule (a `;` in a closure) is reported where it is.

### Using plugins

```
# charmi.toml
[fmt]
plugins = ["tools/fmt/rules.charmi"]   # relative to charmi.toml

[lints]
no-exit = "forbid"                     # "allow" (off), "lint" or "forbid": overrides the rule's action
```

`charmc fmt` (and `--check`) inside the package runs the rules on every file before formatting it: findings go to
stderr as `path:LINE:COL: warning[NAME]: message` (`error[...]` for a forbidden match, `note[...]` with the
replacement for a rewrite), sorted by position; rewrites are applied and then formatted with the rest, so
`--check` shows them in the file's diff.  A method call is reported at its name (`x.unwrap()` at `unwrap`).
A rewrite whose result does not parse is an error naming the rule and leaves the file alone.  When two rewrites
overlap (`f(f(1))`), the outer one is applied and the inner one is reported "run again".  A file with
`// fmt: ignore-file` is left to itself by the plugins too.  Mistakes in `[fmt]` name their line,
`charmi.toml:7: error: ...`, and a misspelt rule name gets a "did you mean".  `[lints]` also takes clippy's
`"warn"` (`"lint"`) and `"deny"` (`"forbid"`).  While writing a plugin, `charmc fmt --rule FILE --check` shows its
findings alone, without the formatter's diffs.

### In every command

`charmc check` (and `check --tests`), `build`, `run` and `test` (and so `package`, which builds) run the package's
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

a `.Lint` is warning X0102, a `.Forbid` error X0101 (exit 1); `[fmt.rules]` and `// fmt-allow:` apply as in `charmc
fmt`.  `.Rewrite` rules are left to `charmc fmt` and `charmi code fix` (below).  Every file of the package is checked (not the standard library
or dependencies).  Where sema has no answer for an expression (an intrinsic, code it rewrote, a type with no declaration such as a
slice), the `charmc fmt` rules above apply.  Tools read the same findings from `fmt.plugins.findings` (the language server).

### In `charmi code fix`: typed rewrites, verified, to a fixed point

`charmi code fix [FILE|DIR...]` applies the package's `.Rewrite` rules with the type checker's answers, as `charmc
check` matches its lints, then checks the result.  A rewrite that would not type-check is undone **at that site
only** (the sites of every file are bisected together, one analysis per program and step) and listed:

```
src/main.charmi:6:18: skipped `list-len`: the result would not type-check; rolled back: src/main.charmi:6:18: T0001 mismatched types: expected `i32`, found `u32`
charmi code fix: 411 rewrites in 12 of 40 files (list-len 411); skipped 1 site (listed above)
```

Every write verb of `charmi code` is one transaction (`charmc/src/code/txn.charmi`): the plan is made on the files as read, each file is compared with that text right before writing (a file that changed since: exit 4, nothing written), the pre-images go to `target/charmi-code/txn/ID/`, then the files are written one by one through a temporary file and a rename; a failed write restores the others.  `charmi code undo [ID]` restores the pre-images of the last (or of that) transaction and leaves, and lists, a file that changed since.  A dirty git or jj tree is never refused: the journal is the protection.  A journal left `pending` by a killed process is rolled back at the next write.

The passes repeat until one applies nothing (at most 8): overlapping matches keep the outer one, and the next pass
rewrites the inner one.  A file that comes back to an earlier text is a cycle: the rules that undo each other are
named and the run stops.  A rewrite that would drop a comment inside its match is refused.

| Option | Effect |
|---|---|
| `--rule FILE` | that plugin alone (`builtin:NAME` a built-in rule, `builtin:option-chain` T0909's `x?.f` -> `(x?).f`); the compiler's own fixes are skipped |
| `--progress` | a line on standard error as each analysis and file starts (the default when standard error is a terminal) |
| `-e 'PATTERN => REPLACEMENT'` | a one-off rewrite without a rule file, a `.Code` pattern and its template (fmt plugins, above): `charmi code fix -e '($xs: List(_)).size() => $xs.len()'`; typed holes use sema's types; repeatable; alone (beside `--rule`'s plugins), no compiler fixes |
| `--typed` | a program that does not type-check stops the run (exit 1); else it is matched file by file, as `charmc fmt` does, with a note, and a rewrite may add no error to it |
| `--dry-run` (`--full`), `--check` | print the unified diff (its first 12 KiB; `--full`: all) instead of writing, for every mode (a package or workspace, `--rule`, `builtin:` rules, `-e`, compiler fixes; exit 0); `--check` is the same and exits 1 when something is pending |
| `-v`, `--verbose` | also list the files without fixes (by default only files with fixes get an `applied N fixes to PATH` line, then one `charmi code fix: ...` summary line per kind: rewrites by rule, compiler fixes) |
| `--verify=parse` | each file alone, its passes only parsed, files in parallel on the native workers (fmt.fixpoint) |
| `--stats` | the counted work: `fix-stats: files= prefiltered= parses= passes= analyses= rewrites= rolled_back= cycles= parallel=` |

Files named on the command line without any of the rules' required words are neither analyzed nor parsed (the
prefilter).  Decision `fx-typed`.

The stages after the typed rewrites need no analysis per file:

* the built-in rules' fixes (`charmi code fix`'s, at any level) are applied file by file, parsed only, in parallel;
* one analysis per program (its entry module first, the other inputs as overlays) finds the T0909 sites that
  `--rule builtin:option-chain` parenthesizes (the edit keeps today's meaning, so it is not re-checked) and which
  files have a compiler diagnostic: only those get the compiler fixes, each of which re-analyzes the program.

T0909 is not a `charmi fmt` built-in: whether `x?` unwraps an option or an error union is sema's answer, and fmt
reads one file without types.

The engine is `charmc/src/tools/fix/typed.charmi`; the driver is `charmc/src/lsp/fixcmd.charmi`:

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

A change that breaks downstream code (a rename, a moved module) is migrated by a rule written inline and run once:
nothing is checked in, and the changelog entry of the change gives each downstream app the rule to run.  The rule is
typed and verified as above, `--dry-run` previews it, and `--rule -` reads the plugin from standard input (as `./x try`
reads a program).  Copy-paste form; `on: .Code(..)` matches an expression, a type or an `import` line, `$t` is a
hole, and a rule with no `fix`/`where` code needs no build:

```
charmi code fix --rule - --dry-run <<'EOF'
import std.syntax.Rule

pub const rules = [
    Rule { name: "import-inbox", on: .Code("import std.fiber.Inbox"), action: .Rewrite, message: "now std.sync.Channel", rewrite: "import std.sync.Channel" },
    Rule { name: "import-inbox-rx", on: .Code("import std.fiber.InboxReceiver"), action: .Rewrite, message: "now std.sync.Receiver", rewrite: "import std.sync.Receiver" },
    Rule { name: "import-inbox-tx", on: .Code("import std.fiber.InboxSender"), action: .Rewrite, message: "now std.sync.Sender", rewrite: "import std.sync.Sender" },
    Rule { name: "inbox", on: .Code("Inbox($t)"), action: .Rewrite, message: "now Channel", rewrite: "Channel($t)" },
    Rule { name: "inbox-rx", on: .Code("InboxReceiver($t)"), action: .Rewrite, message: "now Receiver", rewrite: "Receiver($t)" },
    Rule { name: "inbox-tx", on: .Code("InboxSender($t)"), action: .Rewrite, message: "now Sender", rewrite: "Sender($t)" },
]
EOF
```

Drop `--dry-run` to write.  For one pattern, no plugin: `charmi code fix -e 'InboxSender($t) => Sender($t)' --dry-run`.  The
example is the `std.fiber.Inbox` to `std.sync.Channel` rename, run by `tests/lsp/test_fix_inline_rule.py`.

After a rename the code no longer type-checks (`N0004 no associated function named `new``): that is the case these
rules exist for.  `charmi code fix` then matches the rules by syntax, without types, keeps each rewrite that adds no
error, and says whether the program type-checks afterwards; `--typed` refuses instead.  Every module of the package
is matched, also those only tests reach (`*_test_support` files).  A rename of an associated function takes two
rules per type, the bare and the qualified name:

```
charmi code fix --rule - --dry-run <<'EOF'
import std.syntax.Rule

pub const rules = [
    Rule { name: "zlib", on: .Code("Zlib($t).new($..a)"), action: .Rewrite, message: "now init", rewrite: "Zlib($t).init($..a)" },
    Rule { name: "zlib-m", on: .Code("$m.Zlib($t).new($..a)"), action: .Rewrite, message: "now init", rewrite: "$m.Zlib($t).init($..a)" },
    // A call through a local alias (`const Zlib = pipe.Zlib(pipe.Leb128)`) is matched by the alias's name.
    Rule { name: "zlib-alias", on: .Code("Zlib.new($..a)"), action: .Rewrite, message: "now init", rewrite: "Zlib.init($..a)" },
]
EOF
```

Syntax matching does not follow an alias: a call left behind shows as the same `N0004` in `charmi check`, and the
note says so.  `tests/lsp/test_fix_migrate.py` runs this case.

### Migrating to a new charmc

1. Nothing to prepare: a dirty tree is fine, and `charmi code undo` restores the last write.
2. Read the changelog entries between your charmc and the new one: a breaking change carries its inline rule (above).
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

The language server (`charmc lsp`) runs the package's plugins on each open file when it publishes the file's
diagnostics: every lint, forbid and rewrite finding is a diagnostic with source `charmi-fmt` and the rule's name as
its code, an error for a forbidden match, a warning for a lint and an information for a rewrite (after
`[lints]`), shown from where `charmc fmt` reports it to the end of the match on that line.  Its quick fixes:

* *Apply fmt rule `NAME`* (a rewrite rule, preferred): the match replaced by the rule's `rewrite`, as `charmc fmt`
  would write it (before formatting);
* *Allow `NAME` on this line (// fmt-allow)*: `// fmt-allow: NAME` on a new line above the finding's line with
  its indentation, or `NAME,` added to the `// fmt-allow:` comment already alone on that line.

The findings of a text are cached in the build cache (`$XDG_CACHE_HOME/charmi/fmt/`, `charmi cache stats` and
`clean` count it; `CHARMI_NO_CACHE` turns it off), keyed by the text, the loaded rules (the plugins and
`[lints]`) and the compiler, so reopening or reanalyzing a text does not match the rules again.  A mistake in
`[fmt]` or a plugin goes to the server's log (in VS Code, the *Charmi Language Server* output) as `charmc fmt`
prints it; the rules that loaded still run.  The program of rules with `where` / `fix` code is started once and
kept while the plugins stay the same.  The
`fmtPlugins: false` initialization option turns the findings off; in VS Code, the setting
`charmi.fmtPlugins.enable`.

### One-shot rules

`charmc fmt --rule FILE [--check] PATHS` runs only FILE's rules (not the charmi.toml plugins) and does not
reformat.  From the repository, `./x fmt-try` takes the rules on stdin:

```
./x fmt-try charmc/src/fmt <<'EOF'
import std.syntax.Rule

pub const rules = [Rule { name: "no-exit", on: .Call("std.process.exit"), action: .Lint, message: "exit" }]
EOF
```

prints the findings (each rewrite as a `rewrite:` line) and the diff of the rewritten files; `--rewrite` writes
the rewrites.  The rules are kept under `build/fmt-try/` (the first output line names the file, which mistakes in
the rules point at), ready to move to `tools/fmt/`.

### Testing a rule

A rewrite rule (a plugin's or a built-in one) states its `examples` beside it: whole programs, `before` and
`after`.  The harness (`tests/charmc/fix_harness.py`; `tests/charmc/test_fix_examples.py` runs it over the built-in
rules and `tests/fix_harness/`) checks each example against four promises:

| Promise | Fails when |
|---|---|
| the rewrite matches | one `charmc fmt --rule FILE --fix` of `before` is not `after` |
| a second run is a no-op | the result of the first run changes again |
| comments survive | a `//` comment of `before` is missing from the result |
| the result type-checks | `charmc check` rejects `before` or `after` |

Large cases are file pairs, `NAME.in.charmi` and `NAME.out.charmi`, in a rule's directory (`check_fixtures`);
`expect_rewrite(test, rule_args, before, after)` runs one example from a test of one's own.  A rule file runs all
its rules on an example, so keep one rule's examples free of the others' matches.

Exit status: 0 nothing to report beyond lints; 1 a forbidden match, a rewrite pending under `--check`, or a
rewrite that failed; 2 a usage error or a mistake in a plugin or in `[fmt]`.

## Built-in rules

charmc ships lint rules of its own (decision builtin-lints), on in every package (a directory with a
`charmi.toml`) without a setting: `charmc fmt` (and `--check`), `charmc check` and the language server report
them as they report a plugin's rules, and `[lints]` and `// fmt-allow:` turn them off.  Code outside a
package (a lone file, the compiler's test corpus) is not linted.  They read the syntax only, so `charmc fmt` and
`charmc check` find the same things.

They come in clippy's groups.  `correctness`, `style` and `complexity` are on (a warning each, X0102 under
`charmc check`); `pedantic` and `restriction` are opt-in:

```
# charmi.toml
[fmt]
groups = ["pedantic"]                 # turn a whole opt-in group on (as "lint")

[lints]
needless-return = "allow"             # one rule off
style = "allow"                       # a group off: group names work where rule names do
heap-page = "forbid"                  # an opt-in rule on, as an error
compound-assign = "fix"               # `charmc fmt` applies its fix every time
```

A rule's own setting wins over its group's, whatever their order.  `"fix"` applies the rule's fix whenever
`charmc fmt` runs (what the rule cannot fix it still reports); it is an error for a rule without fixes.
`charmi code fix` applies the fixes of every rule that is on, once; the editor offers each as the quick fix
*Apply fmt rule `NAME`*, and `charmc fmt` prints a one-line fix under its finding (`  fix: x += 1`).
`charmc fmt --list` lists every rule of the package (built-in and plugins) with its level, group, whether it
fixes what it finds, and its message; `charmc fmt --rule builtin --check PATHS` runs the built-in rules alone
over any files (`--rule builtin:pedantic,manual-try` runs exactly the groups and rules listed), as `--rule
FILE` runs a plugin.  A
plugin rule with a built-in rule's name takes its place.

| Rule | Group | Finds | Fix |
|---|---|---|---|
| `self-assign` | correctness | `x = x` | removes it |
| `option-release` | correctness | `errdefer if x is Some(v) { v.deinit() }` (also `defer`; rejected, T0806) | `errdefer x.deinit()` (D-option-release) |
| `sort-with` | correctness | `xs.sort_by(less)` (also `sort_by_ctx`, `sort_unstable_by`, `sort_unstable_by_ctx`): renamed `sort_with*`; `sort_by(.field)` is the key-path sort | the method renamed |
| `abort-for-fatal` | style | `unsafe { process.abort() }` alone in a block | `process.fatal("unreachable")`: safe, `never`, prints the location (D-safe-fatal) |
| `errdefer-discard` | style | `errdefer _ = x.m()` | `errdefer x.m()` |
| `compound-assign` | style | `x = x + y` (also `-`, `*`, `&`, `\|`, `^`, `+%`, `-%`, `*%`) | `x += y` |
| `bool-compare` | style | `c == true`, `c != false`, `c == false` | `c`, `not c` |
| `needless-return` | style | `return v` (or a bare `return`) ending a function | `v` |
| `collapsible-else-if` | style | `else { if .. }` | `else if ..` |
| `empty-else` | style | `else {}` | removes it |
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
`switch`; branching inside an arm counts with its nesting.  A genuine exception (a generated table) takes `// fmt-allow: too-long-fn REASON` above the
function; without the reason the comment silences nothing.  In std and charmc/src the rules are a ratchet
(`./x style-lint`, tools/style-lint-baseline.tsv): each existing offender has a row with its measure, and CI
fails on a new offender or one that grew; a function that shrank must lower its row with `./x style-lint --update`.

A rule matches only the shapes its fix keeps the meaning of: `compound-assign` and `self-assign` only places
without calls (`x`, `a.b`, `a[i]`); `manual-range-loop` only a loop whose bound cannot change inside (a literal,
a path the body does not write, `xs.len()` of a list the body only reads, the sum of two such), since a `for`
evaluates its bound once; nothing whose rewrite would drop a comment.  The rules without a fix (`-`) need a
decision only a person can make (a name, a doc comment, where to split, who owns the work, a new parameter);
their help says what to do.

Not rules, because the compiler already warns: an unused `E!T` (T0905), a local shadowing an import (N0009), a
variant constructor named alone (T0108), a `defer` that never runs (L0204); and a narrowing `as` is an error
(T0402).  A `defer x.close()` whose `close` returns `E!T` drops the error silently; no rule reports it yet, since
a linear `x` has no way to drop the error on purpose inside `defer` (the backlog's entry).

### Writing rules

Every rule, built-in or a plugin's, ships a fix unless a fix makes no sense: a `.Rewrite` with `rewrite` or
`fix` for a plugin, a replacement for a built-in rule.  A report-only rule is one whose fix needs a person's
decision (a name, a doc comment, a split, an owner); its `help` then says exactly what to write.  A rule
matches only the shapes whose fix keeps the meaning, and runs twice to the same result (its fix is not matched
again).

## `charmi code`: semantic queries for agents

`charmi code VERB TARGET...` answers from the language server's engine (the same code as the editor), one-shot and in
process: `find`, `refs`, `hover`, `doc`, `members`, `outline`, `symbols`, `diag`, `actions`, `status`, and `q` (one verb
per stdin line, one session).  `./x hover|def|sig|check FILE` forward to it (`code hover|find|doc|diag`).  The design
and its next steps (transactions, fix ids, a daemon, disk tiers) are docs/design/agent-lsp-cli.md.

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
(`path:line:name`).  Text output is `./x grep`-shaped: the path once, then `  LINE [decl A-B] source`; every printed
`path` + `LINE` is a TARGET again.  `--json` prints versioned NDJSON (`{"v":1,"t":"ref","path":..,"line":..,"at":"path:line:word",...}`,
the last record `{"t":"summary"}`).  A truncated answer ends with the flag that gives the rest (`+17 refs: --in DIR`).
`--stats` prints the counted work on stderr (`analyses= docs= bytes_out=`).  Exit codes: 0 answered, 1 findings, 2 usage
or an unknown or ambiguous target, 5 no semantic answer (the file does not analyze).  `refs` and `find` analyze every
package file that spells the name, so over the compiler's own tree they take as long as a `charmi check`.

## Lint levels: `[lints]`

`[lints]` of charmi.toml is the one place that sets how strict a package is.  Every command that analyzes the package
(`check`, `check --tests`, `build`, `run`, `test`, `package`'s builds, the language server and `charmi code diag`)
runs the built-in rules and the plugins' rules at these levels and fails on a `forbid` finding; none skips them.
Formatting is a lint: the built-in rule `unformatted` (group `style`, a warning by default) finds a file that `charmi fmt`
would change, shows the diff and is fixed by `charmi fmt` (in the editor, by its quick fix).

```toml
[lints]
level = "forbid"             # every lint that is on is an error: the one-line "strict" switch
needless-return = "allow"    # a rule off ("allow"), a warning ("warn") or an error ("forbid" / "deny")
unformatted = "forbid"       # an unformatted file fails check, build, run and test (implied by level = "forbid")
pedantic = "warn"            # a group: opt-in groups are turned on this way
```

A rule's own setting wins over its group's, which wins over `level`.  `level` takes "warn" or "forbid"; it moves the
rules that are on (a rule that is off stays off).  Findings are warning X0102 or error X0101, identical in every command;
`// fmt-allow: NAME` silences one place, `// fmt: ignore-file` a whole file (formatting included).  A misspelt name is
error X0104 with a "did you mean".  There is no other table for this: `[fmt.rules]` is gone (`[fmt]` keeps `plugins`,
`export`, `groups` and `limits`); a package migrates with `sed -i 's/^\[fmt\.rules\]/[lints]/' charmi.toml`.

A clean file is remembered by its content (the build cache, namespace `fmt`, keyed by the text, the loaded rules and the
compiler; `CHARMI_NO_CACHE` turns it off), so a repeated build re-lints only the files that changed.  The formatter runs once
per changed file.

## Lints in charmi.toml: file size and `unsafe`

Two package rules (both in the same `[lints]` and `[audit]` tables) run on **every** `charmc check`, `build`, `run` and `test`, and in the language server, as errors
(decision manifest-lints).  Neither is on in a package that does not ask: `charmi new` / `charmi init` write both.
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
`unsafe` keyword.  It is `charmc audit --deny-unsafe` run on every compile, with the same detection and the same
`allow_unsafe` entries (spec 7.6, "Audit policy"); std is always allowed, and so is a dependency or module listed.  A
`[lints]` key other than `max_file_lines`, a value that is not a whole number from 1, or a `deny_unsafe` that is not
`true` or `false` is `K0001`.

## Renames and moves

`charmi code rename` and `charmi code move` are the language server's rename and reference index behind a command, over every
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
charmi code move --keep-forwarders std.fs.walk std/fs/walk.charmi   # an API-preserving split: users untouched
```

- **Exact.**  Each file that spells the name is analyzed, and only occurrences that refer to the def are edited: a
  same-named other symbol is left alone; a shorthand field `P { x }` becomes `P { px: x }`.  A Markdown block is
  analyzed as a module beside its file; a block that mentions the name but does not analyze is listed, not edited.
- **Refused, nothing written**: the editor's checks (a keyword, a built-in type name, an extern function, a name in
  a macro's raw tokens), and a new name that is taken or would hide the def in any file that uses it.
- **One transaction** (`charmc/src/code/txn.charmi`): `--dry-run` prints the diff (`--full`: all of it), `--check` exits 1 when edits are pending, a commit is compare-and-swap (a file that changed while planning: exit 4), and `charmi code undo` restores it.  The report counts the errors of the checked modules before and after (`errors 0 -> 0`) and names the transaction.
- **Verified before writing** (a rename): each analysis the plan came from is repeated in memory with the new
  texts as overlays (fx-typed's check, `fix.typed.errors_of`), all at once; one with more errors than before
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
- **Batch** (`charmi code apply -`, `rename TARGET NEW` and `move DECL DEST` lines on standard input; consecutive lines of one verb are planned and verified together, each run is one transaction): a line that names no def, or a NEW that is not beside OLD (a move), refuses the whole run with every such line.
- **`move`** rewrites each import of the module and of its items (`import lexer.Token` becomes `import
  front.lexer.Token`); when the last segment changes, the uses of the name a plain import binds are renamed too.
  A relative import of the module is refused.
- **`move DECL DEST.charmi`** (DECL as `rename` takes it: `charmi code move src/util.charmi:next src/shapes.charmi`) cuts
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
  `import dest`, and no user is rewritten: the split of a std module that keeps its API.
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
  them.  `std.fs.Fs.write_file` over `std charmc/src tests examples docs`: see docs/checklists/w23-fx-rename.md.
- **The tree's std**: the library is the `std` above the first PATH (else the working directory), as charmc
  finds its own above the working directory; `CHARMI_STDLIB` still wins.  So a rename in a worktree edits that
  worktree's `std`, whichever charmc runs it.

## Typed SQL in the editor

Inside std.db.orm's statement macros (`db.query { SELECT .. }` and the others) the language server completes and
explains SQL from the schema the macros check against: tables after `FROM` / `JOIN` / `INTO` / `UPDATE`, a table's
columns after `t.`, `$` parameters from the locals in scope, the functions the translator accepts and the keywords;
hover on a column, a table or a `$x`.  VS Code highlights the SQL with an injection grammar
(`editors/vscode/syntaxes/charmi-orm-sql.tmLanguage.json`, generated by `editors/vscode/scripts/gen_orm_sql_grammar.py`
from the server's lists; `tests/unit/test_orm_sql_lists.py` keeps both in step with the translator).  Details:
docs/std/30-typed-sql.md "Editor support".

## Fuzzing the front end

`tools/fuzz/front.py` is a mutation fuzzer for charmc's lexer, parser, checker, formatter and language server.  It
takes the Charmi files under `tests/run`, `docs/by-example` and `examples`, and mutates and recombines them: token
deletion and duplication, lines spliced in from another file or swapped, literals and operators swapped, a token
wrapped in thousands of parentheses, blocks or unary operators, unicode in strings, identifiers and comments, and
truncation.  Each input runs against four oracles:

| Oracle | Holds when |
|---|---|
| `check` | `charmc check` and `charmc fmt -` exit 0 or 1: no internal error (I0001, exit 2), no signal, no timeout |
| `idem` | on an input `fmt` accepts, `fmt(fmt(x)) == fmt(x)` |
| `same` | `fmt`'s output still parses and checks with the same diagnostic codes as the input |
| `lsp` | `charmc lsp --stdio` publishes diagnostics for the opened input and answers `textDocument/documentSymbol` |

```
./x q dev
./x run -- uv run python -u tools/fuzz/front.py --seed 1 --count 2000      # a campaign; exit 1 on a finding
uv run python tools/fuzz/front.py --seed 1 --print 40 > in.charmi          # input 40 of seed 1
./x run -- uv run python tools/fuzz/front.py --replay in.charmi            # the oracles on one file
```

Input N of seed S is always the same text, so `--seed S --start N --count 1` replays one input of a campaign.
Findings are deduplicated by signature (the oracle and the first failure line with numbers, names and paths
taken out); the first input with a new signature is shrunk by delta debugging (lines, then tokens) to a minimal
input with the same signature, and both go to `build/fuzz/front/<hash>/` (`input.charmi`, `min.charmi`,
`info.json`).  It uses `build/dev/charmc` when built (`--charmc` or `$CHARMC` choose another).  Each charmc
child has a 30 s timeout; run campaigns inside the memory slice (`./x run --`), in chunks of a few thousand.

`tests/unit/test_fuzz_front.py` runs a fixed-seed campaign of 100 inputs; a regression it finds replays with
`--seed 20261116 --print INDEX`.

## Fuzzing the SQL parser

The SQL parser and checker of `std.db.orm` run at compile time on macro tokens, so `tools/fuzz/sql.py` feeds them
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

Before (fridgie's Makefile): `make web` then `charmi build`, with `test -d web/dist || (cd web && bun run build)`
in front of `check`, `test` and `smoke`; a stale `dist` was embedded silently.  After: `charmi build`.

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
30 minutes.  Under `./x` it runs inside the compiler's memory-capped scope.

## The comptime data pipeline: generators, fetched inputs, large data

A `[[build.generate]]` generator turns data files into Charmi modules at build time, in the comptime evaluator.
Tuff (a Minecraft server) has 14 of them over the vanilla server's data; this section is the plan for what they
still work around, with Tuff's generators as the before/after.  Each part says **landed** or **planned**.

**Reads are tracked, not listed (landed).**  `input.read("data/x.json")` reads any file of the package (below
`charmi.toml`'s directory, never outside it), as does a plain `@embed_file` in the generator's modules, and every file a run reads is recorded with its hash in the cache
entry, as every `.charmi` file it imports is: an edit to one runs the generator again, an edit to anything else
does not.  `inputs` is needed only for the files a generator enumerates (`for f in input.files`, globs such as
`tags/**/*.json`).

Before (Tuff's charmi.toml, `tool_table`; 14 entries, about 170 lines, most listing a helper module too):

```toml
[[build.generate]]
name = "tool_table"
module = "tuff.gen.tools"
inputs = [
    "src/tuff/registry/data/vanilla/tools.json",
    "src/tuff/registry/data/vanilla/tags/block/**/*.json",
    "src/tuff/registry/data/vanilla/ids/block.txt",
    "src/tuff/registry/data/vanilla/ids/item.txt",
    "src/tuff/gen/table.charmi",
]
```

After: the files it reads by name and the helper module drop out; the enumerated glob stays.

```toml
[[build.generate]]
name = "tool_table"
module = "tuff.gen.tools"
inputs = ["src/tuff/registry/data/vanilla/tags/block/**/*.json"]
```

(A generator's `.charmi` imports never needed listing: the key has always covered the package's `.charmi` files.)

**Fetched inputs: `[[build.fetch]]` (landed).**  Tuff downloads the 62 MB vanilla server jar with Java
(`tools/regen-vanilla.sh`).  With `[[build.fetch]]`:

```toml
[[build.fetch]]
name = "vanilla"
url = "https://piston-data.mojang.com/v1/objects/<sha1>/server.jar"
sha256 = "..."
```

- Every compiling command streams it to a temporary file in the fetch cache while hashing with
  `std.crypto.hash` (SHA-256), verifies the digest, and atomically renames it to
  `$XDG_CACHE_HOME/charmi/fetch/<sha256>`.  Subsequent builds never use the network for it again; a mismatch or
  interrupted download removes the temporary file and fails (`K0207`) without leaving a cache entry.
  `--offline` and the language server never download: a missing or corrupt entry fails with `K0207` naming the
  command that fetches it.
- A generator reads it with `input.fetched("vanilla")`; `@embed_file(fetch = "vanilla")` embeds it.  The hash is
  the key, so a cached build is deterministic and offline, and changing `sha256` re-runs the generator.
- Downloads use `std.http.client` (`http://` and `https://`) with a default size limit of 500 MiB (configured via
  `CHARMI_FETCH_MAX`, `[build] fetch-limit`, or `[workspace] fetch-limit` in MiB; `0` disables the limit).
- By default, private, loopback, and link-local addresses are denied for the initial URL and every redirect (SSRF
  protection).  For a local mirror, pass `--allow-host HOST` (repeatable) or set `CHARMI_ALLOW_HOSTS=HOST,...`;
  this grants only the IP addresses that `HOST` resolves to (not loopback plus the whole LAN; cloud metadata
  endpoints remain blocked).

**Large embeds (landed).**  `@embed_file` has no size cap (the bytes are streamed into the pool once and indexing
does not copy them), so a generator can read the jar itself instead of a staged subset.

**Comptime json and zip memory (landed in part).**  The evaluator has a 4 GiB memory cap (C0002), native
`json.parse`, native inflate and native zip central-directory helpers.  Tuff's loot generator (1201 json files)
peaked at 8.3 GB on the 2026-11-28 compiler.

## `charmi.lock` and the toolchain

`web = "toolchain"` means "follow the toolchain's copy".  Every first-party package under `pkg/` (`errors`, `image`, `linalg`,
`pdf`, `wasm`, `web`) is shipped this way: `pdf = "toolchain"`, `charmi add pdf`.  The list is `project.FIRST_PARTY`, kept equal
to `pkg/` by `tests/unit/test_first_party_table.py`; any other name is a path or a git dependency (`K0001`).
Unlike Go's standard library (implicit imports with no manifest entry or lock) or Cargo (crates fetched from a registry),
toolchain dependencies appear explicitly in `[dependencies]` and resolve from the installed `charmc` without fetching,
avoiding version skew with `std` while still letting `[patch]` (`charmi dev`) override them locally.  After a compiler install the lock names the old
toolchain; every command (`check`, `build`, `run`, `test`, `package`, ...) re-records the entry's `toolchain`
(the compiler's first 12 digits) and prints `note: charmi.lock: web now follows toolchain <id>`.  Commit the
changed lock.  Nothing else in the lock changes, so it stays deterministic.  `charmi package --locked` (what CI
uses, like Cargo's `--locked`) refuses instead: `K0101`, naming the recorded and the running toolchain, lock
untouched.  Pinned git and path dependencies are never re-recorded: `charmi fetch --locked` fails with `K0202`
when the lock would change.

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
table), for scripts and the compiler's own tests (docs/internals/12-driver-and-cli.md "Phase times").

## How much stack each entry needs: `--stack-report`

`charmi build --stack-report` (also `run`, `test`) prints, on stderr, the static worst-case stack bound that
P0202 checks, for every entry: `main`, and each thread or fiber spawn site with the closure it starts.  Each row
gives the bound (the frames of the object LLVM emitted along the call graph's deepest path, plus the reserves
of spec 5.5), the stack the entry gets (`--main-stack`, the spawn's `stack_size`) and the deepest path, naming
each recursion (bounded by its `@recursive` count) and the extern it ends in.  An indirect call counts every
type-compatible address-taken function.  The report turns the build cache off: code generation makes it.

```
$ charmi build --stack-report app.charmi
stack report: each entry's worst-case stack bound, of the stack it gets, and its deepest path
  main `main`: 28240 bytes (about 28 KiB) of 8388608 bytes (8 MiB)
    path: main -> mid -> leaf
  thread `{closure@app.charmi:19:48}` spawned at app.charmi:19:48: 29312 bytes (about 29 KiB) of 65536 bytes (64 KiB)
    path: {closure@app.charmi:19:48} -> mid -> leaf
```

Pick a spawn's `stack_size` from it: the bound plus headroom.

`charmi check` does not report P0202: frame sizes exist only after LLVM has generated machine code, and no sound
estimate is available before it (inlining, stack coloring and the optimization level change every frame).  To see
P0202 without linking, run `charmi build --emit-obj OUT.o` (code generation and the stack stage, no link); `test`
and `build` always report it.

## charmi explain

`charmi explain CODE|NAME...` says what a diagnostic code means: `charmi explain T0001`, `charmi explain
type-mismatch`.  A code is a letter (the checker that reports it) and four digits (block, number); every code has a
kebab-case name.
`tools/codemods/renumber_codes.py` applies `tools/codes/mapping.tsv` to the tree; `--check` (run by
`tests/unit/test_renumber_codes.py`) refuses an old-style code anywhere new.

## Offloading tests to machost

`./x test` and `./x q test` use machost (M4 Pro, macOS arm64) as extra CPU on their own (`remote.maybe_offload`):

- Std, unittest and corpus targets are offloaded when a probe (`ssh`, 2 s connect timeout, cached 60 s in
  `~/.cache/charmi-tmp/machost-probe.json`) shows machost reachable, battery at least 20%, load per core at most 0.8, and
  load per core not more than 0.5 above devhost's.  Otherwise the run is local with at most one dim line; a connection that
  drops mid-run reruns locally with one line.  Logs and `./x q --last` are local; the exit code is the remote one.
- `--local` or `CHARMI_OFFLOAD=0` force local; `--remote` forces machost (exit 2 when unreachable); `CHARMI_OFFLOAD_HOST`
  names another host.  Always local: no targets (quick tier), charmc in-file tests, targets naming libc, libcxx, lsp,
  vscode, queue, train, gate, preflight, seed or systemd (`LOCAL_ONLY_MARKERS`), and everything under `ci.sh` (it sets
  `CHARMI_OFFLOAD=0`: the gate and the train stay on devhost).

The explicit form, with the same fallback and no load check:

```
./x remote [-t SECONDS] q test std.json tests.unit.test_x -k name
```

- Opt-in, per call.  Only `q test`, `test` and `try` run there; the gate, `queue`, `land` and every other command are
  refused (exit 2): the train's gate stays authoritative on devhost.
- `tools/xcli/remote.py` reads `~/.local/bin/machost-health`.  Unreachable, battery under 20%, an rsync failure or a
  host refusal (under 10 GB free) makes it run the same command locally, saying why on stderr.
- rsync (`.gitignore` honoured; no `.git`, `build`, `.venv`, `scratch`) goes to `~/charmi-ci/offload/<lane>` on
  machost, `<lane>` the worktree directory without `charmi-`.  `tools/machost_offload_host.sh` runs `./x ...` there
  with the toolchain of `tools/ci_remote_host.sh` (`~/.config/charmi/ci-remote.env`); a new lane directory starts from
  an APFS clone of `~/charmi-ci/wt/build` (the macOS CI worktree: the lane macos-catchup's checkout and toolchain).
- Disk: the offload directories are capped at 20 GB in total; before each run the least recently used lane directory
  is deleted (never the current one, never anything outside `~/charmi-ci/offload/`).
- Evidence: output ends `offload: exit N [machost darwin-arm64]`.  A pass there counts as macOS evidence; Linux-only
  tests skip themselves on darwin and prove nothing about Linux.  Needs `make vendored` done once on machost (the
  shared `~/.cache/charmc`); with it missing the run fails fast with that message.
- No `.git` there: a test that needs git history fails remotely; run it locally.

## Machine-wide job budget (load governor)

Every worktree's parallel test/compile jobs share one budget, so devhost's load stays near its core count however many
lanes run `./x test`, `run_tests.py` or `./ci.sh` at once.

- `tests/slots.py`: `flock` slots in `~/.cache/charmi-tmp/slots` (next to `charmc-slot`'s).  A job (`tests/jobserver.py`
  `acquire`/`token`, a test shard) holds one; `CHARMC_JOB_SLOTS=N` sets the total (default nproc, `0` = off).  Waiters queue
  FIFO per class, so nobody starves; a killed job frees its slot.  A shard holds one slot for its children
  (`CHARMC_JOB_SLOTS=0`).
- The train's gate (`CHARMC_JOB_SLOTS=N,gate`, set by `tools/coord/gate.sh`) owns the first half of the
  slots while it runs; lanes use them when no gate does.
- `CHARMI_CI_JOBS` is honored everywhere a `-j` or shard count is picked (`ci.sh`, `run_tests.py`, shards);
  `-j` and `CHARMI_TEST_JOBS` still win.
- `./x queue add`'s smoke runs the lane's `--tests` through `./x remote q test` (machost, local fallback) when machost
  is usable, then `./ci.sh --smoke --affected` locally (fmt, goldens, Linux-only stages) with no `GATE_TESTS`.

## Checking the tests: `charmc check --tests`

`charmc check` checks the program; test files that nothing imports (`*_tests` files, `tests/`) are not in it, so a
rename that misses one passes.  `charmc check --tests` type-checks the whole package scope, tests included, in one
front-end pass: no CIR checks, no code generation, no link, so it is a fraction of `charmc test --no-run`'s time and
memory.  Its diagnostics are `test`'s (same codes and spans, `--error-format`, `--json`).  It does not report
linearity, borrow or range errors inside test bodies; `charmc test --no-run` does.  A workspace library member's
`charmc check` takes this path too.

## Model checking with TLA+

Concurrency and protocol designs (std.sync channels and select, the landing queue's state machine) have TLA+ specs
in `specs/tla/<area>/`, each with a README mapping the spec to the code; skill `charmi-tla` says when to write one.

- Install (user-local, no sudo): `./x tla install` runs `tools/tla/install.sh`, which fetches pinned, sha256-checked
  tla2tools.jar v1.8.0 (TLC, SANY, PlusCal; MIT) and Apalache 0.63.0 (Apache-2.0) into `~/.local/opt/charmi-tla`,
  and a Temurin JDK 21 when no JDK 17+ is found.  These
  are developer tools: nothing is vendored into or linked by Charmi.
- Check: `./x tla check SPEC.tla [--cfg CFG] [--workers N] [--heap 4g] [--timeout S]` runs TLC on every
  `SPEC_*.cfg` next to the spec (or `--cfg`) inside charmi.slice, 4 workers and a 4 GB heap by default; one verdict
  line per model, and on a violation the trace with only the variables each step changed.  `--apalache --length N`
  runs Apalache instead (it needs type annotations).  `./x tla sany SPEC` parses; `./x tla pcal SPEC` translates
  PlusCal.  Full output: `build/tla/<model>.log`.

## Git or jj: `tools/vcs.py`

Every script reaches the version control through one helper, so it runs the same in a git checkout and in a
colocated jj (Jujutsu) checkout: `tools/vcs.py` (Python: `import vcs`; CLI: `python3 tools/vcs.py [-C DIR] OP`) and
`tools/coord/vcs.sh` (shell: `. "$S/vcs.sh"`, then `vcs OP`).  It picks jj when the checkout root has `.jj/` and `jj`
is on PATH, else git; `CHARMI_VCS=git|jj` overrides.

- **Reads** (`rev`, `head`, `is-ancestor`, `merge-base`, `changed`, `show`, and `vcs git ARGS` for any other
  plumbing such as `cherry` or `merge-tree`) are git on the shared `.git`, which a colocated jj repo keeps.  In a jj
  workspace (no `.git` of its own) `HEAD` in an argument means the workspace's head commit.
- **Mutations** in jj mode are jj commands, used the jj way: `worktree-add` makes a workspace (`<repo>-ws-<lane>`)
  whose change is described first; `commit` is `jj commit` plus `jj bookmark set`; `merge` is `jj new A B -m`, one
  two-parent merge per lane (master-ci's bisect needs it), touching no working copy; `rebase`; `push` sets one
  bookmark and runs `jj git push --bookmark` (never `--all`); `fast-forward` needs no clean tree and no stash.
  `undo` and `op-log` recover.  jj runs no git hooks, so `commit` and `merge` check the message themselves (no
  `Claude-Session:` trailer).
- **Conflicts** never abort in jj: a conflicted merge or rebase is kept and `vcs conflicts [REVSET]` lists it, to be
  resolved in place (`jj new <change>`, fix, `jj squash`).  git mode keeps git's behaviour: the merge or rebase is
  aborted and reported.
- **The queue runner (jj since 2026-12-07):** its checkouts (charmi-queue, -fast, -precheck) are colocated jj
  clones of their own (`vcs.runner_clone`: no shared op log with the agents' workspaces; untracked build output is
  never snapshotted; fsmonitor is off: background snapshots would race the runner's git
  commands).  A batch is one `jj new BATCH LANE` merge change per lane (`merge_queue.merge_lanes`), so master-ci's
  first-parent bisect still names a lane; generated files are settled on the merge change (goldens, VS Code
  snapshots and decision drafts take the batch's side and are regenerated, ratchet and style baselines go through
  `merge_drivers`, `docs/decisions.md`/`docs/backlog.md` are a union).  A lane that still conflicts with the trunk
  leaves the batch and is held with a **resolve task**: its conflicted merge is a change in the main jj repo
  (`vcs.resolve_task`), named in the hold (`jj new CHANGE`, resolve, `jj squash`, `jj bookmark set LANE -r CHANGE`,
  `jj git push -b LANE`).  A clash with another lane of the batch only defers it.  A master that moved is merged in
  as one more merge change; master itself is pushed with `git push HEAD:master`, which a server refuses unless it is
  a fast-forward (`jj git push` would force a moved bookmark).  master-ci, seed_step and publish_o2 keep git
  worktrees for their read-only checkouts of master.

Tests: `tests/unit/test_vcs.py` runs every operation in a temp git repo and a temp colocated jj repo.

## Profiling

Every binary charmc builds is profiler-ready, in `dev` and `release` alike: each function keeps a frame pointer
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
which tool and options were used.  Frame pointers cost a register and a push/pop per non-leaf function: not measurable on a call-heavy
benchmark here (binary +0.5%), 1-2% in the literature, the price Go, Fedora and Ubuntu pay for working profiles by
default.

## Packaging services: `charmi package`

`[package.service]` in `charmi.toml` makes `charmi package` write a hardened `Type=notify` systemd unit (`NAME.service`, `Documentation=man:NAME(1)` followed by `[package] homepage` when set, `TimeoutStopSec=90s`, a dynamic user, `StateDirectory=` and `LogsDirectory=`, `ConfigurationDirectory=<pkg>` when `[package.dist] etc` is non-empty, systemd credentials; the full key table is in `charmc/src/tools/sdunit.charmi`).  A service that sets `listen` also gets `NAME.socket`, which is how a redeploy drops no request:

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
  no-ops (macOS and Windows live service runs are verified manually).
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
  default, a `%config(noreplace)` file in `.rpm`, in `.deb` a default under `usr/share/NAME/etc-defaults/` that `postinst` copies to `/etc` only when absent (never a dpkg conffile: an upgrade over an edited file must not prompt; `purge` removes it), and via `pkgetc.install` in Homebrew), and bash/zsh/fish
  completions.  `[package.dist] etc = [...]` stages additional conffiles under `etc/NAME/`, staging each string
  entry by its basename (e.g. `"data/dist/app.toml"` -> `etc/NAME/app.toml`) and accepting `{ src = "...", dst = "..." }`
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

One program, several configurations (`NAME --instance I`, docs/proposals/multi-instance.md).  The key replaces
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
  program that talks to the Service Control Manager (`std.service` on Windows, slice 12o-16) to report `RUNNING`.
- The OCI image (one image, no instance baked in) sets `XDG_CONFIG_HOME=/etc` and `XDG_STATE_HOME=/var/lib`, exposes
  no port and has no default `Cmd`: `docker run -v ...:/etc/NAME:ro NAME --instance I`.
- The brew formula has no `service do` (brew runs one service per formula); its caveats name the install command.
