"""Comptime `std.json` parsing uses native acceleration (`sema.ct.native`),
reducing evaluator step counts (`branches` in `CHARMI_MEM_STATS`) by >5x and
keeping a 10k-node fixture well below the step budget without wall-clock tests.

    uv run python -m unittest tests.unit.test_ct_json_perf
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

STAT = re.compile(r"^charmi ct: objects (\d+) aggs (\d+) enums (\d+) steps (\d+) branches (\d+)$", re.M)

NATIVE_10K = """import std.json
const DATA = @embed_file("data.json")
const DOC: json.Document = json.parse_const(DATA)
pub fn main() void { _ = DOC.node_count() }
"""

DECODE_10K = """import std.json
const Row = struct { pub id: u32, pub name: []u8, pub ok: bool, pub vals: []u32 }
const DATA = @embed_file("data.json")
const ROWS: []Row = json.decode_const([]Row, DATA)
pub fn main() void { _ = ROWS.len }
"""

COMPARE_1K = """import std.heap
import std.json
const DATA = @embed_file("data.json")
fn Boxed(comptime N: usize) type {
    struct {
        pub pad: u8,
        pub data: [N]u8,
    }
}
fn boxed_copy(comptime N: usize, s: []u8) Boxed(N) {
    var buf: [N]u8 = [0u8] ** N
    for i in 0..s.len { if i < N { buf[i] = s[i] } }
    Boxed(N) { pad: 0, data: buf }
}
const COUNT: usize = comptime {
    let s: []u8 = __INPUT__
    match json.parse(heap.page(), s) {
        Ok(d) => {
            let n = d.node_count()
            d.deinit()
            n
        },
        Err(_) => 0,
    }
}
pub fn main() void { _ = COUNT }
"""


def _max_stats(program: str, payload: str) -> tuple[int, int]:
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "data.json"), "w", encoding="utf-8") as f:
            f.write(payload)
        with open(os.path.join(d, "main.charmi"), "w", encoding="utf-8") as f:
            f.write(program)
        env = dict(os.environ, CHARMI_MEM_STATS="1", CHARMI_NO_CACHE="1")
        r = subprocess.run([*compiler.command(), "check", "main.charmi"], cwd=d, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise AssertionError(r.stdout + r.stderr)
        matches = list(STAT.finditer(r.stderr))
        if not matches:
            raise AssertionError(f"missing CHARMI_MEM_STATS output:\n{r.stderr}")
        return max(int(m.group(4)) for m in matches), max(int(m.group(5)) for m in matches)


def _max_branches(program: str, payload: str) -> int:
    return _max_stats(program, payload)[1]


class ComptimeJsonPerfTest(unittest.TestCase):
    @gap("compiler/src/sema/consteval/TODO.md", "compile-time memory and values: C0003, T0011 where the program is valid")
    def test_10k_node_fixture_eval_steps(self) -> None:
        # 1,112 objects * 9 nodes + 1 root array = 10,009 nodes.
        data = [{"id": i, "name": f"item_{i}", "ok": (i % 2 == 0), "vals": [i, i + 1]} for i in range(1112)]
        branches = _max_branches(NATIVE_10K, json.dumps(data))
        self.assertLess(branches, 25_000, f"expected native 10k-node parse < 25k branches, got {branches}")

    @gap("compiler/src/sema/consteval/TODO.md", "compile-time memory and values: C0003, T0011 where the program is valid")
    def test_10k_node_decode_const_eval_steps(self) -> None:
        # 1,112 objects * 9 nodes + 1 root array = 10,009 nodes decoded into structs.
        data = [{"id": i, "name": f"item_{i}", "ok": (i % 2 == 0), "vals": [i, i + 1]} for i in range(1112)]
        steps, branches = _max_stats(DECODE_10K, json.dumps(data))
        self.assertLess(steps, 80_000, f"expected 10k-node decode_const < 80k steps, got {steps}")
        self.assertLess(branches, 160_000, f"expected 10k-node decode_const < 160k branches, got {branches}")

    @gap("compiler/src/sema/consteval/TODO.md", "compile-time memory and values: C0003, T0011 where the program is valid")
    def test_native_is_at_least_5x_fewer_eval_steps_than_interpreted(self) -> None:
        # 112 objects * 9 nodes + 1 = 1,009 nodes.
        data = [{"id": i, "name": f"item_{i}", "ok": (i % 2 == 0), "vals": [i, i + 1]} for i in range(112)]
        payload = json.dumps(data)
        native_branches = _max_branches(COMPARE_1K.replace("__INPUT__", "DATA"), payload)
        interp_branches = _max_branches(
            COMPARE_1K.replace("__INPUT__", "&boxed_copy(DATA.len, DATA).data"),
            payload,
        )
        self.assertGreater(interp_branches, native_branches * 5,
                           f"expected >= 5x eval-step reduction: native={native_branches}, interp={interp_branches}")


if __name__ == "__main__":
    unittest.main()
