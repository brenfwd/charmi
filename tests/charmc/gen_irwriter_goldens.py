"""Writes charmc/testdata/irwriter/*.ll with llvmlite (phase 8v item 1): the
modules charmc/src/llvmir.charmi's `test` blocks build through its API, so
the writer is diffed byte for byte against llvmlite's `str(ir.Module)`.

    uv run python tests/charmc/gen_irwriter_goldens.py
"""

from __future__ import annotations

import os

from llvmlite import ir

OUT = os.path.join(os.path.dirname(__file__), "..", "..", "charmc", "testdata", "irwriter")


def basic() -> str:
    ctx = ir.Context()
    m = ir.Module("charmi", context=ctx)
    m.triple = "x86_64-unknown-linux-gnu"
    m.data_layout = "e-m:e-i64:64"
    i1, i8, i32, i64, i128 = (ir.IntType(n) for n in (1, 8, 32, 64, 128))
    p = ir.PointerType()
    st = ctx.get_identified_type('struct.A"b\\c.0')
    st.set_body(i32, ir.ArrayType(i8, 3))
    pk = ctx.get_identified_type("struct.P.1", True)
    pk.set_body(i8, i64)
    g = ir.GlobalVariable(m, ir.ArrayType(i8, 6), ".str")
    g.linkage = "private"
    g.unnamed_addr = True
    g.global_constant = True
    g.align = 1
    g.initializer = ir.Constant(ir.ArrayType(i8, 6), bytearray(b'a"\\\x00\n~'))
    g2 = ir.GlobalVariable(m, i64, "tls")
    g2.linkage = "internal"
    g2.storage_class = "thread_local"
    g2.initializer = ir.Constant(i64, 0)
    g3 = ir.GlobalVariable(m, i32, "ext")
    g4 = ir.GlobalVariable(m, ir.LiteralStructType([i128, ir.DoubleType(), ir.FloatType(), p], packed=True), "k")
    g4.initializer = ir.Constant(g4.value_type, [ir.Constant(i128, -(1 << 127)), ir.Constant(ir.DoubleType(), -0.0),
                                                   ir.Constant(ir.FloatType(), 0.1), ir.Constant(p, None)])
    g4.section = ".data.k"
    g5 = ir.GlobalVariable(m, ir.VectorType(ir.FloatType(), 2), "nan")
    g5.initializer = ir.Constant(g5.value_type, [ir.values.FormattedConstant(ir.FloatType(), "0x%016X" % 0x7FF8000000000001),
                                                   ir.Constant(ir.FloatType(), 0.0)])
    decl = ir.Function(m, ir.FunctionType(i32, [p], var_arg=True), "printf")
    decl.attributes.add("nounwind")
    fty = ir.FunctionType(i64, [i64, p, i1])
    f = ir.Function(m, fty, "f")
    f.linkage = "internal"
    f.attributes.add("nounwind")
    f.attributes.add("noinline")
    f.args[1].name = "arg.x"
    f.args[2].add_attribute("zeroext")
    f.return_value.add_attribute("signext")
    entry = f.append_basic_block("entry")
    bb1 = f.append_basic_block("bb1")
    bb2 = f.append_basic_block("bb 2")
    b = ir.IRBuilder(entry)
    a = b.alloca(st, name="x.3")
    a2 = b.alloca(i64, name="x.3")
    b.store(f.args[0], a2, align=8)
    v = b.load(a2, typ=i64, name="x")
    v2 = b.add(v, ir.Constant(i64, 1), name="x", flags=["nsw"])
    v3 = b.mul(v2, v2)
    md = m.add_metadata([ir.Constant(i64, 0), ir.Constant(i64, 10)])
    md2 = m.add_metadata([ir.Constant(i64, 0), ir.Constant(i64, 10)])
    assert md is md2
    v.set_metadata("range", md)
    m.add_metadata(["charmi.hint", None, md])
    c = b.icmp_signed("<", v3, ir.Constant(i64, 5))
    gp = b.gep(a, [ir.Constant(i32, 0), ir.Constant(i32, 1)], inbounds=True, source_etype=st)
    z = b.zext(f.args[2], i64)
    z2 = b.zext(z, i64)
    assert z is z2
    b.call(decl, [g, v3])
    cl = b.call(f, [v3, gp, ir.Constant(i1, True)], name="r")
    cl.attributes.add("noreturn")
    b.cbranch(c, bb1, bb2)
    b.position_at_end(bb1)
    s = b.select(f.args[2], v, v2)
    agg = b.insert_value(ir.Constant(st, ir.Undefined), ir.Constant(i32, 7), 0)
    e = b.extract_value(agg, [1, 2])
    fl = b.fcmp_ordered("==", ir.Constant(ir.DoubleType(), 1.5), ir.Constant(ir.DoubleType(), 2.0))
    b.ret(s)
    b.position_at_end(bb2)
    ph = b.phi(i64, name="p")
    ph.add_incoming(v, entry)
    ph.add_incoming(ir.Constant(i64, 3), bb1)
    b.position_at_start(bb2)
    b.not_(v)
    b.unreachable()
    return str(m)


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "basic.ll"), "w") as fh:
        fh.write(basic())
    from charmi0 import codegen
    for name, triple in (("rstart_x86_64.ll", "x86_64-unknown-linux-gnu"),
                         ("rstart_aarch64.ll", "aarch64-unknown-linux-gnu")):
        with open(os.path.join(OUT, name), "w") as fh:
            fh.write(codegen.self_relocation_ir(triple))


if __name__ == "__main__":
    main()
