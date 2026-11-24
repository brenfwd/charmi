# Ergonomics review: std.db.orm on fridgie's SQL

Lane std-orm-1 (magic plan M4).  The program reviewed is fridgie (a fridge inventory app: src/schema.sql,
src/sql.charmi), ported statement by statement in tests/run/orm_fridgie.charmi.  Before: SQL strings with `?1`
(path parameter), `?2` (the JSON body, read field by field with `json_extract`) and `?3` (the actor), bound and
read by hand in each handler.  After: the same SQL, checked at compile time against the schema structs, with typed
parameters and rows.

## Before and after

**A partial update** (fridgie `PATCH_ITEM`, 17 lines; 14 of them one idiom):

```sql
UPDATE items SET
    name     = CASE WHEN json_type(?2, '$.name') IS NULL THEN name ELSE trim(json_extract(?2, '$.name')) END,
    brand    = CASE WHEN json_type(?2, '$.brand') IS NULL THEN brand ELSE json_extract(?2, '$.brand') END,
    -- .. 11 more ..
    actor    = ?3
WHERE id = CAST(?1 AS INTEGER)
```

```charmi
const ItemPatch = struct { pub name: ?[]u8, pub brand: ??[]u8, /* .. */ }   // None keeps; Some(None) is NULL

db.exec {
    UPDATE items SET
        name  = $patch.name ?? name,
        brand = $patch.brand ?? brand,
        // ..
        actor = $actor
    WHERE id = $id
}?
```

A field name typed wrong (`$patch.nmae`) is a Charmi error at the token; a column typed wrong (`nmae = ..`) is
C0005 with "did you mean `name`?"; a patch field of the wrong type (`brand: ?i64`) is T0001 at `$patch.brand`.
Before, each of these was a silent no-op or a run-time SQL error.

**An insert of `copies` rows** (fridgie `INSERT_ITEMS`): the recursive CTE, `INSERT .. SELECT` and `RETURNING id`
stay as written; `json_extract(?2, '$.upc')` becomes `$body.upc`, and its type comes from where it goes:
`nullif(trim($body.upc), "")` into the nullable `upc` binds a `?[]u8`, `trim($body.name)` into `name` a `[]u8`,
`coalesce($body.quantity, 1)` a `?f64`.  The result is `List` of a row with `id: i64`.

**Reads** (fridgie `ITEMS_ACTIVE`, `ITEM_BY_ID`, the `item_json` view): before, the view built a JSON string per
row with `json_object('id', v.id, 'serial', v.serial, ..)` (31 key/value pairs) so the handler could copy text.
After, the view's struct is the row type and std.json encodes it: `db.query_as(ItemView, { SELECT * FROM
item_view WHERE status = "active" ORDER BY id })`.  The JSON views remain expressible (tests check
`shopping_json`), but are no longer needed.

**An upsert** (fridgie `PUT_SETTINGS`) is unchanged SQL: `ON CONFLICT (key) DO UPDATE SET value =
json_patch(value, excluded.value) RETURNING value`; the macro checks that `key` is unique (else C0005: "no row
conflicts on it").

## What checks now

Of fridgie's 45 statements, 32 are ported and checked: all of items (13), products (6), shopping (6), events
(2), settings (2), report and restock, export (part), receipts (6 of 8).  Not ported, with the reason:
`NEEDS_RECEIPT_COLUMN` and `REVISION` (read `sqlite_master` / `pragma_*`: raw SQL), `ADD_RECEIPT_COLUMN` (a
migration: std-orm-2), `SET_RECEIPT_IMAGE` / `RECEIPT_IMAGE` (blob columns: no blob type yet), `ME` (no table: not
a database query).  The schema's six triggers are raw SQL steps (std-orm-2).

## Friction found, and what was done

1. Text parameters are `[]u8`: a `String` field binds as `$(s.as_bytes())`, and a JSON-decoded patch body (whose
   text fields are `String`) cannot be bound field by field.  Not fixed: the generated `run` cannot take the
   caller's types (a macro gap: macros cannot splice the caller's types); recorded in docs/backlog.md.
2. A row struct with `String` fields needs `DISPOSABLE = true` and a `deinit` to live in a `List`.  Magic plan
   item 1 (owned data structs) removes it; not duplicated here.
3. A view over `i.*` repeats the table's 26 columns in its struct.  No struct spread in Charmi; recorded.
4. `query_as(Row, { .. })` puts the statement inside the parentheses: a method macro cannot take a type and a
   trailing brace (spec 6.4, M0006).  Recorded as a macro-system follow-up.
5. A parameter whose type nothing gives (`json_object("login", $login)`) is an error with help (`CAST($x AS
   TEXT)`); fine, but a default of text for JSON values would remove the CAST.  Left as is: explicit is safer.
6. Compile time: fridgie's file (45 statements, two views) checks in about 45 s and 2.4 GB on the cached HEAD
   compiler; each statement's parser state is fixed arrays.  Recorded: a comptime growable list (macro gap 7)
   would cut it.
