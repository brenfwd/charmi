# examples/orm: SQL checked at compile time

A typed ORM: the schema is plain Charmi structs, and every query is SQL
written inline, checked against those structs when the program compiles,
and run as a prepared statement on SQLite.

```charmi
import orm.sql

const User = struct {
    @sql.primary_key pub id: i64,
    @sql.unique pub email: []u8,
    pub name: []u8,
    @sql.index pub age: i32,
    pub nickname: ?[]u8,
}
const Db = sql.Database(struct { pub users: User })

var db = Db.open(env.allocator(), ":memory:")?
defer db.close()
db.create_tables()?
db.insert(&User { id: 1, email: "ada@example.com", name: "Ada", age: 36, nickname: None })?

let min_age: i32 = 30
let rows = db.query { SELECT name, age FROM users WHERE age > $min_age ORDER BY age }?
defer rows.deinit()
for r in rows.as_slice() { out.println("{} is {}", &r.name, r.age)? }   // r.age: i32
```

A wrong query does not compile, and the error points at the SQL token:

```
error[C0005]: no column `nme` in the tables of FROM
  --> src/main.charmi:22:36
   |
22 |     let rows = db.query { SELECT nme FROM users }?
   |                                    ^^^ reported here by `@compile_error_at`
   = help: did you mean `name`?
```

Likewise an unknown table, `age > "old"`, `nickname = NULL` (use `IS NULL`),
an ambiguous column in a join, a column neither grouped nor aggregated, and a
`$parameter` whose Charmi type does not match the column's.

* `orm/`: the library.  `src/sql.charmi` (schema reading, `Database`,
  `Transaction`, the code the macro emits), `src/translate.charmi` (the
  compile-time SQL parser and checker), `src/sqlite.charmi` (the SQLite calls).
  SQLite itself is vendored (`vendor/sqlite`, version and checksums in its
  `VERSION`) and compiled with the program by `[build] c_sources`: a program
  has no run-time dependency on libsqlite3 and builds with `--static` and
  `--target aarch64-linux` (not `wasm32-wasi`: C sources are K0004 there).
* `demo/`: a blog schema with joins, aggregates, a transaction and a
  constraint error; `examples/check.py` runs it.
* `tests/unit/test_orm_example.py`: the compile errors, at their columns.

What is supported, the design, the gaps found in the macro system and the
plan for the next slices: `docs/decisions/unassigned/sql-comptime-example.md`.
