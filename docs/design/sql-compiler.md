# The SQL compiler of `std.db.orm`

`db.query { SELECT .. }` is checked while the program compiles: names, types, nullability, parameters, the row
type.  The checker is a compiler for the whole dialect (SQLite's): a parser, a resolver, a typer and a renderer
over one AST, not a subset with a one-off fix per construct.  A construct the typer has no rule for degrades to a
run-time-checked type instead of refusing a valid statement.

## The rule

1. **Every valid statement parses.**  The parser covers the dialect's complete grammar (for SQLite: every syntax
   diagram of sqlite.org/lang that a statement macro can hold: select-stmt, expr, join-clause, window-defn,
   with-clause, upsert, returning, insert, update, delete, values, plus `PRAGMA` functions and the table-valued
   functions).  Parsing is a layer of its own, producing an AST; a syntax error is reported at its token, with the
   fix as `help`.
2. **Typing degrades, never refuses what it does not know.**  The typer walks the AST.  A node it can type gets a
   precise type (`i64`, `?String`, the column's own Charmi type).  A node it cannot type yet gets the *checked at
   run time* type (`Kind.Any`): `query_as` decodes it into the row field's type and reports a mismatch as an
   error value, as it does for `json_extract`.  Only real mistakes fail the build: an unknown table, column,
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
- **Type** holds the rules on nodes (kinds, nullability, parameter typing by context,
  GROUP BY checks), plus degradation.  It records for each result column a name, a `Ty` and the column it is.
- **Render** prints the AST back in canonical form (quoted names, `?N` placeholders) through the dialect's
  quoting and parameter style.

## Module map

Small modules, one job each: no file near the file-length limit, no function over about 60 lines (a large `match`
dispatches to one handler per kind), shared logic extracted once (a clause helper such as `where_clause` is used
by SELECT, UPDATE and DELETE alike).

```
std/db/sql.charmi                the public face: Dialect, function(), Kind, Rule, Nulls
std/db/sql/lex.charmi            Charmi tokens -> SQL tokens
std/db/sql/ast.charmi            Node, NodeKind, the arena (alloc, child lists, spans)
std/db/sql/parse.charmi          statement dispatch; the shared expect/eat/error helpers
std/db/sql/parse/expr.charmi     operators by precedence (from the dialect's table); primary.charmi: primaries,
                                 CASE, CAST
std/db/sql/parse/select.charmi   core, compound, ORDER BY, LIMIT, VALUES
std/db/sql/parse/from.charmi     FROM items, joins (USING, NATURAL, RIGHT/FULL), table functions
std/db/sql/parse/with.charmi     WITH, CTE columns, MATERIALIZED
std/db/sql/parse/window.charmi   OVER, window definitions, frames, WINDOW
std/db/sql/parse/dml.charmi      INSERT, UPDATE, DELETE, upsert, RETURNING
std/db/sql/pragmas.charmi        PRAGMA functions
std/db/sql/scope.charmi          the scopes of a statement; resolve.charmi: names, did-you-mean
std/db/sql/typing.charmi         the typing walk (`type` is a keyword); typing/expr, typing/call, typing/select,
                                 typing/window, typing/write, typing/narrow, typing/rules by area
std/db/sql/render.charmi         canonical SQL through the dialect's quoting and placeholders
std/db/sql/dialect.charmi        the Dialect value and its lookups; named / with_functions / with_features /
                                 with_gates / with_operators
std/db/sql/signature.charmi      FnSig, OpSig, Kind, Rule, Nulls, affinity: how a dialect's tables are written
std/db/sql/grammar.charmi        Keyword, Prec, Production: the shape of a generated grammar
std/db/sql/sqlite.charmi         the SQLite dialect value; sqlite/functions.charmi (tables by family: core,
                                 date, aggregate, window; functions/math, json, fts5), sqlite/operators.charmi,
                                 sqlite/grammar.charmi (generated)
std/db/orm/*                     the schema, the macros, binders and row decoders: callers of std.db.sql
```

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
This is the pattern of the dialect interface: each dialect names its grammar source, and its keyword and
precedence tables are generated from it.

## Dialects: an open interface

A dialect is a comptime value implementing `std.db.sql.Dialect`, chosen by the driver: `sqlite.Driver` declares
`pub const DIALECT = sql.sqlite.DIALECT`, and `orm.Database(S, D)` reads `D.DIALECT`.
A construct the target lacks is an error
at its token.

```
pub const Dialect = struct {               // std/db/sql/dialect.charmi
    pub name: []u8,                         // "SQLite"
    pub version: u32,                       // 3054001: grammar gates ("RIGHT JOIN needs SQLite 3.39")
    pub gates: []Gate,                      // Feature -> the version that has it (NEVER: not in this dialect)
    pub grammar: Grammar,                   // generated: keywords (+ fallback to identifier), precedences, productions
    pub functions: []FnSig,                 // name, arity, argument kinds, result rule, nullability rule, since, doc
    pub operators: []OpSig,                 // spelling, grammar token (its precedence), operand and result kinds
    pub types: Types,                       // declared type name -> affinity rules
    pub quoting: Quoting,                   // open and close quote: data, so a comptime caller quotes (quote_ident)
    pub placeholder: Placeholder,           // ?1 | $1 | ?: data (placeholder(d, n))
    pub hooks: []Hook,                      // grammar beyond the shared parser's: site, lead word, production
}
```

- **Shared core:** the AST, resolution and typing are dialect-free; a dialect supplies tables and hooks.
  SQLite's rules (affinity, `0`/`1` as bool, `IS` on any value) live in its tables, not in the core.
- **Restriction:** a feature switched off, or newer than the dialect's version, makes its construct an error at the
  token with help (`RIGHT JOIN` needs SQLite 3.39).
- **Extension, without forking std:** a dialect value is data, so a package composes one:

```
// An application-defined function registered on the connection (sqlite3_create_function), typed for the checker.
const app_sql = sql.sqlite.DIALECT.with_functions(&[
    sql.function("slugify").arg(.Text).returns(.Text).null_if_any_arg(),
])

// A small dialect variant: libSQL is SQLite plus vector functions.
pub const LIBSQL = sql.sqlite.DIALECT
    .named("libSQL")
    .with_functions(&[sql.function("vector_distance_cos").arg(.Blob).arg(.Blob).returns(.Real).null_if_any_arg()])
    .with_features(&[(sql.Feature.RightJoin, true)])

pub const Driver = sqlite.Driver.with_dialect(LIBSQL)   // one spelling: a driver carries its dialect
```

  A derived dialect inherits every
  table, switch and hook of its base; `with_*` replaces or adds entries by name.  A dialect error names the
  dialect and version the driver chose.  An SQLite loadable extension is the same.  std ships SQLite as the
  reference implementation.

## Extension policy: the dialect's real grammar, no more

A dialect accepts exactly its engine's grammar by default, so SQL that compiles in Charmi pastes into `sqlite3`
unchanged.  A rewrite that accepts what the engine refuses is removed, or kept only as an opt-in dialect
extension (`with_features`), documented as such.  When the default dialect refuses such a form, the error names the
portable spelling.  Example: `(VALUES ..) AS v(k, label)` (a column list on a FROM item; PostgreSQL grammar, a
syntax error in sqlite3) is refused at the `(` of the column list, with help `WITH v(k, label) AS (VALUES ..)`.
The Charmi spellings that are not SQL text (`"text"` for `'text'`, `$name` parameters, `==`) are the statement
macro's surface, not grammar extensions; the rendered SQL is the engine's.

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
  <sort> <label>`, rows): torture queries from a real application and the sqllogictest `select` and `evidence`
  files that use SQLite only (public domain, like SQLite).  A case that needs no schema of its own uses the
  corpus's shared schema.
- **Runner:** `tools/sql_conformance.py` (tests: `tests/unit/test_sql_conformance*.py`)
  generates one Charmi program per file (each query a
  `db.query_as` with a row type derived from the expected column kinds), builds it once, and compares its rows
  with Python's sqlite3 running the same text.  A statement the checker refuses that SQLite accepts is a failure,
  listed by grammar node.
- **Coverage table:** docs/std/30-typed-sql.md "Conformance" lists each grammar construct with its cases and their
  statuses (pass, rejected, unsupported, fail); `tools/sql_conformance.py docs` regenerates it from
  `tests/sql/expected.tsv`.

## Magic

The right thing is easy, errors sit at the token with the fix, boilerplate is generated, the editor knows every
name.

A query with window functions compiles; `prev_qty` must be `?i64` because the first row has no previous one, and
the checker says so if the field is `i64`:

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
rule.  The language server reads the dialect's tables (charmc/src/lsp/features_sql_dialect.charmi); its fallback
`SQL_FUNCTIONS` list in charmc/src/lsp/features_sql.charmi is kept equal by tests/unit/test_orm_sql_lists.py.

## Alternatives rejected

- **Keep growing a subset.**  Each missing construct (window functions, `->>`, USING, row values, ...) was a
  one-off fix, and a valid statement could still fail to compile.
- **Parse at run time, or ask SQLite to prepare the statement at compile time** (`sqlite3_prepare` in comptime
  through the interpreter): it would give SQLite's own parse for free, but no types, no Charmi spans for errors,
  and no other dialect; it may come back as a conformance oracle in the test runner.
- **A closed dialect enum in std.**  Packages could not add DuckDB, libSQL or their own functions without forking
  std; a dialect is a value instead.

## What would change this

A comptime interpreter fast enough to run a generated (LALR) parser from SQLite's `parse.y` would replace the
hand-written parser; the AST and the layers above stay.
