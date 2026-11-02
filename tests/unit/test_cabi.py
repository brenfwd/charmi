"""Phase 6a: the C ABI of structs by value (charmi0/cabi.py; spec 7.2, 8.3;
decisions D-334).

``ClangTests`` writes small header-free C files and the equivalent Charmi
`extern "c"` declarations for ~40 shapes (1-4 `i8` / `i32` / `i64` / `f32` /
`f64` mixes, pointers, `bool`, 16 / 17 / 24 / 32 bytes, packed, nested,
unions, arrays of floats and bytes) and for register exhaustion on x86-64,
compiles the C with ``clang -S -emit-llvm`` for x86-64 and AArch64 Linux
(no sysroot needed) and checks that charmi0's declaration of each function
has clang's lowered signature, normalized: parameter names, ``noundef``
and ``sret``'s extra attributes dropped, named struct types written
``%named``.  ``ClassifyTests`` checks a few classifications directly and
that the classifier is bounded on large and deep types.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from charmi0 import cabi, driver, targets  # noqa: E402
from charmi0 import types as T  # noqa: E402
from charmi0.diagnostics import Diagnostics  # noqa: E402

TRIPLES = (("x86_64-unknown-linux-gnu", "x86_64-linux-gnu"), ("aarch64-unknown-linux-gnu", "aarch64-linux-gnu"))

# Field type -> (C spelling, Charmi spelling).  An array is `NAME[N]`.
SCALARS = {
    "i8": ("signed char", "i8"), "u8": ("unsigned char", "u8"), "i16": ("short", "i16"), "i32": ("int", "i32"),
    "i64": ("long", "i64"), "f32": ("float", "f32"), "f64": ("double", "f64"), "ptr": ("void *", "*u8"),
    "bool": ("_Bool", "bool"), "i128": ("__int128", "i128"),
}

# (name, kind, fields): kind "struct", "packed", "union"; a field "S3" names
# an earlier shape (nesting); "f32[4]" an array.
SHAPES = [
    ("A1", "struct", ["i8"]), ("A2", "struct", ["i8", "i8"]), ("A3", "struct", ["i8", "i8", "i8"]),
    ("A4", "struct", ["i8", "i8", "i8", "i8"]), ("B1", "struct", ["i32"]), ("B2", "struct", ["i32", "i32"]),
    ("B3", "struct", ["i32", "i32", "i32"]), ("B4", "struct", ["i32", "i32", "i32", "i32"]),
    ("C1", "struct", ["i64"]), ("C2", "struct", ["i64", "i64"]), ("C3", "struct", ["i64", "i8"]),
    ("D1", "struct", ["f32"]), ("D2", "struct", ["f32", "f32"]), ("D3", "struct", ["f32", "f32", "f32"]),
    ("D4", "struct", ["f32", "f32", "f32", "f32"]), ("E1", "struct", ["f64"]), ("E2", "struct", ["f64", "f64"]),
    ("E3", "struct", ["f64", "f64", "f64"]), ("E4", "struct", ["f64", "f64", "f64", "f64"]),
    ("F1", "struct", ["f64", "i32"]), ("F2", "struct", ["i32", "f64"]), ("F3", "struct", ["f32", "i32"]),
    ("F4", "struct", ["f32", "i32", "f32"]), ("F5", "struct", ["f32", "f64"]), ("F6", "struct", ["i16", "i8"]),
    ("P1", "struct", ["ptr"]), ("P2", "struct", ["ptr", "ptr"]), ("P3", "struct", ["i32", "ptr"]),
    ("P4", "struct", ["ptr", "i64"]), ("G1", "struct", ["i64", "i64", "i8"]),
    ("G2", "struct", ["i64", "i64", "i64"]), ("G3", "struct", ["i64", "i64", "i64", "i64"]),
    ("G4", "struct", ["f64", "f64", "f64", "f64", "f64"]), ("H1", "struct", ["bool", "i8"]),
    ("H2", "struct", ["f32[4]"]), ("H3", "struct", ["u8[17]"]), ("H4", "struct", ["f64[2]"]),
    ("H5", "struct", ["u8[16]"]), ("H6", "struct", ["i128"]),
    ("K1", "packed", ["i8", "i32"]), ("K2", "packed", ["i32", "i32"]), ("K3", "packed", ["i8", "i64", "i8"]),
    ("N1", "struct", ["D2", "f32"]), ("N2", "struct", ["B1", "f64"]), ("N3", "struct", ["D2", "D2"]),
    ("N4", "struct", ["C1", "C3"]),
    ("U1", "union", ["i32", "f32"]), ("U2", "union", ["f32", "f32[2]"]), ("U3", "union", ["i64", "f64"]),
    ("U4", "union", ["ptr", "i8[24]"]),
]

# Functions beyond `T fK(T x)`: (name, C params, Charmi params, result shape).
EXTRA = [
    ("x_ints5", ["long", "long", "long", "long", "long", "struct C3"], ["i64", "i64", "i64", "i64", "i64", "C3"],
     "C1"),
    ("x_ints6", ["long", "long", "long", "long", "long", "long", "struct B2"],
     ["i64", "i64", "i64", "i64", "i64", "i64", "B2"], "B1"),
    ("x_ints6p", ["long", "long", "long", "long", "long", "long", "struct A3"],
     ["i64", "i64", "i64", "i64", "i64", "i64", "A3"], "B1"),
    ("x_sse7", ["double"] * 7 + ["struct F5"], ["f64"] * 7 + ["F5"], "E1"),
    ("x_sret5", ["long", "long", "long", "long", "long", "struct C2"], ["i64", "i64", "i64", "i64", "i64", "C2"],
     "G2"),
    ("x_mixed", ["struct D2", "int", "struct E2", "struct F1"], ["D2", "i32", "E2", "F1"], "F2"),
    ("x_small", ["unsigned char", "short", "_Bool"], ["u8", "i16", "bool"], "A1"),
]


def c_field_decl(ft: str, k: int) -> str:
    m = re.match(r"^(\w+)\[(\d+)\]$", ft)
    if m is not None:
        return f"{SCALARS[m.group(1)][0]} f{k}[{m.group(2)}];"
    if ft in SCALARS:
        return f"{SCALARS[ft][0]} f{k};"
    return f"struct {ft} f{k};"


def charmi_field(ft: str, k: int) -> str:
    m = re.match(r"^(\w+)\[(\d+)\]$", ft)
    if m is not None:
        return f"f{k}: [{m.group(2)}]{SCALARS[m.group(1)][1]}"
    if ft in SCALARS:
        return f"f{k}: {SCALARS[ft][1]}"
    return f"f{k}: {ft}"


def c_source() -> str:
    out: list[str] = []
    for name, kind, fields in SHAPES:
        body = " ".join(c_field_decl(ft, k) for k, ft in enumerate(fields))
        if kind == "union":
            out.append(f"union {name} {{ {body} }};")
        elif kind == "packed":
            out.append(f"struct __attribute__((packed)) {name} {{ {body} }};")
        else:
            out.append(f"struct {name} {{ {body} }};")
    for name, kind, _ in SHAPES:
        tag = "union" if kind == "union" else "struct"
        out.append(f"{tag} {name} f_{name}({tag} {name} x) {{ return x; }}")
    for name, cps, _, ret in EXTRA:
        params = ", ".join(f"{p} a{k}" for k, p in enumerate(cps))
        tag = "union" if ret.startswith("U") else "struct"
        out.append(f"{tag} {ret} {name}({params}) {{ {tag} {ret} r = {{0}}; return r; }}")
    return "\n".join(out) + "\n"


def charmi_source() -> str:
    out: list[str] = []
    for name, kind, fields in SHAPES:
        body = ", ".join(charmi_field(ft, k) for k, ft in enumerate(fields))
        if kind == "union":
            out.append(f"pub const {name} = union {{ {body} }}")
        elif kind == "packed":
            out.append(f"pub const {name} = @repr(c, packed) struct {{ {body} }}")
        else:
            out.append(f"pub const {name} = @repr(c) struct {{ {body} }}")
    out.append("pub extern \"c\" {")
    for name, _, _ in SHAPES:
        out.append(f"    fn f_{name}(x: {name}) {name}")
    for name, _, cps, ret in EXTRA:
        params = ", ".join(f"a{k}: {p}" for k, p in enumerate(cps))
        out.append(f"    fn {name}({params}) {ret}")
    out.append("}")
    return "\n".join(out) + "\n"


DROP = re.compile(r"\b(noundef|dead_on_unwind|noalias|writable|nonnull|nocapture|captures\(none\))\s*")


def normalize(ret: str, params: str) -> str:
    """``ret (p1, p2, ...)`` with names, ``noundef`` and the like dropped."""
    ps: list[str] = []
    depth = 0
    cur = ""
    for ch in params:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth -= 1
        if ch == "," and depth == 0:
            ps.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip() != "":
        ps.append(cur)
    out: list[str] = []
    for p in ps:
        p = DROP.sub("", p.strip())
        p = re.sub(r"\s+%[\w.\"]+$", "", p)  # the parameter's name (clang's definitions)
        p = re.sub(r"\b(sret|byval)\([^)]*\)", r"\1", p)
        p = re.sub(r"%\"[^\"]*\"|%[\w.:]+", "%named", p)
        out.append(" ".join(p.split()))
    r = re.sub(r"%\"[^\"]*\"|%[\w.:]+", "%named", ret.strip())
    r = re.sub(r"\{\s*", "{", re.sub(r"\s*\}", "}", r))
    return r + " (" + ", ".join(out) + ")"


def signatures(ir_text: str, keyword: str) -> dict[str, str]:
    """``@name`` -> normalized signature of each `define` / `declare`."""
    out: dict[str, str] = {}
    for line in ir_text.splitlines():
        if not line.startswith(keyword + " "):
            continue
        m = re.match(keyword + r"\s+(?:dso_local\s+)?(.*?)\s+@\"?([\w.]+)\"?\((.*)\)[^)]*$", line)
        if m is None:
            continue
        ret = DROP.sub("", m.group(1))
        ret = re.sub(r"\b(zeroext|signext)\s*$", lambda mm: mm.group(0), ret)
        out[m.group(2)] = normalize(ret, m.group(3))
    return out


def charmi_ir(src: str, triple: str) -> str:
    d = tempfile.mkdtemp()
    try:
        path = os.path.join(d, "abi.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)
        diags = Diagnostics()
        opts = driver.Options(opt_level=0, target_triple=triple,
                              target_info=targets.resolve_target(triple, None, None))
        res = driver.compile_file(path, opts, diags)
        if res.ir_text is None:
            raise AssertionError(diags.render("short"))
        return res.ir_text
    finally:
        shutil.rmtree(d, ignore_errors=True)


@unittest.skipIf(shutil.which("clang") is None, "needs clang")
class ClangTests(unittest.TestCase):
    def test_signatures_match_clang(self):
        d = tempfile.mkdtemp()
        try:
            cpath = os.path.join(d, "abi.c")
            with open(cpath, "w", encoding="utf-8") as f:
                f.write(c_source())
            src = charmi_source()
            for triple, clang_triple in TRIPLES:
                proc = subprocess.run(["clang", "--target=" + clang_triple, "-S", "-emit-llvm", "-O0", "-o", "-",
                                       cpath], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                      timeout=60)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                want = signatures(proc.stdout, "define")
                got = signatures(charmi_ir(src, triple), "declare")
                names = ["f_" + s[0] for s in SHAPES] + [e[0] for e in EXTRA]
                self.assertGreaterEqual(len(names), 30)
                for name in names:
                    with self.subTest(triple=triple, fn=name):
                        self.assertIn(name, want)
                        self.assertIn(name, got)
                        self.assertEqual(got[name], want[name])
        finally:
            shutil.rmtree(d, ignore_errors=True)


def make_struct(name: str, fields: list[T.Type], packed: bool = False) -> T.StructType:
    st = T.StructType(name=name, repr_c=True, packed=packed)
    k = 0
    for f in fields:
        st.fields.append(T.StructField("f" + str(k), f))
        k += 1
    st.kind_complete = True
    return st


class ClassifyTests(unittest.TestCase):
    def test_x86_pair_and_memory(self):
        s = make_struct("S", [T.I64, T.F64])
        abi = cabi.classify([s], s, "x86_64-unknown-linux-gnu")
        self.assertEqual(abi.text(), "{ i64, double } (i64, double)")
        big = make_struct("B", [T.I64, T.I64, T.I64])
        abi = cabi.classify([big], big, "x86_64-unknown-linux-gnu")
        self.assertEqual(abi.text(), "void (ptr sret align 8, ptr byval align 8)")

    def test_aarch64_hfa(self):
        s = make_struct("H", [T.F32, T.F32, T.F32])
        abi = cabi.classify([s], s, "aarch64-unknown-linux-gnu")
        self.assertEqual(abi.text(), "{ float, float, float } ([3 x float] alignstack(8))")
        # Apple's DarwinPCS packs stack arguments: clang omits alignstack.
        abi = cabi.classify([s], s, "aarch64-apple-darwin")
        self.assertEqual(abi.text(), "{ float, float, float } ([3 x float])")

    def test_deep_small_aggregate(self):
        # [1][1]...[1]f32 nested 1..200 levels is one float leaf (4 bytes).
        for depth in (1, 32, 64, 65, 70, 200):
            t = T.F32
            for _ in range(depth):
                t = T.ArrayType(t, 1)
            s = make_struct("D", [t])
            ls = cabi.flat(s)
            self.assertEqual(len(ls), 1)
            for triple in ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu", "aarch64-apple-darwin"):
                cabi.classify([s], s, triple)

    def test_large_and_deep_types_are_cheap(self):
        # A 200-field struct is MEMORY after one size lookup; 32 levels of
        # nesting around one float are walked once each.
        wide = make_struct("W", [T.I32] * 200)
        t0 = time.monotonic()
        for triple, _ in TRIPLES:
            abi = cabi.classify([wide], wide, triple)
            self.assertIn(abi.ret.kind, ("sret",))
        inner: T.Type = T.F32
        for depth in range(1, 33):
            inner = make_struct("N" + str(depth), [inner])
            for triple, _ in TRIPLES:
                abi = cabi.classify([inner], inner, triple)
                self.assertEqual(abi.params[0].kind, "direct")
        self.assertLess(time.monotonic() - t0, 2.0)


if __name__ == "__main__":
    unittest.main()
