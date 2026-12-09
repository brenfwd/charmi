"""Lazy checking of std and dependency function bodies (and `--all` full mode).

Verifies that:
- Errors in unreached `std` and dependency functions are skipped in default
  (lazy) mode, while directly or transitively reached ones are reported.
- `--all` checks every loaded std/dependency body and does not collide with
  a prior lazy check in the build cache.
- User package functions (including uncalled helpers) are still checked eagerly.
- Reachability via function values, `dyn` vtables, and comptime evaluation
  triggers checking of the referenced std function.
- Checking a `std` file directly as the entry module checks its own bodies
  eagerly.
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests.charmc.test_charmi_cmd import CharmiTest  # noqa: E402

STD_DIR = os.path.join(ROOT, "std")

PROBE_STD = """pub const I = interface {
    fn m(self: &Self) i32
}

pub const S = struct {
    pub x: i32,

    pub fn m(self: &Self) i32 {
        "bad_vtable"
    }
}

pub fn ok_fn() i32 {
    42
}

pub fn broken_direct() i32 {
    "bad_direct"
}

pub fn calls_broken() i32 {
    broken_direct()
}

pub fn broken_fn_val() i32 {
    "bad_fn_val"
}

pub fn broken_comptime() i32 {
    "bad_ct"
}
"""


class LazyStdTests(CharmiTest):
    def make_std_overlay(self, extra_files: dict[str, str]) -> str:
        dst = os.path.join(self.tmp, "std_overlay")
        os.makedirs(dst, exist_ok=True)
        for name in os.listdir(STD_DIR):
            os.symlink(os.path.join(STD_DIR, name), os.path.join(dst, name))
        for rel, content in extra_files.items():
            path = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
        return dst

    def write(self, rel: str, text: str) -> str:
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_unreached_std_skipped_reached_and_all_reported(self) -> None:
        stdlib = self.make_std_overlay({"lazyprobe.charmi": PROBE_STD})
        ok_prog = self.write(
            "ok.charmi",
            "import std.lazyprobe\npub fn main() i32 { lazyprobe.ok_fn() }\n",
        )
        # Lazy mode skips unreached broken functions in std.lazyprobe.
        r = self.charmi("check", "--stdlib", stdlib, ok_prog)
        self.assertEqual(r.returncode, 0, r.stderr)

        # `--all` on the exact same file & cache must NOT hit the lazy cache entry
        # and must report the errors in unreached std functions.
        r_all = self.charmi("check", "--all", "--stdlib", stdlib, ok_prog)
        self.assertNotEqual(r_all.returncode, 0, "expected --all to reject unreached std errors")
        self.assertIn("T0001", r_all.stderr)
        self.assertIn("lazyprobe.charmi", r_all.stderr)

        # Direct call to broken std function is reported in lazy mode.
        direct = self.write(
            "direct.charmi",
            "import std.lazyprobe\npub fn main() i32 { lazyprobe.broken_direct() }\n",
        )
        r_dir = self.charmi("check", "--stdlib", stdlib, direct)
        self.assertNotEqual(r_dir.returncode, 0)
        self.assertIn("T0001", r_dir.stderr)
        self.assertIn("lazyprobe.charmi", r_dir.stderr)

        # Transitive call (main -> calls_broken -> broken_direct) is reported in lazy mode.
        trans = self.write(
            "trans.charmi",
            "import std.lazyprobe\npub fn main() i32 { lazyprobe.calls_broken() }\n",
        )
        r_tr = self.charmi("check", "--stdlib", stdlib, trans)
        self.assertNotEqual(r_tr.returncode, 0)
        self.assertIn("T0001", r_tr.stderr)
        self.assertIn("lazyprobe.charmi", r_tr.stderr)

    def test_fn_value_vtable_and_comptime_reachability(self) -> None:
        stdlib = self.make_std_overlay({"lazyprobe.charmi": PROBE_STD})

        fn_val = self.write(
            "fn_val.charmi",
            "import std.lazyprobe\npub fn main() i32 { let f = lazyprobe.broken_fn_val\n f() }\n",
        )
        r1 = self.charmi("check", "--stdlib", stdlib, fn_val)
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("T0001", r1.stderr)

        vtable = self.write(
            "vtable.charmi",
            "import std.lazyprobe\n"
            "fn call_i(v: dyn lazyprobe.I) i32 { v.m() }\n"
            "pub fn main() i32 { let s = lazyprobe.S { x: 1 }\n call_i(dyn lazyprobe.I(&s)) }\n",
        )
        r2 = self.charmi("check", "--stdlib", stdlib, vtable)
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("T0001", r2.stderr)

        ct = self.write(
            "ct.charmi",
            "import std.lazyprobe\n"
            "const X: i32 = lazyprobe.broken_comptime()\n"
            "pub fn main() i32 { X }\n",
        )
        r3 = self.charmi("check", "--stdlib", stdlib, ct)
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("T0001", r3.stderr)

    def test_dep_lazy_and_user_package_eager(self) -> None:
        self.write("dep/charmi.toml", '[package]\nname = "dep"\nversion = "0.1.0"\n')
        self.write(
            "dep/src/lib.charmi",
            'pub fn ok() i32 { 7 }\npub fn broken() i32 { "bad_dep" }\n',
        )
        self.write(
            "app/charmi.toml",
            '[package]\nname = "app"\nversion = "0.1.0"\n\n[dependencies]\ndep = { path = "../dep" }\n',
        )
        app_dir = os.path.join(self.work, "app")

        # User package helper (even uncalled) is checked eagerly.
        self.write(
            "app/src/main.charmi",
            'import dep.lib\nfn uncalled_user_helper() i32 { "bad_user" }\npub fn main() i32 { lib.ok() }\n',
        )
        r_user = self.charmi("check", "--stdlib", STD_DIR, cwd=app_dir)
        self.assertNotEqual(r_user.returncode, 0)
        self.assertIn("T0001", r_user.stderr)
        self.assertIn("main.charmi", r_user.stderr)

        # Without the broken user helper, unreached dep.broken is skipped in lazy mode.
        self.write(
            "app/src/main.charmi",
            "import dep.lib\npub fn main() i32 { lib.ok() }\n",
        )
        r_ok = self.charmi("check", "--stdlib", STD_DIR, cwd=app_dir)
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)

        # `--all` checks dep.broken too (and does not hit the lazy cache).
        r_all = self.charmi("check", "--all", "--stdlib", STD_DIR, cwd=app_dir)
        self.assertNotEqual(r_all.returncode, 0)
        self.assertIn("T0001", r_all.stderr)
        self.assertIn("lib.charmi", r_all.stderr)

    def test_checking_std_entry_directly_is_eager(self) -> None:
        stdlib = self.make_std_overlay({"lazyprobe.charmi": PROBE_STD})
        r = self.charmi("check", "--stdlib", stdlib, os.path.join(stdlib, "lazyprobe.charmi"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("T0001", r.stderr)
        self.assertIn("lazyprobe.charmi", r.stderr)

    def test_audit_uses_full_mode(self) -> None:
        stdlib = self.make_std_overlay({"lazyprobe.charmi": PROBE_STD})
        ok_prog = self.write(
            "ok_audit.charmi",
            "import std.lazyprobe\npub fn main() i32 { lazyprobe.ok_fn() }\n",
        )
        r = self.charmi("audit", "--stdlib", stdlib, ok_prog)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("T0001", r.stderr)
        self.assertIn("lazyprobe.charmi", r.stderr)


if __name__ == "__main__":
    unittest.main()
