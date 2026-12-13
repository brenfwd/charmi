# Generates layout.html: the charmc2 source layout and pipeline as one SVG.
S = []  # svg parts

def box(x, y, w, h, name, size="", status="done", sub=""):
    S.append(f'<g class="b {status}"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6"/>')
    cy = y + h / 2 - (7 if size or sub else 0) + 4
    S.append(f'<text x="{x+w/2}" y="{cy}" class="n">{name}</text>')
    line2 = " · ".join(t for t in (sub, size) if t)
    if line2:
        S.append(f'<text x="{x+w/2}" y="{cy+15}" class="s">{line2}</text>')
    S.append('</g>')

def group(x, y, w, h, title, size=""):
    S.append(f'<rect class="grp" x="{x}" y="{y}" width="{w}" height="{h}" rx="10"/>')
    S.append(f'<text class="gt" x="{x+12}" y="{y+20}">{title}<tspan class="s"> {size}</tspan></text>')

def arrow(x1, y1, x2, y2, label="", lx=None, ly=None, cls=""):
    S.append(f'<line class="a {cls}" x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" marker-end="url(#ah)"/>')
    if label:
        lx = (x1 + x2) / 2 if lx is None else lx
        ly = (y1 + y2) / 2 - 6 if ly is None else ly
        S.append(f'<text class="al" x="{lx}" y="{ly}">{label}</text>')

def band(y, h, title):
    S.append(f'<text class="band" x="20" y="{y}">{title}</text>')

W, H = 1220, 800

# --- entry points and tools
band(30, 0, "ENTRY POINTS AND TOOLS")
box(20, 44, 90, 44, "cli", status="todo")
group(125, 38, 420, 58, "driver")
for i, (n, st) in enumerate([("session", "landing"), ("cache", "landing"), ("build", "todo"), ("pkg", "todo"), ("test", "todo")]):
    box(205 + i * 67, 46, 62, 42, n, status=st)
tools = [("fmt", "4.9k", "done"), ("lint", "", "todo"), ("lsp", "", "todo"), ("doc", "", "todo"), ("code", "", "todo"),
         ("api", "", "todo"), ("audit", "", "todo"), ("bindgen", "", "todo"), ("dev", "", "todo"), ("dist", "", "todo")]
for i, (n, sz, st) in enumerate(tools):
    box(565 + i * 64, 44, 58, 44, n, sz, st)

# --- pipeline
band(140, 0, "PIPELINE: SOURCE TO EXECUTABLE")
py, ph = 215, 64
box(20, py, 104, ph, "project", "10.3k", sub="load")
box(150, py, 104, ph, "syntax", "10.1k", sub="lex, parse")
box(280, py, 104, ph, "index", "6.8k", sub="items")
arrow(124, py + 32, 148, py + 32)
arrow(254, py + 32, 278, py + 32)
arrow(384, py + 32, 408, py + 32)

group(410, 155, 380, 340, "sema", "40k")
sema = [
    [("query", "5.3k", "done", "engine"), ("queries", "4.7k", "done", "16 decls"), ("ctx", "1.7k", "done", "")],
    [("resolve", "2.4k", "done", ""), ("tyexpr", "2.3k", "done", ""), ("decl", "4.1k", "done", "")],
    [("body", "", "wip", "parts 1-6"), ("tt", "4.9k", "done", "typed tree"), ("builtin", "6.6k", "done", "")],
    [("pattern", "", "todo", ""), ("errset", "", "todo", ""), ("lower", "7.9k", "done", "to CIR")],
    [("generic", "", "todo", ""), ("iface", "", "todo", ""), ("closure", "", "todo", "")],
    [("comptime", "", "todo", ""), ("macro", "", "todo", ""), ("entry · wire", "", "todo", "")],
]
for r, row in enumerate(sema):
    for c, (n, sz, st, sub) in enumerate(row):
        box(422 + c * 120, 185 + r * 50, 112, 42, n, sz, st, sub)

box(820, py, 96, ph, "cir", "9.8k", sub="mid IR")
arrow(790, py + 32, 818, py + 32, "CIR", ly=py + 24)

group(940, 155, 260, 150, "analysis", "21.3k")
for i, (n, sz) in enumerate([("flow", "3.3k"), ("borrow", "5.1k"), ("linearity", "3.1k"), ("ranges", "5.9k"), ("callgraph", "4.0k")]):
    box(952 + (i % 3) * 82, 183 + (i // 3) * 54, 76, 46, n, sz)
arrow(916, py + 32, 938, py + 32)

box(820, 420, 96, 60, "interp", "8.6k", sub="oracle")
arrow(868, py + ph, 868, 418, "runs", lx=890, ly=370)
arrow(820, 450, 792, 450, "comptime", lx=806, ly=470)

# --- back end
group(940, 325, 260, 300, "backend", "34k")
box(952, 358, 76, 44, "lir", "14.1k")
box(1036, 358, 76, 44, "native", "5.2k", sub="regalloc")
box(1120, 358, 70, 44, "x86_64", "6.1k")
box(952, 418, 76, 44, "abi", "2.2k")
box(1036, 418, 76, 44, "arm64", status="todo")
box(1120, 418, 70, 44, "obj", "5.4k")
box(952, 478, 160, 44, "llvm", sub="release", status="landing")
box(1120, 478, 70, 44, "link", status="landing")
box(952, 538, 76, 44, "crossrun", "1.0k", sub="tests")
box(1036, 538, 76, 44, "dwarf", status="todo")
arrow(990, 305, 990, 356, "checked CIR", lx=1035, ly=335)
arrow(1028, 380, 1034, 380)
arrow(1112, 380, 1118, 380)
arrow(1155, 402, 1155, 416)
arrow(1155, 462, 1155, 476)
arrow(1112, 500, 1118, 500)
S.append('<text class="al" x="1155" y="600">executable</text>')
arrow(1155, 522, 1155, 586)

# --- foundation
band(660, 0, "FOUNDATION (IMPORTED BY EVERYTHING ABOVE)")
found = [("base", "4.2k", "arenas, sets, ctx"), ("jobs", "4.0k", "work stealing, fibers"), ("source", "2.1k", "files, spans"),
         ("diag", "5.5k", "diagnostics"), ("targets", "1.5k", "triples, layouts"), ("types", "11.3k", "type store")]
for i, (n, sz, sub) in enumerate(found):
    box(20 + i * 197, 676, 185, 50, n, sz, sub)

# legend
lg = [("done", "on rewrite"), ("landing", "landing now"), ("wip", "being written"), ("todo", "not started")]
for i, (st, t) in enumerate(lg):
    x = 20 + i * 170
    S.append(f'<g class="b {st}"><rect x="{x}" y="756" width="26" height="16" rx="3"/></g><text class="lg" x="{x+34}" y="769">{t}</text>')

svg = (f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="charmc2 source layout: entry points and tools on top, '
       f'the pipeline project, syntax, index, sema, cir, analysis and backend in the middle, the foundation directories below, '
       f'each directory marked by status">'
       '<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
       '<path d="M0,0 L10,5 L0,10 z" fill="currentColor"/></marker></defs>' + "".join(S) + '</svg>')

html = open("page.tmpl").read().replace("{{SVG}}", svg)
open("layout.html", "w").write(html)
