"""A comptime loop that decodes many `@embed_file` JSON inputs keeps its live memory objects bounded: every local,
parameter and temporary is an object, and a dead object's record is reused by the next one (its id stays dead, so a
dangling reference is still reported).  Before, 1,200 decoded loot tables kept ~11 million records (1.6 GB peak RSS).
The tests count the evaluator's peak live objects (``ct_peak_objects`` in the ``CHARMI_PHASE_TIMES`` line), never
time or memory, and check the decoded result.

    uv run python -m unittest tests.charmc.test_comptime_objects   (CHARMC=path overrides the binary)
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

PROGRAM = """import std.collections.List
import std.heap
import std.json
import std.str.String

const Entry = struct { pub name: ?String }
const Pool = struct { pub entries: List(Entry) }
const Table = struct { pub pools: List(Pool), pub random_sequence: ?String }

const SRC: [COUNT][]u8 = [EMBEDS]

/// Per table: 1000 per pool, one per entry, the length of its sequence name.
fn tally() !u64 {
    var s: u64 = 0
    for src in SRC {
        defer let t = json.decode_text(Table, heap.page(), src)?
        s +%= t.pools.len as u64 *% 1000
        for p in t.pools.as_slice() { s +%= p.entries.len as u64 }
        if &t.random_sequence is Some(r) { s +%= r.len as u64 }
    }
    Ok(s)
}

const SUM: u64 = match tally() {
    Ok(v) => if v == EXPECTED { v } else { @compile_error("wrong sum") },
    Err(_) => @compile_error("decode failed"),
}

pub fn main() void {}
"""


def table(i: int) -> dict:
    """A loot-table-shaped input: 1 to 3 pools of 1 to 4 entries."""
    pools = [{"rolls": 1, "entries": [{"type": "minecraft:item", "name": f"minecraft:item_{i}_{e}"}
                                      for e in range(1 + (i + p) % 4)]}
             for p in range(1 + i % 3)]
    return {"type": "minecraft:block", "pools": pools, "random_sequence": f"minecraft:blocks/b{i}"}


ZIP_PROGRAM = """import std.compress.zip
import std.heap

const ZIP: []u8 = @embed_file("z.zip")

fn count() usize {
    var ar = zip.Archive.open(heap.page(), ZIP, zip.Limits {}).ok() ?? return 0
    let n = ar.entries().len
    ar.deinit()
    n
}

const N: usize = if count() == ENTRIES { ENTRIES } else { @compile_error("wrong entry count") }

pub fn main() void {}
"""


class ComptimeObjectsTest(CharmiTest):
    def counters(self, src_text: str) -> dict:
        """The phase-times counters of `charmc check` of `src_text` (as main.charmi in the work directory)."""
        src = os.path.join(self.work, "main.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(src_text)
        phase = os.path.join(self.tmp, "phase.jsonl")
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["CHARMI_PHASE_TIMES"] = phase
        r = subprocess.run([*_compiler.command(), "check", src], cwd=self.work, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(phase) as f:
            lines = f.read().splitlines()
        os.remove(phase)
        out: dict = {}
        for line in lines:
            for k, v in json.loads(line).get("counters", {}).items():
                out[k] = max(out.get(k, 0), v)
        return out

    def zip_objects_made(self, n: int) -> int:
        """The objects (live or dead) `zip.Archive.open` makes at comptime over an embedded `n`-entry archive."""
        import zipfile
        with zipfile.ZipFile(os.path.join(self.work, "z.zip"), "w", zipfile.ZIP_DEFLATED) as z:
            for i in range(n):
                z.writestr(zipfile.ZipInfo(f"data/minecraft/recipe/Item_{i:05d}.json", (1980, 2, 1, 0, 0, 0)),
                           '{"type":"minecraft:crafting_shaped"}')
        return self.counters(ZIP_PROGRAM.replace("ENTRIES", str(n)))["ct_objects_made"]

    def test_zip_open_objects_per_entry(self) -> None:
        # Each made object keeps an id entry, so they bound the memory per entry.  Interpreted, the central
        # directory's byte reads and the name sort's per-byte compares made ~8,000 per entry (a 10.7k-entry data
        # pack needed over 8 GB); natively (sema/ct/native.charmi) about 750 are left.
        few = self.zip_objects_made(100)
        many = self.zip_objects_made(400)
        self.assertLess((many - few) / 300, 1_500)

    def peak_objects(self, n: int) -> int:
        """The evaluator's peak live objects decoding `n` tables (the sum checked at compile time)."""
        os.makedirs(os.path.join(self.work, "d"), exist_ok=True)
        expected = 0
        for i in range(n):
            t = table(i)
            expected += 1000 * len(t["pools"]) + sum(len(p["entries"]) for p in t["pools"]) + len(t["random_sequence"])
            with open(os.path.join(self.work, "d", f"{i}.json"), "w", encoding="utf-8") as f:
                json.dump(t, f, indent=2)
        embeds = ", ".join(f'@embed_file("d/{i}.json")' for i in range(n))
        src = os.path.join(self.work, "main.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(PROGRAM.replace("COUNT", str(n)).replace("EMBEDS", embeds).replace("EXPECTED", str(expected)))
        phase = os.path.join(self.tmp, "phase.jsonl")
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["CHARMI_PHASE_TIMES"] = phase
        r = subprocess.run([*_compiler.command(), "check", src], cwd=self.work, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(phase) as f:
            lines = f.read().splitlines()
        os.remove(phase)
        return max(json.loads(line).get("counters", {}).get("ct_peak_objects", 0) for line in lines)

    def test_decoding_many_embeds_keeps_objects_bounded(self) -> None:
        # Every object ever made stayed: ~9,000 per table here, 900,000 for 100.  Now only the live ones count.
        few = self.peak_objects(20)
        self.assertGreater(few, 0)
        many = self.peak_objects(100)
        self.assertLess(many, 10_000)
        # Each table still costs a few live objects (its embed's name and value); a leak is ~9,000 per table.
        self.assertLess((many - few) / 80, 100)


if __name__ == "__main__":
    unittest.main()
