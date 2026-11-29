"""The language server inside the SQL of std.db.orm's statement macros (docs/std/30-typed-sql.md "Editor
support"): completion of tables after FROM / JOIN / INTO / UPDATE, of a table's columns (with their Charmi and
SQL types), of `$name` parameters, functions and keywords; hover on a column, a table and a `$param`; and the
translator's compile errors at the SQL token."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import Doc, Shared

PROGRAM = """\
import std.db.orm
import std.db.sqlite
import std.str.String

const Product = struct {
    @orm.primary_key pub id: i64,
    @orm.unique pub upc: ?[]u8,
    /// What the shelf label says.
    pub name: []u8,
    @orm.index pub times_bought: i64,
}

const Sale = struct {
    @orm.primary_key pub id: i64,
    @orm.references(table = "products") pub product_id: i64,
    pub price: f64,
}

const Db = orm.Database(struct { pub products: Product, pub sales: Sale }, sqlite.Driver)

fn report(db: &mut Db, min: i64, label: []u8) !void {
    defer let rows = db.query {
        SELECT p.name, s.price FROM products p JOIN sales s ON s.product_id = p.id WHERE p.times_bought >= $min
    }?
    let one = db.first { SELECT times_bought FROM products WHERE upc = $label AND name = $label }?
    let n = db.exec { UPDATE products SET times_bought = times_bought + 1 WHERE id = $min }?
    _ = (rows.len(), one, n)
    Ok()
}

const NewProduct = struct { pub name: []u8, pub upc: ?[]u8 }

fn add(db: &mut Db, body: NewProduct) !void {
    var tx = db.transaction()?
    errdefer tx.rollback()
    let n = tx.exec { INSERT INTO products (name, upc, times_bought) VALUES ($body.name, $body.upc, 0) }?
    tx.commit()?
    _ = n
    Ok()
}

const ProductPatch = struct { pub name: ?String, pub upc: ??String }

fn bulk(db: &mut Db, ids: []i64, patch: ProductPatch) !void {
    defer patch.deinit()
    defer let names = db.query { SELECT name FROM products WHERE id IN $ids }?
    let n = db.exec { UPDATE products SET name = $patch.name ?? name, upc = $patch.upc ?? upc WHERE id = 1 }?
    _ = (names.len(), n)
    Ok()
}
"""

BAD = """\
import std.db.orm
import std.db.sqlite

const Product = struct {
    @orm.primary_key pub id: i64,
    pub name: []u8,
}

const Db = orm.Database(struct { pub products: Product }, sqlite.Driver)

fn find(db: &mut Db) !void {
    let one = db.first { SELECT nmae FROM products }?
    _ = one
}
"""

VIEWS = """\
import std.db.orm
import std.db.sqlite
import std.str.String

const Product = struct {
    @orm.primary_key pub id: i64,
    pub name: []u8,
}

const Item = struct {
    @orm.primary_key pub id: i64,
    pub product_id: ?i64,
}

/// What the API sends for a product.
const WireProduct = struct {
    pub id: i32,
    pub name: String,
    /// How many of it are in the fridge.
    pub in_fridge: i32,
}

const ProductView = orm.view(WireProduct, {
    SELECT p.id, p.name, (SELECT count(*) FROM items i WHERE i.product_id = p.id) AS in_fridge FROM products p
})

const Db = orm.Database(struct { pub products: Product, pub items: Item, pub product_view: ProductView }, sqlite.Driver)

fn list(db: &mut Db) !void {
    defer let rows = db.query_as(WireProduct, { SELECT * FROM product_view WHERE in_fridge > 0 })?
    _ = rows.len()
    Ok()
}
"""

WINDOWS_AND_OPS = """\
import std.db.orm
import std.db.sqlite
import std.str.String

const Order = struct {
    @orm.primary_key pub id: i64,
    pub customer: String,
    pub day: i64,
    pub qty: i64,
    pub meta: String,
}

const Db = orm.Database(struct { pub orders: Order }, sqlite.Driver)

const Row = struct {
    pub id: i64,
    pub prev_qty: ?i64,
    pub running: i64,
    pub root: ?f64,
    pub tag: ?String,
}

fn analyze(db: &mut Db) !void {
    defer let rows = db.query_as(Row, {
        SELECT id,
               lag(qty) OVER w AS prev_qty,
               sum(qty) OVER (PARTITION BY customer ORDER BY day) AS running,
               sqrt(qty) AS root,
               meta ->> "$.tag" AS tag
        FROM orders
        WHERE customer LIKE "a%" AND qty BETWEEN 1 AND 100 AND id IS DISTINCT FROM 0
        WINDOW w AS (ORDER BY day, id), w2 AS (PARTITION BY customer)
        ORDER BY id
    })?
    _ = rows.len()
    Ok()
}
"""

CUSTOM_DIALECT = """\
import std.collections.List
import std.db.orm
import std.db.sql
import std.db.sqlite

const LIBSQL = sqlite.Driver.DIALECT
    .named("libSQL")
    .with_functions(&[
        sql.function("vector_distance_cos")
            .arg(.Blob)
            .arg(.Blob)
            .returns(.Real)
            .null_if_any_arg()
            .with_doc("cosine distance between two embedding vectors"),
    ])

const LibSqlDriver = sqlite.Driver.with_dialect(LIBSQL)

const DocRow = struct {
    @orm.primary_key pub id: i64,
    pub embedding: List(u8),
}

const LibDb = orm.Database(struct { pub docs: DocRow }, LibSqlDriver)

const OLD_SQLITE = sqlite.Driver.DIALECT.at_version(3034000)
const OldDriver = sqlite.Driver.with_dialect(OLD_SQLITE)
const OldDb = orm.Database(struct { pub docs: DocRow }, OldDriver)

const Hit = struct { pub id: i64, pub dist: ?f64 }

fn search(db: &mut LibDb, q: []u8) !void {
    defer let rows = db.query_as(Hit, {
        SELECT id, vector_distance_cos(embedding, $q) AS dist FROM docs ORDER BY id
    })?
    _ = rows.len()
    Ok()
}

fn old_query(db: &mut OldDb) !void {
    defer let rows = db.query { SELECT id FROM docs }?
    _ = rows.len()
    Ok()
}
"""


def labels(items: list) -> list[str]:
    return [i["label"] for i in items]


def hover_text(result) -> str:
    return "" if result is None else result[0]


class OrmSqlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Shared.start()
        cls.doc = Doc(cls.c, "orm_sql.charmi", PROGRAM)
        cls.bad = Doc(cls.c, "orm_sql_bad.charmi", BAD)
        cls.views = Doc(cls.c, "orm_sql_views.charmi", VIEWS)
        cls.win = Doc(cls.c, "orm_sql_windows.charmi", WINDOWS_AND_OPS)
        cls.custom = Doc(cls.c, "orm_sql_custom_dialect.charmi", CUSTOM_DIALECT)

    @classmethod
    def tearDownClass(cls):
        cls.doc.close()
        cls.bad.close()
        cls.views.close()
        cls.win.close()
        cls.custom.close()

    def complete(self, needle: str, delta: int = 0) -> list:
        return self.doc.completion(self.doc.at(needle, delta=delta))

    def test_program_is_clean(self):
        self.assertEqual(self.doc.codes(), [])

    def test_tables_after_from_join_update(self):
        for needle in ("FROM products p", "JOIN sales", "UPDATE products"):
            word = needle.split()[1]
            items = self.complete(needle, delta=needle.index(word))
            self.assertEqual(labels(items), ["products", "sales"], needle)
        self.assertIn("table", self.complete("FROM products p", delta=5)[0]["detail"])

    def test_columns_after_alias_dot(self):
        items = self.complete("p.name", delta=2)
        self.assertEqual(labels(items), ["id", "upc", "name", "times_bought"])
        upc = items[1]
        self.assertIn("?[]u8", upc["detail"])
        self.assertIn("TEXT NULL", upc["detail"])
        self.assertIn("@orm.unique", upc["documentation"]["value"])
        self.assertEqual(labels(self.complete("s.price", delta=2)), ["id", "product_id", "price"])

    def test_columns_of_tables_in_scope_first(self):
        items = self.complete("times_bought FROM")
        got = labels(items)
        # The statement names `products`: its columns, then tables, functions, keywords.
        self.assertEqual(got[:4], ["id", "upc", "name", "times_bought"])
        self.assertNotIn("product_id", got)
        self.assertIn("coalesce", got)
        self.assertIn("WHERE", got)
        self.assertEqual(items[0]["detail"], "products.id: i64, INTEGER NOT NULL")

    def test_params_after_dollar(self):
        items = self.complete("$min }", delta=1)
        got = labels(items)
        self.assertIn("min", got)
        self.assertIn("label", got)
        self.assertNotIn("db", got)  # the database itself binds as nothing
        label = [i for i in items if i["label"] == "label"][0]
        self.assertIn("TEXT", label["detail"])

    def test_transaction_statements_and_struct_params(self):
        self.assertEqual(labels(self.complete("INTO products (", delta=5)), ["products", "sales"])
        got = labels(self.complete("$body.name", delta=6))
        self.assertIn("name", got)
        self.assertIn("upc", got)
        body = [i for i in self.complete("$body.name", delta=1) if i["label"] == "body"]
        self.assertEqual(len(body), 1, "a struct whose fields bind is offered after `$`")

    def test_list_and_merge_patch_params(self):
        items = self.complete("$ids }", delta=1)
        ids = [i for i in items if i["label"] == "ids"]
        self.assertEqual(len(ids), 1, "a slice binds `IN $ids`")
        self.assertIn("a list of INTEGER", ids[0]["detail"])
        self.assertIn("patch", labels(items), "a struct of `String`s binds through its fields")
        got = labels(self.complete("$patch.upc", delta=7))
        self.assertIn("upc", got)
        self.assertIn("name", got)

    def test_hover_column_table_param(self):
        h = hover_text(self.doc.hover(self.doc.at("upc = $label")))
        self.assertIn("products.upc: ?[]u8", h)
        self.assertIn("TEXT NULL", h)
        self.assertIn("@orm.unique pub upc", h)
        h = hover_text(self.doc.hover(self.doc.at("name = $label")))
        self.assertIn("What the shelf label says.", h)
        h = hover_text(self.doc.hover(self.doc.at("sales s ON")))
        self.assertIn("table sales", h)
        self.assertIn("price: f64", h)
        h = hover_text(self.doc.hover(self.doc.at("$label", delta=2)))
        self.assertIn("label: []u8", h)
        self.assertIn("binds as TEXT", h)

    def test_outside_sql_is_unchanged(self):
        got = labels(self.doc.completion(self.doc.at("_ = (rows")))
        self.assertIn("rows", got)
        self.assertNotIn("SELECT", got)

    def test_translator_error_at_the_sql_token(self):
        diags = self.bad.diagnostics
        self.assertTrue(diags, diags)
        d = diags[0]
        self.assertIn("nmae", d["message"])
        start, end = self.bad.span(d["range"])
        self.assertEqual(BAD[start:end], "nmae")

    def test_view_body_is_sql(self):
        v = self.views
        self.assertEqual(v.codes(), [])
        # `orm.view(Row, { .. })`: tables after FROM, a table's columns after `p.`.
        got = labels(v.completion(v.at("FROM products p", delta=5)))
        self.assertEqual(got, ["products", "items", "product_view"])
        self.assertEqual(labels(v.completion(v.at("p.name", delta=2))), ["id", "name"])
        # After `AS`: the row type's fields, the names the view's columns take.
        items = v.completion(v.at("AS in_fridge", delta=3))
        self.assertEqual(labels(items), ["id", "name", "in_fridge"])
        self.assertIn("i32", items[2]["detail"])
        self.assertIn("How many of it are in the fridge.", items[2]["documentation"]["value"])

    def test_view_columns_are_its_row_types(self):
        v = self.views
        h = hover_text(v.hover(v.at("product_view WHERE")))
        self.assertIn("view product_view", h)
        self.assertIn("in_fridge: i32", h)
        h = hover_text(v.hover(v.at("in_fridge > 0")))
        self.assertIn("product_view.in_fridge: i32", h)
        self.assertIn("How many of it are in the fridge.", h)

    def test_dialect_functions_operators_keywords_completion(self):
        self.assertEqual(self.win.codes(), [])
        items = self.win.completion(self.win.at("lag(qty)"))
        by_label = {i["label"]: i for i in items}
        # Functions from SQLite dialect with signatures and nullability in docs.
        for fn in ("coalesce", "sqrt", "json_extract", "string_agg", "row_number", "lag"):
            self.assertIn(fn, by_label, fn)
        self.assertIn("window:", by_label["lag"]["detail"])
        self.assertIn("arg 1", by_label["lag"]["detail"])
        self.assertIn("may be NULL", by_label["sqrt"]["documentation"]["value"])
        # Operators from SQLite dialect (symbolic + multi-word).
        for op in ("||", "->", "->>", "IS DISTINCT FROM", "BETWEEN", "LIKE"):
            self.assertIn(op, by_label, op)
            self.assertEqual(by_label[op]["kind"], 24, op)
        # Keywords from SQLite dialect, without duplicating operators.
        for kw in ("SELECT", "WHERE", "WINDOW", "MATERIALIZED", "RETURNING"):
            self.assertIn(kw, by_label, kw)
        got = labels(items)
        self.assertEqual(len(got), len(set(got)), "completion must not emit duplicate labels")
        # OVER (..) snippets in expression position.
        over_snips = [i for i in items if i["label"].startswith("OVER (")]
        self.assertTrue(over_snips)
        self.assertEqual(over_snips[0]["insertTextFormat"], 2)
        self.assertIn("${1:col}", over_snips[0]["insertText"])

    def test_named_windows_and_over_completion(self):
        # Right after `OVER `: named windows first, then `OVER (..)` spec snippets.
        items = self.win.completion(self.win.at("OVER w AS", delta=5))
        got = labels(items)
        self.assertEqual(got[:2], ["w", "w2"])
        self.assertIn("ORDER BY day, id", items[0]["detail"])
        snips = [i for i in items if i.get("insertTextFormat") == 2]
        self.assertTrue(snips)
        self.assertIn("PARTITION BY", snips[0]["insertText"])
        # Inside `OVER ( .. )`: window clause keywords, named windows, and in-scope columns.
        inside = self.win.completion(self.win.at("PARTITION BY customer", delta=13))
        inside_labels = labels(inside)
        for kw in ("PARTITION BY", "ORDER BY", "ROWS", "RANGE", "GROUPS", "UNBOUNDED", "PRECEDING", "FOLLOWING", "EXCLUDE"):
            self.assertIn(kw, inside_labels, kw)
        self.assertIn("w", inside_labels)
        self.assertIn("customer", inside_labels)
        self.assertIn("qty", inside_labels)

    def test_hover_function_operator_keyword_window(self):
        w = self.win
        # Function hover: signature, family, dialect, nullability rule, doc.
        h = hover_text(w.hover(w.at("lag(qty)")))
        self.assertIn("lag(", h)
        self.assertIn("window function (SQLite)", h)
        self.assertIn("NULL", h)
        h = hover_text(w.hover(w.at("sqrt(qty)")))
        self.assertIn("sqrt(REAL) -> REAL", h)
        self.assertIn("may be NULL", h)
        # Named window hover.
        h = hover_text(w.hover(w.at("OVER w AS", delta=5)))
        self.assertIn("WINDOW w AS (ORDER BY day, id)", h)
        self.assertIn("named window", h)
        # Symbolic operator hover (`->>`).
        h = hover_text(w.hover(w.at('->> "$.tag"', delta=1)))
        self.assertIn("->>", h)
        self.assertIn("SQL operator (SQLite)", h)
        self.assertIn("may be NULL", h)
        # Multi-word keyword operator hover (`IS DISTINCT FROM`).
        h = hover_text(w.hover(w.at("IS DISTINCT FROM", delta=3)))
        self.assertIn("IS DISTINCT FROM", h)
        self.assertIn("SQL operator (SQLite)", h)
        self.assertIn("never NULL", h)
        # Single-word operator hover (`BETWEEN`).
        h = hover_text(w.hover(w.at("BETWEEN 1")))
        self.assertIn("BETWEEN", h)
        self.assertIn("SQL operator (SQLite)", h)
        # Keyword hover (`WINDOW`).
        h = hover_text(w.hover(w.at("WINDOW w AS")))
        self.assertIn("WINDOW", h)
        self.assertIn("SQL keyword (SQLite)", h)

    def test_custom_and_versioned_dialect_completion_and_hover(self):
        c = self.custom
        self.assertEqual(c.codes(), [])
        # Custom function added via `with_functions` completes and hovers with dialect name.
        items = c.completion(c.at("vector_distance_cos(embedding"))
        by_label = {i["label"]: i for i in items}
        self.assertIn("vector_distance_cos", by_label)
        self.assertIn("(BLOB, BLOB) -> REAL", by_label["vector_distance_cos"]["detail"])
        h = hover_text(c.hover(c.at("vector_distance_cos(embedding")))
        self.assertIn("vector_distance_cos(BLOB, BLOB) -> REAL", h)
        self.assertIn("scalar function (libSQL)", h)
        self.assertIn("NULL if any argument is NULL", h)
        self.assertIn("cosine distance between two embedding vectors", h)
        # Older pinned SQLite (3.34) hides 3.35+ `sqrt` and 3.38+ `->`.
        old_items = labels(c.completion(c.at("SELECT id FROM docs")))
        self.assertIn("coalesce", old_items)
        self.assertNotIn("sqrt", old_items)
        self.assertNotIn("->", old_items)


if __name__ == "__main__":
    unittest.main()
