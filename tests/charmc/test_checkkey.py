"""The per-function `check` fingerprint (phase 12b part C1, D-2010): charmc/src/checkkey.charmi.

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

    CHARMC=build/dev/charmc uv run python -m unittest tests.charmc.test_checkkey
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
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
        eql = {sym for (_, sym) in before.keys if re.search(r"(^|\.)eql($|[^A-Za-z0-9_])", sym)}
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


# Struct name -> the checkkey function that keys it.
RECORDS = {"StructInfo": "struct_info", "EnumInfo": "enum_info", "InterfaceInfo": "iface_info",
           "ErrorSetInfo": "error_set_info", "ViewLayout": "view_layout"}


class FieldListTests(unittest.TestCase):
    """charmi0's SHADOWED / NOT_READ table: a new field of a type record is keyed or named as not read.  (The
    CIR's plain structs are destructured without `..` in checkkey.charmi: a new field is a compile error.)"""

    def test_every_field_is_keyed_or_named(self) -> None:
        src = os.path.join(ROOT, "charmc", "src")
        with open(os.path.join(src, "types.charmi")) as f:
            types_src = f.read()
        with open(os.path.join(src, "checkkey.charmi")) as f:
            key_src = f.read()
        header = key_src.split("\nimport ", 1)[0]
        for record, fn in RECORDS.items():
            m = re.search(r"\npub const " + record + r" = linear struct \{\n(.*?)\n\n", types_src, re.S)
            self.assertIsNotNone(m, record)
            fields = re.findall(r"^    pub (\w+):", m.group(1), re.M)
            self.assertTrue(fields, record)
            body = re.search(r"\nfn " + fn + r"\(.*?\n}\n", key_src, re.S)
            self.assertIsNotNone(body, fn)
            for field in fields:
                keyed = re.search(r"\." + field + r"\b", body.group(0))
                named = f"{record}.{field}" in header
                self.assertTrue(keyed or named, f"{record}.{field} is neither keyed in `{fn}` nor named as not read")


if __name__ == "__main__":
    unittest.main()
