"""The build cache's `ct` namespace (sema.ct_cache): a constant's comptime result is evaluated once per input it
depends on.  The tests count evaluations (``ct_hits`` / ``ct_evals`` in the ``CHARMI_PHASE_TIMES`` lines), never
time: a second check of the same module evaluates nothing, an edit of a function the evaluation never entered keeps
the hit, an edit of one it entered (or of the file it embedded) evaluates again, and a cached C0005 is reported again
at the same span.

    uv run python -m unittest tests.charmc.test_comptime_result_cache   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_charmi_cmd import CharmiTest, TIMEOUT  # noqa: E402

# `TABLE` is reached through `fill` and `step`; `DATA_SUM` reads data.txt; `unrelated` is never evaluated.  Both
# helpers sit above the constants, `unrelated` below them, so editing it moves no span the records name.
PROGRAM = """const DATA = @embed_file("data.txt")

fn step(i: usize) u8 { u8.try_from((i *% 7 +% STEP_K) % 251) ?? 0 }

fn fill() [64]u8 {
    var t = [0u8] ** 64
    for i in 0..64 { t[i] = step(i) }
    t
}

fn sum() u32 {
    var s: u32 = 0
    for b in DATA { s +%= b as u32 }
    s
}

const TABLE: [64]u8 = fill()
const DATA_SUM: u32 = sum()

fn unrelated() u32 { UNRELATED_K }

pub fn main() void {
    let _ = TABLE[3]
    let _ = DATA_SUM
    let _ = unrelated()
}
"""

# The C0005 comes from the evaluation of `N`'s initializer (a function body's `@compile_error` is reported when
# the body is checked instead, whatever evaluates it).
ERROR_PROGRAM = """const LIMIT: u32 = 7

const N: u32 = if LIMIT > 3 { @compile_error("the table is too large") } else { LIMIT }

pub fn main() void { let _ = N }
"""

# `table` calls `helper` before it exists: the instance's N0001 must not leave a cached value of `T` that the fixed
# program (the same `table`, a new `helper`, which no record can name) would replay.
BROKEN_PROGRAM = """fn table(comptime k: u32) u32 { k +% helper(k) }

const T: u32 = table(3)

HELPER
pub fn main() void { let _ = T }
"""



class ComptimeResultCacheTest(CharmiTest):
    def write(self, text: str, data: str = "abc") -> str:
        with open(os.path.join(self.work, "data.txt"), "w", encoding="utf-8") as f:
            f.write(data)
        src = os.path.join(self.work, "main.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(text)
        return src

    def check(self, src: str, ok: bool = True) -> tuple[dict[str, int], str]:
        """The `ct` counters of `charmi check src` and its output.  Only the `ct` namespace is on, so every check
        runs the front end (a `build` hit would skip it)."""
        phase = os.path.join(self.tmp, "phase.jsonl")
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["CHARMI_PHASE_TIMES"] = phase
        env["CHARMI_CACHE_ONLY"] = "ct"
        r = subprocess.run([*_compiler.command(), "check", src], cwd=self.work, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        counts = {"ct_hits": 0, "ct_evals": 0, "ct_hashes": 0}
        with open(phase) as f:
            for line in f.read().splitlines():
                got = json.loads(line).get("counters", {})
                for k in counts:
                    counts[k] += got.get(k, 0)
        os.remove(phase)
        return counts, r.stdout + r.stderr

    def program(self, step_k: int = 1, unrelated_k: int = 1) -> str:
        return PROGRAM.replace("STEP_K", str(step_k)).replace("UNRELATED_K", str(unrelated_k))

    def test_second_check_evaluates_nothing(self) -> None:
        src = self.write(self.program())
        cold, _ = self.check(src)
        self.assertGreaterEqual(cold["ct_evals"], 2, cold)
        warm, _ = self.check(src)
        self.assertEqual(warm["ct_evals"], 0, warm)
        self.assertGreaterEqual(warm["ct_hits"], 2, warm)

    def test_unrelated_edit_hits_reached_edit_misses(self) -> None:
        src = self.write(self.program())
        self.check(src)
        self.write(self.program(unrelated_k=2))
        warm, _ = self.check(src)
        self.assertEqual(warm["ct_evals"], 0, warm)
        # `step` is entered by TABLE's evaluation only: TABLE misses, DATA_SUM still hits.
        self.write(self.program(step_k=2))
        edited, _ = self.check(src)
        self.assertEqual(edited["ct_evals"], 1, edited)
        self.assertGreaterEqual(edited["ct_hits"], 1, edited)

    def test_embed_edit_misses(self) -> None:
        src = self.write(self.program())
        self.check(src)
        self.write(self.program(), data="abcd")
        edited, _ = self.check(src)
        # `DATA` (the embed itself) and `DATA_SUM` evaluate again; `TABLE` still hits.
        self.assertEqual(edited["ct_evals"], 2, edited)
        self.assertGreaterEqual(edited["ct_hits"], 1, edited)

    def test_cached_error_replays_at_the_same_span(self) -> None:
        src = self.write(ERROR_PROGRAM)
        cold, cold_out = self.check(src, ok=False)
        self.assertIn("C0005", cold_out)
        self.assertGreaterEqual(cold["ct_evals"], 1, cold)
        warm, warm_out = self.check(src, ok=False)
        self.assertEqual(warm["ct_evals"], 0, warm)
        self.assertGreaterEqual(warm["ct_hits"], 1, warm)
        self.maxDiff = None
        self.assertEqual(warm_out, cold_out)

    def test_value_checked_with_errors_is_not_stored(self) -> None:
        src = self.write(BROKEN_PROGRAM.replace("HELPER", ""))
        self.check(src, ok=False)
        self.write(BROKEN_PROGRAM.replace("HELPER", "fn helper(k: u32) u32 { k *% 10 }\n"))
        fixed, out = self.check(src)
        self.assertEqual(fixed["ct_evals"], 1, (fixed, out))  # `T` (std constants hit)

    def warm_std(self) -> None:
        """Stores the standard library's constants, so the next check's `ct_evals` counts the program's only."""
        self.check(self.write("pub fn main() void {}\n"))

    def test_block_and_instances_evaluate_nothing_warm(self) -> None:
        self.warm_std()
        src = self.write(BLOCK_PROGRAM.replace("STEP_K", "1"))
        cold, _ = self.check(src)
        # main's block and the two instances' blocks of `scaled`.
        self.assertEqual(cold["ct_evals"], 3, cold)
        warm, _ = self.check(src)
        self.assertEqual(warm["ct_evals"], 0, warm)
        self.assertGreaterEqual(warm["ct_hits"], 3, warm)

    def test_block_of_an_instance_whose_type_changed_misses(self) -> None:
        # The instance's binding is the type `Row`: the key names it, so its declaration is a dependency
        # (std.db.orm's `Database(Schema, ...)` read stale columns of an edited table).
        src = self.write(TYPE_BIND_PROGRAM.replace("FIELDS", "pub a: u64"))
        self.check(src)
        _, out = self.check(self.write(TYPE_BIND_PROGRAM.replace("FIELDS", "pub a: u64, pub b: u64")), ok=False)
        self.assertIn("two fields", out)

    def test_block_reaching_an_edited_fn_misses(self) -> None:
        self.warm_std()
        src = self.write(BLOCK_PROGRAM.replace("STEP_K", "1"))
        self.check(src)
        self.write(BLOCK_PROGRAM.replace("STEP_K", "2"))
        edited, _ = self.check(src)
        # Only main's block enters `step`.
        self.assertEqual(edited["ct_evals"], 1, edited)
        self.assertGreaterEqual(edited["ct_hits"], 2, edited)

    def test_embed_dir_hits_until_a_file_changes(self) -> None:
        assets = os.path.join(self.work, "assets")
        os.makedirs(assets, exist_ok=True)
        with open(os.path.join(assets, "a.txt"), "w", encoding="utf-8") as f:
            f.write("one")
        self.warm_std()
        src = self.write(EMBED_DIR_PROGRAM)
        cold, _ = self.check(src)
        # `ASSETS`, main's block and the constants of `std.embed`.
        self.assertGreaterEqual(cold["ct_evals"], 2, cold)
        warm, _ = self.check(src)
        self.assertEqual(warm["ct_evals"], 0, warm)
        self.assertGreaterEqual(warm["ct_hits"], 1, warm)
        with open(os.path.join(assets, "a.txt"), "w", encoding="utf-8") as f:
            f.write("two!")
        edited, _ = self.check(src)
        self.assertEqual(edited["ct_evals"], 2, edited)
        with open(os.path.join(assets, "b.txt"), "w", encoding="utf-8") as f:
            f.write("added")
        added, _ = self.check(src)
        self.assertEqual(added["ct_evals"], 2, added)

    def test_shifted_lines_edit_hits(self) -> None:
        # Lines added above every constant move each record's spans, not its text: all of them hit.
        src = self.write(self.program())
        cold, _ = self.check(src)
        self.write("\n\n// moved\n" + self.program())
        shifted, _ = self.check(src)
        self.assertEqual(shifted["ct_evals"], 0, shifted)
        self.assertGreaterEqual(shifted["ct_hits"], cold["ct_evals"], shifted)
        # The hit stored the record again at the new offsets.
        again, _ = self.check(src)
        self.assertEqual(again["ct_evals"], 0, again)

    def test_replayed_error_points_at_the_new_line(self) -> None:
        src = self.write(ERROR_PROGRAM)
        _, cold_out = self.check(src, ok=False)
        self.assertIn("main.charmi:3:", cold_out)
        self.write("\n\n" + ERROR_PROGRAM)
        warm, warm_out = self.check(src, ok=False)
        self.assertEqual(warm["ct_evals"], 0, warm)
        self.assertIn("main.charmi:5:", warm_out)
        self.assertNotIn("main.charmi:3:", warm_out)

    def test_element_spans_are_stored_and_moved(self) -> None:
        self.warm_std()
        src = self.write(ELEM_SPAN_PROGRAM)
        cold, cold_out = self.check(src, ok=False)
        self.assertIn("main.charmi:1:", cold_out)
        warm, warm_out = self.check(src, ok=False)
        self.assertEqual(warm["ct_evals"], 0, warm)
        self.assertEqual(warm_out, cold_out)
        self.write("\n" + ELEM_SPAN_PROGRAM)
        shifted, shifted_out = self.check(src, ok=False)
        self.assertEqual(shifted["ct_evals"], 0, shifted)
        self.assertIn("main.charmi:2:", shifted_out)

    def test_embeds_hash_once_and_not_on_a_hit(self) -> None:
        # A constant that decodes the files of an array of embeds (reflection inside: `std.json`) is stored too; a
        # hit whose files kept their stat reads and hashes none of them.
        self.warm_std()
        for i in range(3):
            with open(os.path.join(self.work, f"t{i}.json"), "w", encoding="utf-8") as f:
                f.write('{"n": %d}' % (i + 1))
        src = self.write(DECODE_PROGRAM)
        cold, _ = self.check(src)
        self.assertEqual(cold["ct_hashes"], 3, cold)
        warm, _ = self.check(src)
        self.assertEqual(warm["ct_evals"], 0, warm)
        self.assertEqual(warm["ct_hashes"], 0, warm)
        with open(os.path.join(self.work, "t1.json"), "w", encoding="utf-8") as f:
            f.write('{"n": 7}')
        # Only t1.json changed its stat: it alone is hashed again (the pack keeps the digests by path and stat).
        edited, _ = self.check(src, ok=False)
        self.assertEqual(edited["ct_hashes"], 1, edited)


# `XS`'s elements keep their spans in the stored value: the block's error points at the second one.
ELEM_SPAN_PROGRAM = """const XS: []u32 = &[1, 2, 3]

pub fn main() void {
    let _ = comptime { if XS[1] == 2 { @compile_error_at(&XS[1], "two is refused") } else { 0u32 } }
}
"""

# The sum of `n` over the files must be 6.
DECODE_PROGRAM = """import std.heap
import std.json

const Doc = struct { pub n: u64 }

const SRC: [3][]u8 = [@embed_file("t0.json"), @embed_file("t1.json"), @embed_file("t2.json")]

fn total() !u64 {
    var s: u64 = 0
    for src in SRC { s +%= json.decode_text(Doc, heap.page(), src)?.n }
    Ok(s)
}

const SUM: u64 = match total() {
    Ok(6) => 6,
    _ => @compile_error("wrong sum"),
}

pub fn main() void { let _ = SUM }
"""

# `main`'s block enters `step`; `scaled`'s block is evaluated once per instance (its comptime binding in the key).
BLOCK_PROGRAM = """fn step(i: u32) u32 { i *% 7 +% STEP_K }

fn scaled(comptime n: u32) u32 { comptime { n * 3 } }

pub fn main() void {
    let t = comptime {
        var s: u32 = 0
        for i in 0..64 { s +%= step(i as u32) }
        s
    }
    let _ = t
    let _ = scaled(2)
    let _ = scaled(5)
}
"""

# `width`'s block reads `Row` through its comptime binding `T` only.
TYPE_BIND_PROGRAM = """const Row = struct { FIELDS }

fn width(comptime T: type) usize { comptime { if T.size == 16 { @compile_error("two fields") } else { T.size } } }

pub fn main() void { let _ = width(Row) }
"""

EMBED_DIR_PROGRAM = """const ASSETS = @embed_dir("assets")

pub fn main() void {
    let n = comptime { ASSETS.len() +% (ASSETS.get("a.txt") ?? "").len }
    let _ = n
}
"""


if __name__ == "__main__":
    unittest.main()
