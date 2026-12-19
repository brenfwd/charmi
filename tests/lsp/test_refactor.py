"""`charmi code rename` and `charmi code move` (sprint section 8 #4, compiler/src/lsp/refactor.charmi): renames and moves
across the files of a package over the language server's reference index, Markdown ```charmi blocks included,
checked again after writing and undone when a module got worse; and the editor's rename, which now edits the
package's other files with the same occurrences."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest

from tests import compiler
from tests.lsp.lsp_client import LspClient, offset_to_pos
from tests.lsp.test_packages import uri_of

FILES = {
    "charmi.toml": '[package]\nname = "refdemo"\n',
    "src/main.charmi": """\
        import util
        import util.Point
        import shapes.*

        fn helper() i32 { 7 }

        pub fn main() i32 {
            let x = 1
            let p = Point { x, y: 2 }
            util.helper(p.x) +% helper() +% area(p.y)
        }
        """,
    "src/util.charmi": """\
        /// Doubles a number.
        pub fn helper(n: i32) i32 { n *% 2 }

        pub const Point = struct {
            pub x: i32,
            pub y: i32,
        }
        """,
    "src/shapes.charmi": """\
        pub fn area(n: i32) i32 { n *% n }
        """,
    "README.md": """\
        # refdemo

        ```charmi
        import util

        pub fn twice(n: i32) i32 { util.helper(n) }
        ```

        `helper` in prose is left alone.
        """,
}


class RefactorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmi-refactor-")
        for rel, text in FILES.items():
            path = os.path.join(self.tmp, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(textwrap.dedent(text))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_charmi(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([compiler.charmi_binary(), "code", *args], cwd=self.tmp, capture_output=True, text=True,
                              timeout=600, input=stdin)

    def apply(self, *lines: str) -> subprocess.CompletedProcess:
        return self.run_charmi("apply", "-", stdin="".join(line + "\n" for line in lines))

    def read(self, rel: str) -> str:
        with open(os.path.join(self.tmp, rel), encoding="utf-8") as f:
            return f.read()

    def snapshot(self) -> dict[str, str]:
        out = {}
        for d, dirs, names in os.walk(self.tmp):
            dirs[:] = [x for x in dirs if x != "target"]  # the transaction journal is not the tree
            for n in names:
                p = os.path.join(d, n)
                with open(p, encoding="utf-8") as f:
                    out[os.path.relpath(p, self.tmp)] = f.read()
        return out

    def test_rename_by_qualified_name_edits_importers_and_docs_only(self):
        r = self.run_charmi("rename", "util.helper", "double")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("rename `helper` to `double`: 3 edits in 3 files", r.stderr)
        self.assertIn("pub fn double(n: i32) i32", self.read("src/util.charmi"))
        main = self.read("src/main.charmi")
        self.assertIn("util.double(p.x) +% helper()", main)  # main's own `helper` is another symbol
        self.assertIn("fn helper() i32 { 7 }", main)
        readme = self.read("README.md")
        self.assertIn("{ util.double(n) }", readme)
        self.assertIn("`helper` in prose", readme)

    def test_rename_a_field_keeps_the_shorthand(self):
        r = self.run_charmi("rename", "src/util.charmi:Point.x", "px")
        self.assertEqual(r.returncode, 0, r.stderr)
        main = self.read("src/main.charmi")
        self.assertIn("Point { px: x, y: 2 }", main)
        self.assertIn("util.helper(p.px)", main)
        self.assertIn("pub px: i32,", self.read("src/util.charmi"))

    def test_rename_at_a_position_dry_run_writes_nothing(self):
        before = self.snapshot()
        r = self.run_charmi("rename", "--dry-run", "src/shapes.charmi:1:8", "square")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("+pub fn square(n: i32) i32", r.stdout)
        self.assertIn("+    util.helper(p.x) +% helper() +% square(p.y)", r.stdout)
        self.assertIn("would rename `area` to `square`", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_refusals_change_nothing(self):
        before = self.snapshot()
        for args, why in ((("util.helper", "fn"), "is a keyword"),
                          (("src/util.charmi:Point.x", "y"), "already has"),
                          (("util.nothing", "x"), "no module or declaration")):
            r = self.run_charmi("rename", *args)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn(why, r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_a_name_taken_in_an_importer_is_refused(self):
        # `main` declares its own `cube`: `shapes.area` renamed to it would call main's there.
        with open(os.path.join(self.tmp, "src/main.charmi"), "a", encoding="utf-8") as f:
            f.write("\nfn cube(n: i32) i32 { n }\n")
        before = self.snapshot()
        r = self.run_charmi("rename", "shapes.area", "cube")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("the function `cube` (line 13) already exists", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_a_rename_that_breaks_an_importer_is_undone(self):
        # Two star imports would both offer `triple` in `other`: only a check sees it.
        for rel, text in (("src/extra.charmi", "pub fn triple(n: i32) i32 { n *% 3 }\n"),
                          ("src/other.charmi", "import extra.*\nimport shapes.*\n\npub fn f() i32 { area(2) }\n")):
            with open(os.path.join(self.tmp, rel), "w", encoding="utf-8") as f:
                f.write(text)
        before = self.snapshot()
        r = self.run_charmi("rename", "shapes.area", "triple")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        # Checked in memory before anything is written: the error the rename would add, in `other`.
        self.assertIn("the rename adds an error: ", r.stderr)
        self.assertIn("other.charmi", r.stderr)
        self.assertIn("nothing was changed", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_one_analysis_per_package(self):
        # main, util and shapes all spell `helper` or `area`: the package's entry module is analyzed once to plan
        # and once to verify (counted work, not time); the README block is analyzed alone.
        r = self.run_charmi("rename", "util.helper", "double")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("3 edits in 3 files (2 analyses)", r.stderr)

    def test_a_map_renames_many_names_at_once(self):
        r = self.apply("# target new", "rename util.helper double", "rename src/shapes.charmi:area square",
                       "rename util.Point.y why")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("rename 3 names: ", r.stderr)
        self.assertIn("(2 analyses)", r.stderr)
        main = self.read("src/main.charmi")
        self.assertIn("Point { x, why: 2 }", main)
        self.assertIn("util.double(p.x) +% helper() +% square(p.why)", main)
        self.assertIn("pub fn square(n: i32) i32", self.read("src/shapes.charmi"))
        self.assertIn("{ util.double(n) }", self.read("README.md"))

    def test_a_reference_the_index_misses_is_caught_by_the_check(self):
        # The index does not link `count` in the template of macro `sized` (tokens until it expands), and
        # `use_bag` (spelling `count`, a local) plans no edit: its analysis is verified all the same, and the
        # rename is refused.
        self.write("src/bag.charmi", """\
            pub fn Bag(comptime T: type) type {
                struct {
                    pub fn count() i32 { 1 }
                }
            }

            pub fn sized() Tokens { quote { Bag(i32).count() } }
            """)
        self.write("src/use_bag.charmi", "import bag\n\npub fn n() i32 {\n    let count = bag.sized()\n    count\n}\n")
        before = self.snapshot()
        r = self.run_charmi("rename", "src/bag.charmi:3:16", "len")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("the rename adds an error: ", r.stderr)
        self.assertIn("use_bag.charmi", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def write(self, rel: str, text: str) -> None:
        os.makedirs(os.path.dirname(os.path.join(self.tmp, rel)), exist_ok=True)
        with open(os.path.join(self.tmp, rel), "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(text))

    def write_forwarded_deque(self) -> None:
        # `seq.Deque(T)` is reached through a wrapper fn and a `pub const` re-export.
        self.write("src/seq.charmi", """\
            pub fn Deque(comptime T: type) type {
                return struct {
                    n: usize,

                    pub fn with_capacity(n: usize) Self { Self { n } }

                    pub fn len(self: &Self) usize { self.n }
                }
            }

            pub const Ring = struct {
                n: usize,

                pub fn with_capacity(n: usize) Ring { Ring { n } }

                pub fn len(self: &Ring) usize { self.n }
            }
            """)
        self.write("src/coll.charmi", """\
            import seq

            pub fn Deque(comptime T: type) type { seq.Deque(T) }

            pub const Ring = seq.Ring
            """)
        self.write("src/user.charmi", """\
            import coll
            import coll.Deque
            import coll.Ring

            pub fn run() usize {
                let a = Deque(u8).init_capacity(4)
                let b = Ring.init_capacity(2)
                a.len() +% b.len() +% coll.Deque(u8).init_capacity(1).len()
            }
            """)

    def test_a_method_of_a_forwarded_type_is_renamed_through_the_forwarders(self):
        self.write_forwarded_deque()
        r = self.apply("rename seq.Deque.with_capacity init_capacity", "rename seq.Ring.with_capacity init_capacity")
        self.assertEqual(r.returncode, 0, r.stderr)
        user = self.read("src/user.charmi")
        self.assertIn("Deque(u8).init_capacity(4)", user)
        self.assertIn("Ring.init_capacity(2)", user)
        self.assertIn("coll.Deque(u8).init_capacity(1)", user)
        self.assertNotIn("with_capacity", user)

    def test_a_forwarder_is_renamed_with_its_uses(self):
        self.write_forwarded_deque()
        r = self.apply("rename coll.Deque Dequeue", "rename coll.Ring Loop")
        self.assertEqual(r.returncode, 0, r.stderr)
        user = self.read("src/user.charmi")
        self.assertIn("import coll.Dequeue", user)
        self.assertIn("Dequeue(u8).init_capacity(4)", user)
        self.assertIn("Loop.init_capacity(2)", user)
        self.assertIn("coll.Dequeue(u8)", user)

    def test_members_of_a_constructed_type_are_renamed_by_name(self):
        # `Bag.make` names a member of the type `Bag(T)` makes; its references go through instances.
        self.write("src/bag.charmi", """\
            import std.mem.Allocator
            import std.collections.List

            pub fn Bag(comptime T: type) type {
                return struct {
                    items: List(T),

                    pub fn make(alloc: Allocator) Self { Self { items: List(T).init(alloc) } }

                    pub fn make_like(self: &Self) Self { Self.make(self.items.alloc) }

                    pub fn size(self: &Self) usize { self.items.len() }

                    pub fn deinit(self: Self) void {
                        let Self { items } = self
                        items.deinit()
                    }
                }
            }
            """)
        self.write("src/bagged.charmi", """\
            import std.mem.Allocator
            import bag
            import bag.Bag

            fn fill(b: &Bag(u8)) usize { b.size() +% bag.Bag(u16).make(b.items.alloc).size() }

            pub fn run(alloc: Allocator) usize {
                let b = Bag(u8).make(alloc)
                let c = b.make_like()
                let n = fill(&b) +% c.size()
                b.deinit()
                c.deinit()
                n
            }
            """)
        r = self.apply("rename bag.Bag.make init", "rename bag.Bag.size count")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("{ Self.init(self.items.alloc) }", self.read("src/bag.charmi"))
        bagged = self.read("src/bagged.charmi")
        self.assertIn("{ b.count() +% bag.Bag(u16).init(b.items.alloc).count() }", bagged)
        self.assertIn("let b = Bag(u8).init(alloc)", bagged)
        self.assertIn("fill(&b) +% c.count()", bagged)

    def test_a_type_renamed_past_its_self_and_a_qualified_importer(self):
        # `Self` stays; a file that names `util.Point` only through its module may have its own `Spot`.
        self.write("src/util.charmi", textwrap.dedent(FILES["src/util.charmi"]).replace(
            "    pub y: i32,\n", "    pub y: i32,\n\n    pub fn origin() Self { Self { x: 0, y: 0 } }\n"))
        self.write("src/alias.charmi", "import util\n\npub const Spot = util.Point\n")
        r = self.run_charmi("rename", "util.Point", "Spot")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("pub fn origin() Self { Self { x: 0, y: 0 } }", self.read("src/util.charmi"))
        self.assertIn("pub const Spot = util.Spot", self.read("src/alias.charmi"))

    def test_a_map_with_a_bad_line_changes_nothing(self):
        before = self.snapshot()
        r = self.apply("rename util.helper double", "rename util.nothing x")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("apply.tsv:2: ", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_the_trees_own_std_is_renamed(self):
        # A tree with its own standard library: the def is the tree's std file, not charmi's, with no
        # CHARMI_STDLIB set.
        shutil.copytree(os.path.join(compiler.ROOT, "std"), os.path.join(self.tmp, "std"))
        # What makes the tree a Charmi source tree (driver.is_charmi_tree): compiler/src/main.charmi beside std/.
        os.makedirs(os.path.join(self.tmp, "compiler/src"))
        open(os.path.join(self.tmp, "compiler/src/main.charmi"), "w").close()
        with open(os.path.join(self.tmp, "src/letters.charmi"), "w", encoding="utf-8") as f:
            f.write("import std.ascii\n\npub fn first(b: u8) bool { ascii.is_alpha(b) }\n")
        env = {k: v for k, v in os.environ.items() if k != "CHARMI_STDLIB"}
        r = subprocess.run([compiler.charmi_binary(), "code", "rename", "--dry-run", "std.ascii.is_alpha", "is_letter",
                            "src", "std/ascii.charmi"], cwd=self.tmp, env=env, capture_output=True, text=True,
                           timeout=600)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("+++ std/ascii.charmi", r.stdout)  # under the tree, not charmi's own std
        self.assertIn("+pub fn first(b: u8) bool { ascii.is_letter(b) }", r.stdout)

    def test_move_into_a_directory_rewrites_imports(self):
        r = self.run_charmi("move", "src/shapes.charmi", "src/geo/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "src/shapes.charmi")))
        self.assertIn("pub fn area", self.read("src/geo/shapes.charmi"))
        self.assertIn("import geo.shapes.*\n", self.read("src/main.charmi"))

    def test_move_with_a_new_stem_renames_the_uses(self):
        r = self.run_charmi("move", "src/util.charmi", "src/tools.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        main = self.read("src/main.charmi")
        self.assertIn("import tools\nimport tools.Point\n", main)
        self.assertIn("tools.helper(p.x)", main)
        self.assertIn("import tools\n\npub fn twice(n: i32) i32 { tools.helper(n) }", self.read("README.md"))

    def test_move_refusals(self):
        before = self.snapshot()
        r = self.run_charmi("move", "src/util.charmi", "src/shapes.charmi")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already exists", r.stderr)
        r = self.run_charmi("move", "src/util.charmi", "src/my-util.charmi")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not a module path", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_a_move_that_breaks_an_importer_is_undone(self):
        with open(os.path.join(self.tmp, "src/main.charmi"), "a", encoding="utf-8") as f:
            f.write("\nfn tools() i32 { 3 }\n")
        before = self.snapshot()
        r = self.run_charmi("move", "src/util.charmi", "src/tools.charmi")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("every file is restored", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_move_a_declaration_to_another_module(self):
        r = self.run_charmi("move", "util.Point", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Point", self.read("src/util.charmi"))
        self.assertIn("\npub const Point = struct {\n    pub x: i32,", self.read("src/shapes.charmi"))
        self.assertEqual(self.read("src/main.charmi").count("import shapes.Point\n"), 1)

    def test_move_a_declaration_brings_what_it_uses(self):
        with open(os.path.join(self.tmp, "src/util.charmi"), "a", encoding="utf-8") as f:
            f.write("\nfn base() i32 { 1 }\n\n/// Base plus one.\nfn next() i32 { base() +% 1 }\n\npub fn use_next() i32 { next() }\n")
        r = self.run_charmi("move", "src/util.charmi:next", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("made `next` pub", r.stderr)
        self.assertIn("made `base` pub", r.stderr)
        util = self.read("src/util.charmi")
        self.assertIn("import shapes.next\n", util)
        # Within one package a widened item is `pub(package)`.
        self.assertIn("pub(package) fn base() i32 { 1 }", util)
        self.assertNotIn("Base plus one", util)
        shapes = self.read("src/shapes.charmi")
        self.assertTrue(shapes.startswith("import util.base\n"), shapes)
        self.assertIn("/// Base plus one.\npub(package) fn next() i32 { base() +% 1 }\n", shapes)

    def test_move_a_declaration_reuses_an_identical_helper_and_refuses_another(self):
        helper = "fn one() i32 { 1 }\n"
        with open(os.path.join(self.tmp, "src/util.charmi"), "a", encoding="utf-8") as f:
            f.write("\n" + helper + "\npub fn two() i32 { one() +% one() }\n")
        with open(os.path.join(self.tmp, "src/shapes.charmi"), "a", encoding="utf-8") as f:
            f.write("\nfn one() i32 { 2 }\n")
        before = self.snapshot()
        r = self.run_charmi("move", "src/util.charmi:two", "src/shapes.charmi")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("the destination declares another `one`", r.stderr)
        self.assertEqual(self.snapshot(), before)
        with open(os.path.join(self.tmp, "src/shapes.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn area(n: i32) i32 { n *% n }\n\n" + helper)
        r = self.run_charmi("move", "src/util.charmi:two", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("import", self.read("src/shapes.charmi"))

    def test_a_declaration_move_analyzes_its_package_once(self):
        # Counted work, not time: the package is analyzed once to plan (and once more to verify a real move).  A
        # file outside the package that mentions `Point` but not `util` is not analyzed.
        os.makedirs(os.path.join(self.tmp, "other"))
        self.write("other/far.charmi", "pub const Point = 1\n")
        r = self.run_charmi("move", "--dry-run", "util.Point", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("would move `util.Point` to `shapes`: ", r.stderr)
        self.assertIn("(1 analyses)", r.stderr)
        self.assertIn("+import shapes.Point", r.stdout)
        r = self.run_charmi("move", "src/util.charmi:Point", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("(2 analyses); errors ", r.stderr)
        self.assertEqual(self.read("other/far.charmi"), "pub const Point = 1\n")

    def test_a_batch_of_moves_is_one_analysis(self):
        # `next` uses `base`, and both move: the moved `next` needs no import of `base`, and `use_next`, left
        # behind, imports `next` from its new module.
        with open(os.path.join(self.tmp, "src/util.charmi"), "a", encoding="utf-8") as f:
            f.write("\nfn base() i32 { 1 }\n\n/// Base plus one.\nfn next() i32 { base() +% 1 }\n\n"
                    "pub fn use_next() i32 { next() }\n\nfn k() i32 { 2 }\n\npub fn two() i32 { k() }\n\n"
                    "pub fn three() i32 { k() +% 1 }\n")
        # `two` and `three` both use the private `k`: it is made `pub` once.
        self.write("moves.tsv", "# DECL\tDEST\nsrc/util.charmi:base\tsrc/shapes.charmi\n"
                   "src/util.charmi:next\tsrc/shapes.charmi\nutil.Point  src/shapes.charmi\n"
                   "util.two\tsrc/shapes.charmi\nutil.three\tsrc/shapes.charmi\n")
        r = self.run_charmi("move", "--batch", "moves.tsv")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("move 5 declarations: ", r.stderr)
        self.assertEqual(r.stderr.count("made `k` pub"), 1)
        self.assertIn("(2 analyses); errors ", r.stderr)
        util = self.read("src/util.charmi")
        self.assertIn("import shapes.next\n", util)
        self.assertNotIn("base", util)
        self.assertNotIn("Point", util)
        shapes = self.read("src/shapes.charmi")
        self.assertTrue(shapes.startswith("import util.k\n") and shapes.count("import") == 1, shapes)
        self.assertIn("pub(package) fn k() i32 { 2 }", util)
        self.assertIn("\npub(package) fn base() i32 { 1 }\n\n/// Base plus one.\npub(package) fn next() i32 { base() +% 1 }\n",
                      shapes)
        self.assertIn("\npub const Point = struct {", shapes)
        self.assertEqual(self.read("src/main.charmi").count("import shapes.Point\n"), 1)

    def test_a_move_to_a_new_module(self):
        # A module no file imports yet is analyzed alone, once: package and new module, then both verified.
        self.write("src/fresh.charmi", "// Points.\n")
        r = self.run_charmi("move", "util.Point", "src/fresh.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("(4 analyses)", r.stderr)
        self.assertEqual(self.read("src/fresh.charmi"),
                         "// Points.\n\npub const Point = struct {\n    pub x: i32,\n    pub y: i32,\n}\n")
        self.assertIn("import fresh.Point\n", self.read("src/main.charmi"))

    def test_a_batch_between_new_modules_analyzes_each_root_once(self):
        # Each new module is analyzed alone.  Planning kept only the last two analyses, so a batch that went back
        # and forth between three roots analyzed them again on every turn (126 analyses and an 8 GB peak on a game server's
        # 59-move batch); every root is analyzed once now.
        with open(os.path.join(self.tmp, "src/util.charmi"), "a", encoding="utf-8") as f:
            f.write("".join(f"\npub fn f{i}() i32 {{ {i} }}\n" for i in range(6)))
        rows = []
        for i in range(6):
            self.write(f"src/n{i % 3}.charmi", "// N.\n")
            rows.append(f"src/util.charmi:f{i}\tsrc/n{i % 3}.charmi\n")
        self.write("moves.tsv", "".join(rows))
        r = self.run_charmi("move", "--dry-run", "--batch", "moves.tsv")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count("charmi: analyzing "), 4, r.stderr)

    def write_sections(self):
        # Two sections of enough code each, and a test block that stays and imports what moved.
        body = "\n".join(f"    let v{i} = n +% {i}" for i in range(45))
        self.write("src/big.charmi",
                   "// Big.\n\nimport util\n\n// -- the reading part --------\n\n"
                   f"/// Reads.\npub fn read_it(n: i32) i32 {{\n{body}\n    util.helper(v44)\n}}\n\n"
                   "// -- Writing (wire form) --\n\n"
                   f"fn write_it(n: i32) i32 {{\n{body}\n    read_it(v44)\n}}\n\n"
                   "pub fn tiny() i32 { write_it(1) }\n")

    def test_split_proposes_a_batch_by_section(self):
        self.write_sections()
        before = self.snapshot()
        r = self.run_charmi("move", "--split", "src/big.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("src/big.charmi:read_it\tsrc/reading_part.charmi\n", r.stdout)
        self.assertIn("src/big.charmi:write_it\tsrc/writing.charmi\n", r.stdout)
        self.assertIn("src/big.charmi:tiny\tsrc/writing.charmi\n", r.stdout)
        self.assertIn("# Edit", r.stdout)
        self.assertEqual(self.snapshot(), before)  # a proposal writes nothing

    def test_split_apply_moves_each_section(self):
        self.write_sections()
        r = self.run_charmi("move", "--split", "src/big.charmi", "--apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("move 3 declarations: ", r.stderr)
        self.assertIn("errors ", r.stderr)
        self.assertIn("pub fn read_it(n: i32) i32", self.read("src/reading_part.charmi"))
        writing = self.read("src/writing.charmi")
        self.assertIn("import reading_part.read_it\n", writing)
        self.assertIn("pub fn tiny() i32 { write_it(1) }", writing)
        self.assertNotIn("fn ", self.read("src/big.charmi"))

    def test_split_of_a_file_without_groups_is_refused(self):
        r = self.run_charmi("move", "--split", "src/shapes.charmi")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("has no group to split off", r.stderr)

    def test_a_refactor_analysis_serves_generators_from_the_cache(self):
        # Without the `gen` cache every analysis ran every `[[build.generate]]` generator again (minutes on a game server).
        with open(os.path.join(self.tmp, "charmi.toml"), "a", encoding="utf-8") as f:
            f.write('\n[[build.generate]]\nname = "tables"\nmodule = "tools.tables"\ninputs = ["data/*.csv"]\n')
        self.write("data/nums.csv", "a,1\n")
        self.write("src/tools/tables.charmi",
                   "import std.build.gen\npub fn generate(comptime input: gen.GenInput) void {\n"
                   "    let _ = input.read(\"data/nums.csv\")\n"
                   "    gen.write(\"tables.charmi\", \"pub const ANSWER: i32 = 42\\n\")\n}\n")
        cache = os.path.join(self.tmp, "xdg-cache")
        env = dict(os.environ, XDG_CACHE_HOME=cache)
        env.pop("CHARMI_NO_CACHE", None)
        env.pop("CHARMI_CACHE_ONLY", None)
        r = subprocess.run([compiler.charmi_binary(), "code", "move", "--dry-run", "util.Point", "src/shapes.charmi"],
                           cwd=self.tmp, capture_output=True, text=True, timeout=600, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        stored = [d for d, _, names in os.walk(cache) if names and os.sep + "gen" in d]
        self.assertTrue(stored, f"no `gen` cache entry under {cache}")

    def test_a_batch_with_a_bad_line_changes_nothing(self):
        self.write("moves.tsv", "util.Point\tsrc/shapes.charmi\nutil.nothing\tsrc/shapes.charmi\nutil.Point\n")
        before = self.snapshot()
        r = self.run_charmi("move", "--batch", "moves.tsv")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("moves.tsv:2: ", r.stderr)
        self.assertIn("moves.tsv:3: expected DECL and DEST.charmi", r.stderr)
        self.assertIn("nothing was changed", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_a_qualified_use_stays_qualified(self):
        # `main` calls `util.helper` and declares its own `helper`: a bare import of the moved one would clash, so
        # the use is qualified by the destination module.
        r = self.run_charmi("move", "util.helper", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        main = self.read("src/main.charmi")
        self.assertIn("shapes.helper(p.x) +% helper()", main)
        self.assertIn("import shapes\n", main)
        self.assertNotIn("import shapes.helper", main)

    def test_a_wrapper_and_its_callee_moved_apart_stay_qualified(self):
        # `wrap.helper` calls `util.helper`; moved to other modules, the call stays qualified (a bare `helper` in a
        # fn named `helper` would call itself).
        self.write("src/wrap.charmi", "import util\n\npub fn helper(n: i32) i32 { util.helper(n) }\n")
        self.write("moves.tsv", "util.helper\tsrc/shapes.charmi\nsrc/wrap.charmi:helper\tsrc/fresh.charmi\n")
        r = self.run_charmi("move", "--batch", "moves.tsv")
        self.assertEqual(r.returncode, 0, r.stderr)
        fresh = self.read("src/fresh.charmi")
        self.assertIn("pub fn helper(n: i32) i32 { shapes.helper(n) }", fresh)
        self.assertIn("import shapes\n", fresh)

    def test_constants_in_match_patterns_are_imported(self):
        with open(os.path.join(self.tmp, "src/util.charmi"), "a", encoding="utf-8") as f:
            f.write("\nconst AK_A: u32 = 1\n\npub fn kind(x: u32) u32 {\n    match x {\n        AK_A => 1,\n"
                    "        _ => 2,\n    }\n}\n")
        r = self.run_charmi("move", "util.kind", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("import util.AK_A\n", self.read("src/shapes.charmi"))
        self.assertIn("pub(package) const AK_A: u32 = 1", self.read("src/util.charmi"))

    def append_util(self, text: str) -> None:
        with open(os.path.join(self.tmp, "src/util.charmi"), "a", encoding="utf-8") as f:
            f.write(text)

    def test_a_constant_used_only_as_a_for_range_bound_is_imported(self):
        self.append_util("\nconst LIMIT: u32 = 3\n\npub fn total() u32 {\n    var t: u32 = 0\n"
                         "    for i in 0..LIMIT {\n        t +%= i\n    }\n    t\n}\n")
        r = self.run_charmi("move", "util.total", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("import util.LIMIT\n", self.read("src/shapes.charmi"))
        self.assertIn("pub(package) const LIMIT: u32 = 3", self.read("src/util.charmi"))

    def test_an_embed_file_path_is_rewritten_for_the_destination(self):
        self.write("src/data.txt", "hello")
        os.makedirs(os.path.join(self.tmp, "src/sub"))
        self.append_util('\npub fn text() []u8 { @embed_file("data.txt") }\n')
        r = self.run_charmi("move", "util.text", "src/sub/dest.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('@embed_file("../data.txt")', self.read("src/sub/dest.charmi"))

    def test_a_destination_name_a_use_site_shadows_is_refused_with_a_suggestion(self):
        # `main` declares `helper` (so the moved one is used qualified) and a local `fresh`: `fresh.helper(..)`
        # would be that local.
        self.write("src/main.charmi", "import util\n\nfn helper() i32 { 7 }\n\npub fn main() i32 {\n"
                                      "    let fresh = 1\n    util.helper(fresh) +% helper()\n}\n")
        before = self.snapshot()
        r = self.run_charmi("move", "util.helper", "src/fresh.charmi")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("`fresh`", r.stderr)
        self.assertIn("choose another module name", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_moved_text_spelling_a_full_module_path_gets_its_import(self):
        # Verified (no --no-verify): `core.f` is written as `lib.core.f` in text that moves to a file without
        # `import lib.core`.
        self.write("src/lib/core.charmi", "pub fn f(n: i32) i32 { n }\n")
        self.write("src/lib/a.charmi", "import lib.core\n\npub fn g(n: i32) i32 { lib.core.f(n) }\n")
        self.write("src/lib/b.charmi", "// b\n")
        r = self.run_charmi("move", "lib.a.g", "src/lib/b.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("import lib.core\n", self.read("src/lib/b.charmi"))

    def test_a_move_to_a_missing_module_creates_it(self):
        before = self.snapshot()
        r = self.run_charmi("move", "--dry-run", "util.Point", "src/fresh.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.snapshot(), before)
        r = self.run_charmi("move", "util.Point", "src/fresh.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read("src/fresh.charmi"), "pub const Point = struct {\n    pub x: i32,\n    pub y: i32,\n}\n")
        self.assertIn("import fresh.Point\n", self.read("src/main.charmi"))
        # A refused move leaves no new file behind.
        before = self.snapshot()
        r = self.run_charmi("move", "util.nothing", "src/other.charmi")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_a_move_keeps_visibility_comments_and_attributes(self):
        # `pub(package)` is not made `pub pub(package)`; `pub` goes after the attributes and the comment between
        # them and the fn; the plain `//` lines right above a declaration go with it.
        with open(os.path.join(self.tmp, "src/util.charmi"), "a", encoding="utf-8") as f:
            f.write("\n// A plain comment about it.\n// Second line.\npub(package) fn pkg_fn() i32 { 4 }\n\n"
                    "@doc(\"Root.\")\n// The root.\nfn root(x: f64) f64 { x }\n\n"
                    "pub fn use_root() f64 { root(4.0) }\n")
        self.write("moves.tsv", "util.pkg_fn\tsrc/shapes.charmi\nsrc/util.charmi:root\tsrc/shapes.charmi\n")
        r = self.run_charmi("move", "--batch", "moves.tsv")
        self.assertEqual(r.returncode, 0, r.stderr)
        util = self.read("src/util.charmi")
        self.assertNotIn("plain comment", util)
        self.assertNotIn("The root", util)
        shapes = self.read("src/shapes.charmi")
        self.assertNotIn("pub pub", shapes)
        self.assertIn("\n// A plain comment about it.\n// Second line.\npub(package) fn pkg_fn() i32 { 4 }\n", shapes)
        self.assertIn("\n@doc(\"Root.\")\n// The root.\npub(package) fn root(x: f64) f64 { x }\n",
                      shapes)

    def test_a_files_leading_comment_stays(self):
        self.write("src/shapes.charmi", "// shapes: areas.\npub fn area(n: i32) i32 { n *% n }\n")
        r = self.run_charmi("move", "shapes.area", "src/util.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read("src/shapes.charmi"), "// shapes: areas.\n")

    def test_items_of_an_extern_block_move_into_one(self):
        with open(os.path.join(self.tmp, "src/util.charmi"), "a", encoding="utf-8") as f:
            f.write('\nextern "c" {\n    fn getpid() i32\n    fn getppid() i32\n}\n\n'
                    "pub fn pids() i32 { unsafe { getpid() +% getppid() } }\n")
        r = self.run_charmi("move", "src/util.charmi:getpid", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        util = self.read("src/util.charmi")
        self.assertIn('extern "c" {\n    fn getppid() i32\n}\n', util)
        self.assertIn("import shapes.getpid\n", util)
        self.assertTrue(self.read("src/shapes.charmi").endswith('\nextern "c" {\n    pub(package) fn getpid() i32\n}\n'))
        # The last fn of a block takes the block along.
        r = self.run_charmi("move", "src/util.charmi:getppid", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("extern", self.read("src/util.charmi"))
        self.assertEqual(self.read("src/shapes.charmi").count('extern "c" {'), 2)

    def test_a_shared_generic_helper_is_widened_to_pub_package(self):
        with open(os.path.join(self.tmp, "src/util.charmi"), "a", encoding="utf-8") as f:
            f.write("\nfn ident(comptime T: type, x: T) T { x }\n\npub fn four() i32 { ident(i32, 4) }\n")
        r = self.run_charmi("move", "util.four", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("made `ident` pub(package)", r.stderr)
        self.assertIn("linear pre-check", r.stderr)
        self.assertIn("pub(package) fn ident(comptime T: type, x: T) T { x }", self.read("src/util.charmi"))

    def test_keep_forwarders_leaves_the_users_alone(self):
        with open(os.path.join(self.tmp, "src/util.charmi"), "a", encoding="utf-8") as f:
            f.write("\n/// Same.\npub fn same(comptime T: type, x: T) T { x }\n")
        self.write("src/user.charmi", "import util.same\n\npub fn s() i32 { same(i32, 1) }\n")
        main_before = self.read("src/main.charmi")
        self.write("moves.tsv", "util.helper\tsrc/shapes.charmi\nutil.same\tsrc/shapes.charmi\n")
        r = self.run_charmi("move", "--keep-forwarders", "--batch", "moves.tsv")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read("src/main.charmi"), main_before)
        self.assertEqual(self.read("src/user.charmi"), "import util.same\n\npub fn s() i32 { same(i32, 1) }\n")
        util = self.read("src/util.charmi")
        self.assertTrue(util.startswith("import shapes\n"), util)
        self.assertIn("/// Doubles a number.\npub const helper = shapes.helper\n", util)
        self.assertIn("/// Same.\npub fn same(comptime T: type, x: T) T { shapes.same(T, x) }\n", util)
        shapes = self.read("src/shapes.charmi")
        self.assertIn("pub fn helper(n: i32) i32 { n *% 2 }", shapes)
        self.assertIn("pub fn same(comptime T: type, x: T) T { x }", shapes)

    def test_a_clash_suggests_the_rename(self):
        with open(os.path.join(self.tmp, "src/shapes.charmi"), "a", encoding="utf-8") as f:
            f.write("\npub const Point = 1\n")
        r = self.run_charmi("move", "util.Point", "src/shapes.charmi")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("the destination already declares `Point`: rename one first (`charmi code rename util.Point NEW_NAME`)",
                      r.stderr)

    def test_editor_rename_edits_the_package(self):
        c = LspClient()
        c.initialize()
        try:
            uri = uri_of(os.path.join(self.tmp, "src/util.charmi"))
            text = self.read("src/util.charmi")
            c.open(uri, text)
            res = c.request("textDocument/rename", {
                "textDocument": {"uri": uri}, "position": offset_to_pos(text, text.index("helper")),
                "newName": "double"})
            changes = res["changes"]
            main_uri = uri_of(os.path.join(self.tmp, "src/main.charmi"))
            self.assertIn(main_uri, changes)
            self.assertEqual([e["newText"] for e in changes[main_uri]], ["double"])
            self.assertEqual([e["newText"] for e in changes[uri]], ["double"])
        finally:
            self.assertEqual(c.shutdown_and_exit(), 0)

    def test_variants_named_with_a_leading_dot(self):
        # `.Timeout` names a variant of the enum sema infers, `Failed.Timeout` the variant of the inferred error
        # set that came from `Wait`: the rename edits them, references list them.
        text = textwrap.dedent("""\
            pub const Wait = enum { Ready, Timeout }

            fn code(w: Wait) u32 {
                match w {
                    .Ready => 0,
                    .Timeout => 2,
                }
            }

            pub fn late(r: Wait!u32) u32 {
                match r {
                    Ok(_) => code(.Timeout),
                    Err(e) => code(e),
                }
            }

            fn wait_once(n: u32) !u32 {
                if n == 0 { return Err(Wait.Timeout) }
                Ok(n)
            }

            pub fn timed_out(n: u32) bool {
                match wait_once(n) {
                    Ok(_) => false,
                    Err(e) => {
                        const Failed = wait_once.Error
                        match e {
                            Failed.Ready => false,
                            Failed.Timeout => true,
                        }
                    },
                }
            }
            """)
        self.write("src/wait.charmi", text)
        c = LspClient()
        c.initialize()
        try:
            uri = uri_of(os.path.join(self.tmp, "src/wait.charmi"))
            c.open(uri, text)
            refs = c.request("textDocument/references", {
                "textDocument": {"uri": uri}, "position": offset_to_pos(text, text.index("Timeout")),
                "context": {"includeDeclaration": True}})
            self.assertEqual(len(refs), 5, refs)
        finally:
            self.assertEqual(c.shutdown_and_exit(), 0)
        r = self.run_charmi("rename", "src/wait.charmi:Wait.Timeout", "TimedOut")
        self.assertEqual(r.returncode, 0, r.stderr)
        renamed = self.read("src/wait.charmi")
        self.assertIn(".TimedOut => 2,", renamed)
        self.assertIn("code(.TimedOut)", renamed)
        self.assertIn("Failed.TimedOut => true,", renamed)


if __name__ == "__main__":
    unittest.main()
