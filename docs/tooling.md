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
    Rule { name: "unwrap", on: .Method("unwrap"), action: .Lint, message: "`unwrap` panics on `None`" },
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
| `name` | its name in findings, `[fmt.rules]` and `// fmt-allow:`; kebab-case (`a-z`, `0-9`, `-`) |
| `on` | the matcher: `.Call("std.heap.page")` (a call of that function; `heap.page()` after `import std.heap` matches), `.Method("unwrap")` (a method call by name on any receiver, not a module function), `.Literal(.Str)` (`.Int`, `.Float`, `.Str`, `.Char`, `.Bool`, `.Null`), `.Import("std.process")` (an import of the module or of something in it) |
| `action` | `.Lint` (a warning), `.Forbid` (an error: `charmc fmt` exits 1, with or without `--check`), `.Rewrite` (the match is replaced) |
| `message`, `help` | what the finding says, and how to fix it (`help` is optional) |
| `rewrite` | for `.Rewrite`: the replacement; `$0` the matched code, `$1`..`$9` the arguments, `$args` all of them, `$recv` the method's receiver, `$$` a `$`; a receiver or argument followed by `.` is parenthesized when it needs it (`f(a + b, 1)` with `$1.g($2)` gives `(a + b).g(1)`) |
| `args` | optional: match a call only with this many arguments |
| `skip_tests` | optional: match nothing inside `test` blocks |

The rules are read as constant data, not run: every field is a literal (a string, an integer, a bool, an enum
shorthand) written in the `Rule { ... }` itself, so a plugin cannot do I/O and its result depends only on the
source.  A `const`, a helper function or `++` is not followed (each is an error naming the field): repeat the
text.  A plugin is ordinary Charmi that imports `std.syntax.Rule`: `charmc check tools/fmt/rules.charmi`
type-checks it, and the editor completes `Rule` and its fields.

Matching is syntactic: `.Call` sees through the file's imports (`import std.heap as h` then `h.page()`, or
`import std.heap.page` then `page()`), and a name that is not imported matches only when written in full.
`.Method` does not know types: it skips calls on an imported module but matches a call on a local value or a
type of the same name (type-aware matchers are unit 2).  `.Literal` matches every literal of its kind, in tests too
(add `skip_tests: true`).

### Using plugins

```
# charmi.toml
[fmt]
plugins = ["tools/fmt/rules.charmi"]   # relative to charmi.toml

[fmt.rules]
unwrap = "forbid"                      # "allow" (off), "lint" or "forbid": overrides the rule's action
```

`charmc fmt` (and `--check`) inside the package runs the rules on every file before formatting it: findings go to
stderr as `path:LINE:COL: warning[NAME]: message` (`error[...]` for a forbidden match, `note[...]` with the
replacement for a rewrite), sorted by position; rewrites are applied and then formatted with the rest, so
`--check` shows them in the file's diff.  A method call is reported at its name (`x.unwrap()` at `unwrap`).
A rewrite whose result does not parse is an error naming the rule and leaves the file alone.  When two rewrites
overlap (`f(f(1))`), the outer one is applied and the inner one is reported "run again".  A file with
`// fmt: ignore-file` is left to itself by the plugins too.  A dependency's plugin (`"dep:NAME/path.charmi"`) is
not supported yet.

Silence a finding with `// fmt-allow: NAME` (several: `NAME, NAME`) at the end of its line, alone on the line
above it, or alone on the line above anything holding it that starts a line (an item, a method, a statement).
A name in `// fmt-allow:` that no plugin defines is a warning, so a misspelling does not silently silence
nothing.

### One-shot rules

`charmc fmt --rule FILE [--check] PATHS` runs only FILE's rules (not the charmi.toml plugins) and does not
reformat.  From the repository, `./x fmt-try` takes the rules on stdin:

```
./x fmt-try charmc/src/fmt <<'EOF'
import std.syntax.Rule

pub const rules = [Rule { name: "unwrap", on: .Method("unwrap"), action: .Lint, message: "unwrap" }]
EOF
```

prints the findings (each rewrite as a `rewrite:` line) and the diff of the rewritten files; `--rewrite` writes
the rewrites.  The rules are kept under `build/fmt-try/` (the first output line names the file, which mistakes in
the rules point at), ready to move to `tools/fmt/`.

Exit status: 0 nothing to report beyond lints; 1 a forbidden match, a rewrite pending under `--check`, or a
rewrite that failed; 2 a usage error or a mistake in a plugin or in `[fmt]`.
