## JSON

`std.json` is RFC 8259: a flat `Document` you read by reference, a streaming `Writer`, and
encoding and decoding derived from types by reflection.  Everything allocating takes its allocator once; every failure
is a value.

```charmi
import std.json

fn read_count(alloc: Allocator, text: []u8) !u64 {
    let doc = json.parse(alloc, text)?   // ParseError!Document
    defer doc.deinit()                   // after the last JsonRef
    let name = doc.root().get("name") ?? return Err(error.NoName)      // ?JsonRef, borrows doc
    let count = doc.root().get("count") ?? return Err(error.NoCount)
    Ok(count.as_u64() ?? 0)
}
```

* **Reading.** `JsonRef`: `kind`, `as_bool`, `as_i64` / `as_u64` / `as_int(T)` (an integer literal only: `1.0` is
  `None`; a number keeps its text, so `u64.MAX` and 128-bit integers survive), `as_f64`, `as_number_text`, `as_str`,
  `len`, `at(i)`, `get(key)` (first match; duplicates are kept), `path(p)` (dot-separated keys and `[N]` indices:
  `root.path("a.b[0].c")`; `None` on a miss or a malformed path; keys are raw bytes, no escape for `.` or `[`),
  `items()`, `entries()`.  A `JsonRef` borrows its `Document`: `doc.deinit()` while one is used later is `L0104`.
* **Comptime documents and decoding.** `const DOC = json.parse_const(@embed_file("data.json"))` parses at compile time
  into a
  `Document` whose nodes and bytes live in `.rodata` with no run-time allocation or `deinit` (`DOC.deinit()` is
  `L0106`), and uses the identical `&Document` / `root()` / `JsonRef` / `json.decode` / `write.stringify` /
  `DecodeError.explain` API. Inside a function, `let doc = comptime json.parse_const(src)` yields an owned
  `.rodata`-backed `Document` whose `deinit()` is a no-op, so it unifies with `json.parse(alloc, text)`.
  `doc.parts()` returns `([]Node, []u8)` and `Document.from_parts(alloc, nodes, bytes)` builds an owned `Document`
  without re-parsing. `json.decode_const(T, text)` decodes JSON directly into a `const` `T` (bool, integers, floats,
  `[]u8`, slices, `?T`, structs with `@json.field`) at compile time with no allocator; invalid JSON or mismatched shapes
  are `C0005` naming the JSON line and column.
* **Strict.** No comments, trailing commas, `NaN`, leading `+` or zeros, single quotes; valid UTF-8 only; lone
  surrogate escapes and a BOM are errors.  `ParseError` variants carry the byte offset (`offset()`,
  `line_col(text)`); `{}` prints `unexpected byte at byte 13`.  A `DecodeError` prints with `{}` too, and
  `e.explain(&doc, w)` names where it is: `.members[1].age: a value is of the wrong JSON kind for the field's type
  (found a string)` (`doc.write_path(id, w)` writes a node's path).  `ParseOptions { max_depth: 128, max_nodes: 1 << 24
  }`.  The parser is a loop (nesting costs
  heap, not stack): 10,000 nested brackets with a larger `max_depth` is fine.
* **Writing.** `json.Writer.init(dyn io.Writer(&mut out), json.Pretty { indent: 2 })` onto stdout, a `File`, a hasher,
  `StrBuf(N)` or `json.write.ListWriter`; `begin_object`, `key`, `end_object`, `begin_array`, `end_array`,
  `null_value`, `bool_value`, `int(T, x)`, `float(x)`, `string(s)`, `raw_number(s)`, `finish()`.  Calling them in an
  order that is not one JSON value is `WriteError.Misuse`, never a panic.  `json.write.stringify(&doc, &mut w)` writes
  a parsed document.
* **Derived.** `json.encode(&x, &mut w)` (structs as objects of their public fields, `?T`, enums, `List`, `Map(String,
  V)`, strings, numbers; a `to_json` method overrides; pointers and recursive types are `C0005`, naming the field
  path) and `json.decode(T, alloc, v)` (a macro: unknown keys ignored, missing / duplicate / out-of-range / wrong
  kind are `DecodeError` values, a failure half way frees what was built; linear component types must be disposable).
  Types of unbounded depth are modelled with `Document` itself.
* **Merge patches.**  A `??T` field is a field of a JSON merge patch (RFC 7396), whose three states decoding keeps
  apart: the key absent is `None`, `null` is `Some(None)`, a value is `Some(Some(v))` (a `?T` field reads both
  absent and `null` as `None`).  Encoding leaves a `None` `??T` field out.  `std.db.orm` binds such a field
  straight into `SET col = $patch.col ?? col` ([typed SQL](30-typed-sql.md)), so a PATCH handler decodes the body
  with `req.json(ItemPatch)?` and runs one `UPDATE`.  Decoding a body by hand:

  ```charmi
  import std.json

  const ItemPatch = struct { pub quantity: ?f64, pub price: ??f64 }

  fn apply(alloc: Allocator, body: []u8, price: &mut ?f64) !void {
      let patch = json.decode_text(ItemPatch, alloc, body)?
      match patch.price {
          None => {},                           // key absent: keep the price
          Some(None) => { *price = None },      // `"price": null` clears it
          Some(Some(p)) => { *price = Some(p) },
      }
  }
  ```
* **Strict decoding.**  `json.decode_strict(T, alloc, v)`, `json.decode_text_strict(T, alloc, text)` and
  std.http's `req.json_strict(T)` refuse a key the type has no field for (`DecodeError.UnknownField`, at the key's
  value) and need every `?T` field's key (`null` is its `None`; a `??T` patch field may still be absent): for API
  contract tests (the JSON a view builds decodes strictly into its wire type) and for endpoints that reject what
  they do not understand.
* **Renaming and skipping fields**.  The annotation `json.field` (`name: ?[]u8`, `skip: bool`) on a struct
  field: `@json.field(name = "enforcesSecureChat") pub enforces_secure_chat: bool` writes and reads the key
  `enforcesSecureChat` (the field's own name is then an unknown key); `@json.field(skip = true)` leaves the field out
  of the JSON, and decoding gives it `None` (a `?T` field) or `false` (a `bool`); a skipped field of any other type is
  `C0005` at the `decode`, naming the field and the fix (only when the type is decoded).  The shortest rename is
  positional (`@json.field("enforcesSecureChat")`: the first field is `name`), and the path follows the import
  (`import std.json as js` gives `@js.field(..)`).  Encoding and decoding such a struct:

  ```charmi
  import std.io
  import std.json
  import std.json.write.ListWriter

  /// A chat server's status, as its JSON names it.
  pub const Status = struct {
      @json.field("enforcesSecureChat") pub enforces_secure_chat: bool,
      @json.field(skip = true) pub cached: ?u64,
  }

  fn round_trip(alloc: Allocator, s: &Status) !Status {
      var lw = ListWriter.init(alloc)
      defer lw.into_list().deinit()
      var w = json.Writer.init(dyn io.Writer(&mut lw), json.Pretty.compact())
      json.encode(s, &mut w)?          // {"enforcesSecureChat":false}
      w.finish()?
      let doc = json.parse(alloc, lw.bytes())?
      defer doc.deinit()
      Ok(json.decode(Status, alloc, doc.root())?)
  }
  ```

