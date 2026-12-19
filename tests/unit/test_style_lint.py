"""The style lint of std and charmc/src (tools/style_lint.py, tools/lint-plugin/rules.charmi): one offending and one
clean snippet per rule, the baseline that only shrinks, the allowlist and the automatic fixes.

    uv run python -m unittest tests.unit.test_style_lint
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import style_lint as sl  # noqa: E402


def rules_of(path: str, text: str) -> list[tuple[str, str]]:
    return sorted((f.rule, f.item) for f in sl.check_source(path, text) if sl.in_scope(f))


STD = "std/demo.charmi"
CHARMC = "charmc/src/demo.charmi"

# rule -> (offending source, the item it names, clean source); each is formatted Charmi, checked as a std file.
CHECKED_HERE = {
    "c1-new-prefix": (
        "pub const P = struct {\n    pub fn new_like(o: &Self) Self { *o }\n}\n", "P.new_like",
        "pub const P = struct {\n    pub fn init_like(o: &Self) Self { *o }\n}\n"),
    "c2-with-init": (
        "pub const P = struct {\n    n: usize,\n\n    pub fn with_capacity(n: usize) P { P { n: n } }\n}\n",
        "P.with_capacity",
        "pub const P = struct {\n    n: usize,\n\n    pub fn with_level(self: Self, n: usize) P { P { n: n } }\n}\n"),
    "p1-allocator-order": (
        "pub fn parse(argv: [][]u8, alloc: mem.Allocator) void {}\n", "parse",
        "pub fn parse(comptime T: type, fs: &Fs, alloc: mem.Allocator, argv: [][]u8) void {}\n"),
    "a1-len-is-empty": (
        "pub const B = struct {\n    n: usize,\n\n    pub fn len(self: &Self) usize { self.n }\n}\n", "B",
        "pub const B = struct {\n    n: usize,\n\n    pub fn len(self: &Self) usize { self.n }\n"
        "    pub fn is_empty(self: &Self) bool { self.n == 0 }\n}\n"),
    "e1-invalid-word": (
        "pub const ParseError = enum {\n    BadTag,\n    InvalidLength,\n}\n", "ParseError.BadTag",
        "pub const ParseError = enum {\n    InvalidTag,\n    NotFound,\n}\n"),
    "e2-end-of-input": ("pub const E = enum { Truncated, Io }\n", "E.Truncated", "pub const E = enum { EndOfInput, Io }\n"),
    "e3-too-word": ("pub const E = enum { NestingTooDeep }\n", "E.NestingTooDeep", "pub const E = enum { TooDeep }\n"),
    "e6-out-of-memory": ("pub const E = enum { Alloc }\n", "E.Alloc", "pub const E = enum { OutOfMemory }\n"),
    "e7-io-words": ("pub const E = enum { Timeout }\n", "E.Timeout", "pub const E = enum { TimedOut }\n"),
    "e8-bare-error": ("pub const Error = enum { Io }\n", "Error", "pub const WireError = enum { Io }\n"),
    "n1-throwaway-name": ("fn f() void {\n    let s3 = 1\n}\n", "f:s3", "fn f() void {\n    let size = 1\n}\n"),
    "n2-magic-index": ("fn f(xs: []u8) u8 {\n    xs[3]\n}\n", "f:xs[3]",
                       "const SLOT: usize = 3\n\nfn f(xs: []u8) u8 {\n    xs[SLOT] + xs[0]\n}\n"),
    "h1-copy-paste": (
        "fn a(xs: []u8) usize {\n    var n: usize = 0\n    for x in xs {\n        n = n + 1\n    }\n    n\n}\n\n"
        "fn b(ys: []u8) usize {\n    var k: usize = 0\n    for y in ys {\n        k = k + 1\n    }\n    k\n}\n", "a=b",
        "fn a(xs: []u8) usize {\n    var n: usize = 0\n    for x in xs {\n        n = n + 1\n    }\n    n\n}\n\n"
        "fn b(ys: []u8) usize {\n    var k: usize = 0\n    for y in ys {\n        k = k + 2\n    }\n    k\n}\n"),
}


class CheckedHereTests(unittest.TestCase):
    def test_each_rule_has_an_offending_and_a_clean_snippet(self) -> None:
        for rule, (bad, item, good) in CHECKED_HERE.items():
            with self.subTest(rule=rule):
                self.assertIn((rule, item), rules_of(STD, bad))
                self.assertNotIn(rule, [r for r, _ in rules_of(STD, good)])

    def test_every_rule_checked_here_has_a_snippet(self) -> None:
        here = {r.name for r in sl.RULES.values() if r.message} - {"m3-testdata"}  # m3 looks at directories
        self.assertEqual(here, set(CHECKED_HERE))

    def test_a_type_header_over_several_lines_owns_its_methods(self) -> None:
        src = ("pub const S = @satisfies(\n    io.Reader,\n) linear struct {\n    n: usize,\n\n"
               "    pub fn len(self: &Self) usize { self.n }\n}\n")
        self.assertIn(("a1-len-is-empty", "S"), rules_of(STD, src))

    def test_a_generic_type_owns_its_methods(self) -> None:
        src = ("pub fn Box(comptime T: type) type {\n    return struct {\n        n: usize,\n\n"
               "        pub fn len(self: &Self) usize { self.n }\n    }\n}\n")
        self.assertIn(("a1-len-is-empty", "Box"), rules_of(STD, src))

    def test_a_generic_type_without_return_owns_its_methods(self) -> None:
        # needless-return's form: the body ends in the bare type expression
        src = ("pub fn Box(comptime T: type) type {\n    @send(true) linear struct {\n        n: usize,\n\n"
               "        pub fn len(self: &Self) usize { self.n }\n    }\n}\n")
        self.assertIn(("a1-len-is-empty", "Box"), rules_of(STD, src))

    def test_test_code_may_use_sample_names_and_literal_indices(self) -> None:
        src = 'test "t" {\n    let a1 = [1, 2, 3]\n    a1[2]\n}\n'
        self.assertEqual(rules_of(STD, src), [])

    def test_std_only_rules_skip_charmc_and_charmc_checks_only_error_enums(self) -> None:
        self.assertEqual(rules_of(CHARMC, "pub const Kind = enum { BadThing }\n"), [])
        self.assertEqual(rules_of(CHARMC, "pub const SemaError = enum { BadThing }\n"),
                         [("e1-invalid-word", "SemaError.BadThing")])
        f = sl.Finding("a2-count-operand", CHARMC, 1, "count")
        self.assertFalse(sl.in_scope(f))

    def test_a_pub_package_declaration_is_read_and_is_not_public_api(self) -> None:
        # `charmi code move` writes `pub(package) ` when it widens: the declaration reader must see the item (a
        # type's methods stay owned by it) and not count it as public API.
        src = "pub(package) const P = struct {\n    pub fn new_like(o: &Self) Self { *o }\n}\n"
        self.assertEqual(rules_of(STD, src), [])
        self.assertEqual(rules_of(STD, src.replace("pub(package) ", "pub ")), [("c1-new-prefix", "P.new_like")])
        twin = '@intrinsic("{}")\npub(package) unsafe fn {}(comptime T: type, p: *mut T, v: T,\n    comptime order: u8) T\n'
        self.assertEqual(rules_of(STD, twin.format("a", "swap_a") + twin.format("b", "swap_b")), [])
        fn = sl.Source(STD, "pub(package) fn f(n: i32) i32 { n }\n")
        self.assertEqual([(f.name, f.public) for f in fn.fns], [("f", False)])

    def test_kept_not_words_are_not_findings(self) -> None:
        self.assertEqual(rules_of(STD, "pub const E = enum { NotFound, NotConnected, NotDirectory }\n"), [])


class BaselineTests(unittest.TestCase):
    F = sl.Finding

    def test_a_new_finding_fails_and_a_baselined_one_passes(self) -> None:
        found = [self.F("c1-new", "std/a.charmi", 3, "A.new"), self.F("c1-new", "std/a.charmi", 9, "B.new")]
        new, stale, _ = sl.compare(found, [sl.Row("c1-new", "std/a.charmi", "A.new")], {"c1-new"})
        self.assertEqual(([f.item for f in new], stale), (["B.new"], []))

    def test_a_fixed_row_is_stale_and_a_moved_item_keeps_its_row(self) -> None:
        rows = [sl.Row("c1-new", "std/a.charmi", "A.new"), sl.Row("c1-new", "std/a.charmi", "Gone.new")]
        new, stale, _ = sl.compare([self.F("c1-new", "std/b.charmi", 1, "A.new")], rows, {"c1-new"})
        self.assertEqual((new, stale), ([], [rows[1]]))

    def test_a_measured_row_allows_shrinking_only_to_a_lower_row(self) -> None:
        row = sl.Row("too-long-fn", "std/a.charmi", "f", 70)
        same = sl.Finding("too-long-fn", "std/a.charmi", 1, "f", "", "", 70)
        grown = same._replace(value=71)
        shrunk = same._replace(value=65)
        ran = {"too-long-fn"}
        self.assertEqual(sl.compare([same], [row], ran), ([], [], []))
        self.assertEqual([f.value for f in sl.compare([grown], [row], ran)[0]], [71])
        self.assertEqual(sl.compare([shrunk], [row], ran), ([], [], [sl.Row("too-long-fn", "std/a.charmi", "f", 65)]))

    def test_a_fixed_functions_row_is_not_taken_by_a_same_named_new_offender(self) -> None:
        row = sl.Row("too-long-fn", "std/a.charmi", "call", 100)
        other = sl.Finding("too-long-fn", "std/b.charmi", 1, "call", "", "", 61)
        ran = {"too-long-fn"}
        new, stale, _ = sl.compare([other], [row], ran, defined=lambda r: r.path == "std/a.charmi")
        self.assertEqual(([f.path for f in new], stale), (["std/b.charmi"], [row]))
        new, stale, _ = sl.compare([other], [row], ran)  # a moved function keeps its row
        self.assertEqual((new, stale), ([], []))

    def test_update_drops_a_row_that_no_longer_offends(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "std"))
            os.makedirs(os.path.join(d, "tools"))
            with open(os.path.join(d, "std", "a.charmi"), "w", encoding="utf-8") as f:
                f.write("pub fn call() void {}\n")
            with open(os.path.join(d, "tools", "style-lint-baseline.tsv"), "w", encoding="utf-8") as f:
                f.write("too-long-fn\tstd/a.charmi\tcall\t100\n")
            with mock.patch.object(sl, "collect", return_value=([], {"too-long-fn"}, "")):
                self.assertEqual(sl.run(d, update=True, quiet=True, cc=""), 0)
            self.assertFalse(os.path.exists(os.path.join(d, "tools", "style-lint-baseline.tsv")))

    def test_rows_of_rules_that_did_not_run_are_kept(self) -> None:
        new, stale, _ = sl.compare([], [sl.Row("c1-new", "std/a.charmi", "A.new")], set())
        self.assertEqual((new, stale), ([], []))

    def test_an_allowed_finding_is_not_reported(self) -> None:
        allow = [["d2-close-error", "std/sync.charmi", "*Receiver.close", "a channel end"]]
        self.assertTrue(sl.allowed(self.F("d2-close-error", "std/sync.charmi", 1, "Receiver.close"), allow))
        self.assertFalse(sl.allowed(self.F("d2-close-error", "std/net.charmi", 1, "Receiver.close"), allow))


REAL_BASELINE = os.path.join(ROOT, sl.BASELINE)


def read_real_baseline() -> bytes | None:
    try:
        with open(REAL_BASELINE, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


class TreeTests(unittest.TestCase):
    """The whole flow over a small repository: --init, a fix, --update, the baseline deleted when empty.  It runs in
    a temp copy; the checkout's own tools/style-lint-baseline.tsv is never read or written."""

    def setUp(self) -> None:
        self.assertNotEqual(os.path.realpath(tempfile.gettempdir()), os.path.realpath(ROOT))
        before = read_real_baseline()
        self.addCleanup(lambda: self.assertEqual(read_real_baseline(), before, "the test touched the real baseline"))
        self.root = tempfile.mkdtemp(prefix="style-lint-")
        self.assertFalse(os.path.realpath(self.root).startswith(os.path.realpath(ROOT) + os.sep))
        self.addCleanup(shutil.rmtree, self.root, True)
        os.makedirs(os.path.join(self.root, "std"))
        os.makedirs(os.path.join(self.root, "tools"))
        self.write("std/a.charmi", "pub const E = enum { Timeout, Alloc }\n")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)

    def write(self, rel: str, text: str) -> None:
        with open(os.path.join(self.root, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def run_lint(self, **kw) -> int:
        return sl.run(self.root, quiet=True, cc="", **kw)

    def test_the_real_baseline_is_unchanged_by_every_flow(self) -> None:
        before = read_real_baseline()
        self.run_lint(init=True)
        self.write("std/a.charmi", "pub const E = enum { TimedOut, OutOfMemory }\n")
        self.run_lint(update=True)
        self.assertEqual(read_real_baseline(), before)

    def test_a_plugin_that_cannot_run_with_a_compiler_present_fails(self) -> None:
        # E.g. a fresh worktree whose compiler cannot build the plugin: never a silent skip.
        os.makedirs(os.path.join(self.root, "tools", "lint-plugin"))
        self.write("tools/lint-plugin/rules.charmi", "pub const rules = []\n")
        cc = os.path.join(self.root, "fake-charmc")
        self.write("fake-charmc", "#!/bin/sh\necho \"error[F0202]: no LLVM-libc\" >&2\nexit 2\n")
        os.chmod(cc, 0o755)
        self.assertEqual(sl.run(self.root, quiet=True, cc=cc), 1)

    def test_the_baseline_only_shrinks_and_goes_when_empty(self) -> None:
        baseline = os.path.join(self.root, sl.BASELINE)
        self.assertEqual(self.run_lint(init=True), 0)
        self.assertEqual(self.run_lint(), 0)
        self.write("std/a.charmi", "pub const E = enum { TimedOut, Alloc, Malformed }\n")
        self.assertEqual(self.run_lint(), 1, "a new offender and a stale row both fail")
        self.write("std/a.charmi", "pub const E = enum { TimedOut, Alloc }\n")
        self.assertEqual(self.run_lint(), 1, "the fixed row is stale")
        self.assertEqual(self.run_lint(update=True), 0)
        with open(baseline, encoding="utf-8") as f:
            self.assertEqual([line for line in f if not line.startswith("#")], ["e6-out-of-memory\tstd/a.charmi\tE.Alloc\n"])
        self.write("std/a.charmi", "pub const E = enum { TimedOut, OutOfMemory }\n")
        self.assertEqual(self.run_lint(update=True), 0)
        self.assertFalse(os.path.exists(baseline), "an empty baseline is deleted: the rules are plain lints")
        self.assertEqual(self.run_lint(), 0)

    def test_the_fix_script_renames_and_adds_is_empty(self) -> None:
        self.write("std/a.charmi", "pub const E = enum { Timeout }\n\npub const B = struct {\n    n: usize,\n\n"
                                   "    pub fn len(self: &Self) usize { self.n }\n}\n")
        found, _, _ = sl.collect(self.root, "")
        script = sl.fix_script(self.root, found)
        self.assertIn("rename('std/a.charmi', 1, 'Timeout', 'TimedOut')  # e7-io-words", script)
        self.assertIn("replace_lines('std/a.charmi', 6, 6, lines('std/a.charmi')[5] + '\\n    /// True when it holds "
                      "nothing.\\n    pub fn is_empty(self: &Self) bool { self.len() == 0 }')  # a1", script)

    def test_every_rule_without_a_fix_says_why(self) -> None:
        for rule in sl.RULES:
            with self.subTest(rule=rule):
                self.assertTrue(rule in sl.DEFAULT_NAMES or rule in sl.REPORT_ONLY or rule == "a1-len-is-empty")


def compiler() -> str:
    cc = os.environ.get("CHARMC", "")
    if cc:
        return cc
    import preflight  # noqa: E402

    return preflight.find_cached_compiler(ROOT)[0]


# rule -> (offending function, clean function); the plugin's rules, each checked with `charmi fmt --rule`.
PLUGIN_CASES = {
    "c1-new": ("pub fn new() P { P {} }", "pub fn init() P { P {} }"),
    "c3-create": ("pub fn create(a: Allocator) P { P {} }", "pub fn init(a: Allocator) P { P {} }"),
    "d1-deinit-void": ("pub fn deinit(self: Self) IoError!void { Ok() }", "pub fn deinit(self: Self) void {}"),
    "d1-release-verb": ("pub fn release(self: Self) void {}", "pub fn retain(self: Self) void {}"),
    "d2-close-error": ("pub fn close(self: Self) void {}", "pub fn close(self: Self) IoError!void { Ok() }"),
    "a2-count-operand": ("pub fn count(self: &Self) usize { 0 }", "pub fn count(self: &Self, x: u8) usize { 0 }"),
    "a4-add-operand": ("pub fn add(self: &mut Self, c: Cert) void {}", "pub fn add(self: &mut Self, n: u64) void {}"),
    "a4-add-str": ("pub fn append_str(self: &mut Self, s: []u8) void {}", "pub fn push_str(self: &mut Self, s: []u8) void {}"),
    "a6-copy": ("pub fn copy(self: &Self) Self { *self }", "pub fn clone(self: &Self) Self { *self }"),
}


class PluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cc = compiler()
        if not cls.cc:
            raise unittest.SkipTest("no compiler: build one with ./x dev")

    def findings(self, src: str) -> list[str]:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            got, why = sl.run_plugin(ROOT, [path], self.cc)
        self.assertIsNotNone(got, why)
        return [f.rule for f in got]

    def test_each_rule_has_an_offending_and_a_clean_example(self) -> None:
        bad = "pub const P = struct {\n" + "".join(f"    {b}\n" for b, _ in PLUGIN_CASES.values()) + "}\n"
        good = "pub const P = struct {\n" + "".join(f"    {g}\n" for _, g in PLUGIN_CASES.values()) + "}\n"
        self.assertEqual(sorted(self.findings(bad)), sorted(PLUGIN_CASES))
        self.assertEqual(self.findings(good), [])

    def test_every_plugin_rule_has_a_case(self) -> None:
        self.assertEqual({r.name for r in sl.RULES.values() if not r.message} - set(sl.MEASURED), set(PLUGIN_CASES))

    def test_a_size_finding_carries_its_measure(self) -> None:
        src = "fn long() void {\n" + "    g()\n" * 70 + "}\n"
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            got, why = sl.run_plugin(ROOT, [path], self.cc)
        self.assertIsNotNone(got, why)
        if why == sl.NO_MEASURES:
            self.skipTest(why)
        self.assertEqual([(f.rule, f.item, f.value) for f in got], [("too-long-fn", "long", 72)])

    def test_a_private_function_is_not_public_api(self) -> None:
        self.assertEqual(self.findings("fn new() P { P {} }\n"), [])


class CompilerPickTests(unittest.TestCase):
    def test_the_gates_latest_build_beats_a_newer_stale_chain_link(self) -> None:
        import preflight
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as root:
            old = os.path.join(home, ".cache", "charmi-ci", "charmc-O2", "latest", "charmc")
            stale = os.path.join(home, ".cache", "charmi-chain", "wasm-head", "abc", "charmc")
            for path, mtime in ((old, 1000), (stale, 2000)):
                os.makedirs(os.path.dirname(path))
                with open(path, "w") as fh:
                    fh.write("#!/bin/sh\n")
                os.chmod(path, 0o755)
                os.utime(path, (mtime, mtime))
            saved = {k: os.environ.pop(k, None) for k in ("CHARMC", "CHARMI_WASM_HEAD", "XDG_CACHE_HOME")}
            saved["HOME"] = os.environ.get("HOME")
            os.environ["HOME"] = home
            try:
                self.assertEqual(preflight.find_cached_compiler(root), (old, False))
            finally:
                for k, v in saved.items():
                    if v is not None:
                        os.environ[k] = v


class MatchingCompilerTests(unittest.TestCase):
    """The measured rules are never skipped for want of a compiler that has them: one is built."""

    def test_a_compiler_without_the_measured_rules_is_replaced(self) -> None:
        with mock.patch.object(sl, "build_dev", return_value="/new/charmc") as build, \
                mock.patch.object(sl, "rules_changed", return_value=False):
            self.assertEqual(sl.matching_compiler("r", "/old", True, sl.NO_MEASURES), "/new/charmc")
        build.assert_called_once_with("r")

    def test_another_trees_compiler_is_replaced_only_when_the_lane_changes_the_rules(self) -> None:
        with mock.patch.object(sl, "build_dev", return_value="/new/charmc") as build:
            with mock.patch.object(sl, "rules_changed", return_value=False):
                self.assertEqual(sl.matching_compiler("r", "/old", False, ""), "/old")
            build.assert_not_called()
            with mock.patch.object(sl, "rules_changed", return_value=True):
                self.assertEqual(sl.matching_compiler("r", "/old", False, ""), "/new/charmc")
            self.assertEqual(sl.matching_compiler("r", "/exact", True, ""), "/exact")

    def test_a_failed_build_fails_the_run_loudly(self) -> None:
        with mock.patch.object(sl, "find_compiler", return_value=("/old", False)), \
                mock.patch.object(sl, "collect", return_value=([], set(), sl.NO_MEASURES)), \
                mock.patch.object(sl, "build_dev", return_value=""):
            self.assertEqual(sl.run(ROOT, quiet=True), 1)

    def test_stale_compiler_plugin_discrepancy_rechecks_with_dev_build(self) -> None:
        stale_finding = sl.Finding("too-long-fn", "charmc/src/a.charmi", 1, "foo", value=90)
        all_rules = set(sl.RULES)
        calls: list[str | None] = []

        def fake_collect(_root: str, cc: str | None):
            calls.append(cc)
            if cc == "/old":
                return ([stale_finding], all_rules, "")
            return ([], all_rules, "")

        with mock.patch.object(sl, "find_compiler", return_value=("/old", False)), \
                mock.patch.object(sl, "rules_changed", return_value=False), \
                mock.patch.object(sl, "read_tsv", return_value=[]), \
                mock.patch.object(sl, "collect", side_effect=fake_collect), \
                mock.patch.object(sl, "build_dev", return_value="/dev") as build:
            self.assertEqual(sl.run(ROOT, quiet=True), 0)
        build.assert_called_once_with(ROOT)
        self.assertEqual(calls, ["/old", "/dev"])


if __name__ == "__main__":
    unittest.main()
