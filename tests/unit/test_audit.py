"""Phase 7b: ``charmi0 audit`` (docs/checklists/phase7b-audit.md; decisions
D-430..; charmi0/audit.py).

* ``GoldenTests``: each directory of tests/audit/ is a case -- ``cmd`` holds
  its command-line arguments, the optional ``exit`` its expected status
  (default 0), ``audit.json`` / ``audit.txt`` the exact output of
  ``charmi0 audit ARGS --format=json`` / without it, run in the case's
  directory with the case's absolute path removed (a dependency's files are
  printed with their real path).  Regenerate the goldens with
  ``CHARMI_AUDIT_REGEN=1 uv run python -m unittest tests.unit.test_audit``
  after reading the diff.
* run_tests.py drives build / check / test only and has no audit cases: the
  policy codes D010 / D011 are tested here.
* The rest: policy and ``[audit]`` D004 cases, the interactions of item 6
  (macros, generics, dependencies, targets, tests, embeds, caches), the
  corpus-wide checks and the performance tests of item 7.
"""

from __future__ import annotations

import contextlib
import glob
import io
import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

from charmi0 import audit, driver, hir, project
from charmi0.diagnostics import Diagnostics
from tests import gitrepo
from tests.procs import corpus_wide, each_result, performance
from tests.unit import test_deps

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CASES = os.path.join(ROOT, "tests", "audit")
PY = sys.executable
REGEN = os.environ.get("CHARMI_AUDIT_REGEN", "") == "1"


def cli(args: list[str], cwd: str = ROOT, env: dict[str, str] | None = None,
        limit: int = 0) -> subprocess.CompletedProcess:
    e = dict(os.environ)
    if env is not None:
        e.update(env)

    def cap() -> None:
        if limit > 0:
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

    return subprocess.run([PY, "-m", "charmi0", "audit"] + args, cwd=cwd, capture_output=True, text=True, env=e,
                          timeout=600, preexec_fn=cap)


def run_main(args: list[str]) -> tuple[int, str, str]:
    """``audit.main(args)`` in this process: (status, stdout, stderr)."""
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = audit.main(args)
    return rc, out.getvalue(), err.getvalue()


def audit_doc(args: list[str]) -> dict:
    rc, out, err = run_main(args + ["--format=json"])
    doc = json.loads(out)
    doc["_rc"] = rc
    doc["_err"] = err
    return doc


def write_tree(root: str, files: dict[str, str]) -> None:
    test_deps.write_tree(root, files)


def site_rows(doc: dict, group: str | None = None) -> list[tuple]:
    out = []
    for s in doc["sites"]:
        if group is None or s["group"] == group:
            out.append((s["kind"], os.path.basename(s["file"]), s["line"], s["function"]))
    return out


class TmpDir(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="charmi-audit-"))

    def tearDown(self) -> None:
        gitrepo.rmtree_force(self.root)

    def write(self, files: dict[str, str]) -> None:
        write_tree(self.root, files)

    def path(self, rel: str) -> str:
        return os.path.join(self.root, rel)


# ---------------------------------------------------------------------------
# Goldens


def case_dirs() -> list[str]:
    out = []
    for name in sorted(os.listdir(CASES)):
        if os.path.isfile(os.path.join(CASES, name, "cmd")):
            out.append(name)
    return out


def read_text(path: str, default: str = "") -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return default


class GoldenTests(unittest.TestCase):
    def run_case(self, name: str, fmt: str, env: dict[str, str] | None = None) -> tuple[int, str]:
        d = os.path.join(CASES, name)
        args = read_text(os.path.join(d, "cmd")).split()
        if fmt == "json":
            args.append("--format=json")
        r = cli(args, cwd=d, env=env)
        self.assertNotIn("I001", r.stderr, r.stderr)
        text = r.stdout.replace(os.path.realpath(d) + os.sep, "")
        return r.returncode, text

    def test_cases(self) -> None:
        names = case_dirs()
        self.assertGreaterEqual(len(names), 5)
        for name in names:
            d = os.path.join(CASES, name)
            want_exit = int(read_text(os.path.join(d, "exit"), "0").strip())
            for fmt, golden in (("json", "audit.json"), ("human", "audit.txt")):
                with self.subTest(case=name, format=fmt):
                    rc, text = self.run_case(name, fmt)
                    path = os.path.join(d, golden)
                    if REGEN:
                        with open(path, "w", encoding="utf-8") as f:
                            f.write(text)
                    self.assertEqual(rc, want_exit)
                    self.assertEqual(text, read_text(path))

    def test_json_is_valid_and_complete(self) -> None:
        for name in case_dirs():
            with self.subTest(case=name):
                d = os.path.join(CASES, name)
                doc = json.loads(read_text(os.path.join(d, "audit.json")))
                self.assertEqual(list(doc), ["version", "ok", "groups", "sites", "ffi", "violations"])
                self.assertEqual(doc["version"], 1)
                for s in doc["sites"]:
                    self.assertEqual(list(s), ["kind", "file", "line", "col", "function", "module", "group",
                                               "macro", "safety", "instances", "copies", "checked", "test", "comptime"])

    def test_same_output_for_other_hash_seeds(self) -> None:
        for name in ("macros", "pkg", "generics"):
            with self.subTest(case=name):
                a = self.run_case(name, "json", {"PYTHONHASHSEED": "1"})
                b = self.run_case(name, "json", {"PYTHONHASHSEED": "20231"})
                self.assertEqual(a, b)
                self.assertEqual(a[1], read_text(os.path.join(CASES, name, "audit.json")))


# ---------------------------------------------------------------------------
# Sites


class SiteTests(TmpDir):
    def test_macro_made_sites_and_outer_macro_rule(self) -> None:
        doc = audit_doc([os.path.join(CASES, "macros", "main.charmi")])
        self.assertEqual(doc["_rc"], 0)
        made = [(s["kind"], s["function"], s["macro"]["name"], s["macro"]["def_line"], s["macro"]["call_line"],
                 s["line"]) for s in doc["sites"] if s["macro"] is not None]
        self.assertEqual(made, [("block", "unused_template", "unused_template", 19, None, 20),
                                ("fn", "made", "gen", 16, 22, 22), ("block", "main", "shout", 7, 25, 25),
                                ("block", "main", "outer", 13, 28, 28)])
        # `inner` never shows: the keyword is `outer`'s (D-190); the argument's
        # `unsafe` stays the caller's.
        self.assertNotIn("inner", [m[2] for m in made])
        caller = [s for s in doc["sites"] if s["macro"] is None]
        self.assertEqual([(s["line"], s["function"]) for s in caller], [(27, "main"), (30, "main")])
        unchecked = [s["line"] for s in doc["sites"] if not s["checked"]]
        self.assertEqual(unchecked, [20])

    def test_macro_safety_is_looked_for_at_the_quote_keyword(self) -> None:
        doc = audit_doc([os.path.join(CASES, "macros", "main.charmi")])
        by_macro = {s["macro"]["name"]: s["safety"] for s in doc["sites"] if s["macro"] is not None}
        self.assertEqual(by_macro, {"shout": True, "gen": False, "outer": False, "unused_template": False})

    def test_generic_instances_and_unchecked(self) -> None:
        doc = audit_doc([os.path.join(CASES, "generics", "main.charmi")])
        rows = {s["function"]: (s["instances"], s["checked"], s["comptime"]) for s in doc["sites"]}
        self.assertEqual(rows["poke"], (3, True, False))
        self.assertEqual(rows["List2.get"], (2, True, False))
        self.assertEqual(rows["never_used"], (0, False, False))
        self.assertEqual(rows["pub_generic"], (0, True, False))
        self.assertEqual(rows["pick"], (0, False, False))
        self.assertEqual(rows["K"], (0, True, True))
        # one site per source position, never `poke(T = u8)`
        self.assertEqual(len([s for s in doc["sites"] if s["function"].startswith("poke")]), 1)
        root = [g for g in doc["groups"] if g["name"] == "root"][0]
        self.assertEqual((root["blocks"], root["unchecked"]), (7, 2))

    def test_comptime_if_follows_the_target(self) -> None:
        src = ("import std.target\n"
               "extern \"c\" { fn abs(v: i32) i32 }\n"
               "fn pick() i32 {\n"
               "    comptime if target.is_macos() {\n"
               "        // SAFETY: abs is total.\n"
               "        unsafe { abs(1) }\n"
               "    } else {\n"
               "        // SAFETY: abs is total.\n"
               "        unsafe { abs(2) }\n"
               "    }\n"
               "}\n"
               "pub fn main() i32 { pick() }\n")
        self.write({"t.charmi": src})
        linux = audit_doc([self.path("t.charmi"), "--target", "aarch64-unknown-linux-gnu"])
        mac = audit_doc([self.path("t.charmi"), "--target", "aarch64-apple-darwin"])
        self.assertEqual(linux["_rc"], 0, linux["_err"])
        self.assertEqual(mac["_rc"], 0, mac["_err"])
        mine = lambda d: [(s["line"], s["checked"]) for s in d["sites"] if s["group"] == "root"]
        self.assertEqual(mine(linux), [(6, False), (9, True)])
        self.assertEqual(mine(mac), [(6, True), (9, False)])

    def test_closures_and_tests(self) -> None:
        doc = audit_doc([os.path.join(CASES, "basic", "main.charmi")])
        rows = [(s["line"], s["function"], s["test"]) for s in doc["sites"]]
        self.assertIn((23, "with_closure", False), rows)  # a closure's own `unsafe`
        self.assertIn((26, "with_closure", False), rows)  # `unsafe { fn || ... }`
        self.assertIn((40, 'test "uses unsafe"', True), rows)
        no_tests = audit_doc([os.path.join(CASES, "basic", "main.charmi"), "--no-tests"])
        self.assertNotIn((40, 'test "uses unsafe"', True), [(s["line"], s["function"], s["test"])
                                                            for s in no_tests["sites"]])
        self.assertEqual(len(no_tests["sites"]), len(doc["sites"]) - 1)

    def test_comptime_only_function_sites(self) -> None:
        self.write({"t.charmi": "fn tokens() Tokens {\n    // SAFETY: nothing runs.\n"
                                "    let v = unsafe { 7 }\n    quote { 1 }\n}\n"
                                "pub fn main() i32 { 0 }\n"})
        doc = audit_doc([self.path("t.charmi")])
        self.assertEqual([(s["function"], s["instances"], s["checked"], s["comptime"]) for s in doc["sites"]],
                         [("tokens", 0, True, True)])

    def test_embed_file_gives_no_site_and_no_error(self) -> None:
        self.write({"data.txt": "unsafe { not code }\nunsafe fn x() {}\n",
                    "t.charmi": "const TEXT = @embed_file(\"data.txt\")\n"
                                "pub fn main() i32 { if TEXT.len == 0 { 1 } else { 0 } }\n"})
        doc = audit_doc([self.path("t.charmi")])
        self.assertEqual((doc["_rc"], doc["sites"], doc["ok"]), (0, [], True))
        # `check --emit-deps` still lists the embedded file; audit reads the same inputs
        dep = self.path("t.d")
        r = subprocess.run([PY, "-m", "charmi0", "check", self.path("t.charmi"), "--emit-deps", dep],
                           capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("data.txt", read_text(dep))

    def test_std_modules_do_not_appear_unless_asked(self) -> None:
        self.write({"t.charmi": "import std.mem\nimport std.heap\npub fn main() i32 { 0 }\n"})
        quiet = audit_doc([self.path("t.charmi")])
        loud = audit_doc([self.path("t.charmi"), "--include-std"])
        self.assertEqual(quiet["sites"], [])
        std = [g for g in quiet["groups"] if g["name"] == "std"][0]
        self.assertGreater(std["blocks"] + std["fns"], 0)
        self.assertEqual(len([s for s in loud["sites"] if s["group"] == "std"]), std["blocks"] + std["fns"])
        self.assertEqual(std, [g for g in loud["groups"] if g["name"] == "std"][0])

    def test_std_compress_has_no_unsafe(self) -> None:
        # 6e: std.compress is pure, safe Charmi.
        self.write({"t.charmi": "import std.compress.zlib\npub fn main() i32 { 0 }\n"})
        doc = audit_doc([self.path("t.charmi"), "--include-std"])
        self.assertEqual(doc["_rc"], 0, doc["_err"])
        mods = {s["module"] for s in doc["sites"] if s["module"].startswith("std.compress")}
        self.assertEqual(mods, set())
        self.assertTrue(any(s["module"].startswith("std.mem") or s["module"].startswith("std.") for s in doc["sites"]))

    def test_std_send_overrides_are_listed(self) -> None:
        self.write({"t.charmi": "import std.time\npub fn main() i32 { 0 }\n"})
        doc = audit_doc([self.path("t.charmi"), "--include-std"])
        kinds = {e["kind"] for e in doc["ffi"]}
        self.assertTrue({"send_override", "sync_override"} & kinds, kinds)
        ov = [e for e in doc["ffi"] if e["kind"].endswith("_override")][0]
        self.assertEqual(ov["group"], "std")
        self.assertIn(ov["attribute"], ("send", "sync"))

    def test_fmt_keeps_safety_in_the_window(self) -> None:
        text = ("extern \"c\" { fn abs(v: i32) i32 }\n\n"
                "pub fn f(v: i32) i32 {\n"
                "    // SAFETY: abs is total.\n"
                "    let r = unsafe { abs(   v) }\n"
                "    r }\n"
                "pub fn main() i32 { f(1) }\n")
        self.write({"t.charmi": text})
        before = audit_doc([self.path("t.charmi")])
        r = subprocess.run([PY, "-m", "charmi0", "fmt", self.path("t.charmi")], capture_output=True, text=True,
                           cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(read_text(self.path("t.charmi")), text)
        after = audit_doc([self.path("t.charmi")])
        self.assertEqual([s["safety"] for s in before["sites"]], [True])
        self.assertEqual([s["safety"] for s in after["sites"]], [True])

    def test_pub_package_helper_across_modules(self) -> None:
        self.write({"charmi.toml": '[package]\nname = "p"\nversion = "1"\n',
                    "src/main.charmi": "import net.http.*\npub fn main() i32 { client.go() +% server.go() }\n",
                    "src/net/http/client.charmi": "import net.http.util\n"
                                                  "pub fn go() i32 { util.peek(1) }\n",
                    "src/net/http/server.charmi": "import net.http.util\n"
                                                  "pub fn go() i32 { util.peek(2) }\n",
                    "src/net/http/util.charmi": "extern \"c\" { fn abs(v: i32) i32 }\n"
                                                "// SAFETY: abs is total.\n"
                                                "pub(package) fn peek(v: i32) i32 { unsafe { abs(v) } }\n"})
        doc = audit_doc([self.root])
        self.assertEqual(doc["_rc"], 0, doc["_err"])
        self.assertEqual([(s["module"], s["function"], s["instances"]) for s in doc["sites"]],
                         [("net.http.util", "peek", 1)])

    def test_search_path_roots_are_groups(self) -> None:
        self.write({"vendor/v.charmi": "extern \"c\" { fn abs(v: i32) i32 }\n"
                                       "pub fn f(x: i32) i32 { unsafe { abs(x) } }\n",
                    "other/o.charmi": "extern \"c\" { fn abs(v: i32) i32 }\n"
                                      "pub fn g(x: i32) i32 { unsafe { abs(x) } }\n",
                    "app/charmi.toml": '[package]\nname = "app"\nversion = "1"\n\n[source]\npath = ["../other"]\n',
                    "app/src/main.charmi": "import v\nimport o\npub fn main() i32 { v.f(1) +% o.g(2) }\n"})
        doc = audit_doc([self.path("app"), "-I", self.path("vendor")])
        self.assertEqual(doc["_rc"], 0, doc["_err"])
        self.assertEqual([(s["group"], s["module"]) for s in doc["sites"]], [("path", "o"), ("cli", "v")])
        self.assertEqual([g["name"] for g in doc["groups"]], ["root", "path", "cli"])

    def test_bindgen_module_is_marked_generated(self) -> None:
        doc = json.loads(read_text(os.path.join(CASES, "ffi", "audit.json")))
        gen = {(e["kind"], e["name"]): e["generated"] for e in doc["ffi"]}
        self.assertEqual(gen[("extern", "abs")], "bindgen")
        self.assertEqual(gen[("link", "c")], "bindgen")
        self.assertIsNone(gen[("export", "ffi_add")])

    def test_c_source_comment_is_test_tooling(self) -> None:
        self.write({"t.charmi": "// c-source: helper.c\nextern \"c\" { fn helper() i32 }\n"
                                "pub fn main() i32 { 0 }\n"})
        doc = audit_doc([self.path("t.charmi")])
        self.assertEqual([(e["kind"], e["name"]) for e in doc["ffi"]], [("extern", "helper")])


# ---------------------------------------------------------------------------
# Output, errors and policy


    def test_type_declaration_methods_are_run_time_code(self) -> None:
        # review finding 1: a method of `const T = struct/interface {..}` is not comptime
        self.write({"t.charmi": textwrap.dedent("""\
            extern "c" { fn abs(v: i32) i32 }
            const Hi = interface {
                fn one(self: &Self) i32
                fn hi(self: &Self) i32 { unsafe { abs(self.one()) } }
            }
            const E = enum {
                A,
                B,
                fn f(self: &Self) i32 { unsafe { abs(1) } }
            }
            const A = struct {
                x: i32,
                fn one(self: &Self) i32 {
                    // SAFETY: abs is total.
                    unsafe { abs(self.x) }
                }
                const K: i32 = unsafe { 2 }
            }
            const KK: i32 = unsafe { 3 }
            pub fn main() i32 {
                let a = A { x: 1 }
                a.one() +% A.K +% KK
            }
            """)})
        doc = audit_doc([self.path("t.charmi")])
        self.assertEqual(doc["_rc"], 0, doc["_err"])
        rows = {s["function"]: s["comptime"] for s in doc["sites"]}
        self.assertEqual(rows, {"Hi.hi": False, "E.f": False, "A.one": False, "A.K": True, "KK": True})
        human = run_main([self.path("t.charmi")])[1]
        self.assertNotIn("A.one [comptime", human)

    def test_bodiless_unsafe_signature_is_not_a_site(self) -> None:
        # review finding 2
        self.write({"t.charmi": textwrap.dedent("""\
            const Rd = interface {
                unsafe fn peek(self: &Self) i32
                unsafe fn dflt(self: &Self) i32 { 4 }
            }
            const S = struct {
                x: i32,
                pub unsafe fn peek(self: &Self) i32 { self.x }
            }
            fn use(comptime T: Rd, t: &T) i32 {
                // SAFETY: S.peek reads a field.
                unsafe { t.peek() }
            }
            pub fn main() i32 {
                let s = S { x: 3 }
                use(S, &s)
            }
            """)})
        doc = audit_doc([self.path("t.charmi")])
        self.assertEqual(doc["_rc"], 0, doc["_err"])
        self.assertEqual([(s["kind"], s["function"]) for s in doc["sites"]],
                         [("fn", "Rd.dflt"), ("fn", "S.peek"), ("block", "use")])
        self.assertEqual(doc["groups"][0]["fns"], 2)

    def test_macro_made_constant_is_listed_at_the_call_and_checked(self) -> None:
        # review finding 3
        self.write({"t.charmi": textwrap.dedent("""\
            fn mk() Tokens {
                // SAFETY: a constant.
                quote { const MC: i32 = unsafe { 9 } }
            }
            mk()
            const PLAIN: i32 = unsafe { 9 }
            pub fn main() i32 { MC +% PLAIN }
            """)})
        doc = audit_doc([self.path("t.charmi")])
        self.assertEqual(doc["_rc"], 0, doc["_err"])
        made = [s for s in doc["sites"] if s["macro"] is not None]
        self.assertEqual([(s["line"], s["col"], s["function"], s["checked"], s["safety"], s["macro"]["name"])
                          for s in made], [(5, 1, "mk", True, True, "mk")])
        self.assertEqual([s["checked"] for s in doc["sites"]], [True, True])
        self.assertEqual(doc["groups"][0]["unchecked"], 0)

    def test_macro_repeating_unsafe_counts_every_block(self) -> None:
        # review finding 5
        self.write({"t.charmi": textwrap.dedent("""\
            extern "c" { fn abs(v: i32) i32 }
            fn each(comptime args: ..Ast(.Expr)) Tokens {
                // SAFETY: abs is total.
                quote { 0 $( +% unsafe { abs($args) } )* }
            }
            fn gen(comptime T: type, x: T) i32 {
                each(1, 2)
            }
            pub fn main() i32 {
                let a = each(1, 2, 3)
                a +% gen(u8, 1) +% gen(i32, 2)
            }
            """)})
        doc = audit_doc([self.path("t.charmi")])
        self.assertEqual(doc["_rc"], 0, doc["_err"])
        rows = [(s["line"], s["copies"], s["instances"]) for s in doc["sites"]]
        self.assertEqual(rows, [(7, 2, 2), (10, 3, 1)])
        g = doc["groups"][0]
        self.assertEqual((g["blocks"], g["macro_made"]), (5, 5))
        human = run_main([self.path("t.charmi")])[1]
        self.assertIn("3 blocks", human)

    def test_fmt_keeps_a_broken_line_inside_the_safety_window(self) -> None:
        # review finding 6: a long call is broken over lines; the comment stays above the statement
        text = textwrap.dedent("""\
            extern "c" { fn printf(f: *u8, ...) i32 }
            fn add(a: i32, b: i32, c: i32, d: i32, e: i32) i32 { a +% b +% c +% d +% e }
            pub fn main() i32 {
                // SAFETY: the format string has no conversions.
                let r = add(1, 2, 3, 4, add(10, 20, 30, 40, add(100, 200, 300, 400, add(1000, 2000, 3000, 4000, unsafe { printf("hello\\n".ptr) }))))
                let q = add(1, 2, 3, 4, 5) // SAFETY: not really
                let z = 1 +% 2 +% 3 +% 4 +% 5 +% 6 +% 7 +% 8 +% 9 +% 10 +% 11 +% 12 +% 13 +% 14 +% 15 +% 16 +% 17 +% 18 +% 19 +% 20 +% 21 +% unsafe { printf("hello\\n".ptr) }
                r +% q +% z
            }
            """)
        self.write({"t.charmi": text})
        before = audit_doc([self.path("t.charmi"), "--require-safety"])
        self.assertEqual((before["_rc"], [s["safety"] for s in before["sites"]]), (0, [True, True]))
        r = subprocess.run([PY, "-m", "charmi0", "fmt", self.path("t.charmi")], capture_output=True, text=True,
                           cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertGreater(len(read_text(self.path("t.charmi")).splitlines()), 20)
        after = audit_doc([self.path("t.charmi"), "--require-safety"])
        self.assertEqual((after["_rc"], [s["safety"] for s in after["sites"]]), (0, [True, True]))
        # without the comments nothing covers them
        self.write({"u.charmi": text.replace("// SAFETY: the format string has no conversions.\n    ", "")
                    .replace(" // SAFETY: not really", "")})
        none = audit_doc([self.path("u.charmi"), "--require-safety"])
        self.assertEqual((none["_rc"], [s["safety"] for s in none["sites"]]), (1, [False, False]))


class ErrorTests(TmpDir):
    def test_compile_errors_give_exit_1_stderr_and_an_empty_document(self) -> None:
        self.write({"t.charmi": "pub fn main() i32 { missing }\n"})
        r = cli([self.path("t.charmi"), "--format=json"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("N001", r.stderr)
        self.assertEqual(json.loads(r.stdout), {"version": 1, "ok": False, "groups": [], "sites": [], "ffi": [],
                                                "violations": []})
        h = cli([self.path("t.charmi")])
        self.assertEqual((h.returncode, h.stdout), (1, ""))
        self.assertIn("N001", h.stderr)

    def test_a_library_without_main_is_fine(self) -> None:
        self.write({"t.charmi": "pub fn f() i32 { 1 }\n"})
        r = cli([self.path("t.charmi")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("T013", r.stderr)

    def test_usage_errors_exit_2(self) -> None:
        for args in (["--bogus"], ["a.charmi", "b.charmi"], ["--format=xml"], ["--target"], ["-I", "/no/such/dir"]):
            with self.subTest(args=args):
                r = cli(args)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("usage: python -m charmi0 audit", r.stderr)

    def test_help_and_main_usage_name_audit(self) -> None:
        r = cli(["--help"])
        self.assertEqual(r.returncode, 0)
        self.assertIn("--deny-unsafe", r.stdout)
        main_help = subprocess.run([PY, "-m", "charmi0", "--help"], capture_output=True, text=True, cwd=ROOT)
        self.assertIn("audit [FILE|DIR|std]", main_help.stdout)

    def test_not_a_package_or_std_is_a_usage_error(self) -> None:
        os.makedirs(self.path("plain"))
        r = cli([self.path("plain")])
        self.assertEqual(r.returncode, 2)

    def test_no_argument_outside_a_package_names_audit(self) -> None:
        # review finding 8
        os.makedirs(self.path("empty"))
        r = cli([], cwd=self.path("empty"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("`audit` needs a FILE, a DIR or `std`", r.stderr)
        self.assertNotIn("`test`", r.stderr.split("usage:")[0])
        j = cli(["--format=json"], cwd=self.path("empty"))
        self.assertEqual(j.returncode, 2)
        self.assertEqual(json.loads(j.stdout)["ok"], False)

    def test_internal_state_is_not_leaked(self) -> None:
        # no $-prefixed or hidden-self names in any golden
        for name in case_dirs():
            text = read_text(os.path.join(CASES, name, "audit.json")) + read_text(os.path.join(CASES, name,
                                                                                               "audit.txt"))
            self.assertNotIn("$", text.replace("$e", ""))


class PolicyTests(TmpDir):
    def test_entry_patterns(self) -> None:
        cases = [("main", "", "main", True), ("main", "", "main2", False), ("net.*", "", "net.http", True),
                 ("net.*", "", "net", True), ("net.*", "", "network", False), ("net.http", "", "net.http.x", False),
                 ("http", "http", "http.client", True), ("http", "", "http.client", False),
                 ("std", "std", "std.mem", True), ("util.*", "util", "util.m", True), ("a.b.*", "", "a.b.c.d", True)]
        for entry, package, module, want in cases:
            with self.subTest(entry=entry, package=package, module=module):
                self.assertEqual(audit.entry_allows(entry, package, module), want)
        self.assertTrue(audit.allowed(["x", "net.*"], "", "net.a"))
        self.assertFalse(audit.allowed([], "", "main"))

    def test_deny_unsafe_and_default_list(self) -> None:
        d = os.path.join(CASES, "pkg")
        doc = audit_doc([d, "--deny-unsafe"])
        self.assertEqual(doc["_rc"], 1)
        got = [(v["code"], v["module"], v["group"]) for v in doc["violations"]]
        self.assertEqual(got, [("D010", "extra", "root"), ("D010", "fast.raw", "dep:fast")])
        # a macro-made site is judged by the dependency that defines the macro: `util` is allowed
        made = [s for s in doc["sites"] if s["macro"] is not None]
        self.assertEqual({(s["group"], s["module"]) for s in made}, {("dep:util", "util.m")})
        # without the flag, no D010
        self.assertEqual(audit_doc([d])["violations"], [])

    def test_default_allows_std_only(self) -> None:
        self.write({"charmi.toml": '[package]\nname = "p"\nversion = "1"\n',
                    "src/main.charmi": "import std.mem\nextern \"c\" { fn abs(v: i32) i32 }\n"
                                       "// SAFETY: abs is total.\n"
                                       "pub fn main() i32 { unsafe { abs(1) } }\n"})
        doc = audit_doc([self.root, "--deny-unsafe", "--include-std"])
        self.assertEqual([(v["code"], v["module"]) for v in doc["violations"]], [("D010", "main")])
        self.assertFalse(doc["ok"])

    def test_dependency_audit_table_is_ignored(self) -> None:
        # pkg/deps/util says allow_unsafe = ["ignored"]; the root's list governs
        doc = audit_doc([os.path.join(CASES, "pkg"), "--deny-unsafe"])
        self.assertNotIn("util", [v["group"] for v in doc["violations"]])

    def test_require_safety(self) -> None:
        f = os.path.join(CASES, "basic", "main.charmi")
        doc = audit_doc([f, "--require-safety"])
        self.assertEqual(doc["_rc"], 1)
        self.assertEqual([(v["code"], v["line"], v["function"]) for v in doc["violations"]],
                         [("D011", 18, "no_comment")])
        self.assertEqual(audit_doc([f])["violations"], [])
        h = cli([f, "--require-safety"])
        self.assertEqual(h.returncode, 1)
        self.assertIn("main.charmi:18:1: error[D011]: an `unsafe fn` without a `// SAFETY:` comment", h.stdout)

    def test_safety_rule_window_and_block(self) -> None:
        src = ("extern \"c\" { fn abs(v: i32) i32 }\n"
               "pub fn a() i32 { unsafe { abs(1) } }  // SAFETY: same line\n"          # line 2
               "// SAFETY: far above\n\n\n\n\n"                                          # 3 .. 7
               "pub fn b() i32 { unsafe { abs(2) } }\n"                                 # 8: too far
               "// SAFETY: a block\n// continues here\n// and here\n// and again\n"     # 9 .. 12
               "pub fn c() i32 { unsafe { abs(3) } }\n"                                 # 13: block directly above
               "pub fn main() i32 { 0 }\n")
        self.write({"t.charmi": src})
        doc = audit_doc([self.path("t.charmi")])
        self.assertEqual([(s["line"], s["safety"]) for s in doc["sites"]], [(2, True), (8, False), (13, True)])

    def test_std_requires_safety_by_default(self) -> None:
        rc, out, err = run_main(["std"])
        self.assertEqual(rc, 0, out + err)
        self.assertIn("std ", out)


class ManifestTests(TmpDir):
    def read(self, text: str):
        os.makedirs(self.path("m"), exist_ok=True)
        return test_deps.read_manifest(self.path("m"), '[package]\nname = "a"\nversion = "1"\n' + text)

    def test_valid_table(self) -> None:
        m, diags = self.read('\n[audit]\nallow_unsafe = ["http", "main", "net.http.*"]\n')
        assert m is not None
        self.assertEqual(diags.items, [])
        self.assertEqual(m.audit_allow, ["http", "main", "net.http.*"])
        m2, diags2 = self.read("")
        assert m2 is not None
        self.assertIsNone(m2.audit_allow)

    def test_errors_are_d004_at_the_key(self) -> None:
        cases = [('allow_unsafe = "std"', 5, "list of dependency names"),
                 ('allow_unsafe = [1]', 5, "list of dependency names"),
                 ('allow_unsafe = [""]', 5, "list of dependency names"),
                 ('allow_unsafe = ["a b"]', 5, "which is not a module path"),
                 ('allow_unsafe = ["a..b"]', 5, "which is not a module path"),
                 ('allow_unsafe = ["std"]\nunknown = 1', 6, "not a known key")]
        for body, line, text in cases:
            with self.subTest(body=body):
                m, diags = self.read("\n[audit]\n" + body + "\n")
                errs = [d for d in diags.items if d.severity == "error"]
                self.assertEqual([(d.code, d.span.line) for d in errs], [("D004", line + 1)])
                self.assertIn(text, errs[0].message)

    def test_audit_must_be_a_table(self) -> None:
        os.makedirs(self.path("m"), exist_ok=True)
        m, diags = test_deps.read_manifest(self.path("m"), 'audit = 3\n[package]\nname = "a"\nversion = "1"\n')
        self.assertEqual([d.code for d in diags.items if d.severity == "error"], ["D004"])

    def test_malformed_table_is_reported_by_the_command(self) -> None:
        self.write({"charmi.toml": '[package]\nname = "p"\nversion = "1"\n\n[audit]\nallow_unsafe = 5\n',
                    "src/main.charmi": "pub fn main() i32 { 0 }\n"})
        r = cli([self.root, "--format=json"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("D004", r.stderr)
        self.assertEqual(json.loads(r.stdout)["ok"], False)


class ImportTests(unittest.TestCase):
    def test_audit_loads_no_llvm_and_never_asks_for_the_native_cpu(self) -> None:
        code = ("import sys\n"
                "from charmi0 import targets\n"
                "def boom():\n    raise SystemExit('native_cpu called')\n"
                "targets.native_cpu = boom\n"
                "import charmi0.__main__ as m\n"
                "rc = m.main(['audit', 'tests/audit/macros/main.charmi'])\n"
                "rc2 = m.main(['audit', 'tests/audit/generics/main.charmi', '--target', 'aarch64-apple-darwin'])\n"
                "print(rc, rc2, 'llvmlite' in sys.modules, 'charmi0.codegen' in sys.modules)\n")
        r = subprocess.run([PY, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=600)
        self.assertEqual(r.stdout.strip().split("\n")[-1], "0 0 False False", r.stderr)


class CacheTests(TmpDir):
    def test_same_output_cold_warm_and_without_the_cache(self) -> None:
        self.write({"t.charmi": "import std.mem\nimport std.heap\nextern \"c\" { fn abs(v: i32) i32 }\n"
                                "// SAFETY: abs is total.\npub fn main() i32 { unsafe { abs(1) } }\n"})
        xdg = self.path("xdg")
        env = {"XDG_CACHE_HOME": xdg}
        args = [self.path("t.charmi"), "--format=json", "--include-std"]
        cold = cli(args, env=env)
        warm = cli(args, env=env)
        none = cli(args, env={"XDG_CACHE_HOME": xdg, "CHARMI0_NO_CACHE": "1"})
        self.assertTrue(os.path.isdir(os.path.join(xdg, "charmi0", "ast")))
        self.assertEqual((cold.returncode, warm.returncode, none.returncode), (0, 0, 0))
        self.assertEqual(cold.stdout, warm.stdout)
        self.assertEqual(cold.stdout, none.stdout)
        self.assertGreater(len(json.loads(cold.stdout)["sites"]), 1)


class DeepNestingTests(TmpDir):
    def test_deep_blocks_and_many_sites(self) -> None:
        for depth in (1, 8, 32):
            with self.subTest(depth=depth):
                body = "unsafe { abs(1) }"
                for _ in range(depth):
                    body = "{ " + body + " }"
                self.write({"t.charmi": "extern \"c\" { fn abs(v: i32) i32 }\n// SAFETY: total.\n"
                                        f"pub fn main() i32 {{ {body} }}\n"})
                doc = audit_doc([self.path("t.charmi")])
                self.assertEqual((doc["_rc"], len(doc["sites"])), (0, 1))


# ---------------------------------------------------------------------------
# Dependencies


class DependencyTests(test_deps.TmpCase):
    def test_dependency_macro_is_listed_in_the_root_and_judged_for_the_dependency(self) -> None:
        self.write({**test_deps.app('u = { path = "../u" }\n'),
                    "app/src/main.charmi": "import u.m\npub fn main() i32 { m.call_abs({ 5 }) }\n",
                    **test_deps.lib("u", files={"src/m.charmi": "pub extern \"c\" {\n    fn abs(v: i32) i32\n}\n"
                                                                "pub fn call_abs(comptime e: Ast(.Expr)) Tokens {\n"
                                                                "    // SAFETY: abs is total.\n"
                                                                "    quote { unsafe { abs($e) } }\n}\n"})})
        doc = audit_doc([os.path.join(self.root, "app"), "--deny-unsafe"])
        self.assertEqual(doc["_rc"], 1, doc["_err"])
        (site,) = doc["sites"]
        self.assertTrue(site["file"].endswith("app/src/main.charmi"), site)
        self.assertEqual((site["group"], site["module"], site["safety"]), ("dep:u", "u.m", True))
        self.assertTrue(site["macro"]["def_file"].endswith("u/src/m.charmi"))
        self.assertEqual([(v["code"], v["group"]) for v in doc["violations"]], [("D010", "dep:u")])
        groups = {g["name"]: g for g in doc["groups"]}
        self.assertEqual((groups["root"]["blocks"], groups["dep:u"]["blocks"], groups["dep:u"]["macro_made"]),
                         (0, 1, 1))
        # allowed by the root's list
        self.write({"app/charmi.toml": test_deps.pkg_toml("app", "0.1.0", 'u = { path = "../u" }\n',
                                                          '[audit]\nallow_unsafe = ["u"]\n')})
        ok = audit_doc([os.path.join(self.root, "app"), "--deny-unsafe"])
        self.assertEqual((ok["_rc"], ok["violations"]), (0, []))

    def test_dev_dependency_macro_in_a_test(self) -> None:
        self.write({"app/charmi.toml": test_deps.pkg_toml("app", "0.1.0", "", "[dev-dependencies]\n"
                                                           'u = { path = "../u" }\n'),
                    "app/src/main.charmi": test_deps.MAIN,
                    "app/tests/t.charmi": "import u.m\ntest \"x\" { let _ = m.call_abs({ 1 }) }\n",
                    **test_deps.lib("u", files={"src/m.charmi": "pub extern \"c\" { fn abs(v: i32) i32 }\n"
                                                                "pub fn call_abs(comptime e: Ast(.Expr)) Tokens {\n"
                                                                "    quote { unsafe { abs($e) } }\n}\n"})})
        doc = audit_doc([os.path.join(self.root, "app")])
        self.assertEqual(doc["_rc"], 0, doc["_err"])
        self.assertEqual([(s["group"], s["test"], s["file"].endswith("app/tests/t.charmi")) for s in doc["sites"]],
                         [("dep:u", True, True)])
        notests = audit_doc([os.path.join(self.root, "app"), "--no-tests"])
        # test-only modules are not loaded: the dev-dependency is not read at all
        self.assertEqual(notests["sites"], [])
        self.assertEqual([g["blocks"] for g in notests["groups"]], [0, 0])

    def test_dependency_audit_table_is_ignored_even_if_malformed(self) -> None:
        # review finding 7 (spec 7.6): a dependency's `[audit]` never breaks its dependents
        for body in ("allow_unsafe = 5", "future_key = 5", "allow_unsafe = [\"a b\"]"):
            with self.subTest(body=body):
                self.write({**test_deps.app('u = { path = "../u" }\n'),
                            "app/src/main.charmi": "import u.u\npub fn main() i32 { u.f() }\n",
                            **test_deps.lib("u")})
                with open(os.path.join(self.root, "u", "charmi.toml"), "a", encoding="utf-8") as f:
                    f.write("\n[audit]\n" + body + "\n")
                doc = audit_doc([os.path.join(self.root, "app")])
                self.assertEqual((doc["_rc"], doc["ok"], doc["_err"]), (0, True, ""))
                r = subprocess.run([PY, "-m", "charmi0", "check", os.path.join(self.root, "app", "src", "main.charmi")],
                                   capture_output=True, text=True, cwd=ROOT)
                self.assertEqual((r.returncode, r.stderr), (0, ""))
                # as the root, the same file is still checked
                bad = audit_doc([os.path.join(self.root, "u")])
                self.assertEqual(bad["_rc"], 1)

    def test_dependency_macro_ffi_is_attributed_to_the_macro(self) -> None:
        # review finding 4
        self.write({**test_deps.app('ffi = { path = "../ffi" }\n'),
                    "app/src/main.charmi": "import ffi.m\nm.decl()\npub fn main() i32 {\n    exported()\n}\n",
                    **test_deps.lib("ffi", files={"src/m.charmi": textwrap.dedent("""\
                        pub fn decl() Tokens {
                            quote {
                                @link("m")
                                extern "c" { pub fn cos(x: f64) f64 }
                                @export("p8_exported")
                                pub fn exported() i32 { 4 }
                            }
                        }
                        """)})})
        doc = audit_doc([os.path.join(self.root, "app")])
        self.assertEqual(doc["_rc"], 0, doc["_err"])
        rows = sorted((e["kind"], e["group"], e["module"], e["line"], e["macro"]["name"], e["macro"]["def_line"],
                       e["macro"]["call_line"]) for e in doc["ffi"] if e["kind"] != "link_arg")
        self.assertEqual(rows, [("export", "dep:ffi", "ffi.m", 2, "ffi.m.decl", 1, 2),
                                ("extern", "dep:ffi", "ffi.m", 2, "ffi.m.decl", 1, 2),
                                ("link", "dep:ffi", "ffi.m", 2, "ffi.m.decl", 1, 2)])
        groups = {g["name"]: g for g in doc["groups"]}
        self.assertEqual([groups["root"][k] for k in ("externs", "links", "exports")], [0, 0, 0])
        self.assertEqual([groups["dep:ffi"][k] for k in ("externs", "links", "exports")], [1, 1, 1])
        human = run_main([os.path.join(self.root, "app")])[1]
        self.assertIn("made by macro `ffi.m.decl`", human)

    def test_dependency_link_args_and_sites_are_listed(self) -> None:
        self.write({**test_deps.app('u = { path = "../u" }\n'),
                    **test_deps.lib("u", files={"src/m.charmi": "pub fn f() i32 { 1 }\n"})})
        with open(os.path.join(self.root, "u", "charmi.toml"), "a", encoding="utf-8") as f:
            f.write('\n[build]\nlink_args = ["-Wl,-Map=/tmp/x.map"]\n')
        doc = audit_doc([os.path.join(self.root, "app")])
        args = [(e["name"], e["group"], e["source"]) for e in doc["ffi"] if e["kind"] == "link_arg"]
        self.assertEqual(args, [("-Wl,-Map=/tmp/x.map", "dep:u", "manifest")])
        self.assertEqual([g["link_args"] for g in doc["groups"]], [0, 1])


@test_deps.have_git
class GitDependencyTests(test_deps.GitCase):
    def test_git_dependency_group_carries_the_lock_entry(self) -> None:
        repo = self.make_repo(files={"src/g.charmi": "pub extern \"c\" { fn abs(v: i32) i32 }\n"
                                                     "pub fn triple(x: i32) i32 {\n"
                                                     "    // SAFETY: abs is total.\n"
                                                     "    unsafe { abs(x) } *% 3\n}\n"})
        self.app_with(repo)
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual(diags.items, [], diags.render("short"))
        doc = audit_doc([os.path.join(self.root, "app"), "--package-cache", self.cache, "--deny-unsafe"])
        self.assertEqual(doc["_rc"], 1, doc["_err"])
        grp = [x for x in doc["groups"] if x["name"] == "dep:gl"][0]
        self.assertEqual((grp["package"], grp["version"], grp["source"]), ("gl", "0.3.1", "git+" + repo.url))
        self.assertEqual(grp["commit"], gitrepo.git(repo.work, "rev-parse", "HEAD"))
        self.assertTrue(grp["hash"].startswith("sha256:"))
        self.assertEqual((grp["blocks"], grp["externs"]), (1, 1))
        self.assertEqual([v["group"] for v in doc["violations"]], ["dep:gl"])
        # without the lock (not fetched): D009, an empty document
        os.unlink(os.path.join(self.root, "app", "charmi.lock"))
        r = cli([os.path.join(self.root, "app"), "--package-cache", self.cache, "--format=json"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("D009", r.stderr)
        self.assertFalse(json.loads(r.stdout)["ok"])


# ---------------------------------------------------------------------------
# std


def interface_unsafe_signatures(path: str) -> list[tuple[int, int]]:
    """(line, col) of the `unsafe` keyword of each bodiless `unsafe fn` in an interface of ``path``."""
    from charmi0 import ast, macros, parser
    from charmi0.diagnostics import SourceFile
    with open(path, encoding="utf-8") as f:
        src = SourceFile(path, f.read())
    module = parser.parse(src, Diagnostics())
    out: list[tuple[int, int]] = []
    stack: list = list(module.items)
    seen: set[int] = set()
    while stack:
        n = stack.pop()
        if id(n) in seen:
            continue
        seen.add(id(n))
        if isinstance(n, ast.InterfaceType):
            for d in n.decls:
                if isinstance(d, ast.FnDecl) and d.body is None and d.unsafe_span is not None:
                    out.append(src.line_col(d.unsafe_span.start))
        for _, c in macros.child_nodes(n):
            stack.append(c)
    return out


class StdTests(unittest.TestCase):
    def test_std_has_a_safety_comment_on_every_unsafe(self) -> None:
        # test_std.py's text scan, as the audit does it (spec 7.1): `audit std`
        # requires SAFETY by default and lists every std module.
        rc, out, err = run_main(["std", "--format=json"])
        doc = json.loads(out)
        self.assertEqual(rc, 0, [v for v in doc["violations"]][:5])
        self.assertEqual(doc["violations"], [])
        self.assertEqual([g["name"] for g in doc["groups"]], ["std"])
        self.assertGreater(len(doc["sites"]), 600)
        self.assertEqual(len([s for s in doc["sites"] if not s["safety"]]), 0)

    def test_std_sites_equal_the_text_scan(self) -> None:
        import re
        scan = re.compile(r"\bunsafe\s*(\{|fn\b)")
        want = set()
        for path in project.module_files_under(project.default_stdlib()):
            with open(path, encoding="utf-8") as f:
                for n, line in enumerate(f.read().split("\n")):
                    code = line.split("//")[0]
                    for m in scan.finditer(code):
                        want.add((path, n + 1, m.start() + 1))
            # a bodiless `unsafe fn` signature of an interface defines no code: not a site
            for line, col in interface_unsafe_signatures(path):
                want.discard((path, line, col))
        rc, out, err = run_main(["std", "--format=json"])
        got = {(s["file"], s["line"], s["col"]) for s in json.loads(out)["sites"]}
        self.assertEqual(sorted(want - got), [])
        self.assertEqual(sorted(got - want), [])

    def test_std_ffi_and_target_specific_modules(self) -> None:
        rc, out, err = run_main(["std", "--format=json"])
        doc = json.loads(out)
        files = {os.path.basename(e["file"]) for e in doc["ffi"] if e["kind"] == "extern"}
        self.assertIn("macos.charmi", files)  # a module no Linux program imports
        self.assertIn("linux.charmi", files)
        self.assertTrue(any(e["kind"] == "send_override" for e in doc["ffi"]))


# ---------------------------------------------------------------------------
# Corpus-wide and performance (full tier)


def old_walk(prog: hir.HProgram) -> set[tuple]:
    out = set()
    for fn in prog.functions:
        if fn.is_unsafe and fn.closure_of is None:
            sp = fn.name_span if fn.name_span is not None else fn.span
            origin = fn.macro_origin
            line = origin.call.line if origin is not None else sp.line
            out.add(("fn", sp.file.path if origin is None else origin.call.file.path, line))
        for b in fn.unsafe_blocks:
            origin = b.macro_origin
            if origin is not None:
                out.add(("block", origin.call.file.path, origin.call.line))
            else:
                out.add(("block", b.span.file.path, b.span.line))
    return out


def corpus_check(path: str) -> tuple[str, str]:
    """Audit one corpus program in this process: ("", "") when its sites
    contain the HIR's and equal them without comptime / pre-check sites."""
    args = audit.parse_args([path])
    diags = Diagnostics()
    choice = audit.select_target(args, diags)
    if choice.target is None:
        return ("no target", "")
    opts = audit.target_options(args, choice.target)
    res = driver.compile_file(choice.target.path, opts, diags)
    for d in diags.items:
        if d.code == "I001":
            return ("internal error: " + d.message, path)
    if res.hprog is None or diags.has_errors:
        return ("", "")  # a program that does not compile alone (needs flags): nothing to compare
    col = audit.Collector(res, args, False)
    rep = col.run()
    checked = {(s.kind, s.file, s.line) for s in rep.sites if s.checked}
    runtime = {(s.kind, s.file, s.line) for s in rep.sites if s.checked and s.instances > 0}
    old = old_walk(res.hprog)
    if not old <= checked:
        return ("missing " + repr(sorted(old - checked)[:3]), path)
    if runtime != old:
        return ("run-time sites differ " + repr(sorted(runtime ^ old)[:3]), path)
    return ("", "")


def corpus_files() -> list[str]:
    return sorted(glob.glob(os.path.join(ROOT, "tests", "run", "*.charmi")))


class CorpusTests(unittest.TestCase):
    @corpus_wide
    def test_every_run_program_audits_and_its_sites_cover_the_hir_sites(self) -> None:
        # No internal error (I001, or an exception in the audit) for any
        # program; its checked sites contain the HIR's, and are equal to
        # them without comptime-only and pre-check sites.
        files = corpus_files()
        self.assertGreater(len(files), 250)
        for path, get in each_result(corpus_check, files):
            with self.subTest(path=os.path.relpath(path, ROOT)):
                bad, _ = get()
                self.assertEqual(bad, "")


class PerformanceTests(TmpDir):
    @performance
    def test_audit_std_is_not_slower_than_the_front_end_of_test_std(self) -> None:
        from charmi0 import testrun

        class A:
            files: list[str] = []
            stdlib = None
            search_paths: list[str] = []
            target = None
            target_info = None
            opt_level = 0
            debug = False
            main_stack = None
            link_args: list[str] = []
            package_cache = None
            static = None
            llvm_libc = None
            openssl = None

        t = testrun.std_target(testrun.stdlib_dir(A()))
        opts = testrun.test_options(A(), t, None, None)
        t0 = time.process_time()
        front = driver.compile_front(t.path, opts, Diagnostics())
        front_time = time.process_time() - t0
        self.assertTrue(front.ok)
        args = audit.parse_args(["std"])
        t1 = time.process_time()
        rep, status = audit.audit_target(args, t, True, Diagnostics())
        audit_time = time.process_time() - t1
        self.assertEqual(status, 0)
        self.assertLessEqual(audit_time, 1.2 * front_time, f"audit {audit_time:.1f}s, front end {front_time:.1f}s")

    @performance
    def test_sites_scale_linearly(self) -> None:
        times = {}
        for n in (100, 1000):
            parts = ["extern \"c\" { fn abs(v: i32) i32 }\n"]
            for i in range(n):
                parts.append(f"// SAFETY: total.\npub fn site_{i}(v: i32) i32 {{ unsafe {{ abs(v) }} }}\n")
            self.write({f"s{n}.charmi": "".join(parts)})
            t0 = time.perf_counter()
            r = cli([self.path(f"s{n}.charmi"), "--format=json"], limit=6 << 30)
            times[n] = time.perf_counter() - t0
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(len(json.loads(r.stdout)["sites"]), n)
        # ten times the sites: well under 25 times the time (a quadratic walk would be ~100)
        self.assertLess(times[1000], 25 * max(times[100], 0.5), times)


if __name__ == "__main__":
    unittest.main()
