# Database migrations: `std.db.migrate`

A program that keeps its data in SQLite changes its schema as it grows: a new table, a new column, a stricter
constraint.  `std.db.migrate` keeps the whole history as one list in the program, and brings any database up to
date when the program starts:

```charmi
import std.db.migrate
import std.db.migrate.Step
import std.db.sqlite

pub const SCHEMA = migrate.Plan {
    steps: &[
        Step.sql("tables", @embed_file("schema/tables.sql")),          // version 1
        Step.sql("receipts", @embed_file("schema/receipts.sql")),      // version 2
        Step.add_column("items", "receipt_id INTEGER REFERENCES receipts (id) ON DELETE SET NULL"),
    ],
    objects: @embed_file("schema/views_and_triggers.sql"),
}

pub fn open(alloc: Allocator, path: []u8) !sqlite.Conn {
    var conn = sqlite.Conn.open(alloc, path)?
    errdefer conn.close()
    conn.exec("PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON")?
    let done = SCHEMA.run(&mut conn)?     // "migrated from version 1 to 3 (2 steps)", "up to date at version 3"
    Ok(conn)
}
```

- **Versions are positions.**  Step 1 makes version 1, step `n` version `n`; the database's version is
  `PRAGMA user_version`.  Append steps; never edit, remove or reorder one that has shipped (the upgrade test below
  catches most slips).
- **One transaction.**  `run` takes the write lock (`BEGIN IMMEDIATE`), runs the steps the database has not had,
  re-creates the views and triggers, sets the version and checks every foreign key, then commits.  Any failure
  rolls all of it back: the database is at its old version, untouched.  Two processes starting at once migrate
  one after the other.
- **A newer database is refused.**  An old binary on a database a newer one migrated stops with
  `the database is at schema version 4, newer than this program's 3: run a newer build, or restore a backup`
  before writing anything.
- **Re-runs are free.**  Up to date, `run` writes nothing.

`run` returns a `migrate.Report`: `from` and `to` (the versions before and after), `objects_changed` (the views and
triggers were re-created differently) and `changed()` (either); `{}` prints it as a sentence.  It fails with a
`migrate.MigrateError` (`{}` prints a sentence for the operator): `TooNew`, `Step` (the version, the step's name and the
database's error), `ForeignKey` (the table), `InTransaction` (`run` was called inside one), `Db`.

## Steps

| Step | Does |
|---|---|
| `Step.sql(name, sql)` | Runs hand-written SQL, any number of statements (data fixes, `CREATE TABLE`, anything); `name` is only shown by `preview` and errors. |
| `Step.add_column(table, def)` | `ALTER TABLE table ADD COLUMN def`; skipped when the column is already there. |
| `Step.add_index(table, columns)`, `add_unique_index` | `CREATE [UNIQUE] INDEX IF NOT EXISTS table_columns ON table (columns)`. |
| `Step.create_table(name, T)` | `CREATE TABLE IF NOT EXISTS` with a column per `pub` field of the struct `T`. |
| `Step.add_field(table, T, field)` | `add_column` of one field of `T`, typed the same way. |
| `Step.rebuild(table, create)` | A change `ALTER TABLE` cannot make (below). |
| `Step.rebuild_with(table, create, select)` | `rebuild`, filling the new table from `select`. |

Struct fields map as integers and `bool` to `INTEGER`, `f64` to `REAL`, `[]u8` to `TEXT`, each `NOT NULL` unless it
is `?T`; an integer field `id` is the `INTEGER PRIMARY KEY`.  A field of any other type is a compile error at the
field, and `add_field` with a name the struct does not have is one at the call:

```
error[C0005]: a column is an integer, `bool`, `f64` or `[]u8` (or `?` of one), not `[]i32`
  --> src/schema.charmi:12:5
   |
12 |     pub sizes: []i32,
   |     ^^^^^^^^^^^^^^^^
```

### Rebuilding a table

SQLite's `ALTER TABLE` adds, renames and drops columns, and nothing else: a new `CHECK`, a changed type, default
or key needs the table rebuilt.  `Step.rebuild("items", NEW_CREATE)` does SQLite's twelve-step procedure
(sqlite.org/lang_altertable.html#otheralter) for you:

1. foreign keys off (around the transaction: they cannot change inside one);
2. save the table's indexes and triggers and every view, and drop them;
3. rename `items` to `items_old` (the legacy rename, so the foreign keys of *other* tables keep naming `items`);
4. run `NEW_CREATE`, a `CREATE TABLE items (...)` under the same name (another name fails the step: the
   copy finds no `items`);
5. copy the rows: the columns both tables have, by name; or `rebuild_with`'s `SELECT ... FROM items_old`, which
   can compute new columns (`round(price * 100)`) or drop rows.  A new `NOT NULL` column needs a `DEFAULT`
   or `rebuild_with`, or the copy fails;
6. drop `items_old`, re-create the saved indexes, triggers and views;
7. after every step, `pragma_foreign_key_check`: a row pointing nowhere rolls everything back with
   `MigrateError.ForeignKey` naming the table.

## Views and triggers

`objects` is a script of `CREATE VIEW` and `CREATE TRIGGER` statements: the views and triggers the database has.
`run` drops every view and trigger before the steps and runs `objects` after them, so a step can change any table
a view reads, and editing a view needs no new step: the next `run` re-creates it (`done.objects_changed`).  Keep
views and triggers out of steps: one a step creates is dropped by the next `run` that changes anything.

## Printing the plan

`SCHEMA.preview(&mut conn)` returns the SQL `run` would execute on this database as a `std.str.String` (yours
to `deinit`), step by step, rebuilds expanded, and writes nothing (it runs the plan and rolls back, so it also
proves the plan applies):

```charmi
import std.io

if opts.print_migrations {
    let plan = SCHEMA.preview(&mut conn)?
    defer plan.deinit()
    io.println(&mut env.stdout(), "{}", &plan)?
    return Ok()
}
```

```
-- step 3: add column
ALTER TABLE "items" ADD COLUMN receipt_id INTEGER REFERENCES receipts (id) ON DELETE SET NULL;
CREATE VIEW item_view AS ...
PRAGMA user_version = 3;
```

## Testing upgrades

`check_upgrades` is the test every program with a plan should have.  For each old version `v` it builds a database
with steps 1 to `v` (and the `seeds` of those versions), migrates it, and checks that it has the schema a fresh
database has (columns in any order, as `ADD COLUMN` appends them; foreign keys; indexes; views; triggers), that
each invariant query is true (from every version, the empty one too), that `PRAGMA integrity_check` passes, and that a second `run` changes nothing:

```charmi
import std.db.migrate
import std.heap

test "every old database migrates to today's schema" {
    SCHEMA.check_upgrades_with(heap.page(), &migrate.Upgrades {
        fresh: @embed_file("schema.sql"),     // or "": the plan run on an empty database
        seeds: &[migrate.Seed { version: 1, sql: "INSERT INTO items (name) VALUES ('Milk')" }],
        invariants: &["SELECT (SELECT count(*) FROM items) = (SELECT count(*) FROM item_json)"],
    })?
}
```

`fresh` is the script a new database is made with; `""` compares with the plan run on an empty database.  A seed
of version `v` runs right after step `v` (against that version's tables); seeds are optional.
`SCHEMA.check_upgrades(alloc)` is the same with no `fresh`, seeds or invariants.

A failure names the version and the first difference:
`an upgrade from version 0 differs from a fresh database: missing foreign key items.receipt_id -> receipts (id) on
update NO ACTION on delete SET NULL`.  `migrate.compare_schemas(&mut a, &mut b)` compares two databases the same
way (a copy of production with a fresh one).

## Before and after: fridgie

Fridgie re-ran its whole `schema.sql` (every statement `IF NOT EXISTS`, every view and trigger dropped and
re-created) at each start, and probed for the one column it had added since its first release:

```charmi
// sql.charmi
// Databases made before receipts existed get the column the schema now declares (SQLite has no
// ADD COLUMN IF NOT EXISTS).  Run before SCHEMA, whose views read the column: 1 when it is missing.
pub const NEEDS_RECEIPT_COLUMN =
    \\SELECT EXISTS (SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'items')
    \\   AND NOT EXISTS (SELECT 1 FROM pragma_table_info('items') WHERE name = 'receipt_id')
pub const ADD_RECEIPT_COLUMN = "ALTER TABLE items ADD COLUMN receipt_id INTEGER REFERENCES receipts (id) ON DELETE SET NULL"

// main.charmi
if conn.scalar(i64, sql.NEEDS_RECEIPT_COLUMN, &[])? == 1 { conn.exec(sql.ADD_RECEIPT_COLUMN)? }
conn.exec(sql.SCHEMA)?
```

Every later column would add a probe; a stricter `CHECK` had no path at all; nothing stopped an old binary from
running on a newer database.  With `std.db.migrate`, schema.sql splits into the first release's tables, the
receipts table and the views and triggers, and the probe becomes a step:

```charmi
// sql.charmi
pub const SCHEMA = migrate.Plan {
    steps: &[
        Step.sql("tables", @embed_file("schema/tables.sql")),
        Step.sql("receipts", @embed_file("schema/receipts.sql")),
        Step.add_column("items", "receipt_id INTEGER REFERENCES receipts (id) ON DELETE SET NULL"),
    ],
    objects: @embed_file("schema/views_and_triggers.sql"),
}

// main.charmi
conn.exec("PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON")?
env.println("fridgie: database {}", &sql.SCHEMA.run(&mut conn)?)
```

Fridgie's existing databases have `user_version` 0 and some or all of the tables: step 1 and 2 are
`IF NOT EXISTS`, and `add_column` skips a column that is there, so both releases' databases are adopted as they are
(tests/sqlite/src/db_migrate.charmi checks both, and every version against today's schema.sql).

## Seam

Struct-derived steps follow plain type rules today.  When the ORM moves into std, `create_table` and `add_field`
read its field annotations (`@sql.primary_key`, `@sql.unique`, `@sql.index`), and a plan can be checked against
the ORM's schema struct.  Decision: std-db-migrate.
