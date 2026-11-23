"""After the r-split-4 batches and ./x fmt: the style-lint fixes the lane made by hand.

The split makes these private functions `pub`, so style-lint's P1 (allocator right after `self`, comptime
parameters and capabilities) and C1 (`init_<what>`) now see them.  The baseline never grows: their parameters
are reordered and the constructors renamed, as on the lane."""
import os, re

os.chdir(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
SIG = "charmc/src/lsp/features_signature.charmi"
EDITS = [
    (
        SIG,
        "pub fn annotation_at(an: &Analysis, ix: &Index, text: []u8, off: u32, alloc: mem.Allocator) Abort!?(",
        "pub fn annotation_at(alloc: mem.Allocator, an: &Analysis, ix: &Index, text: []u8, off: u32) Abort!?(",
    ),
    (SIG, "open_call_at(text, off, alloc)?", "open_call_at(alloc, text, off)?"),
    (SIG, "pub fn open_call_at(text: []u8, off: u32, alloc: mem.Allocator)", "pub fn open_call_at(alloc: mem.Allocator, text: []u8, off: u32)"),
    (SIG, "open_call_at(text, off, out.alloc)?", "open_call_at(out.alloc, text, off)?"),
    (SIG, "pub fn annotation_field(\n    ix: &Index,", "pub fn annotation_field(\n    alloc: mem.Allocator,\n    ix: &Index,"),
    (SIG, "    active: u32,\n    alloc: mem.Allocator,\n) u32 {", "    active: u32,\n) u32 {"),
    (
        "charmc/src/lsp/features_completion.charmi",
        "annotation_at(an, ix, text, off, out.alloc)?",
        "annotation_at(out.alloc, an, ix, text, off)?",
    ),
    (
        "charmc/src/lsp/features_completion.charmi",
        "annotation_field(ix, text, u32_of(k - 1), t, active, out.alloc)",
        "annotation_field(out.alloc, ix, text, u32_of(k - 1), t, active)",
    ),
    (
        "charmc/src/lsp/index_marks.charmi",
        "pub fn classify_map_key_kind(ts: &types.Types, k: TypeId, alloc: mem.Allocator)",
        "pub fn classify_map_key_kind(alloc: mem.Allocator, ts: &types.Types, k: TypeId)",
    ),
    ("charmc/src/lsp/index_marks.charmi", "classify_map_key_kind(ts, key_ty, out.alloc)?", "classify_map_key_kind(out.alloc, ts, key_ty)?"),
    (
        "charmc/src/tools/testrun_fuzz.charmi",
        "pub fn spawn_fuzz_worker(\n    env: &Env,\n    exe: []u8,",
        "pub fn spawn_fuzz_worker(\n    env: &Env,\n    alloc: mem.Allocator,\n    exe: []u8,",
    ),
    ("charmc/src/tools/testrun_fuzz.charmi", "    runner: ?[]u8,\n    alloc: mem.Allocator,\n) Abort!FuzzWorker", "    runner: ?[]u8,\n) Abort!FuzzWorker"),
    (
        "charmc/src/tools/testrun_fuzz.charmi",
        "spawn_fuzz_worker(env, exe, idx, tmp, w, wenv.as_slice(), args.runner, alloc)?",
        "spawn_fuzz_worker(env, alloc, exe, idx, tmp, w, wenv.as_slice(), args.runner)?",
    ),
    (
        "charmc/src/tools/testrun_variants.charmi",
        "pub fn variant_run(\n    env: &Env,\n    args: &TestArgs,",
        "pub fn variant_run(\n    env: &Env,\n    alloc: mem.Allocator,\n    args: &TestArgs,",
    ),
    ("charmc/src/tools/testrun_variants.charmi", "    k: usize,\n    alloc: mem.Allocator,\n    cap: &mut Captured,", "    k: usize,\n    cap: &mut Captured,"),
    (
        "charmc/src/tools/testrun_variants.charmi",
        "variant_run(env, args, t, path, files, k, alloc, &mut cap)",
        "variant_run(env, alloc, args, t, path, files, k, &mut cap)",
    ),
]
# c1-new-prefix: constructor variants the split makes `pub` are `init_<what>` (each used only in these files).
RENAMES = [
    ("new_here", "init_here", ["charmc/src/tools/pkgcmd_add.charmi", "charmc/src/tools/pkgcmd.charmi"]),
    ("new_line", "init_line", ["charmc/src/fmt/plugins_report.charmi"]),
    ("new_target", "init_target", ["charmc/src/tools/testrun_select.charmi"]),
]
for old, new, paths in RENAMES:
    for path in paths:
        text = open(path).read()
        if not re.search(rf"\b{old}\b", text):
            raise SystemExit(f"lint_fixes: {path}: no `{old}`")
        open(path, "w").write(re.sub(rf"\b{old}\b", new, text))

for path, old, new in EDITS:
    text = open(path).read()
    if text.count(old) != 1:
        raise SystemExit(f"lint_fixes: {path}: expected one `{old[:60]}`, found {text.count(old)}")
    open(path, "w").write(text.replace(old, new))
print("lint_fixes: P1 parameter order fixed in", len({p for p, _, _ in EDITS}), "files")
