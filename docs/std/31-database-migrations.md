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
triggers were re-created differently), `marked` (the database was given the plan's `application_id`, below) and
`changed()` (any of them); `{}` prints it as a sentence.  It fails with a `migrate.MigrateError` (`{}` prints a
sentence for the operator): `TooNew`, `Step` (the version, the step's name and the database's error), `ForeignKey`
(the table), `InTransaction` (`run` was called inside one), `Drift` (`check_upgrades`), `Foreign` (another
program's database), `Db`.  Each payload has the same `{}` sentence, so an error set a function infers from
`MigrateError` and other errors (`!Report` with an allocation in it) prints exactly as `MigrateError` does.

### Marking the database as the program's

`application_id` stamps the program's mark on its files (`PRAGMA application_id`, a 32-bit number in the
database header; `file` and other tools read it), inside `run`'s transaction:

```charmi
pub const SCHEMA = migrate.Plan {
    steps: &[Step.sql("tables", orm.tables_sql(db.Schema))],
    objects: orm.views_sql(db.Schema),
    application_id: 0x46524447,   // "FRDG"
}
```

- a new database, and one this plan migrated before it had the id, is given it with the steps (`done.marked`);
- a database with another id, or with tables but neither an id nor a version (another program's, or one made
  before migrations), is refused before anything is written: `MigrateError.Foreign`;
- a run that fails leaves no mark, so the next run sees a new database again.  Setting the id yourself after
  `run` leaves a window: a crash between the two leaves a migrated but unmarked file, which a later start then
  refuses as foreign.

### Backing up before an upgrade

One line makes `run` copy the database before it applies steps:

```charmi
pub const SCHEMA = migrate.Plan {
    steps: &[..],
    objects: ..,
    backup_before_upgrade: "backups",   // relative to the database file's directory; keep_backups: 5
}
```

- The copy is SQLite's online backup (a consistent snapshot, also while others write), written as `.partial`
  and renamed, so a backup file is always whole.  `fridge.db` upgraded from version 7 makes
  `backups/fridge.db-20261125T101500Z-v7.db`, which opens as a version-7 database.
- The path is relative to the database file's directory (absolute paths are used as they are): the state
  directory under systemd, the unpacked directory of a tarball, the working directory of a dev run.
- Nothing is written, and no directory made, when no step applies: up to date, only `objects` changed, a new
  database, an in-memory one, `preview`.
- An empty database (version 0 and no tables, even with `application_id` set) is not backed up either: there is
  nothing to lose.  A version-0 database that has tables is.
- `keep_backups` (default 5, at least 1) is how many stay: the oldest of that database's backups are deleted.
- A failed backup stops `run` before anything is changed: `MigrateError.Backup` prints the directory and the
  reason, and says how to go on.

## Steps

| Step | Does |
|---|---|
| `Step.sql(name, sql)` | Runs hand-written SQL, any number of statements (data fixes, `CREATE TABLE`, anything); `name` is only shown by `preview` and errors. |
| `Step.add_column(table, def)` | `ALTER TABLE table ADD COLUMN def`; skipped when the column is already there. |
| `Step.add_index(table, columns)`, `add_unique_index` | `CREATE [UNIQUE] INDEX IF NOT EXISTS table_columns ON table (columns)`. |
| `Step.create_table(name, T)` | `CREATE TABLE IF NOT EXISTS` and its indexes, from the struct `T` as std.db.orm declares it. |
| `Step.add_field(table, T, field)` | `add_column` of one field of `T`, declared the same way, and its `@orm.index`. |
| `Step.rebuild(table, create)` | A change `ALTER TABLE` cannot make (below). |
| `Step.rebuild_with(table, create, columns, select)` | `rebuild`, filling `columns` (comma-separated) of the new table from `select`. |

A struct makes the table std.db.orm makes from it (docs/std/30-typed-sql.md): integers and `bool` are `INTEGER`,
`f64` `REAL`, text `TEXT`, `List(u8)` `BLOB`, each `NOT NULL` unless it is `?T`, with the field's
`@orm.primary_key`, `@orm.unique`, `@orm.index` (its `name` and `collate`), `@orm.default`, `@orm.check` and
`@orm.references`.  So the ORM's row structs and the plan's tables cannot disagree.  A field of any other type is a
compile error at the field; so is an `add_field` of a field `ALTER TABLE` cannot add (a key or `@orm.unique`: rebuild
the table; not `?T` and no `@orm.default`: the rows already there would have no value), and `add_field` with a
name the struct does not have is one at the call:

```
error[C0005]: a column is an integer, `bool`, `f64`, `[]u8`, `String` or `List(u8)` (a blob), or `?` of one, not `[]i32`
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
5. copy the rows: the columns both tables have, by name; or `rebuild_with`'s `columns` and `SELECT ... FROM items_old`,
   which can compute new columns (`"id, name, price_cents"`, `"SELECT id, name, round(price * 100) FROM items_old"`)
   or drop rows.  Because `columns` names only the columns this step fills, later `add_column` / `add_field` steps
   never break it.  A new `NOT NULL` column needs a `DEFAULT` or `rebuild_with`, or the copy fails;
6. drop `items_old`, re-create the saved indexes (those `NEW_CREATE` did not make already: `orm.table_ddl` comes
   with the table's indexes), triggers and views;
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
    defer let plan = SCHEMA.preview(&mut conn)?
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
database has (columns in any order, as `ADD COLUMN` appends them; foreign keys; indexes; views; triggers; `CHECK`
constraints and column defaults, compared without whitespace, keyword case or redundant outer parentheses), that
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

### With std.db.orm

When the program's tables are ORM structs, the plan takes their DDL from the schema instead of a copy of it.
Fridgie wrote the loops itself, and set its mark after `run`:

```charmi
// db.charmi
pub const TABLES: []u8 = tables_sql()
fn tables_sql() []u8 {
    comptime {
        var out: []u8 = ""
        for t in 0..Db.SCHEMA.tables.len {
            if not Db.SCHEMA.tables[t].view { out = text.concat(out, text.concat(orm.table_sql(Schema, Db.SCHEMA, t), "\n")) }
        }
        out
    }
}
pub fn table_ddl(comptime name: []u8) []u8 { /* the same loop, by name */ }
pub const VIEWS: []u8 = views_sql()   // the same loop again, for the views

// schema.charmi
pub const PLAN = migrate.Plan { steps: &[Step.sql("tables", db.TABLES)], objects: text.concat(db.VIEWS, TRIGGERS) }
pub fn bring_up_to_date(conn: &mut sqlite.Conn) migrate.MigrateError!migrate.Report {
    if foreign(conn)? { return Err(migrate.MigrateError.Db(sdb.Error.Mismatch)) }
    let ours = conn.scalar(i64, "PRAGMA application_id", &[])? == APP_ID
    let done = PLAN.run(conn)?
    if not ours { conn.exec("PRAGMA application_id = 1179796551")? }   // a crash here: refused forever
    Ok(done)
}
```

After, the loops and the mark are the library's, and the mark is set in the migration's transaction.  Applied steps
are fingerprinted in `_charmi_migrations` (existing databases without fingerprints are backfilled silently): in
production `PLAN.run(conn)` warns via `Report.changed_steps` (and `preview` logs a warning) and continues, while
`PLAN.verify(conn)` (also called by `check_upgrades`) fails with `MigrateError.ChangedStep` if an applied step was
edited.  Keep shipped steps immutable (freeze their DDL or pass a versioned struct such as `SchemaV1`, rather than
a live `db.Schema` struct that later steps will modify):

```charmi
// schema.charmi
pub const PLAN = migrate.Plan {
    steps: &[
        Step.sql("tables", orm.tables_sql(db.SchemaV1)),
        // later: Step.rebuild("items", orm.table_ddl(db.SchemaV2, "items")),
        // or:    Step.rebuild_with("items", orm.table_ddl(db.SchemaV2, "items"), "id, name, price_cents", "SELECT id, name, round(price * 100) FROM items_old"),
    ],
    objects: text.concat(orm.views_sql(db.Schema), TRIGGERS),
    application_id: 0x46524447,   // "FRDG"
}
// main.charmi: `PLAN.run(conn)` refuses a foreign database itself (`MigrateError.Foreign`)
```

A struct-derived step and the ORM produce the same DDL, and an ORM table compares equal to the same table written
by hand (`migrate.compare_schemas`; `NOT NULL` on an `INTEGER PRIMARY KEY` is not a difference, since databases
an earlier std.db.orm made have it).  Decisions: std-db-migrate, orm-friction.

### Migrate, then open the typed database

A migration runs on a plain `sqlite.Conn`; `Db.from_conn` then wraps that same connection as the ORM's `Db`
(`into_conn` gives it back, `Db.close` closes it):

```charmi
const Schema = struct { pub memberships: Membership }
const Db = orm.Database(Schema, sqlite.Driver)

@orm.unique_together([["user", "org"]])   // one membership per user and org: a composite UNIQUE index
@orm.index([["org", "joined_at"]])       // a plain composite index, for lookups
const Membership = struct {
    @orm.primary_key pub id: i64,
    pub user: []u8,
    pub org: i64,
    pub joined_at: []u8,
}

const PLAN = migrate.Plan { steps: &[Step.sql("tables", orm.tables_sql(Schema))], objects: "" }

pub fn open_db(alloc: Allocator, path: []u8) !Db {
    var conn = sqlite.Conn.open(alloc, path)?
    errdefer conn.close()
    let _ = PLAN.run(&mut conn)?        // the plan first, on the bare connection
    Ok(Db.from_conn(conn))              // `conn` moves in: close the `Db`, not `conn`
}

// caller: var db = open_db(alloc, "app.db")?; defer db.close()
//         let _ = db.exec { INSERT INTO memberships (user, org, joined_at) VALUES ("ada", 1, "2026-01-01") }?
//         a second ("ada", 1) is `Constraint`
```

`@orm.unique_together([..])` on the row struct is the composite form of the field's `@orm.unique`: each key is a
list of the row's fields, and `[["user", "org"], ["org", "email"]]` makes two keys.  A key adds
`CREATE UNIQUE INDEX "memberships.user.org" ON "memberships" ("user", "org")` (named `table.col.col`, or by
`names = ["one_membership", "one_email"]`, one name per key) to
`create_table`, `tables_sql` and `table_ddl`.  `@orm.index([..])` on the struct is the same with a plain
`CREATE INDEX` (a field's own `@orm.index` stays for one column).  `migrate.compare_schemas` and `check_upgrades`
see both kinds like any other index, so a table made without one drifts.  An unknown column is a compile error at
the string that names it; a key of one column, at the struct.
