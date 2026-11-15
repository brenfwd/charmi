"""AB5, first batch: accessors that exist only to hold the `Abort.Internal` fallback (idioms E4) return the `?&T`
of the table lookup; every caller already writes `acc(..)?` (`Internal` is `@from(None)`, D-1660), so none changes.
`linearity.func(c, fid)` wraps `Cir.func(fid)` and goes: its 14 callers call `c.func(k.fid)?`.
Run: ./x py tools/codemods/ab5_option_accessors.py   (a miss fails loudly and writes nothing)."""
LL = "charmc/src/llvmir.charmi"
for name, arg, ty, table in [("g_mut", "g", "GlobalRec", "globals"), ("i_mut", "i", "InstRec", "insts"),
                             ("b_mut", "b", "BlockRec", "blocks")]:
    sub(LL, f"fn {name}(self: &mut Self, {arg}: u32) Abort!&mut {ty} {{\n        Ok(self.{table}.get_mut({arg} as usize)?)\n    }}",
        f"fn {name}(self: &mut Self, {arg}: u32) ?&mut {ty} {{ self.{table}.get_mut({arg} as usize) }}")
sub("charmc/src/stack.charmi", "fn bound_mut(sb: &mut StackBounds, i: u32) Abort!&mut Bound {\n    Ok(sb.bounds.get_mut(i as usize)?)\n}",
    "fn bound_mut(sb: &mut StackBounds, i: u32) ?&mut Bound { sb.bounds.get_mut(i as usize) }")
for p in ["charmc/src/bindgen/emit.charmi", "charmc/src/bindgen/walk.charmi"]:
    sub(p, "fn dmut(w: &mut Walker, id: u32) Abort!&mut Decl {\n    match w.decls.get_mut(id as usize) { Some(d) => Ok(d), None => Err(Abort.Internal) }\n}",
        "fn dmut(w: &mut Walker, id: u32) ?&mut Decl { w.decls.get_mut(id as usize) }")
LN = "charmc/src/linearity.charmi"
sub(LN, "fn func(c: &Cir, fid: cir.FnId) Abort!&Function {\n    match c.func(fid) {\n        Some(f) => Ok(f),\n        None => Err(Abort.Internal),\n    }\n}\n\n", "")
sub(LN, "let f = func(c, k.fid)?", "let f = c.func(k.fid)?", n=None)
