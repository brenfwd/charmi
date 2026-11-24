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
    @orm.index pub times_bought: i64,
    @orm.references(table = "products", on_delete = "SET NULL") pub replaced_by: ?i64,
}

const Db = orm.Database(struct { pub products: Product }, sqlite.Driver)

var db = Db.open(env.allocator(), "fridge.db")?
defer db.close()
db.create_tables()?                                  // CREATE TABLE / INDEX IF NOT EXISTS, views
```

A column is an integer type, `bool`, `f64`, `[]u8` or `String`, or `?` of one.  The schema struct's `pub` fields
are the tables, in the order `create_tables` makes them.  `Db.CREATE` is the DDL as a string, and
`orm.table_sql` / `orm.view_sql` give one table's or view's: migrations (`std.db.orm` lane 2) build on these, and
`db.exec_sql(text)` runs a raw step (a PRAGMA, an `ALTER TABLE`) unchecked.

## Statements

| Macro | Returns |
|---|---|
| `db.query { SELECT .. }` | every row: a `List` of a struct with one field per result column |
| `db.query_as(Row, { .. })` | every row, as your struct `Row` |
| `db.first { .. }` / `db.first_as(Row, { .. })` | the first row, or None |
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
LEFT JOIN, an aggregate, a scalar subquery.

**Parameters** are `$name`, `$a.b.c` or `$(expression)`.  A parameter takes the type of where its value goes:
`age > $min` binds the type of `age`; `SET notes = $notes` binds `?[]u8` when `notes` is nullable, so `None`
writes NULL; `coalesce($quantity, 1)` takes a `?f64`.  Text parameters are `[]u8` (`$(s.as_bytes())` for a
`String`).

**What is checked**: every table, column and function name (with a did-you-mean); ambiguity across joins; the
kinds on both sides of a comparison, in arithmetic, in a function's arguments and in CASE branches; `= NULL`;
conditions that are not true or false; aggregates outside the select list and HAVING; plain columns beside an
aggregate that are not grouped; an INSERT that leaves out a NOT NULL column with no default; NULL (or a value that
may be NULL) written to a NOT NULL column; ON CONFLICT on a column that is not unique; writes to a view; result
columns without a name or with the same name.  Each error is at the SQL token, with the fix as `help`.

The SQL covered: `WITH [RECURSIVE]`, compound selects (`UNION [ALL]`, `INTERSECT`, `EXCEPT`), joins, subqueries
in FROM, scalar subqueries, `EXISTS`, `IN (SELECT ..)`, CASE, CAST, COLLATE, `count(*) FILTER (WHERE ..)`,
`count(DISTINCT ..)`, `json_each(..)` as a table; `INSERT .. VALUES | SELECT | DEFAULT VALUES`, `INSERT OR ..`,
`ON CONFLICT (..) DO NOTHING | DO UPDATE SET .. [WHERE ..]` with `excluded.col`; `UPDATE .. SET .. WHERE`;
`DELETE`; `RETURNING`.  Functions: the aggregates, coalesce / ifnull / nullif / iif, scalar min / max, the text
functions (trim, lower, upper, substr, instr, replace, printf, length, hex, ..), the date functions (date, time,
datetime, julianday, strftime, unixepoch), the JSON functions, round and abs.  SQL text is written in double
quotes, `"Fridge"` (the macro renders `'Fridge'`).

## Row types you name

`query_as(Row, { .. })` reads into your own struct, so a row type can be returned from a function, encoded by `std.json`
and described to a client.  Each result column must be a field of `Row`, of a type that holds it (`String` for
text, `?` where the column may be NULL), and each field must be a column; a mismatch is an error at the field.

```charmi
const ProductRow = struct { pub id: i64, pub name: String, pub upc: ?String }

defer let rows = db.query_as(ProductRow, { SELECT id, name, upc FROM products ORDER BY id })?
```

## Partial updates: `$patch.field ?? column`

A PATCH body sets the fields it names and keeps the others.  Write the body as a struct of `?` fields, one `?`
more than the column: `None` keeps the column, `Some(x)` sets it, and for a nullable column `Some(None)` sets NULL.

```charmi
const ItemPatch = struct { pub name: ?[]u8, pub brand: ??[]u8, pub quantity: ?f64 }

let changed = db.exec {
    UPDATE items SET
        name     = $patch.name ?? name,
        brand    = $patch.brand ?? brand,
        quantity = $patch.quantity ?? quantity
    WHERE id = $id
}?
```

`$p ?? e` renders `CASE WHEN ?1 THEN ?2 ELSE e END`: one statement for every combination of fields.

## Views

A view is a struct with a `VIEW` constant: its SELECT, checked like any query.  Its fields are its columns: each
must be a result of the SELECT, with a type that holds it.  A view is read-only (an INSERT, UPDATE or DELETE on it
is an error), and `create_tables` makes it again from its SELECT.  With `String` fields, the view's struct is also
the row type of `query_as`.

```charmi
const ItemView = struct {
    pub id: i64,
    pub name: String,
    pub use_by: ?String,

    pub const VIEW: Tokens = quote {
        SELECT i.id, i.name,
               CASE WHEN i.opened_on IS NOT NULL THEN date(i.opened_on, "+" || i.open_days || " days")
                    ELSE i.expires_on END AS use_by
        FROM items i
    }
}
```

## Transactions

`db.transaction()` borrows the database until `commit()` or `rollback()`; the handle is linear, so one of them
must run.  Every statement macro works on it, RETURNING included.

```charmi
var tx = db.transaction()?
errdefer tx.rollback()
defer let made = tx.query { INSERT INTO shopping (name) VALUES ("Tea"), ("Coffee") RETURNING id }?
tx.commit()?
```

## Compared

Rust's sqlx `query_as!` checks SQL against a live database at build time and returns an anonymous record; Diesel
checks a Rust DSL, not SQL.  Swift's GRDB and SwiftData check at run time.  Zig could check in comptime, but its
SQL would be a string, so errors point at the string.  `std.db.orm` checks against the program's own structs, with
no database at build time, and points at the SQL token.
