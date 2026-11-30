"""The per-function `check` fingerprint: charmc/src/build/checkkey.charmi.

`CHARMI_CHECK_KEYS=FILE` makes a compile append one line `CHECKER SYMBOL KEY` per function and checker
(linearity, borrow, ranges), the key taken right before that checker runs (`-`: the function cannot be
keyed).  The tests compile a small multi-module program, edit it, and check that a key changes exactly
when the function's checker input changes:

* the same program twice: every key is the same (std's too);
* a body edit: that function's keys change, no other's (its callers keep theirs: a callee's body is not
  part of a caller's key);
* a callee's signature edit: the callee's and its callers' keys change, no other's;
* a struct's attribute changed in another module: the keys of the functions that use it change;
* a std function edited (a copy of std via `CHARMI_STDLIB`): that function's keys change;
* an edit to an unrelated function, a comment between functions or anything that shifts a function down
  the file: no other key changes (spans inside a function are keyed relative to its start);
* every field of the type records the key walks (types.charmi's linear structs) is keyed or named as
  not read in checkkey.charmi's module comment.

The `check` cache (part C2, checkcache.charmi) stores what each checker did to a function under its
key and replays it; `CacheTests` compile with a private `XDG_CACHE_HOME` and read the counters
`check_hits` / `check_misses` of `CHARMI_PHASE_TIMES`:

* a second compile of the same program replays every function; an edit misses exactly the functions
  whose keys changed;
* what a hit replays (linearity's errdefer rewrite, ranges' proven flags) gives the same IR as a check
  (`--emit-llvm` with `CHARMI_CACHE_ONLY=check` against `CHARMI_NO_CACHE=1`);
* `CHARMI_CHECK_VERIFY=1` checks every hit again and agrees; a corrupt pack is a miss;
* a function whose check reported anything is not stored: its report comes back on every compile;
* an accessor's body edited (range analysis reads it) misses its callers' ranges checks: a
  cached proof of `b.as_slice()[i]` under `i < b.len()` is P0001 once `len` returns another field or
  is no accessor.

    CHARMC=build/dev/charmc uv run python -m unittest tests.charmc.test_checkkey
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import json
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 300.0
CHECKERS = ("linearity", "borrow", "ranges")

MAIN = """import util
import res

extern "c" {
    fn printf(fmt: *u8, ...) i32
}

pub fn report(n: i32) void {
    unsafe { printf("%d\\n".ptr, n) }
}

pub fn main() i32 {
    let x = util.leaf(2)
    let r = res.make()
    report(x +% util.other(1) +% res.value(&r))
    0
}
"""
UTIL = """// util: two leaves
pub fn leaf(x: i32) i32 { x *% 2 }

pub fn other(x: i32) i32 {
    let y = x +% 1
    y *% 3
}
"""
RES = """pub const R = struct { pub v: i32 }

pub fn make() R { R { v: 1 } }

pub fn value(r: &R) i32 { r.v }
"""
FILES = {"main.charmi": MAIN, "util.charmi": UTIL, "res.charmi": RES}

# User functions by their name in a symbol (the symbol of `util.leaf` contains `leaf`, ...).
USER = ("main", "report", "leaf", "other", "make", "value")


class Keys:
    """The keys of one compile: {(checker, symbol): key}."""

    def __init__(self, text: str) -> None:
        self.keys: dict[tuple[str, str], str] = {}
        for line in text.splitlines():
            parts = line.split()
            self.keys[(parts[0], parts[1])] = parts[2]

    def user(self, name: str) -> dict[tuple[str, str], str]:
        """The keys of the user function `name` (one symbol, three checkers)."""
        pat = re.compile(r"(^|[^A-Za-z0-9_])" + re.escape(name) + r"($|[^A-Za-z0-9_])")
        found = {k: v for k, v in self.keys.items() if pat.search(k[1]) and _user_symbol(k[1])}
        return found

    def changed(self, other: "Keys") -> set[str]:
        """The symbols whose key differs in `other` (or is missing there)."""
        return {sym for (chk, sym), key in self.keys.items() if other.keys.get((chk, sym)) != key}


def _user_symbol(sym: str) -> bool:
    """A symbol of the program's own modules (`main`, `charmi.util:util.leaf`), not of std's."""
    return "std." not in sym.split(":")[0]


class Lab:
    def __init__(self, test: unittest.TestCase, files: dict[str, str] | None = None) -> None:
        self.dir = tempfile.mkdtemp(prefix="checkkey-")
        test.addCleanup(shutil.rmtree, self.dir, True)
        self.test = test
        self.std = os.environ.get("CHARMI_STDLIB") or os.path.join(ROOT, "std")
        self.write(files if files is not None else FILES)

    def write(self, files: dict[str, str]) -> None:
        for rel, text in files.items():
            with open(os.path.join(self.dir, rel), "w") as f:
                f.write(text)

    def keys(self) -> Keys:
        out = os.path.join(self.dir, "keys.txt")
        if os.path.exists(out):
            os.remove(out)
        env = dict(os.environ, CHARMI_CHECK_KEYS=out, CHARMI_NO_CACHE="1", CHARMI_STDLIB=self.std)
        r = subprocess.run(_compiler.command() + ["check", "main.charmi"], cwd=self.dir, env=env,
                           capture_output=True, text=True, timeout=TIMEOUT)
        self.test.assertTrue(os.path.exists(out), f"no keys written:\n{r.stderr}")
        with open(out) as f:
            return Keys(f.read())


class FingerprintTests(unittest.TestCase):
    def assert_changed(self, before: Keys, after: Keys, names: tuple[str, ...]) -> None:
        """Exactly the user functions `names` changed key (each under all three checkers); std unchanged."""
        changed = before.changed(after)
        for name in USER:
            syms = {sym for (_, sym) in before.user(name)}
            self.assertTrue(syms, f"no key for {name}: {sorted(before.keys)[:20]}")
            if name in names:
                self.assertTrue(syms <= changed, f"{name} kept its key")
            else:
                self.assertFalse(syms & changed, f"{name} changed its key")
        user_syms = {sym for name in USER for (_, sym) in before.user(name)}
        self.assertEqual(changed - user_syms, set(), "a function outside the edit changed its key")

    def test_dump_format_and_every_checker(self) -> None:
        keys = Lab(self).keys()
        for name in USER:
            got = keys.user(name)
            self.assertEqual(sorted(chk for chk, _ in got), sorted(CHECKERS), name)
            for key in got.values():
                self.assertRegex(key, r"^[0-9a-f]{64}$")

    def test_same_program_same_keys(self) -> None:
        lab = Lab(self)
        self.assertEqual(lab.keys().keys, lab.keys().keys)

    def test_body_edit_changes_only_that_function(self) -> None:
        lab = Lab(self)
        before = lab.keys()
        lab.write({"util.charmi": UTIL.replace("x *% 2", "x *% 5")})
        self.assert_changed(before, lab.keys(), ("leaf",))

    def test_comment_inside_a_function_changes_only_that_function(self) -> None:
        lab = Lab(self)
        before = lab.keys()
        lab.write({"util.charmi": UTIL.replace("    let y = x +% 1\n", "    // one more\n    let y = x +% 1\n")})
        self.assert_changed(before, lab.keys(), ("other",))

    def test_signature_edit_changes_its_callers(self) -> None:
        lab = Lab(self)
        before = lab.keys()
        lab.write({"util.charmi": UTIL.replace("pub fn leaf(x: i32) i32 { x *% 2 }",
                                               "pub fn leaf(x: u8) i32 { (x as i32) *% 2 }"),
                   "main.charmi": MAIN.replace("util.leaf(2)", "util.leaf(2u8)")})
        # `main`'s text changed too; `report` and the rest keep theirs.
        self.assert_changed(before, lab.keys(), ("leaf", "main"))

    def test_callee_parameter_type_edit_changes_its_callers(self) -> None:
        # Only util.charmi changes: `main`'s text is the same, the callee's header in its key is not.
        two = UTIL.replace("pub fn other(x: i32) i32 {", "pub fn other(x: i32, z: i32) i32 {")
        lab = Lab(self, {"main.charmi": MAIN.replace("util.other(1)", "util.other(1, 0)"), "util.charmi": two,
                         "res.charmi": RES})
        before = lab.keys()
        lab.write({"util.charmi": two.replace("z: i32", "z: i64")})
        self.assert_changed(before, lab.keys(), ("other", "main"))

    def test_struct_attribute_edit_in_another_module_changes_its_users(self) -> None:
        lab = Lab(self)
        before = lab.keys()
        # `make` and `value` (in res) and `main` (in main.charmi, unchanged text) see R's structure.
        lab.write({"res.charmi": RES.replace("pub const R = struct", "pub const R = @repr(c) struct")})
        self.assert_changed(before, lab.keys(), ("make", "value", "main"))

    def test_unrelated_edit_and_shifts_change_nothing_else(self) -> None:
        lab = Lab(self)
        before = lab.keys()
        # A comment between functions and a longer first function shift `other` down the file.
        lab.write({"util.charmi": UTIL.replace("// util: two leaves\n", "// util: two leaves\n// and more\n\n")})
        self.assert_changed(before, lab.keys(), ())
        lab.write({"util.charmi": UTIL.replace("x *% 2", "x *% 2 +% 0")})
        self.assert_changed(before, lab.keys(), ("leaf",))

    def test_unrelated_additions_keep_the_keys(self) -> None:
        # New types and closures in a module compiled before the others renumber `TypeId`s and the
        # program-wide closure counter (`{closure#N}`); neither is keyed, so no other function moves.
        cl = UTIL + "\npub fn twice(x: i32) i32 {\n    let f = fn |x| (y: i32) i32 { x +% y }\n    f(x)\n}\n"
        prog = MAIN.replace("report(x +%", "report(util.twice(x) +%")
        lab = Lab(self, {"main.charmi": prog, "util.charmi": cl, "res.charmi": RES})
        before = lab.keys()
        extra = ("const Extra = struct { a: u64, b: bool }\n\n"
                 "fn extra(n: u64) u64 {\n    let e = Extra { a: n, b: true }\n"
                 "    let g = fn |e| (k: u64) u64 { e.a +% k }\n    g(1)\n}\n\n")
        lab.write({"main.charmi": prog.replace("pub fn report", extra + "pub fn report").replace(
            "    0\n}\n", "    let _ = extra(1)\n    0\n}\n")})
        after = lab.keys()
        # `twice`'s closure is renumbered (`{closure#N}` counts over the program): its symbol may
        # change, its key must not (the cache finds entries by key, never by symbol).
        def closure_keys(keys: Keys) -> dict[str, str]:
            return {chk: key for (chk, sym), key in keys.keys.items() if "twice.{closure#" in sym}
        self.assertEqual(sorted(closure_keys(before)), sorted(CHECKERS))
        self.assertEqual(closure_keys(before), closure_keys(after))
        changed = {s for s in before.changed(after) if "{closure#" not in s}
        main_syms = {sym for (_, sym) in before.user("main")}
        self.assertTrue(main_syms <= changed, "main kept its key")
        self.assertEqual(changed - main_syms, set(), "an unrelated addition changed other keys")

    def test_types_of_one_shape_keep_their_identity(self) -> None:
        # Review of C2: two closures of one shape have one structural digest; an instance that gets the same
        # closure twice (`same(C1, C1)`) and one that gets two (`same(C1, C2)`) have the same text and the
        # same digests, but the checkers compare `TypeId`s, so their keys must differ.
        # (The instances also differ in what else the key holds; this guards the outcome, not only the
        # part numbers.)
        prog = ("pub fn same(comptime T: type, comptime G: type, t: &T, g: &G) i32 { 1 }\n\n"
                "pub fn main() i32 {\n    let a = fn || () i32 { 1 }\n    let b = fn || () i32 { 2 }\n"
                "    let t = (a, 1)\n    same(&t, &t.0) +% same(&t, &b)\n}\n")
        keys = Lab(self, {"main.charmi": prog}).keys()
        inst = {}
        for (chk, sym), key in keys.keys.items():
            if ".same(" in sym and "precheck" not in sym:
                inst.setdefault(sym, {})[chk] = key
        self.assertEqual(len(inst), 2, sorted(keys.keys))
        one, two = inst.values()
        for chk in CHECKERS:
            self.assertNotEqual(one[chk], two[chk], chk)

    def test_thread_entries_are_keyed(self) -> None:
        # The stack size of a spawn is a `thread_entries` field of the spawned entry function: changing
        # it at the call changes that entry's keys (std's `Packet(F).run` instance), not only the caller's.
        prog = ("import std.heap\nimport std.thread\n\n"
                "fn work() u64 {\n    match thread.spawn(heap.page(), 65536, fn || () u64 { 7 }) {\n"
                "        Ok(h) => h.join(),\n        Err((_, f)) => f(),\n    }\n}\n\n"
                "pub fn main() i32 {\n    if work() == 7 { 0 } else { 1 }\n}\n")
        lab = Lab(self, {"main.charmi": prog})
        before = lab.keys()
        lab.write({"main.charmi": prog.replace("65536", "131072")})
        changed = before.changed(lab.keys())
        others = {s for s in changed if not re.search(r"(^|[^A-Za-z0-9_])work($|[^A-Za-z0-9_])", s)}
        self.assertTrue(others, f"only `work` changed: {sorted(changed)}")

    def test_not_send_changes_its_users(self) -> None:
        lab = Lab(self)
        before = lab.keys()
        lab.write({"res.charmi": RES.replace("pub const R = struct", "pub const R = @not_send struct")})
        self.assert_changed(before, lab.keys(), ("make", "value", "main"))

    def test_macro_edit_changes_its_callers(self) -> None:
        # The expansion's tokens are spans in the macro's module (keyed absolutely), its link by content.
        mac = ("pub fn ensure(comptime cond: Ast(.Expr), comptime err: Ast(.Expr)) Tokens {\n"
               "    return quote { if not ($cond) { return Err($err) } }\n}\n")
        util = UTIL + "\n" + mac + "\npub fn checked(x: u32) !u32 {\n    ensure({ x > 0 }, { error.Zero })\n    Ok(x)\n}\n"
        prog = MAIN.replace("    0\n}\n", "    let _ = match util.checked(3) { Ok(v) => v, Err(_) => 0u32 }\n    0\n}\n")
        lab = Lab(self, {"main.charmi": prog, "util.charmi": util, "res.charmi": RES})
        before = lab.keys()
        checked = {sym for (_, sym) in before.user("checked")}
        self.assertTrue(checked, sorted(before.keys)[:40])
        lab.write({"util.charmi": util.replace("    return quote {", "    // the guard\n    return quote {")})
        changed = before.changed(lab.keys())
        self.assertTrue(checked <= changed, "the macro's caller kept its key")
        for name in ("leaf", "main", "report", "make", "value"):
            self.assertFalse({sym for (_, sym) in before.user(name)} & changed, name)

    def test_moved_std_keeps_every_key(self) -> None:
        # Spans of std are keyed by value path (`<std>/...`), not by where std lies: a std copied
        # elsewhere gives the same keys, and borrow_fn's `in_std_file` still sees std.
        std = os.environ.get("CHARMI_STDLIB") or os.path.join(ROOT, "std")
        copy = tempfile.mkdtemp(prefix="checkkey-std-")
        self.addCleanup(shutil.rmtree, copy, True)
        shutil.copytree(std, os.path.join(copy, "std"))
        prog = MAIN.replace("import res\n", "import res\nimport std.mem\n").replace(
            "    0\n}\n", "    if mem.eql(u8, \"a\", \"b\") { return 1 }\n    0\n}\n")
        lab = Lab(self, dict(FILES, **{"main.charmi": prog}))
        before = lab.keys()
        lab.std = os.path.join(copy, "std")
        self.assertEqual(before.keys, lab.keys().keys)

    def test_std_edit_changes_the_std_function(self) -> None:
        std = os.environ.get("CHARMI_STDLIB") or os.path.join(ROOT, "std")
        copy = tempfile.mkdtemp(prefix="checkkey-std-")
        self.addCleanup(shutil.rmtree, copy, True)
        dst = os.path.join(copy, "std")
        shutil.copytree(std, dst)
        prog = MAIN.replace("import res\n", "import res\nimport std.mem\n").replace(
            "    0\n}\n", "    if mem.eql(u8, \"a\", \"b\") { return 1 }\n    0\n}\n")
        lab = Lab(self, dict(FILES, **{"main.charmi": prog}))
        lab.std = dst
        before = lab.keys()
        eql = {sym for (_, sym) in before.keys if re.search(r"\bstd\.mem\.eql($|[^A-Za-z0-9_])", sym)}
        self.assertTrue(eql, "no key for std.mem.eql")
        path = os.path.join(dst, "mem.charmi")
        with open(path) as f:
            text = f.read()
        m = re.search(r"\npub fn eql\([^\n]*\{\n", text)
        self.assertIsNotNone(m)
        with open(path, "w") as f:
            f.write(text[:m.end()] + "    // edited\n" + text[m.end():])
        after = lab.keys()
        changed = before.changed(after)
        self.assertTrue(eql <= changed, "std.mem.eql kept its key")
        for name in USER:
            self.assertFalse({sym for (_, sym) in before.user(name)} & changed, name)


class Cached:
    """One compile with the cache on: exit status, stderr and the `check_*` counters."""

    def __init__(self, rc: int, err: str, counters: dict[str, int]) -> None:
        self.rc = rc
        self.err = err
        self.hits = counters.get("check_hits", 0)
        self.misses = counters.get("check_misses", 0)


class CacheLab(Lab):
    def __init__(self, test: unittest.TestCase, files: dict[str, str] | None = None) -> None:
        super().__init__(test, files)
        self.xdg = os.path.join(self.dir, "xdg")
        self.runs = 0

    def run(self, args: list[str], cache: bool = True, extra: dict[str, str] | None = None) -> Cached:
        self.runs += 1
        times = os.path.join(self.dir, f"times-{self.runs}.jsonl")
        env = dict(os.environ, XDG_CACHE_HOME=self.xdg, CHARMI_STDLIB=self.std, CHARMI_PHASE_TIMES=times,
                   CHARMI_CACHE_ONLY="check")
        for var in ("CHARMI_NO_CACHE", "CHARMI_CHECK_VERIFY", "CHARMI_CHECK_KEYS"):
            env.pop(var, None)
        if not cache:
            env["CHARMI_NO_CACHE"] = "1"
        env.update(extra or {})
        r = subprocess.run(_compiler.command() + args, cwd=self.dir, env=env, capture_output=True, text=True,
                           timeout=TIMEOUT)
        counters: dict[str, int] = {}
        if os.path.exists(times):
            with open(times) as f:
                counters = json.loads(f.read().strip().split("\n")[-1]).get("counters", {})
        return Cached(r.returncode, r.stderr, counters)

    def check(self, **kw) -> Cached:
        return self.run(["check", "main.charmi", "--error-format=short"], **kw)

    def packs(self) -> list[str]:
        top = os.path.join(self.xdg, "charmi", "check")
        return [os.path.join(d, n) for d, _, names in os.walk(top) for n in names if n.endswith(".entry")]


ACC_BUF = """pub const Buf = struct {
    pub items: []i32,
    pub n: usize,

    pub fn len(self: &Self) usize { self.items.len }

    pub fn as_slice(self: &Self) []i32 { self.items }
}
"""

ACC_MAIN = """import buf

pub fn get(b: &buf.Buf, i: usize) i32 {
    if i < b.len() { b.as_slice()[i] } else { 0 }
}

pub fn main() i32 { 0 }
"""


class CacheTests(unittest.TestCase):
    def test_second_compile_replays_every_function(self) -> None:
        lab = CacheLab(self)
        first = lab.check()
        self.assertEqual(first.rc, 0, first.err)
        self.assertEqual(first.hits, 0)
        self.assertGreaterEqual(first.misses, 2 * len(USER))  # linearity and ranges; borrow_fn is not cached
        self.assertEqual(len(lab.packs()), 1)
        second = lab.check()
        self.assertEqual((second.rc, second.err), (0, first.err))
        self.assertEqual((second.hits, second.misses), (first.misses, 0))

    def test_an_edit_misses_exactly_the_changed_keys(self) -> None:
        lab = CacheLab(self)
        lab.check()
        before = lab.keys()
        lab.write({"util.charmi": UTIL.replace("x *% 2", "x *% 5")})
        changed = len([1 for (chk, sym), key in lab.keys().keys.items() if before.keys.get((chk, sym)) != key])
        self.assertEqual(changed, 3)
        warm = lab.check()
        self.assertEqual(warm.rc, 0, warm.err)
        # borrow_fn is keyed but not cached: it reads its callees' inferred escape summaries.
        self.assertEqual(warm.misses, changed - 1)
        self.assertGreater(warm.hits, 0)
        # Undone: the edit's records were kept beside the new ones, the original ones carried over.
        lab.write({"util.charmi": UTIL})
        self.assertEqual(lab.check().misses, 0)

    def test_replayed_rewrites_give_the_same_ir(self) -> None:
        # errdefer markers (linearity's rewrite) and proven index / arithmetic operations (ranges' flags).
        for rel in ("tests/run/errdefer_exits.charmi", "tests/run/for_ranges.charmi", "examples/12_closures.charmi"):
            lab = CacheLab(self, {})
            shutil.copy(os.path.join(ROOT, rel), os.path.join(lab.dir, "main.charmi"))

            def ir(name: str, **kw) -> tuple[Cached, str]:
                # -g: debug info describes every type codegen meets (a hit skips the checkers' interning).
                out = os.path.join(lab.dir, name)
                r = lab.run(["build", "main.charmi", "-g", "-o", out, "--emit-llvm=" + out + ".ll"], **kw)
                with open(out + ".ll") as f:
                    return r, f.read()
            cold, cold_ir = ir("cold")
            warm, warm_ir = ir("warm")
            off, off_ir = ir("off", cache=False)
            self.assertEqual(cold.rc, 0, rel + cold.err)
            self.assertGreater(warm.hits, 0, rel)
            self.assertEqual(warm.misses, 0, rel)
            self.assertEqual(warm_ir, off_ir, rel)
            self.assertEqual(cold_ir, off_ir, rel)

    def test_an_accessor_body_edit_misses_its_callers(self) -> None:
        for body in ("self.n", "self.items.len +% 0"):  # another field; not an accessor
            lab = CacheLab(self, {"main.charmi": ACC_MAIN, "buf.charmi": ACC_BUF})
            first = lab.check()
            self.assertEqual(first.rc, 0, first.err)
            lab.write({"buf.charmi": ACC_BUF.replace("self.items.len }", body + " }")})
            edited = lab.check()
            self.assertEqual(edited.rc, 1, body + edited.err)
            self.assertIn("P0001", edited.err, body)
            self.assertIn("main.charmi:4:", edited.err, body)

    def test_a_callee_write_edit_misses_its_callers(self) -> None:
        # `bump` writes only `n`, so `get` keeps `i < b.items.len` across the call; once `bump` writes `items`
        # the fact dies and the cached "proven" index must not be replayed.
        buf = "pub const Buf = struct { pub items: []i32, pub n: usize }\n\npub fn bump(b: &mut Buf) void { b.n = b.n +% 1 }\n"
        main = ("import buf\n\npub fn get(b: &mut buf.Buf, i: usize) i32 {\n"
                "    if i < b.items.len {\n        buf.bump(b)\n        b.items[i]\n    } else { 0 }\n}\n\n"
                "pub fn main() i32 { 0 }\n")
        lab = CacheLab(self, {"main.charmi": main, "buf.charmi": buf})
        first = lab.check()
        self.assertEqual(first.rc, 0, first.err)
        self.assertEqual(lab.check().misses, 0)
        lab.write({"buf.charmi": buf.replace("b.n = b.n +% 1", "b.items = b.items")})
        edited = lab.check()
        self.assertEqual(edited.rc, 1, edited.err)
        self.assertIn("P0001", edited.err)

    def test_verify_agrees_with_every_hit(self) -> None:
        lab = CacheLab(self)
        lab.check()
        v = lab.check(extra={"CHARMI_CHECK_VERIFY": "1"})
        self.assertEqual(v.rc, 0, v.err)
        self.assertNotIn("I0001", v.err)
        self.assertEqual(v.hits, 0)

    def test_a_corrupt_pack_is_a_miss(self) -> None:
        lab = CacheLab(self)
        first = lab.check()
        [pack] = lab.packs()
        with open(pack, "r+b") as f:
            f.seek(-10, os.SEEK_END)
            f.write(b"\xff" * 4)
        again = lab.check()
        self.assertEqual((again.rc, again.hits, again.misses), (0, 0, first.misses))

    def test_a_reported_check_is_not_stored(self) -> None:
        # `value` leaks a linear value: L0001 on every compile, the other functions replayed.
        res = RES.replace("pub const R = struct", "pub const R = linear struct").replace(
            "pub fn value(r: &R) i32 { r.v }",
            "pub fn value(r: &R) i32 { r.v }\n\npub fn drop(r: R) void { let R { v: _ } = r }\n\n"
            "pub fn leak() i32 {\n    let r = make()\n    1\n}\n")
        prog = MAIN.replace("    report(", "    res.drop(r)\n    let _ = res.leak()\n    report(").replace(
            "res.value(&r))", "0)")
        prog = prog.replace("    let r = res.make()\n", "    let r = res.make()\n    let _ = res.value(&r)\n")
        lab = CacheLab(self, {"main.charmi": prog, "util.charmi": UTIL, "res.charmi": res})
        first = lab.check()
        self.assertEqual(first.rc, 1)
        self.assertIn("L0001", first.err)
        second = lab.check()
        self.assertEqual((second.rc, second.err), (first.rc, first.err))
        self.assertGreater(second.hits, 0)
        self.assertGreaterEqual(second.misses, 1)


# Struct name -> the checkkey function that keys it.
RECORDS = {"StructInfo": "struct_info", "EnumInfo": "enum_info", "InterfaceInfo": "iface_info",
           "ErrorSetInfo": "error_set_info", "ViewLayout": "view_layout"}


class FieldListTests(unittest.TestCase):
    """The Python compiler's SHADOWED / NOT_READ table: a new field of a type record is keyed or named as not read.  (The
    CIR's plain structs are destructured without `..` in checkkey.charmi: a new field is a compile error.)"""

    def test_every_field_is_keyed_or_named(self) -> None:
        src = os.path.join(ROOT, "charmc", "src")
        with open(os.path.join(src, "sema", "types.charmi")) as f:
            types_src = f.read()
        with open(os.path.join(src, "build", "checkkey.charmi")) as f:
            key_src = f.read()
        header = key_src.split("\nimport ", 1)[0]
        for record, fn in RECORDS.items():
            m = re.search(r"\npub const " + record + r" = linear struct \{\n(.*?)\n\n", types_src, re.S)
            self.assertIsNotNone(m, record)
            fields = re.findall(r"^    pub (?:mut )?(\w+):", m.group(1), re.M)
            self.assertTrue(fields, record)
            body = re.search(r"\nfn " + fn + r"\(.*?\n}\n", key_src, re.S)
            self.assertIsNotNone(body, fn)
            for field in fields:
                keyed = re.search(r"\." + field + r"\b", body.group(0))
                named = f"{record}.{field}" in header
                self.assertTrue(keyed or named, f"{record}.{field} is neither keyed in `{fn}` nor named as not read")

    def test_destructurings_name_every_field(self) -> None:
        # Every `let S { ... } = ...` in checkkey.charmi names exactly the fields of S (none missing, no
        # `..`), and every CIR struct a checker reads of an instruction, operand or function is
        # destructured that way, so a new field is a compile error in the walk (or a failure here).
        src = os.path.join(ROOT, "charmc", "src")
        structs: dict[str, list[str]] = {}
        for mod, stage in (("cir", "middle"), ("types", "sema")):
            with open(os.path.join(src, stage, mod + ".charmi")) as f:
                text = f.read()
            lines = text.split("\n")
            for i, line in enumerate(lines):
                m = re.match(r"pub const (\w+) = (?:linear )?struct \{(.*)$", line)
                if not m:
                    continue
                if m.group(2).endswith("}"):  # `pub const Use = struct { pub operand: Operand }`
                    body = [m.group(2)]
                else:
                    body = lines[i + 1:lines.index("}", i)]
                structs[f"{mod}.{m.group(1)}"] = [f for b in body for f in re.findall(r"^\s*pub (\w+):", b)]
        with open(os.path.join(src, "build", "checkkey.charmi")) as f:
            key_src = re.sub(r"//[^\n]*", "", f.read())
        seen = set()
        for m in re.finditer(r"\blet (?:(cir|types)\.)?([A-Z]\w*) \{(.*?)\} = ", key_src, re.S):
            mod = m.group(1) or ("cir" if f"cir.{m.group(2)}" in structs else "local")
            name = f"{mod}.{m.group(2)}"
            if name not in structs:
                continue
            self.assertNotIn("..", m.group(3), name)
            named = re.findall(r"(\w+)\s*(?::\s*\w+)?\s*(?:,|$)", m.group(3).strip())
            self.assertEqual(sorted(named), sorted(structs[name]), f"{name}: destructured fields")
            seen.add(name)
        required = {"cir.Const", "cir.ExternFn", "cir.OpSite", "cir.BoundsSite", "cir.ViewSlot", "cir.Ref",
                    "cir.RawAddr", "cir.BinOp", "cir.UnOp", "cir.Cast", "cir.BitCast", "cir.MakeStruct",
                    "cir.MakeAggregate", "cir.RepeatArray", "cir.MakeSlice", "cir.MakeEnum", "cir.IndexRef",
                    "cir.OverflowOp", "cir.TakeElem", "cir.MakeView", "cir.ViewConst", "cir.Upcast",
                    "cir.Intrinsic", "cir.VectorOp", "cir.Assign", "cir.Call", "cir.StorageLive",
                    "cir.StorageDead", "cir.Discard", "cir.Destructure", "cir.WildSpan", "cir.IterEnd",
                    "cir.Forget", "cir.ErrDeferBegin", "cir.ErrDeferEnd", "cir.Goto", "cir.Branch",
                    "cir.Return", "cir.Unreachable", "cir.BasicBlock", "cir.Local", "cir.Function",
                    "cir.ThreadEntry", "types.ClosureInfo", "types.StructField", "types.ErrorSource",
                    "types.EnumVariant", "types.InterfaceMember", "types.ParamInfo"}
        self.assertEqual(required - seen, set(), "not destructured in checkkey.charmi")


if __name__ == "__main__":
    unittest.main()
