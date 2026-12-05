# Typed SQL: `std.db.orm`

`std.db.orm` turns plain structs into a database schema and checks every SQL statement against it when the
program compiles.  A statement is written inline, as SQL; its names, types and clauses are checked, its result
columns become a row struct, and its `$parameters` bind Charmi values of the right type.  Nothing is parsed or
built at run time: each statement is one prepared SQL string, so there is no injection to get wrong.  It runs on
any `std.db` driver; SQLite is `std.db.sqlite` (decision std-orm).

## The schema is structs

```charmi
import std.db.orm
import std.db.sqlite

const Product = struct {
    @orm.primary_key pub id: i64,                     // INTEGER PRIMARY KEY: the rowid, given by INSERT
    @orm.unique pub upc: ?[]u8,                       // `?T`: the column may be NULL
    @orm.check("length(trim(name)) > 0") pub name: []u8,
    @orm.default("'item'") pub unit: []u8,            // an INSERT may leave it out
    @orm.index pub times_bought: i64,                 // CREATE INDEX "products.times_bought"
    @orm.index(name = "products_name", collate = .Nocase) pub brand: ?[]u8,
    @orm.references(table = "products", on_delete = "SET NULL") pub replaced_by: ?i64,
}

const Db = orm.Database(struct { pub products: Product }, sqlite.Driver)

var db = Db.open(env.allocator(), "fridge.db")?
defer db.close()
db.create_tables()?                                  // CREATE TABLE / INDEX IF NOT EXISTS, views
```

A column is an integer type, `bool`, `f64`, `[]u8` or `String` (TEXT), a plain `enum` without payloads (TEXT, with an
auto-generated `CHECK ("col" IN ('v1', 'v2', ...))`), `List(u8)` (a BLOB), or `?` of one, and `NOT NULL` unless it is
`?T`, except an `INTEGER PRIMARY KEY`: that is SQLite's rowid, never NULL, and the DDL writes it as SQLite's own idiom
does (`"id" INTEGER PRIMARY KEY`), so `pragma_table_info` reads the same for an ORM table and a hand-written one.  `@orm.index` names its index `"table.column"`; `name =` names it, and `collate =`
(`.Binary`, `.Nocase`, `.Rtrim`) makes it compare by that collation: the `brand` above is
`CREATE INDEX "products_name" ON "products" ("brand" COLLATE NOCASE)`.

The schema struct's `pub` fields are the tables, in the order `create_tables` makes them.  `Db.CREATE` is the
whole DDL as a string; for migrations (docs/std/31-database-migrations.md) it comes in parts:

| Call | Gives |
|---|---|
| `orm.tables_sql(Schema)` | every table with its indexes, views left out: a plan's first step, `Step.sql("tables", orm.tables_sql(Schema))` |
| `orm.table_ddl(Schema, "items")` | one table with its indexes, by name (a wrong name is a compile error at the call, with the closest name): `Step.rebuild("items", orm.table_ddl(Schema, "items"))` |
| `orm.views_sql(Schema)` | every view, `DROP VIEW IF EXISTS` and `CREATE VIEW` in declared order: a plan's `objects` |
| `orm.struct_table_sql("items", Item)` | a table from one row struct, without a schema (what `Step.create_table` runs) |

**Raw SQL** is the escape hatch for what the statements do not cover: `db.exec_sql(text)` runs a step that returns
no rows (a PRAGMA that sets something, `ALTER TABLE`, a trigger), unchecked; `db.connection()` is the driver's
connection (`std.db`), whose `statement(sql)` steps and reads rows by hand.  SQLite's own tables need neither:
`sqlite_master` (`sqlite_schema`) and every `pragma_NAME` table function of SQLite's documented pragmas
(`pragma_table_info("t")`, `pragma_application_id`, `pragma_journal_mode`, ..) are read like tables, checked and typed;
`PRAGMA name` and `PRAGMA name = v` answer typed rows too (`db.scalar(String, { PRAGMA journal_mode = WAL })`), and
`std.db.sql.pragmas` is the list.  `changes()`, `total_changes()` and
`last_insert_rowid()` are functions:

```charmi
let needs = db.first {
    SELECT EXISTS (SELECT 1 FROM sqlite_master WHERE type = "table" AND name = "items")
       AND NOT EXISTS (SELECT 1 FROM pragma_table_info("items") WHERE name = "receipt_id") AS missing
}? ?? return Err(error.NoAnswer)
if needs.missing { db.exec_sql("ALTER TABLE items ADD COLUMN receipt_id INTEGER")? }
let rev = db.first { SELECT total_changes() + (SELECT data_version FROM pragma_data_version) AS n }?
```

## Statements

| Macro | Returns |
|---|---|
| `db.query { SELECT .. }` | every row: a `List` of a struct with one field per result column |
| `db.query_as(Row, { .. })` | every row, as your struct `Row` |
| `db.first { .. }` / `db.first_as(Row, { .. })` | the first row, or None |
| `db.scalar(T, { .. })` | one column of the first row as `orm.First(T)` (no `AS` alias or wrapper struct needed) |
| `db.exec { INSERT / UPDATE / DELETE .. }` | the number of rows changed (`u64`) |
| `Db.sql { .. }` | the SQL the macros prepare, as a string |

```charmi
let min: i64 = 2
defer let popular = db.query {
    SELECT name, times_bought FROM products WHERE times_bought >= $min ORDER BY name COLLATE NOCASE
}?
for p in popular.as_slice() { out.println("{}: {}", &p.name, p.times_bought)? }   // p.times_bought: i64

let id = db.first { INSERT INTO products (name) VALUES ($name) RETURNING id }? ?? return Err(error.NotAdded)
let gone = db.exec { DELETE FROM products WHERE id = $(id.id) }?
```

Text comes back as `String` (the row owns it; `defer let rows = ..` releases them).  A column's own Charmi type
is kept: a `u32` column reads as `u32`.  A value that may be NULL is `?T`: a nullable column, the right side of a
LEFT JOIN (the left side of a RIGHT JOIN, both of a FULL JOIN), an aggregate outside a GROUP BY (inside one, an
aggregate of values that are not NULL is not NULL), a scalar subquery.

A result column is named by its alias, its column (`name`), or its call (`count` for `count(*)`, `max_age` for
`max(age)`).  A name an earlier column has takes its table's: `SELECT x.a, y.a` of a self-join gives `a` and `y_a`,
`count(a.id), count(b.id)` gives `count_id` and `count_b_id`; any other unnamed column needs `AS name`.  An alias
may be a string, as in SQLite: `AS "total"`.

**Parameters** are `$name`, `$a.b.c` or `$(expression)`.  A parameter takes the type of where its value goes:
`age > $min` binds the type of `age`; `SET notes = $notes` binds `?[]u8` when `notes` is nullable, so `None`
writes NULL; `coalesce($quantity, 1)` takes a `?f64`.  A text parameter takes a `[]u8`, a `String` or a
reference to one (`?` of one where NULL fits), so a JSON-decoded body binds as it is: `$body.name` with
`name: String`.  `IN $ids` binds a list: a slice, array or `List` of the left side's type (`String`s for a text
column), as one JSON array that `json_each` reads, so the statement is prepared once whatever the length
(`WHERE id IN $ids` renders `"id" IN (SELECT value FROM json_each(?1))`; an empty list matches nothing).  A blob
parameter takes a `[]u8` or a `List(u8)`:

```charmi
let set = db.exec { UPDATE receipts SET image = $bytes, image_type = $kind WHERE id = $id }?
let img = db.first { SELECT image, image_type FROM receipts WHERE id = $id AND image IS NOT NULL }?
// img: ?struct { image: ?List(u8), image_type: ?String }
```

**What is checked**: every table, column and function name (with a did-you-mean); ambiguity across joins; the
kinds on both sides of a comparison, in arithmetic, in a function's arguments and in CASE branches; `= NULL`;
conditions that are not true or false; aggregates outside the select list and HAVING; plain columns beside an
aggregate that are not grouped; an INSERT that leaves out a NOT NULL column with no default; NULL (or a value that
may be NULL) written to a NOT NULL column; ON CONFLICT on columns that are not unique; writes to a view; result
columns without a name or with the same name.  Each error is at the SQL token, with the fix as `help`.

A statement costs what it has when the program compiles: its tokens are kept in a list of their own length and
the schema's columns are read in place, so checking fridgie's 45 statements takes about 15 s of CPU and 1.2 GB
(it was 43 s and 2.3 GB).

The SQL covered: `WITH [RECURSIVE]`, compound selects (`UNION [ALL]`, `INTERSECT`, `EXCEPT`), joins, subqueries
in FROM, `(VALUES (1, "a"), (2, "b")) AS v` as a table (columns `column1 ..`; name them with a CTE,
`WITH v(k, label) AS (VALUES ..)`: SQLite has no `AS v(k, label)`, and std.db.orm accepts SQLite's grammar and no
more, so its SQL always pastes into sqlite3), `RIGHT` and `FULL [OUTER] JOIN`, `GROUP BY 1`,
`IS [NOT] DISTINCT FROM`, scalar subqueries, `EXISTS`, `IN (SELECT ..)`, CASE, CAST, COLLATE, `count(*) FILTER (WHERE ..)`,
`count(DISTINCT ..)`, an aggregate's own `ORDER BY` (`group_concat(name, ", " ORDER BY name)`, SQLite 3.44),
`json_each(..)` as a table; `INSERT .. VALUES | SELECT | DEFAULT VALUES`, `INSERT OR ..`,
`ON CONFLICT (..) DO NOTHING | DO UPDATE SET .. [WHERE ..]` with `excluded.col` (the target is a unique column, the primary key, or all the columns of an `@orm.unique_together` key, in any order); `UPDATE .. SET .. [FROM ..]
WHERE` (SQLite 3.33: the FROM's tables and subqueries are in scope in the SET and WHERE, so a value worked out per
row is written once); `WITH .. UPDATE | INSERT | DELETE`; `DELETE`; `RETURNING` (of the written table's row).  Functions: every function of SQLite as std.db.sqlite builds it (the core, date and time, math, JSON, aggregate and
window functions of sqlite.org's lists), each with its argument kinds, result type and nullability, from the
dialect's table (`std.db.sql.sqlite.functions`; a math function with a domain, `sqrt`, `ln`, `pow`, is nullable;
`floor`, `ceil`, `trunc` keep an integer an integer; `iif(c, v)` without an else is nullable).  SQL text is written in double
quotes, `"Fridge"` (the macro renders `'Fridge'`).  A `""` inside the text is an escaped quote (`"say ""hi"""` is `say "hi"`).  SQL's `-- comment` is not supported (it is an error at the `--`): comments in a statement are Charmi's `//`.  A date function takes a number
(Julian day, Unix time) as its time value as well as text.  A parameter tested with `IS NULL` (`($cat IS NULL OR category_id = $cat)`) binds a `?T`, in every place the same `$cat` is written.  `TRUE` and `FALSE` are truth values; a literal `0` or `1`
also fills a `bool` field, and a truth value meeting a number (`coalesce(done, 0)`, a CASE with a `1` branch) stays
one.  A `$param` nothing in the statement types (`SELECT $devices AS devices`) binds as its Charmi value is: an
integer, `f64`, `bool`, text (`[]u8`, `String`, an enum's name) or `?` of one, and the column has that type.  An
integer `$param` binds as its own width: compared, it takes any integer type (an `i32` id meets an `i64` key and a
view's `i32` column alike); written to a column, any type the column holds every value of (`i32` into an `i64`
column), and a narrowing store is an error at the parameter (`$(i32.try_from(x)?)`).

Every statement is first read by `std.db.sql`'s parser, which knows SQLite's whole grammar: a syntax error is
reported at its token (a misspelt keyword read as an alias, `SELECT a FORM t`, is named as such), and a construct
newer than the dialect's SQLite says which version brought it.  A SELECT is then resolved and typed on that tree:
JOIN USING / NATURAL merge their columns (`*` and an unqualified name see one), a JOIN without ON is a cross
join, the bitwise operators, `->` / `->>`, REGEXP and MATCH are typed by the dialect's operator table, a CAST to
any type name takes the dialect's affinity, `LIMIT n, m` renders as `LIMIT m OFFSET n`, and an alias may be a
string (`AS "total"`).  A part with no precise rule (a row value) is of the type checked at run time.  A write
that uses a construct its checker does not type yet (`SET (a, b) = ..`, an alias on the written table, a USING in
its subquery) still compile: tables checked, SQL from its own text, result columns checked at
run time (docs/design/sql-compiler.md, unit 4 types them).  When a column may be NULL and the row's field is not
optional, the error says why: the optional side of an outer join, an aggregate of no rows, a window frame that can
be empty, `lag` past the partition's edge, a CASE without ELSE, a subquery that finds no row.  OFFSET needs a
LIMIT, as in SQLite: `LIMIT -1 OFFSET n`.  Triggers and
`ALTER TABLE` are raw steps.  SQL text takes the Charmi escapes `\\ \" \' \n \t \r` as their characters:
`name LIKE "%\\_%" ESCAPE "\\"` is SQL's `ESCAPE '\'`.

### Window functions

A window function reads the rows of its window: `f(..) OVER (PARTITION BY .. ORDER BY .. frame)`, or `OVER w`
with `WINDOW w AS (..)` after HAVING.  Every aggregate takes a window too (`sum(qty) OVER (ORDER BY day)` is a
running total), with its FILTER before the OVER; a window over a GROUP BY's aggregates ranks the groups.

```charmi
// A running total: the frame holds the current row, so it is NULL only where `qty` may be.
const Running = struct { pub id: i64, pub total: i64, pub prev: ?i64, pub prev_or_0: i64 }
defer let rows = db.query_as(Running, {
    SELECT id, sum(qty) OVER (ORDER BY id) AS total,
           lag(qty) OVER (ORDER BY id) AS prev,            // NULL on the first row
           lag(qty, 1, 0) OVER (ORDER BY id) AS prev_or_0  // the default fills it
    FROM orders
})?

const Ranked = struct { pub customer: String, pub units: ?i64, pub place: i64, pub prev: ?i64 }
defer let rows = db.query_as(Ranked, {
    SELECT customer, sum(qty) AS units,
           rank() OVER (ORDER BY sum(qty) DESC) AS place,
           lag(sum(qty)) OVER (ORDER BY sum(qty) DESC) AS prev
    FROM orders GROUP BY customer ORDER BY place
})?
```

| Function | Type |
|---|---|
| `row_number()`, `rank()`, `dense_rank()`, `ntile(n)` | integer, never NULL |
| `percent_rank()`, `cume_dist()` | real in 0..1, never NULL |
| `lag(x [, offset [, default]])`, `lead(..)` | `x`'s type; NULL past the partition's edge, unless the default is not NULL |
| `first_value(x)`, `last_value(x)` | `x`'s type; NULL when `x` may be or the frame may be empty |
| `nth_value(x, n)` | `x`'s type, may be NULL |
| an aggregate `OVER (..)` | its type; NULL only when its values may be, or the frame may be empty, or it has a FILTER |

A default that may be NULL (`lag(qty, 1, note)` with a nullable `note`) makes the result nullable, and so does a
frame that can be empty: `sum(qty) OVER (ORDER BY id ROWS BETWEEN 2 FOLLOWING AND 3 FOLLOWING)` is a `?i64`.

Frames: `ROWS | RANGE | GROUPS` with one bound (`ROWS 2 PRECEDING`) or `BETWEEN a AND b` (`UNBOUNDED PRECEDING`,
`n PRECEDING`, `CURRENT ROW`, `n FOLLOWING`, `UNBOUNDED FOLLOWING`), then `EXCLUDE NO OTHERS | CURRENT ROW | GROUP |
TIES`.  A window may build on a named one: `OVER (w ROWS 1 PRECEDING)`.  Errors at the token: a window function
without OVER, OVER on a scalar function, a window function in WHERE / ON / GROUP BY / HAVING (compute it in a
CTE, then filter that), `no window `v` in this SELECT` with did-you-mean, a frame that ends before it starts,
GROUPS without ORDER BY, a RANGE offset over more than one ORDER BY term or over text, DISTINCT in a window
aggregate.  Two of them:

```
SELECT row_number() AS n FROM orders
error: `row_number` is a window function: it needs `OVER (..)`
  help: write `row_number(..) OVER (PARTITION BY .. ORDER BY ..)`
SELECT lag(qty) OVER v AS prev FROM orders WINDOW w AS (ORDER BY day)
error: no window `v` in this SELECT
  help: did you mean `w`?
```

A plain column beside a lone `max(x)` is refused (SQLite would take the row holding the max; decision
orm-sql-compiler): write `ORDER BY x DESC LIMIT 1`, or `WHERE x = (SELECT max(x) FROM ..)`.

## Row types you name

`query_as(Row, { .. })` reads into your own struct, so a row type can be returned from a function, encoded by `std.json`
and described to a client.  Each result column must be a field of `Row`, of a type that holds it (`String` for
text, `List(u8)` for a blob, `?` where the column may be NULL), and each field must be a column; a mismatch is an
error at the field.  The struct needs no `deinit`: `query_as` returns `orm.Rows(Row)`, whose `deinit` releases
each row's `String`s and blobs (a `List(Row)` when `Row` has a `deinit` of its own).  `first_as` returns
`orm.First(Row)`, which is `orm.OneRow(Row)` for a row that owns text or blobs, released the same way: `get()` borrows the row (None when there was none), `take()` keeps it
past the scope (its owner then releases it); a `Row` of plain values (no `String`, no blob) is plain `?Row`.

```charmi
const ProductRow = struct { pub id: i64, pub name: String, pub upc: ?String }

defer let rows = db.query_as(ProductRow, { SELECT id, name, upc FROM products ORDER BY id })?
defer let row = db.first_as(ProductRow, { SELECT id, name, upc FROM products WHERE id = $id })?
let product = row.get() ?? return Err(ApiError.NotFound)       // `&ProductRow`
```

An enum without payloads is a parameter too, mirroring the read: `$source` binds the variant name as text, a
`?Source` binds NULL for None, and a `??Source` patch field works (`source = $body.source ?? source`).  An enum
with payloads is an error at the parameter, with help.

Any JSON-encodable value — a struct, `List(T)` (`T != u8`), tuple, slice or array — binds directly to a `TEXT`
parameter (`INSERT`, `coalesce($b.lines, "[]")`, `$p.lines ?? lines`) as JSON text without a manual `json.to_bytes`
step.  Nullability is checked against the column: `?List(T)` is rejected for a `NOT NULL` column.

A single-column row list (such as `INSERT .. RETURNING id` or `SELECT id ..`) can be passed directly to `IN $made`
without copying its column into a `List(i64)` or `List(String)`.

A text column also fills a field that is an enum (by variant name: `'active'` is `Status.active`) or anything
`std.json` decodes (a struct, `List(T)`, `Map(String, V)`, a tuple), from the JSON the column holds: what
`json_object(..)`, `json_group_array(..)` or a JSON column give.  When a column is produced by `json_object(..)`
or `json_group_array(..)` (including inside scalar subqueries and `coalesce`), its keys, element types and
nullability are checked at compile time against the target struct or `List(E)` (decoding into `String` still reads
raw JSON text).  So the API's wire type can be the row type, nested parts and all, and `Rows(Row)` encodes as a
JSON array:

```charmi
const Stock = struct { pub left: f64, pub unit: String }
const Item = struct { pub id: i32, pub name: String, pub status: Status, pub stock: Stock, pub tags: List(String) }

defer let rows = db.query_as(Item, {
    SELECT id, name, status, json_object("left", quantity, "unit", unit) AS stock, coalesce(tags, "[]") AS tags
    FROM items WHERE status = "active"
})?
res.json(orm.Rows(Item), &rows)   // [{"id":1,"name":"Milk","status":"active","stock":{..},"tags":[..]}, ..]
```

Text that is not a variant's name or JSON that is not the field's type is `DbError.Mismatch` for that row.

## Partial updates: `$patch.field ?? column`

A PATCH body sets the fields it names and keeps the others.  Write the body as a struct of `?` fields, one `?`
more than the column, or, on a nullable column, the same `?` count: `None` keeps the column and `Some(x)`
sets it.  Only `??T` can also clear: `Some(None)` sets NULL.
`std.json` decodes a JSON merge patch into exactly that (a `??T` field: absent is `None`, `null` is
`Some(None)`), so `let patch = req.json(ItemPatch)?` and the one UPDATE below are the whole handler.

```charmi
const ItemPatch = struct { pub name: ?[]u8, pub brand: ??[]u8, pub quantity: ?f64 }  // `quantity` is nullable: None keeps, Some(x) sets

let changed = db.exec {
    UPDATE items SET
        name     = $patch.name ?? name,
        brand    = $patch.brand ?? brand,
        quantity = $patch.quantity ?? quantity
    WHERE id = $id
}?
```

A patch value with the column's own type is a compile error (it never keeps the column): write `?[]u8` to keep or set,
`??[]u8` to also clear.  Likewise `coalesce($x, col)` needs `$x` to be
a `?T`.

`$p ?? e` renders `CASE WHEN ?1 THEN ?2 ELSE e END`: one statement for every combination of fields.

`given($p.field)` is true when the patch field was supplied, an explicit clear (`Some(None)`) included, which
`$p.field IS NOT NULL` cannot tell from absent.  Use it for what a patch should record about itself:

```charmi
UPDATE products SET
    open_days_room   = $p.room ?? open_days_room,
    open_days_fridge = $p.fridge ?? open_days_fridge,
    open_days_source = CASE WHEN given($p.room) OR given($p.fridge) THEN "user" ELSE open_days_source END
WHERE id = $id
```

The field must be a `?T` or `??T`: `given($id)` on an `i64` is a compile error (it is always given).  Each `given`
binds its own placeholder.

## Views

`orm.view(Row, { SELECT .. })` is a view whose rows are `Row`, usually the type the API sends, so its columns are
declared once.  The SELECT is checked against `Row` as `query_as` reads it: each field must be a result column
(`p.*` gives a table's), with a value that fills it: an integer field of any width (each value range-checked when
read: `i32` ids), `f64`, `bool`, `String`, `List(u8)`, an enum from text naming a variant, a struct, `List(T)`,
map or tuple from JSON text, `?` of one where the column may be NULL.  The view is a field of the schema struct,
like a table; it is read-only (an INSERT, UPDATE or DELETE on it is an error), and `create_tables`,
`orm.views_sql` and a migration plan's objects make it again from its SELECT.

```charmi
pub const ProductView = orm.view(wire.Product, {
    SELECT p.*, (SELECT count(*) FROM items i WHERE i.product_id = p.id AND i.status = "active") AS in_fridge
    FROM products p
})

pub const Schema = struct { pub products: Product, pub items: Item, pub product_view: ProductView }

defer let rows = db.query_as(wire.Product, { SELECT * FROM product_view ORDER BY name })?
let first = db.first { SELECT source FROM product_view WHERE id = $id }?   // `source`: a wire.ProductSource
```

A field the SELECT does not give, a column no field takes, a type that does not fit (`status: Status` from an
integer) and a column that may be NULL for a field that is not `?` are errors at the SQL token.  A view has no
`$parameters`: filter it in the query that reads it.

`orm.view` makes a struct with the row type as `ROW` and the SELECT as `VIEW`; a struct of its own with a `VIEW`
constant (`pub const VIEW: Tokens = quote { SELECT .. }`) is a view whose fields are its columns.

## Transactions

`db.transaction()` borrows the database until `commit()` or `rollback()`; the handle is linear, so one of them
must run.  Every statement macro works on it, RETURNING included.

```charmi
var tx = db.transaction()?
errdefer tx.rollback()
defer let made = tx.query { INSERT INTO shopping (name) VALUES ("Tea"), ("Coffee") RETURNING id }?
tx.commit()?
```

## Extending the dialect

A driver carries its SQL dialect in `pub const DIALECT: std.db.sql.Dialect` (`sqlite.Driver.DIALECT` is SQLite
as `std.db.sqlite` vendors it).  `orm.Database(S, D)` reads `D.DIALECT`, so you can derive a dialect variant
(libSQL, an older SQLite release, or application-defined functions) without forking `std`:

```charmi
import std.db.orm
import std.db.sql
import std.db.sqlite

// Derive a dialect variant: add functions, switch features, rename for diagnostics.
pub const LIBSQL = sqlite.Driver.DIALECT
    .named("libSQL")
    .with_functions(&[
        sql.function("vector_distance_cos")
            .arg(.Blob)
            .arg(.Blob)
            .returns(.Real)
            .null_if_any_arg()
            .with_doc("cosine distance between two vector blobs"),
    ])
    .with_features(&[(sql.Feature.RightJoin, true), (sql.Feature.JsonArrows, false)])

pub const Driver = sqlite.Driver.with_dialect(LIBSQL)
```

Register the runtime implementation on the SQLite connection with `conn.create_function(name, nargs, callback)`:

```charmi
fn slugify(args: &sqlite.FnArgs, out: &mut sqlite.FnResult) void {
    if args.is_null(0) { out.set_null(); return }
    let text = args.text(0) ?? return  // ?[]u8: None for a NULL (or a value that is not text)
    // transform `text` and write out.text(..)
}

const APP = LIBSQL.with_functions(&[
    sql.function("slugify").arg(.Text).returns(.Text).null_if_any_arg(),
])
const Db = orm.Database(Schema, sqlite.Driver.with_dialect(APP))

var db = Db.open(alloc, ":memory:")?
defer db.close()
db.connection().create_function("slugify", 1, slugify)?
```

`Dialect` methods are pure compile-time transformations:
- `.named("libSQL")`: sets the dialect name shown in errors (`"RIGHT JOIN is not in libSQL"`).
- `.at_version(3038000)`: pins the engine version (`major * 1_000_000 + minor * 1_000 + patch`); newer
  constructs and functions fail at their token naming both versions.
- `.with_functions(&[..])`: adds or overrides function signatures built with `sql.function(name)` (`.arg(k)`,
  `.optional_arg(k)`, `.variadic(k)`, `.returns(k)`, `.with_rule(r)`, `.null_if_any_arg()`,
  `.null_if_first_arg()`, `.always_nullable()`, `.never_null()`, `.as_aggregate()`, `.from(v)`, `.with_doc(..)`).
- `.with_features(&[(Feature.X, bool)])`: turns grammar features on or off; `.with_gates(&[..])` sets
  version-specific gates; `.with_operators(&[..])` adds or overrides operators.
- `sqlite.Driver.with_dialect(D)`: wraps the SQLite driver so `orm.Database(S, Driver)` checks queries, views and
  transactions against `D`.

## Editor support

The language server reads the schema (`Tables`) and the live SQL dialect (`DIALECT`) that the macros check against,
so inside `db.query { .. }`, `db.query_as(Row, { .. })`, `first`, `first_as`, `exec`, `Db.sql { .. }`, a
transaction's statements, `orm.view(Row, { .. })` and a view's `VIEW: Tokens = quote { .. }`:

| Where the cursor is | Completion offers |
|---|---|
| after `FROM`, `JOIN`, `INTO`, `UPDATE` | the tables and views (`detail`: `table: Product`) |
| after `p.` (a table or its alias), `excluded.` | that table's columns: `products.upc: ?[]u8, TEXT NULL`, with the field's declaration (`@orm.unique pub upc: ?[]u8`) and `///` doc |
| after `AS` in `orm.view(Row, { .. })` | `Row`'s fields: the names the view's columns take, with their types and docs |
| after `$` | the locals that bind: a column type or `?` of one (`$min: i64 (binds as INTEGER)`), then the structs whose fields do (`$body.name`); `$body.` completes the struct's fields as Charmi does |
| after `OVER ` | the statement's named windows (`WINDOW w AS (..)`), then `OVER (..)` snippets |
| inside `OVER (..)` or `WINDOW w AS (..)` | window clauses (`PARTITION BY`, `ORDER BY`, `ROWS`, `RANGE`, `GROUPS`, `UNBOUNDED`, `PRECEDING`, `FOLLOWING`, `EXCLUDE`), named windows, in-scope columns, and dialect functions |
| anywhere else | the columns of the tables the statement names (all tables before it names one), the tables, every function and operator of the database's `DIALECT` (including custom `with_functions` and version-filtered by `at_version`), `OVER (..)` snippets, and the dialect's keywords |

Hover shows a column's Charmi type, SQL type and nullability, declaration and doc; a table's columns; a `$x`'s
Charmi type and the SQL type it binds as; a named window's `WINDOW w AS (..)` definition; a function's signature,
family, dialect, nullability rule and doc; an operator's signature and nullability rule (both symbolic operators like
`->>` / `||` and keyword operators like `IS DISTINCT FROM` / `BETWEEN`); and SQL keywords.  The translator's errors
are diagnostics at the SQL token (`SELECT nmae ..` underlines `nmae`, with the did-you-mean as help).  In VS Code
the SQL is highlighted as SQL (keywords, functions, operators, strings, numbers) and `$x` / `$(expr)` as parameters
(`syntaxes/charmi-orm-sql.tmLanguage.json`, an injection into Charmi).  The cursor's statement is found from the text
(a brace group after `.query` and the others): a statement whose database type the server cannot tell (a receiver it
did not type) gets the ordinary completion.  `const V = orm.view(Row, { .. })` uses the database type whose schema has
`V` (a view's quote, the program's first); a view's columns are its `Row`'s fields.

## Conformance

The SQL compiler is proven against SQLite itself.  `tests/sql/sqlite/*.test` is a corpus in sqllogictest's record
format (`statement ok|error`, `query <types> <sort>`): fridgie's sqltorture queries, and select1/select2/evidence
style cases.  `tools/sql_conformance.py` turns each file into one Charmi program (every query a `db.query_as`),
builds it, and compares the rows with Python's sqlite3 running the same text.  Each case is **pass**, **rejected**
(SQLite refuses the text and so does the checker), **unsupported** (SQLite accepts it, the checker does not yet),
or **fail** (a wrong answer).  `tests/sql/expected.tsv` holds each case's status: CI fails on a regression, a
better result is recorded with `uv run python tools/sql_conformance.py run --update`.  The table below is
generated by `uv run python tools/sql_conformance.py docs`.

<!-- sql-conformance:begin -->
| Construct | Cases | Pass | Rejected as invalid | Not yet supported | Fail |
|---|---:|---:|---:|---:|---:|
| SELECT list and expressions | 108 | 94 | 13 | 1 | 0 |
| WHERE | 71 | 66 | 5 | 0 | 0 |
| DISTINCT | 9 | 8 | 1 | 0 | 0 |
| Aggregate functions | 27 | 26 | 1 | 0 | 0 |
| GROUP BY / HAVING | 10 | 9 | 1 | 0 | 0 |
| ORDER BY / LIMIT / OFFSET | 82 | 78 | 4 | 0 | 0 |
| Inner / cross JOIN | 20 | 18 | 2 | 0 | 0 |
| LEFT / RIGHT / FULL JOIN | 6 | 6 | 0 | 0 | 0 |
| USING / NATURAL | 2 | 2 | 0 | 0 | 0 |
| Compound (UNION, INTERSECT, EXCEPT) | 10 | 10 | 0 | 0 | 0 |
| WITH / recursive CTE | 7 | 7 | 0 | 0 | 0 |
| Subquery (scalar, IN, EXISTS) | 27 | 27 | 0 | 0 | 0 |
| CASE | 6 | 5 | 1 | 0 | 0 |
| CAST | 2 | 2 | 0 | 0 | 0 |
| LIKE / GLOB / BETWEEN / IN | 18 | 16 | 2 | 0 | 0 |
| IS [NOT] NULL / IS DISTINCT FROM | 9 | 7 | 2 | 0 | 0 |
| Window functions (OVER) | 2 | 2 | 0 | 0 | 0 |
| FILTER clause | 2 | 2 | 0 | 0 | 0 |
| VALUES | 87 | 86 | 1 | 0 | 0 |
| INSERT / UPSERT / RETURNING | 92 | 92 | 0 | 0 | 0 |
| UPDATE / DELETE | 8 | 8 | 0 | 0 | 0 |
| JSON functions and operators | 2 | 2 | 0 | 0 | 0 |
| Scalar functions | 13 | 12 | 1 | 0 | 0 |
| String literals and `||` | 57 | 50 | 4 | 3 | 0 |
| DDL (CREATE / DROP) | 18 | 0 | 0 | 18 | 0 |
<!-- sql-conformance:end -->

## Compared

Rust's sqlx `query_as!` checks SQL against a live database at build time and returns an anonymous record; Diesel
checks a Rust DSL, not SQL.  Swift's GRDB and SwiftData check at run time.  Zig could check in comptime, but its
SQL would be a string, so errors point at the string.  `std.db.orm` checks against the program's own structs, with
no database at build time, and points at the SQL token.
