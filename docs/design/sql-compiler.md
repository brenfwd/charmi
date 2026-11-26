# The SQL compiler of `std.db.orm`

Decision `orm-sql-compiler` (docs/decisions/unassigned/orm-sql-compiler.md).  Status: unit 0 (window functions in
the current checker, this design) landed by lane `orm-sql-windows`; units 1-3 (parser, grammar tables, SELECT typed
on the tree: std/db/sql/typing*, resolve, render) by lanes sql-compiler-1 to -3; units 4-8 are planned.

`db.query { SELECT .. }` is checked while the program compiles: names, types, nullability, parameters, the row
type.  Until now the checker was a single pass that parsed, typed and rendered a growing subset of SQLite, and
every construct it did not know was a compile error, even in a valid statement.  Fridgie's stress test (18
queries, 40 one-feature probes) hit eleven such walls: window functions, `->>`, math functions, USING, NATURAL,
row values, MATERIALIZED, bitwise operators, RIGHT/FULL JOIN, `VALUES` in FROM, `UPDATE .. SET (a, b) = ..`.
This document replaces "a subset with one-off fixes" by a compiler for the whole dialect.

## The rule

1. **Every valid statement parses.**  The parser covers the dialect's complete grammar (for SQLite: every syntax
   diagram of sqlite.org/lang that a statement macro can hold: select-stmt, expr, join-clause, window-defn,
   with-clause, upsert, returning, insert, update, delete, values, plus `PRAGMA` functions and the table-valued
   functions).  Parsing is a layer of its own, producing an AST; a syntax error is reported at its token, with the
   fix as `help`.
2. **Typing degrades, never refuses what it does not know.**  The typer walks the AST.  A node it can type gets a
   precise type (`i64`, `?String`, the column's own Charmi type).  A node it cannot type yet gets the *checked at
   run time* type (`Kind.Any`): `query_as` decodes it into the row field's type and reports a mismatch as an
   error value, as it does for `json_extract` today.  Only real mistakes fail the build: an unknown table, column,
   function or window; a type the row field cannot hold; NULL into a NOT NULL column; a parameter of the wrong
   type; an aggregate where SQL forbids one.
3. **The tables are the dialect's own.**  Functions, operators, keywords and types come from the dialect's
   documentation lists (for SQLite: core, date and time, math, JSON with `->` / `->>`, aggregate and window
   functions), each with a signature and a nullability rule.  A function in the dialect's list but without a
   precise rule yet is typed `Any`; a name in no list is an error with did-you-mean.
4. **Conformance is proven.**  A corpus runs in CI: every valid statement must parse and type-check, and its
   rows (through `query_as`) must equal the dialect engine's own run of the same text.  The docs carry a coverage
   table per grammar node.

## Layers

```
tokens (std.db.orm.core)  ->  parse (AST, dialect grammar hooks)  ->  resolve (scopes, names)
   ->  type (Ty per node, dialect tables, degrade to Any)  ->  render (dialect quoting, placeholders)
   ->  the macro's code (binder, row decoder: std/db/orm.charmi, unchanged)
```

- **AST.** Flat arrays in comptime memory (`@comptime_alloc`, as the token array is): `Node { kind, tok, a, b,
  c, next }`, children by index, lists by `next`.  Every node keeps its first token, so every later error is at
  the token.  Kinds are the grammar's nodes (`Select`, `Compound`, `Join`, `Using`, `Cte`, `WindowDef`, `Frame`,
  `Call`, `Over`, `Binary`, `Unary`, `RowValue`, `Case`, `Cast`, `Param`, `Column`, `Subquery`, `Values`, ..).
- **Resolve** builds the scopes (FROM entries per level, CTEs, USING-merged columns, named windows) and binds
  every column reference; unknown names fail here with did-you-mean.
- **Type** is the current checker's rules moved onto nodes (kinds, nullability, parameter typing by context,
  GROUP BY checks), plus degradation.  It records for each result column a name, a `Ty` and the column it is.
- **Render** prints the AST back in canonical form (quoted names, `?N` placeholders) through the dialect's
  quoting and parameter style.  Output is byte-identical to today's for every statement that passes today
  (the port's regression check: tests/run/orm_*.charmi and std/db/orm.charmi's tests, plus a golden of rendered
  SQL for the corpus).

## Module map

Small modules, one job each: no file near the 1,500-line ratchet (aim under 600), no function over about 60
lines (a large `match` dispatches to one handler per kind), shared logic extracted once (a clause helper such as
`where_clause` is used by SELECT, UPDATE and DELETE alike).  Reviewers flag violations; every unit's brief
carries the rule.

```
std/db/sql.charmi                the public face: Dialect, func(), Kind, the statement entry point
std/db/sql/lex.charmi            Charmi tokens -> SQL tokens (today's std/db/orm/core.charmi token half)
std/db/sql/ast.charmi            Node, NodeKind, the arena (alloc, child lists, spans)
std/db/sql/parse.charmi          statement dispatch; the shared expect/eat/error helpers
std/db/sql/parse/expr.charmi     operators by precedence (from the dialect's table), primaries, CASE, CAST
std/db/sql/parse/select.charmi   core, compound, ORDER BY, LIMIT, VALUES
std/db/sql/parse/from.charmi     FROM items, joins (USING, NATURAL, RIGHT/FULL), table functions
std/db/sql/parse/with.charmi     WITH, CTE columns, MATERIALIZED
std/db/sql/parse/window.charmi   OVER, window definitions, frames, WINDOW
std/db/sql/parse/dml.charmi      INSERT, UPDATE, DELETE, upsert, RETURNING
std/db/sql/resolve.charmi        scopes, names, did-you-mean
std/db/sql/typing.charmi         the typing walk (`type` is a keyword); typing/expr, typing/call, typing/select,
                                 typing/window by area
std/db/sql/render.charmi         canonical SQL through the dialect's quoting and placeholders
std/db/sql/dialect.charmi        the Dialect interface and its lookups; with_functions / with_features / named (unit 7)
std/db/sql/signature.charmi      FnSig, OpSig, Kind, Rule, Nulls, affinity: how a dialect's tables are written
std/db/sql/grammar.charmi        Keyword, Prec, Production: the shape of a generated grammar
std/db/sql/sqlite.charmi         the SQLite dialect value; sqlite/functions.charmi (tables by family: core,
                                 date, math, json, aggregate, window), sqlite/operators.charmi,
                                 sqlite/grammar.charmi (generated)
std/db/orm/*                     the schema, the macros, binders and row decoders: callers of std.db.sql
```

Unit 0 follows the rule inside today's checker (std/db/orm/parse/window.charmi; `call` split into argument,
arity, aggregate and window helpers; `core_select`'s WHERE shares write.charmi's `where_clause`).

## The grammar source: SQLite's own

The SQLite dialect is driven by SQLite's official grammar and keyword list, vendored at the same version as the
library (third_party/deps.toml `sqlite-grammar`, public domain like the amalgamation): `src/parse.y` (the Lemon
grammar) and `tool/mkkeywordhash.c` (the keyword table).  A generator, `tools/sql_grammar.py`, reads them and
writes `std/db/sql/sqlite/grammar.charmi` (the keyword table with each keyword's fallback-to-identifier rule, the
productions as data for the parser's conformance check, operator precedences from parse.y's `%left` / `%right`),
**checked in** (std must compile with no tool run; the seed builds it), and CI checks it is current
(`tests/unit/test_sql_grammar.py`, as tests/unit/test_orm_sql_lists.py does for the editor's lists).  The parser
itself stays hand-written (Lemon's LALR tables would be slow to drive in the comptime interpreter, and a
hand-written recursive descent gives better errors at the token), and the conformance check proves it accepts
exactly parse.y's productions: every production has a corpus statement, and every corpus statement SQLite
accepts parses.  Bumping SQLite: bump the pin, regenerate, read the diff of grammar.charmi, add what changed.
This is the pattern of the dialect interface: each dialect names its grammar source (PostgreSQL's `gram.y` and
`kwlist.h` next), and its keyword and precedence tables are generated from it.

## Dialects: an open interface

A dialect is a comptime value implementing `std.db.sql.Dialect`, chosen by the driver: `sqlite.Driver` declares
`pub const DIALECT = sql.sqlite.DIALECT`, and `orm.Database(S, D)` reads `D.DIALECT`.  Hobby to Google scale
through one API: the same `db.query { .. }` checks against SQLite on a laptop and against PostgreSQL in
production; only the driver type changes, and a construct the target lacks is an error at its token.

```
pub const Dialect = struct {               // std/db/sql/dialect.charmi (unit 2)
    pub name: []u8,                         // "SQLite"
    pub version: u32,                       // 3054001: grammar gates ("RIGHT JOIN needs SQLite 3.39")
    pub gates: []Gate,                      // Feature -> the version that has it (NEVER: not in this dialect)
    pub grammar: Grammar,                   // generated: keywords (+ fallback to identifier), precedences, productions
    pub functions: []FnSig,                 // name, arity, argument kinds, result rule, nullability rule, since, doc
    pub operators: []OpSig,                 // spelling, grammar token (its precedence), operand and result kinds
    pub types: Types,                       // declared type name -> affinity rules (Kind via kind_of)
    pub quoting: Quoting,                   // "name" | `name`: data, so a comptime caller quotes (quote_ident)
    pub placeholder: Placeholder,           // ?1 | $1 | ?: data (placeholder(d, n))
    pub hooks: []Hook,                      // grammar beyond the shared parser's: site, lead word, production
}
```

- **Shared core:** the AST, resolution and typing are dialect-free; a dialect supplies tables and hooks.
  SQLite's rules (affinity, `0`/`1` as bool, `IS` on any value) live in its tables, not in the core.
- **Restriction:** a feature switch off makes its construct an error at the token with help: `RIGHT JOIN is not
  in SQLite 3.38 (needs 3.39)`, `ON CONFLICT is not MySQL: write ON DUPLICATE KEY UPDATE`.
- **Extension, without forking std:** a dialect value is data, so a package composes one:

```
// An application-defined function registered on the connection (sqlite3_create_function), typed for the checker.
const app_sql = sql.sqlite.DIALECT.with_functions(&[
    sql.func("slugify", 1, 1, "T", sql.Rule.Fixed, Kind.Text, sql.Nulls.Args),
])

// A small dialect variant: libSQL is SQLite plus vector functions and ALTER COLUMN.
pub const LIBSQL = sql.sqlite.DIALECT
    .named("libSQL")
    .with_functions(&[sql.func("vector_distance_cos", 2, 2, "BB", sql.Rule.Fixed, Kind.Real, sql.Nulls.Args)])
    .with_features(.{ alter_column: true })

pub const Driver = sqlite.Driver.with_dialect(LIBSQL)   // one spelling: a driver carries its dialect
```

  `sql.func` is spelt positionally above for brevity; unit 7 gives it named fields or a builder
  (`sql.function("slugify").arg(.Text).returns(.Text).null_if_any_arg()`).  A derived dialect inherits every
  table, switch and hook of its base; `with_*` replaces or adds entries by name.  A dialect error names the
  dialect and version the driver chose ("RIGHT JOIN needs SQLite >= 3.39, and this driver's dialect is SQLite
  3.38"; "`->>` is not in MySQL 5.7").
  PostGIS, DuckDB, an SQLite loadable extension: the same.  std ships SQLite as the reference implementation;
  PostgreSQL and MySQL are the next ones (each with its corpus).

## Extension policy: the dialect's real grammar, no more

A dialect accepts exactly its engine's grammar by default, so SQL that compiles in Charmi pastes into `sqlite3`
(or `psql`) unchanged.  A rewrite that accepts what the engine refuses is removed, or kept only as an opt-in
dialect extension (`.with_features(.{ values_alias: true })`), documented as such.  When the default dialect
refuses such a form, the error names the portable spelling.  First case: `(VALUES ..) AS v(k, label)` (a column
list on a FROM item; PostgreSQL grammar, a syntax error in sqlite3 3.46), which lane orm-sql-bugs-2 rewrites into
`SELECT column1 AS k ..`: unit 1 refuses it at the `(` of the column list, with help
`WITH v(k, label) AS (VALUES ..)`.  The Charmi spellings that are not SQL text (`"text"` for `'text'`, `$name`
parameters, `==`) are the statement macro's surface, not grammar extensions; the rendered SQL is the engine's.

## Typing rules worth stating

- Ranking functions (`row_number`, `rank`, `dense_rank`, `ntile`) are non-null integers; `percent_rank` and
  `cume_dist` non-null reals.
- `lag(x)` / `lead(x)` are `x`'s type and nullable; with a default, NULL only when `x` or the default may be.
- An aggregate over a window frame that holds the current row reads one row at least: NULL only when its values
  may be.  A frame that can be empty (`ROWS BETWEEN 1 FOLLOWING AND 2 FOLLOWING`, `EXCLUDE CURRENT ROW`) or a
  FILTER makes `sum`, `avg`, `min`, `max`, `first_value` nullable.
- `x -> path` is JSON text, `x ->> path` an `Any` value; both nullable (a missing path).
- Math functions with a domain (`sqrt`, `ln`, `log`, `acos`, `pow`, `mod`) are nullable (SQLite returns NULL
  outside it); `floor`, `ceil`, `trunc` keep an integer argument's kind.
- A bare column next to a lone `min()`/`max()` stays an error (SQLite's documented "bare column" rule is not
  taken): the help writes `ORDER BY x DESC LIMIT 1` or a `WHERE x = (SELECT max(x) ..)` instead.

## Conformance

- **Corpus:** `tests/sql/<dialect>/*.test` in sqllogictest's record format (`statement ok`, `query <types>
  <sort> <label>`, rows).  Seeds: fridgie's sqltorture (q01-q18, w1-w4, s1-s7, p1-p4, the batch-4 probes) and the
  sqllogictest `select1`-`select5` and `evidence/` files that use SQLite only (public domain, like SQLite).  A
  case that needs no schema of its own uses the corpus's shared schema.
- **Runner:** `tools/sql_conformance.py` (tests: `tests/unit/test_sql_conformance*.py`) generates one Charmi program per file (each query a
  `db.query_as` with a row type derived from the expected column kinds), builds it once, and compares its rows
  with Python's sqlite3 running the same text.  A statement the checker refuses that SQLite accepts is a failure,
  listed by grammar node.
- **Coverage table:** docs/std/30-typed-sql.md "Conformance" lists each grammar construct with its cases and their
  statuses (pass, rejected, unsupported, fail); `tools/sql_conformance.py docs` regenerates it from
  `tests/sql/expected.tsv`.  Per-node *parsed* / *typed* columns follow when the new parser lands.

## Magic

The bar is MAGICAL (docs/design/README.md's language-feature gate): the right thing is easy, errors sit at the
token with the fix, boilerplate is generated, the editor knows every name.

Fridgie's q04 before (window functions refused; the query lived as a comment, and the code computed `lag` and
`ntile` in Charmi over all the rows):

```
error[C0005]: window functions (`OVER (..)`) are not supported
  = help: compute the running value in Charmi over the rows, or use a correlated subquery
```

After (it compiles; `prev_qty` must be `?i64` because the first row has no previous one, and the checker says so
if the field is `i64`):

```
const Q04 = struct { pub id: i64, pub qty: i64, pub prev_qty: ?i64, pub tile: i64, pub first_cust: String }
defer let rows = db.query_as(Q04, {
    SELECT id, qty, lag(qty) OVER w AS prev_qty, ntile(3) OVER w AS tile,
           first_value(customer) OVER w AS first_cust
    FROM orders WINDOW w AS (ORDER BY day, id) ORDER BY id
})?
```

Errors at the token, with the fix written out:

```
SELECT row_number() AS n FROM orders
       ^^^^^^^^^^ `row_number` is a window function: it needs `OVER (..)`
       = help: write `row_number(..) OVER (PARTITION BY .. ORDER BY ..)`
SELECT lag(qty) OVER v FROM orders WINDOW w AS (ORDER BY day)
                     ^ no window `v` in this SELECT
                     = help: did you mean `w`?
sum(qty) OVER (ORDER BY id ROWS BETWEEN 2 FOLLOWING AND CURRENT ROW)
                                                        ^^^^^^^ this frame ends before it starts
SELECT customer, max(qty) FROM orders
       ^^^^^^^^ `customer` is neither grouped nor aggregated
       = help: to read the row that holds the min or max, order by it and take one: `ORDER BY x DESC LIMIT 1`,
               or compare with a subquery: `WHERE x = (SELECT max(x) FROM ..)`; else `GROUP BY customer`
```

Generated: the row decoder, the binder and the parameter types come from the statement (unchanged); a dialect
extension is one `with_functions` line, and its functions complete and hover in the editor.

Editor: completion offers the window functions with their result types, `PARTITION BY` / `ORDER BY` / `ROWS` /
`RANGE` / `GROUPS` / `UNBOUNDED` / `PRECEDING` / `FOLLOWING` / `EXCLUDE` inside `OVER (`, the SELECT's named
windows after `OVER `, and columns inside the window; hover on a function shows its signature and nullability
rule.  Units 1-8 keep this: the language server reads the dialect's tables, not a copy (today's
`SQL_FUNCTIONS` list in charmc/src/lsp/features_sql.charmi, kept equal by tests/unit/test_orm_sql_lists.py,
becomes generated from the dialect).

## Units (each one landable lane, 4 h at most)

| # | Unit | Done when |
|---|---|---|
| 0 | Window functions in the current checker; this design and its decision | landed (lane orm-sql-windows): tests/run/orm_sql_windows.charmi equals sqlite3 |
| 1 | The AST and the complete SQLite parser (`std.db.sql.parse`, through the `Dialect` interface's grammar switches), run first on every statement: syntax errors from it, at the token; the extension policy applied (`(VALUES ..) AS v(k, ..)` refused with the WITH form as help); a statement that parses but uses a construct the checker lacks takes the degraded path (rendered from tokens, result columns `Any`, tables still checked) instead of failing | sqllogictest select1-5 + fridgie parse; nothing that passes today changes |
| 2 | The grammar source: `sqlite-grammar` in deps.toml (parse.y, mkkeywordhash.c), `tools/sql_grammar.py` generating std/db/sql/sqlite/grammar.charmi (checked in, CI checks it is current), the parser's keyword and precedence tables read from it; the production conformance check.  `std.db.sql`: the `Dialect` interface, `sql.sqlite` with SQLite's complete function table (core, date, math, JSON, aggregate, window: signatures and nullability) and keyword list; the checker reads its tables from it; math functions (`SQLITE_ENABLE_MATH_FUNCTIONS` in third_party/deps.toml) | every SQLite function is accepted; LSP list generated from it |
| 3 | Resolve + type on the AST for SELECT (the current select/expr/names/types phases ported), render from the AST; byte-identical SQL for today's tests; degraded `Any` for nodes without rules | all tests/run/orm_* pass through the new path |
| 4 | INSERT / UPDATE / DELETE / upsert / RETURNING / patch parameters ported; the old single-pass checker deleted | old parser gone |
| 5 | Grammar breadth on the AST: JOIN USING / NATURAL, RIGHT/FULL (version-gated), row values, `VALUES` in FROM, `SET (a, b) = ..`, MATERIALIZED, bitwise and JSON operators, typed | fridgie batch 4 compiles |
| 6 | The conformance runner in CI (`tests/unit/test_sql_conformance.py`), the coverage table generated into the docs | runner green on the seeded corpus |
| 7 | Dialect extension API (`with_functions`, `with_features`, `named`), the driver's `DIALECT`, a test package defining a libSQL-like variant and an app function | the example above compiles and runs |
| 8 | LSP from the dialect: completion and hover of every function, operator, keyword and named window; snippets for `OVER (..)` | tests/lsp/test_orm_sql.py cases |

PostgreSQL and MySQL dialects are follow-ups after unit 8, each with its corpus.

## Alternatives rejected

- **Keep growing the subset.**  Each fridgie wall was a one-off fix; a valid statement could still fail to
  compile.  Rejected by the user (2026-11-25).
- **Parse at run time, or ask SQLite to prepare the statement at compile time** (`sqlite3_prepare` in comptime
  through the interpreter): it would give SQLite's own parse for free, but no types, no Charmi spans for errors,
  and no other dialect; it may come back as a conformance oracle in the test runner.
- **A closed dialect enum in std.**  Packages could not add DuckDB, libSQL or their own functions without forking
  std; a dialect is a value instead.

## What would change this

A comptime interpreter fast enough to run a generated (LALR) parser from SQLite's `parse.y` would replace the
hand-written parser of unit 2; the AST and the layers above stay.
