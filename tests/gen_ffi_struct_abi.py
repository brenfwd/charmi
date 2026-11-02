"""Generates tests/run/ffi_struct_abi.charmi and its C helper
ffi_struct_abi.c (phase 6a, decisions D-334): every shape of SHAPES returned
from C and passed to and returned from a Charmi callback, with the expected
output computed here.  Run ``python3 tests/gen_ffi_struct_abi.py tests/run``
after changing SHAPES."""
import sys
C = {"i8": "signed char", "u8": "unsigned char", "i16": "short", "i32": "int", "i64": "long", "f32": "float",
     "f64": "double", "ptr": "const char *", "bool": "_Bool"}
CH = {"i8": "i8", "u8": "u8", "i16": "i16", "i32": "i32", "i64": "i64", "f32": "f32", "f64": "f64", "ptr": "*u8",
      "bool": "bool"}
SHAPES = [
    ("A3", "struct", ["i8", "i8", "i8"]), ("B3", "struct", ["i32", "i32", "i32"]), ("B4", "struct", ["i32"] * 4),
    ("C3", "struct", ["i64", "i8"]), ("D2", "struct", ["f32", "f32"]), ("D3", "struct", ["f32", "f32", "f32"]),
    ("E2", "struct", ["f64", "f64"]), ("E4", "struct", ["f64"] * 4), ("F1", "struct", ["f64", "i32"]),
    ("F2", "struct", ["i32", "f64"]), ("F4", "struct", ["f32", "i32", "f32"]), ("F6", "struct", ["i16", "i8"]),
    ("P3", "struct", ["i32", "ptr"]), ("G1", "struct", ["i64", "i64", "i8"]), ("G2", "struct", ["i64"] * 3),
    ("G4", "struct", ["f64"] * 5), ("H1", "struct", ["bool", "i8"]), ("H2", "struct", ["f32[4]"]),
    ("H3", "struct", ["u8[17]"]), ("K1", "packed", ["i8", "i32"]), ("K3", "packed", ["i8", "i64", "i8"]),
    ("N1", "struct", ["D2", "f32"]), ("N2", "struct", ["F6", "f64"]), ("U1", "union", ["i32", "f32"]),
]
KIND = {n: (k, f) for n, k, f in SHAPES}
HELPERS = set()


def parse(ft):
    if "[" in ft:
        b, n = ft[:-1].split("[")
        return ("arr", b, int(n))
    if ft in C:
        return ("sc", ft, 0)
    return ("st", ft, 0)


def c_decl():
    out = []
    for n, k, fs in SHAPES:
        parts = []
        for i, ft in enumerate(fs):
            t, b, m = parse(ft)
            if t == "arr":
                parts.append(f"{C[b]} f{i}[{m}];")
            elif t == "sc":
                parts.append(f"{C[b]} f{i};")
            else:
                parts.append(f"struct {b} f{i};")
        tag = "union" if k == "union" else "struct"
        attr = " __attribute__((packed))" if k == "packed" else ""
        out.append(f"typedef {tag}{attr} {n} {{ {' '.join(parts)} }} {n};")
    return out


def c_bump(n, x, d):
    """C statements adding d to every scalar of the value named x of shape n."""
    k, fs = KIND[n]
    out = []
    if k == "union":
        return [f"{x}.f0 += {d};"]
    for i, ft in enumerate(fs):
        t, b, m = parse(ft)
        p = f"{x}.f{i}"
        if t == "arr":
            out.append(f"for (int j = 0; j < {m}; j++) {p}[j] += {d};")
        elif t == "st":
            out += c_bump(b, p, d)
        elif b == "bool":
            out.append(f"{p} = !{p};")
        elif b == "ptr":
            pass
        else:
            out.append(f"{p} += {d};")
    return out


def ch_bump(n, x, d):
    """A Charmi expression: the value x of shape n with d added to every scalar."""
    k, fs = KIND[n]
    if k == "union":
        return f"{n} {{ f0: unsafe {{ {x}.f0 }} +% {d} }}"
    parts = []
    for i, ft in enumerate(fs):
        t, b, m = parse(ft)
        p = f"{x}.f{i}"
        if t == "arr":
            parts.append(f"f{i}: bump_{b}_{m}({p}, {d}{'.0' if b == 'f32' else ''})")
            HELPERS.add((b, m))
        elif t == "st":
            parts.append(f"f{i}: {ch_bump(b, p, d)}")
        elif b == "bool":
            parts.append(f"f{i}: not {p}")
        elif b == "ptr":
            parts.append(f"f{i}: {p}")
        elif b in ("f32", "f64"):
            parts.append(f"f{i}: {p} + {d}.0")
        else:
            parts.append(f"f{i}: {p} +% {d}")
    return f"{n} {{ {', '.join(parts)} }}"


def init_val(n, ctr):
    """(Charmi literal, python model)"""
    k, fs = KIND[n]
    if k == "union":
        ctr[0] += 1
        return f"{n} {{ f0: {ctr[0]} }}", [("i32", ctr[0])]
    parts = []
    model = []
    for i, ft in enumerate(fs):
        t, b, m = parse(ft)
        if t == "arr":
            vals = []
            for j in range(m):
                ctr[0] += 1
                vals.append(ctr[0])
                model.append((b, ctr[0] + (0.25 if b == "f32" else 0)))
            if b == "f32":
                parts.append(f"f{i}: [{', '.join(str(v) + '.25' for v in vals)}]")
            else:
                parts.append(f"f{i}: [{', '.join(str(v) for v in vals)}]")
        elif t == "st":
            lit, sub = init_val(b, ctr)
            parts.append(f"f{i}: {lit}")
            model += sub
        elif b == "bool":
            parts.append(f"f{i}: true")
            model.append(("bool", True))
        elif b == "ptr":
            parts.append(f"f{i}: TAG.ptr")
            model.append(("ptr", 0))
        elif b in ("f32", "f64"):
            ctr[0] += 1
            parts.append(f"f{i}: {ctr[0]}.25")
            model.append((b, ctr[0] + 0.25))
        else:
            ctr[0] += 1
            parts.append(f"f{i}: {ctr[0]}")
            model.append((b, ctr[0]))
    return f"{n} {{ {', '.join(parts)} }}", model


def leaves_expr(n, x):
    """[(type, charmi expression)] of the scalars, for printing."""
    k, fs = KIND[n]
    if k == "union":
        return [("i32", f"unsafe {{ {x}.f0 }}")]
    out = []
    for i, ft in enumerate(fs):
        t, b, m = parse(ft)
        p = f"{x}.f{i}"
        if t == "arr":
            for j in range(m):
                out.append((b, f"{p}[{j}]"))
        elif t == "st":
            out += leaves_expr(b, p)
        else:
            out.append((b, p))
    return out


def fmt_model(model, d, flips):
    out = []
    for t, v in model:
        if t == "bool":
            out.append("1" if (v if flips % 2 == 0 else not v) else "0")
        elif t == "ptr":
            out.append("1")
        elif t in ("f32", "f64"):
            out.append("%g" % (v + d))
        else:
            out.append(str(v + d))
    return " ".join(out)


def print_stmt(n, x):
    les = leaves_expr(n, x)
    fmts = []
    args = []
    for t, e in les:
        if t == "bool":
            fmts.append("%d")
            args.append(f"({e}) as i32")
        elif t == "ptr":
            fmts.append("%d")
            args.append(f"({e} == TAG.ptr) as i32")
        elif t in ("f32", "f64"):
            fmts.append("%g")
            args.append(f"({e}) as f64")
        elif t == "i64":
            fmts.append("%ld")
            args.append(e)
        else:
            fmts.append("%d")
            args.append(f"({e}) as i32")
    return f'unsafe {{ printf("{n}: {" ".join(fmts)}\\n".ptr, {", ".join(args)}) }}'


c = ["// C side of tests/run/ffi_struct_abi.charmi (phase 6a, D-334): every shape by value",
     "// both ways -- returned from C, and passed to and returned from a Charmi callback."]
c += c_decl()
for n, k, fs in SHAPES:
    c.append(f"{n} c_echo_{n}({n} x) {{ {' '.join(c_bump(n, 'x', 1))} return x; }}")
    c.append(f"{n} c_call_{n}({n} (*cb)({n}), {n} x) {{ {n} r = cb(x); {' '.join(c_bump(n, 'r', 1))} return r; }}")
c.append("long c_regs(long a, long b, long c, long d, long e, B4 s, long f) "
         "{ return a + b + c + d + e + f + s.f0 + s.f1 + s.f2 + s.f3; }")
c.append("double c_sse(double a, double b, double c, double d, double e, double f, double g, F2 s) "
         "{ return a + b + c + d + e + f + g + s.f0 + s.f1; }")
c.append("typedef E2 (*e2_fn)(E2);")
c.append("e2_fn c_pick(void) { return c_echo_E2; }")
c.append("G2 c_call_ex(G2 (*f)(long, G2), G2 x) { return f(7, x); }")

ch = ["// Phase 6a (decisions D-334): structs by value across the C ABI, both ways, for",
      "// every shape class of x86-64 (INTEGER, SSE, mixed, MEMORY, packed, nested, union,",
      "// arrays) -- returned from C (`c_echo_*`), and passed to and returned from a Charmi",
      "// `extern \"c\" fn` callback that C calls (`c_call_*`); register exhaustion; an",
      "// `extern \"c\" fn` pointer C returns; an `@export` called through a pointer.",
      "// Generated by tests/gen_ffi_struct_abi.py.",
      "// c-source: ffi_struct_abi.c", ""]
for n, k, fs in SHAPES:
    parts = []
    for i, ft in enumerate(fs):
        t, b, m = parse(ft)
        if t == "arr":
            parts.append(f"f{i}: [{m}]{CH[b]}")
        elif t == "sc":
            parts.append(f"f{i}: {CH[b]}")
        else:
            parts.append(f"f{i}: {b}")
    if k == "union":
        ch.append(f"const {n} = union {{ {', '.join(parts)} }}")
    elif k == "packed":
        ch.append(f"const {n} = @repr(c, packed) struct {{ {', '.join(parts)} }}")
    else:
        ch.append(f"const {n} = @repr(c) struct {{ {', '.join(parts)} }}")
ch.append("const TAG = \"tag\"")
ch.append("")
ch.append("extern \"c\" {")
ch.append("    fn printf(fmt: *u8, ...) i32")
for n, k, fs in SHAPES:
    ch.append(f"    fn c_echo_{n}(x: {n}) {n}")
    ch.append(f"    fn c_call_{n}(cb: extern \"c\" fn({n}) {n}, x: {n}) {n}")
ch.append("    fn c_regs(a: i64, b: i64, c: i64, d: i64, e: i64, s: B4, f: i64) i64")
ch.append("    fn c_sse(a: f64, b: f64, c: f64, d: f64, e: f64, f: f64, g: f64, s: F2) f64")
ch.append("    fn c_pick() extern \"c\" fn(E2) E2")
ch.append("    fn c_call_ex(f: extern \"c\" fn(i64, G2) G2, x: G2) G2")
ch.append("}")
ch.append("")
for n, k, fs in SHAPES:
    ch.append(f"extern \"c\" fn cb_{n}(x: {n}) {n} {{ {ch_bump(n, 'x', 10)} }}")
for b, m in sorted(HELPERS):
    op = "+" if b == "f32" else "+%"
    dt = "f32" if b == "f32" else b
    ch.append(f"fn bump_{b}_{m}(a: [{m}]{CH[b]}, d: {dt}) [{m}]{CH[b]} {{")
    ch.append("    var r = a")
    ch.append(f"    for i in 0..r.len {{ r[i] = r[i] {op} d }}")
    ch.append("    r")
    ch.append("}")
ch.append("")
ch.append("@export(\"charmi_abi_ex\") pub fn ex(k: i64, x: G2) G2 { G2 { f0: x.f0 +% k, f1: x.f1, f2: x.f2 +% k } }")
ch.append("")
ch.append("pub fn main() void {")
expected = []
ctr = [0]
for n, k, fs in SHAPES:
    lit, model = init_val(n, ctr)
    ch.append(f"    let x_{n} = {lit}")
    ch.append(f"    let e_{n} = unsafe {{ c_echo_{n}(x_{n}) }}")
    ch.append(f"    {print_stmt(n, 'e_' + n)}")
    ch.append(f"    let r_{n} = unsafe {{ c_call_{n}(cb_{n}, x_{n}) }}")
    ch.append(f"    {print_stmt(n, 'r_' + n)}")
    expected.append(f"{n}: {fmt_model(model, 1, 1)}")
    expected.append(f"{n}: {fmt_model(model, 11, 2)}")
ch.append("    let regs = unsafe { c_regs(1, 2, 3, 4, 5, B4 { f0: 10, f1: 20, f2: 30, f3: 40 }, 6) }")
ch.append("    unsafe { printf(\"regs: %ld\\n\".ptr, regs) }")
expected.append("regs: 121")
ch.append("    let sse = unsafe { c_sse(1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, F2 { f0: 8, f1: 9.5 }) }")
ch.append("    unsafe { printf(\"sse: %g\\n\".ptr, sse) }")
expected.append("sse: 45.5")
ch.append("    let pick = unsafe { c_pick() }")
ch.append("    let p = unsafe { pick(E2 { f0: 1.5, f1: 2.5 }) }")
ch.append("    unsafe { printf(\"pick: %g %g\\n\".ptr, p.f0, p.f1) }")
expected.append("pick: 2.5 3.5")
ch.append("    let g = unsafe { c_call_ex(ex, G2 { f0: 1, f1: 2, f2: 3 }) }")
ch.append("    unsafe { printf(\"export: %ld %ld %ld\\n\".ptr, g.f0, g.f1, g.f2) }")
expected.append("export: 8 2 10")
ch.append("}")
ch.append("")
ch.append("// expect-output:")
for e in expected:
    ch.append("// " + e)
open(sys.argv[1] + "/ffi_struct_abi.c", "w").write("\n".join(c) + "\n")
open(sys.argv[1] + "/ffi_struct_abi.charmi", "w").write("\n".join(ch) + "\n")
