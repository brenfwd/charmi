# examples/orm: SQL checked at compile time

A small blog on `std.db.orm` (docs/std/30-typed-sql.md): the schema is plain
Charmi structs, and every statement is SQL written inline, checked against
those structs when the program compiles, and run as a prepared statement on
SQLite (`std.db.sqlite`).

```charmi
import std.db.orm
import std.db.sqlite

const User = struct {
    @orm.primary_key pub id: i64,
    @orm.unique pub email: []u8,
    pub name: []u8,
    @orm.index pub age: i32,
    pub nickname: ?[]u8,
}
const Db = orm.Database(struct { pub users: User }, sqlite.Driver)

var db = Db.open(env.allocator(), ":memory:")?
defer db.close()
db.create_tables()?
let _ = db.exec { INSERT INTO users (email, name, age) VALUES ("ada@example.com", "Ada", 36) }?

let min_age: i32 = 30
defer let rows = db.query { SELECT name, age FROM users WHERE age > $min_age ORDER BY age }?
for r in rows.as_slice() { out.println("{} is {}", &r.name, r.age)? }   // r.age: i32
```

A wrong statement does not compile, and the error points at the SQL token:

```
error[C0005]: no column `nme` in the tables of FROM
  --> src/main.charmi:22:36
   |
22 |     let rows = db.query { SELECT nme FROM users }?
   |                                  ^^^ reported here by `@compile_error_at`
   = help: did you mean `name`?
```

* `demo/`: a blog schema with joins, aggregates, a transaction, a constraint
  error, an UPDATE and an INSERT .. RETURNING; `examples/check.py` runs it.
* `tests/unit/test_orm_example.py`: the compile errors, at their columns, and
  run cases; `tests/run/orm_fridgie.charmi`: a real application's SQL.
