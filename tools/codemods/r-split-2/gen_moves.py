"""Regenerate moves.tsv (one `charmc move --batch` file, one analysis) from the split plan in SPLIT below.

Each entry is (source module, destination module, ranges of declaration START lines in the ORIGINAL source);
`@NAME` is a single declaration (a const the outline does not list).  Run from the repo root at the pre-split commit:
    uv run python tools/codemods/r-split-2/gen_moves.py > tools/codemods/r-split-2/moves.tsv
"""
import re, subprocess, sys

DIR = "charmc/src/sema/"
SPLIT = [
    ("macros", "macros_text", "756-1367"),
    ("macros", "macros_raw", "1368-1682"),
    ("macros", "macros_flat", "1927-2392"),
    ("macros", "macros_ast", "2394-3113"),
    ("macros", "macros_parse", "3115-3536"),
    ("macros", "macros_meta", "3537-3675"),
    ("macros", "macros_remap", "3676-4162"),
    ("methods", "methods_report", "740-1048 1195-1231"),
    ("methods", "methods_prim", "1049-1194 1887-2658"),
    ("methods", "methods_recv", "1232-1886"),
    ("methods", "methods_special", "2921-3308"),
    ("methods", "methods_vector", "3410-3828"),
    ("reflect_body", "reflect_runtime", "1306-1768"),
    ("reflect_body", "reflect_build", "1811-2192"),
    ("state", "state_say", "1622-1795 1897-2012 2287-2349"),
    ("state", "state_report", "2013-2286"),
    ("state", "state_env", "2388-2700"),
    ("state", "state_values", "445-644 2703-2780"),
    ("stmts", "stmts_defer", "371-955"),
    ("stmts", "stmts_let", "1047-1696"),
    ("template_call", "template_infer", "66-603"),
    ("template_call", "template_source", "604-1235"),
    ("templates", "templates_notes", "221-494"),
    ("templates", "templates_memo", "828-1182"),
    ("templates", "templates_nominal", "1183-1466"),
    ("ops", "ops_unary", "201-536"),
    ("ops", "ops_compare", "671-1014 1517-1707"),
    ("ops", "ops_divshift", "1709-1902"),
    ("trycoalesce", "trycoalesce_coalesce", "741-1387"),
    ("trycoalesce", "trycoalesce_pipe", "1388-1726 2044-2170"),
    ("type_eval", "type_eval_units", "375-509"),
    ("type_eval", "type_eval_range", "1659-1969"),
    ("type_eval", "type_eval_fn", "1970-2107"),
    ("type_eval", "type_eval_lookup", "2163-2657"),
    ("types", "types_preds", "2984-3353"),
    ("types", "types_variants", "3355-3566"),
    ("types", "types_names", "3571-4023"),
    ("types", "types_walk", "4031-4391"),
    ("types", "types_kind", "4398-4940"),
    ("types", "types_sendsync", "4945-5313"),
    ("types", "types_layout", "5316-5784 @SIZE_CAP"),
    ("untaken", "untaken_comptime", "1286-1857"),
    ("untaken", "untaken_nodes", "1858-2347"),
    ("untaken", "untaken_hooks", "2408-3464"),
    ("variants", "variants_dot", "923-1264"),
    ("variants", "variants_query", "1569-1990"),
    ("variants", "variants_convert", "1991-2836"),
    ("variants", "variants_util", "2837-3241"),
]

def starts(mod):
    out = subprocess.run(["./x", "outline", f"{DIR}{mod}.charmi"], capture_output=True, text=True).stdout.splitlines()
    res = []
    for l in out[1:]:
        m = re.match(r"(\d+)-\d+\t(?:pub )?(fn|const|struct|enum|var|type|union|interface|impl)\s+(\w+)", l)
        if m:
            res.append((int(m.group(1)), m.group(3)))
    return res

cache = {}
for src, dest, spec in SPLIT:
    cache.setdefault(src, starts(src))
    for part in spec.split():
        if part[0] == "@":
            lines = [part[1:]]
        else:
            a, b = map(int, part.split("-"))
            lines = [n for s, n in cache[src] if a <= s <= b]
        for name in lines:
            assert [n for _, n in cache[src]].count(name) <= 1, f"{src}.{name} is not unique"
            print(f"{DIR}{src}.charmi:{name}\t{DIR}{dest}.charmi")
