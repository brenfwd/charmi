"""`charmi doc` and doc examples (phase 12k unit 1, D-2082 / D-2083) from the outside.

* the package's and std's site in target/doc: pages, members, signatures as
  written, Markdown, cross-links, source line anchors, the search index;
* everything the user wrote is HTML-escaped (doc text, string literals in
  signatures, link URLs; `javascript:` links are text);
* an unresolved intra-doc link is a warning with the file and line;
* `charmi doc std`, `-o`, `--open` ($BROWSER), the refusals, `help doc`;
* the output is the same bytes twice (no timestamps);
* `charmi test` runs the examples, a member's too, and a failure names the line.

    uv run python -m unittest tests.charmc.test_charmi_doc   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 300.0
STD = os.path.join(ROOT, "std")

GEO = '''// geo: points and distances.
//
// A second paragraph of the module doc.

import std.mem.Allocator
import std.testing

/// A point on the grid; see [`Point.sum`] and [`dist`].
///
/// <script>alert(1)</script> & [bad](javascript:alert(1)) [good](https://example.com/?a=1&b=2)
///
/// ```
/// let p = Point.new(1, 2)
/// testing.expect_eq(i32, 3, p.sum())?
/// ```
pub const Point = struct {
    /// The column.
    pub x: i32,
    pub y: i32,
    hidden: i32,

    /// Makes one.
    ///
    /// ```
    /// testing.expect_eq(i32, 4, Point.new(4, 0).x)?
    /// ```
    pub fn new(x: i32, y: i32) Point { Point { x: x, y: y, hidden: 0 } }

    /// The sum of the coordinates.
    pub fn sum(self: &Self) i32 { self.x +% self.y }

    fn secret(self: &Self) i32 { self.hidden }
}

/// The distance of `a` from the origin, along the grid.  Uses [`nowhere`], again [`nowhere`].
pub fn dist(a: Point, alloc: Allocator) i32 { a.sum() }

/// A greeting with "quotes" and <tags> in its value.
pub const GREETING: []u8 = "<b>hi</b>"

fn private_helper() void {}

@doc("Twice `n`, from an attribute.")
pub fn twice(n: i32) i32 { n *% 2 }

@audited("signature test")
@doc("After another attribute.")
pub fn after_attr(n: i32) i32 { n }

@audited("signature test")  @doc("Same line.")  pub fn same_line(n: i32) i32 { n }

/// A direction.
pub const Dir = enum {
    @doc("Upward.") Up,
    /// Downward.
    Down,
    @doc("Left.")
    Left,
}

/// A size.
pub const Size = struct {
    @doc("The width.") pub w: i32,
    pub h: i32,
}
'''


_compiler.pin_tool_caches()  # the fake HOME below must still find the caller's LLVM-libc, as ci.sh does


class DocTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-doc-")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.pkg = os.path.join(self.tmp, "geo")
        os.makedirs(os.path.join(self.pkg, "src"))
        with open(os.path.join(self.pkg, "charmi.toml"), "w") as f:
            f.write('[package]\nname = "geo"\n')
        with open(os.path.join(self.pkg, "src", "geo.charmi"), "w") as f:
            f.write(GEO)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def charmi(self, *args: str, cwd: str | None = None, extra: dict | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["CHARMI_STDLIB"] = STD
        env.pop("BROWSER", None)
        if extra:
            env.update(extra)
        return subprocess.run([*_compiler.command(), *args], cwd=cwd or self.pkg, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def page(self, *parts: str) -> str:
        with open(os.path.join(self.pkg, "target", "doc", *parts), encoding="utf-8") as f:
            return f.read()

    def test_package_site(self) -> None:
        r = self.charmi("doc")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Documented", r.stderr)
        self.assertIn("Generated target/doc/index.html", r.stderr)
        for p in ("index.html", "style.css", "search.js", "search-index.js", "m/geo.html", "src/geo.html",
                  "m/std.mem.html", "m/std.collections.html"):
            self.assertTrue(os.path.isfile(os.path.join(self.pkg, "target", "doc", p)), p)
        index = self.page("index.html")
        self.assertIn('<a href="m/geo.html">geo</a></td><td>points and distances.</td>', index)
        self.assertIn("<h2>Standard library</h2>", index)
        g = self.page("m", "geo.html")
        # the module doc, the items and members, signatures as written
        self.assertIn("<p>A second paragraph of the module doc.</p>", g)
        self.assertIn('<h2 id="Point">', g)
        self.assertIn('<h3 class="member" id="Point.x">', g)
        self.assertIn("<p>The column.</p>", g)
        self.assertIn('<h3 class="member" id="Point.new">', g)
        self.assertIn('<pre class="sig"><code>pub fn sum(self: &amp;Self) i32</code></pre>', g)
        # `@doc("..")` is a doc like `///` (D-2610): shown as the doc, not in the signature
        self.assertIn("<p>Twice <code>n</code>, from an attribute.</p>", g)
        self.assertIn('<pre class="sig"><code>pub fn twice(n: i32) i32</code></pre>', g)
        # `@doc` after another attribute is not in the signature either, wherever it is written
        self.assertIn("<p>After another attribute.</p>", g)
        self.assertIn("<p>Same line.</p>", g)
        self.assertNotIn("@doc", g)
        self.assertIn("pub fn after_attr(n: i32) i32</code>", g)
        self.assertIn("pub fn same_line(n: i32) i32</code>", g)
        self.assertIn("<p>Upward.</p>", g)
        self.assertIn("<p>Downward.</p>", g)
        self.assertIn("<p>Left.</p>", g)
        self.assertEqual(g.count("<p>Downward.</p>"), 1)  # `Left` has its own doc, not the line above it
        self.assertIn("<p>The width.</p>", g)
        self.assertIn('<pre class="sig"><code>pub w: i32</code></pre>', g)
        self.assertNotIn("hidden", g)
        # the private method `Point.secret` has no anchor or member (the nav links std.crypto.secret)
        self.assertNotIn("Point.secret", g)
        self.assertNotIn("private_helper", g)
        # cross-links: own items, std's types, intra-doc links
        self.assertIn('<a href="std.mem.html#Allocator">Allocator</a>', g)
        self.assertIn('<a href="geo.html#Point.sum"><code>Point.sum</code></a>', g)
        self.assertIn('<a href="geo.html#dist"><code>dist</code></a>', g)
        # source links and line anchors
        self.assertIn('href="../src/geo.html#L16"', g)
        self.assertIn('<span id="L16">pub const Point = struct {</span>', self.page("src", "geo.html"))
        # the example is shown
        self.assertIn('<pre class="example"><code>let p = Point.new(1, 2)', g)
        # the search index
        idx = self.page("search-index.js")
        self.assertIn('["geo.Point.new","fn","m/geo.html#Point.new"]', idx)
        self.assertIn('["std.mem.copy","fn","m/std.mem.html#copy"]', idx)

    def test_escaping(self) -> None:
        r = self.charmi("doc")
        self.assertEqual(r.returncode, 0, r.stderr)
        g = self.page("m", "geo.html")
        self.assertNotIn("<script>alert", g)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp;", g)
        self.assertNotIn("javascript:", g)
        self.assertIn('<a href="https://example.com/?a=1&amp;b=2">good</a>', g)
        self.assertIn("pub const GREETING: []u8 = &quot;&lt;b&gt;hi&lt;/b&gt;&quot;", g)
        self.assertNotIn("<b>hi</b>", g)
        for name in os.listdir(os.path.join(self.pkg, "target", "doc", "m")):
            text = self.page("m", name)
            self.assertEqual(text.count("<script"), 2, name)  # search-index.js and search.js only

    def test_unresolved_link_warns(self) -> None:
        r = self.charmi("doc")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning[X0201]: unresolved link to `nowhere`", r.stderr)
        # once per name in a comment, at the link's line and column in the comment (the renderer's excerpt)
        self.assertEqual(r.stderr.count("unresolved link to `nowhere`"), 1, r.stderr)
        line = next(i for i, t in enumerate(GEO.splitlines(), 1) if "[`nowhere`]" in t)
        col = GEO.splitlines()[line - 1].index("[`nowhere`]") + 3
        self.assertIn(f"--> src/geo.charmi:{line}:{col}\n", r.stderr)
        self.assertNotIn("--> ./", r.stderr)
        self.assertIn(f"{line} | /// The distance of `a`", r.stderr)
        self.assertIn(" " * (col - 1) + "^^^^^^^ no item has this name", r.stderr)
        self.assertIn("= help: name an item as", r.stderr)
        self.assertIn("1 warning", r.stderr)
        self.assertIn("[<code>nowhere</code>]", self.page("m", "geo.html"))

    def test_long_fences(self) -> None:
        """A four-backtick fence closes only on four or more (CommonMark), in the page and in the test."""
        with open(os.path.join(self.pkg, "src", "geo.charmi"), "a") as f:
            f.write("\n/// Shows a fence.\n///\n/// ````text\n/// ```\n/// inner\n/// ````\n/// after\npub fn fenced() void {}\n")
        r = self.charmi("doc")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("X0202", r.stderr)
        g = self.page("m", "geo.html")
        self.assertIn("<pre><code>```\ninner\n</code></pre>\n<p>after</p>", g)

    def test_unclosed_fence_warns_at_its_line(self) -> None:
        """X0202 points at the fence that is never closed, in a module doc and in an item's doc."""
        path = os.path.join(self.pkg, "src", "geo.charmi")
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("// A second paragraph of the module doc.", "// A second paragraph.\n// ~~~\n// open"))
            f.write("\n/// Text.\n///\n/// ```text\n/// shown\npub fn unclosed() void {}\n")
        r = self.charmi("doc")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count("warning[X0202]: a fenced code block in this doc comment is never closed"), 2, r.stderr)
        self.assertIn("--> src/geo.charmi:4:1\n", r.stderr)
        self.assertIn("4 | // ~~~\n", r.stderr)
        with open(path) as f:
            fence = f.read().splitlines().index("/// ```text") + 1
        self.assertIn(f"--> src/geo.charmi:{fence}:1\n", r.stderr)
        self.assertIn("^^^^^^^^^^^ opened here", r.stderr)

    def test_unit2_items_imports_nav(self) -> None:
        """Imports on the page, nested members, extern fns, `--private`, short type signatures, the side bar (12k unit 2)."""
        with open(os.path.join(self.pkg, "src", "geo.charmi"), "a") as f:
            f.write("""
/// A box with a nested type.
pub const Outer = struct {
    /// The inner type.
    pub const Inner = struct {
        /// Deep field.
        pub deep: i32,
    }
    pub const Color = enum { Red, Green }
}

extern "C" {
    /// Adds in C.
    pub fn c_add(a: i32, b: i32) i32
}

/// ~~~
/// let s: []u8 = "```"
/// ~~~
pub fn tilded() void {}

/// # Title
/// - first item of the list.
pub const LISTY: i32 = 1
""")
        r = self.charmi("doc")
        self.assertEqual(r.returncode, 0, r.stderr)
        g = self.page("m", "geo.html")
        # the module's imports are on its page (the examples see them)
        self.assertIn('<pre class="imports"><code>import std.mem.Allocator\nimport std.testing\n</code></pre>', g)
        # nested type: listed with its members, under the outer type's anchor
        self.assertIn('id="Outer.Inner"', g)
        self.assertIn('id="Outer.Inner.deep"', g)
        self.assertIn("<p>Deep field.</p>", g)
        # a short type is shown whole
        self.assertIn("pub const Color = enum { Red, Green }", g)
        # extern functions
        self.assertIn('<h2 id="c_add">', g)
        self.assertIn("<p>Adds in C.</p>", g)
        # a tilde fence is a block, with a backtick line inside it
        self.assertIn("<pre class=\"example\"><code>let s: []u8 = &quot;```&quot;", g)
        # the summary is prose, not raw Markdown
        self.assertIn("first item of the list.</td>", g)
        self.assertNotIn("# Title", g.split("<table class=\"summary\">")[1].split("</table>")[0])
        # std is collapsed in the side bar
        self.assertIn('<details><summary class="kind">std</summary>', g)
        self.assertNotIn("private_helper", g)
        r = self.charmi("doc", "--private")
        self.assertEqual(r.returncode, 0, r.stderr)
        g = self.page("m", "geo.html")
        self.assertIn('<h2 id="private_helper">', g)
        self.assertIn('id="Point.hidden"', g)
        self.assertIn('id="Point.secret"', g)

    def test_tilde_fence_example_runs(self) -> None:
        with open(os.path.join(self.pkg, "src", "geo.charmi"), "a") as f:
            f.write("\n/// ~~~\n/// let s: []u8 = \"```\"\n/// testing.expect_eq(usize, 3, s.len)?\n/// ~~~\npub fn tilded() void {}\n")
        r = self.charmi("test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("doc: tilded", r.stdout)

    def test_syntax_error_skips_the_module(self) -> None:
        """A module that does not parse is warned about and left out; the others are documented (D-2082)."""
        with open(os.path.join(self.pkg, "src", "broken.charmi"), "w") as f:
            f.write("/// Broken.\npub fn oops( {\n")
        r = self.charmi("doc")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning: the modules above do not parse and are not documented", r.stderr)
        self.assertIn("2 warnings", r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.pkg, "target", "doc", "m", "geo.html")))
        self.assertFalse(os.path.exists(os.path.join(self.pkg, "target", "doc", "m", "broken.html")))

    def test_deterministic(self) -> None:
        self.assertEqual(self.charmi("doc").returncode, 0)
        first = {}
        for d, _, files in os.walk(os.path.join(self.pkg, "target", "doc")):
            for f in files:
                with open(os.path.join(d, f), "rb") as fh:
                    first[os.path.join(d, f)] = fh.read()
        self.assertEqual(self.charmi("doc").returncode, 0)
        for p, data in first.items():
            with open(p, "rb") as fh:
                self.assertEqual(fh.read(), data, p)

    def test_std_alone(self) -> None:
        out = os.path.join(self.tmp, "stddoc")
        r = self.charmi("doc", "std", "-o", out, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("warning", r.stderr)
        with open(os.path.join(out, "index.html"), encoding="utf-8") as f:
            index = f.read()
        self.assertIn("The Charmi standard library", index)
        self.assertNotIn("m/geo.html", index)
        with open(os.path.join(out, "m", "std.collections.html"), encoding="utf-8") as f:
            coll = f.read()
        # a type made by a `fn ... type` lists its members
        self.assertIn('id="List.push"', coll)
        self.assertIn('<pre class="example"><code>var xs = List(u32).init(heap.page())', coll)

    def test_open_uses_browser(self) -> None:
        log = os.path.join(self.tmp, "opened")
        fake = os.path.join(self.tmp, "browser.sh")
        with open(fake, "w") as f:
            f.write(f'#!/bin/sh\nprintf "%s" "$1" > {log}\n')
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        r = self.charmi("doc", "--open", extra={"BROWSER": fake})
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(log) as f:
            self.assertEqual(f.read(), "target/doc/index.html")

    def test_refusals_and_help(self) -> None:
        r = self.charmi("doc", cwd=self.tmp)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: `charmi doc` works on a package", r.stderr)
        self.assertIn("= help: make a package with `charmi init`", r.stderr)
        r = self.charmi("doc", "--bogus")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown option `--bogus`", r.stderr)
        r = self.charmi("help", "doc")
        self.assertEqual(r.returncode, 0)
        self.assertIn("usage: charmi doc", r.stdout)
        self.assertIn("doc [--open]", self.charmi("help").stdout)

    def test_examples_run_in_charmi_test(self) -> None:
        r = self.charmi("test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('test geo: "doc: Point (line 12)" ... ok', r.stdout)
        self.assertIn('test geo: "doc: new (line 24)" ... ok', r.stdout)
        # a broken example is reported at its own line and column
        path = os.path.join(self.pkg, "src", "geo.charmi")
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("Point.new(4, 0).x)?", "Point.new(true, 0).x)?"))
        r = self.charmi("test", "--error-format=short")
        self.assertEqual(r.returncode, 1)
        self.assertIn("src/geo.charmi:25:", r.stderr)
        # the excerpt shows the line as written and a note names the example
        r = self.charmi("test")
        self.assertEqual(r.returncode, 1)
        self.assertIn("25 |     /// testing.expect_eq(i32, 4, Point.new(true, 0).x)?", r.stderr)
        self.assertIn("= note: in the doc example `doc: new (line 24)`", r.stderr)
        # `check` never sees the examples as code
        r = self.charmi("check", "src/geo.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
