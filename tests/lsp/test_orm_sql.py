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

    @classmethod
    def tearDownClass(cls):
        cls.doc.close()
        cls.bad.close()
        cls.views.close()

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


if __name__ == "__main__":
    unittest.main()
