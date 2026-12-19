"""Comptime gzip/zlib inflate uses native acceleration (`sema.ct.native`) and
reuses freed comptime byte-heap storage (`sema.ct.byte_heap` / `Values.bytes`),
keeping eval counters and peak memory flat/bounded with no wall-clock assertions.

    uv run python -m unittest tests.unit.test_ct_inflate_perf
"""

from __future__ import annotations

import gzip
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

from tests.unit.gaps import gap
from tests import compiler

CT_STAT = re.compile(r"^charmi ct: objects (\d+) aggs (\d+) enums (\d+) steps (\d+) branches (\d+)$", re.M)
SEMA_MEM = re.compile(r"^charmi mem: sema live (\d+) MiB, peak (\d+) MiB$", re.M)


def _pack_templates(count: int, payload_size: int) -> tuple[bytes, int, int]:
    """Pack `count` distinct gzip streams (~`payload_size` inflated bytes each)
    into a simple index+payload blob: u32 count, count * (u32 off, u32 len), data.
    Returns (blob, total_inflated_bytes, combined_crc32).
    """
    compressed: list[bytes] = []
    total_len = 0
    combined_crc = 0
    # Deterministic varied data so deflate produces real Huffman + LZ77 blocks.
    chunk = bytes((i * 31 + 17) & 0xFF for i in range(256))
    for i in range(count):
        hdr = f"template-{i:04d}-".encode("ascii")
        raw = bytearray()
        while len(raw) < payload_size:
            raw.extend(hdr)
            raw.extend(chunk)
            raw.extend(struct.pack("<I", i ^ len(raw)))
        raw_bytes = bytes(raw[:payload_size])
        total_len += len(raw_bytes)
        combined_crc = zlib.crc32(raw_bytes, combined_crc) & 0xFFFFFFFF
        compressed.append(gzip.compress(raw_bytes, compresslevel=6, mtime=0))
    out = bytearray(struct.pack("<I", count))
    offset = 0
    for c in compressed:
        out.extend(struct.pack("<II", offset, len(c)))
        offset += len(c)
    for c in compressed:
        out.extend(c)
    return bytes(out), total_len, combined_crc


SCALED_TEMPLATE_SRC = """import std.collections.List
import std.compress.gzip
import std.hash.crc32
import std.heap
import std.math

extern "c" {
    fn printf(fmt: *u8, ...) i32
}

const BLOB: []u8 = @embed_file("templates.bin")
const LIMIT: usize = __LIMIT__

fn inflate_all(body: []u8, limit: usize) (usize, u32) {
    let count = (math.load_le(u32, body, 0) ?? 0) as usize
    let data_base = 4 +% count *% 8
    var total: usize = 0
    var crc: u32 = 0
    var i: usize = 0
    while i < limit {
        let at = 4 +% i *% 8
        let off = (math.load_le(u32, body, at) ?? 0) as usize
        let len = (math.load_le(u32, body, at +% 4) ?? 0) as usize
        let Some(bytes) = body.slice(data_base +% off, data_base +% off +% len) else {
            return (0, 0)
        }
        var out = List(u8).init(heap.page())
        if gzip.decompress(bytes, &mut out, 4000000).is_err() {
            out.deinit()
            return (0, 0)
        }
        total +%= out.len()
        crc = crc32.crc32_update(crc, out.as_slice())
        out.deinit()
        i +%= 1
    }
    (total, crc)
}

const CT_RESULT: (usize, u32) = inflate_all(BLOB, LIMIT)

pub fn main() i32 {
    let rt = inflate_all(BLOB, LIMIT)
    let same = rt.0 == CT_RESULT.0 and rt.1 == CT_RESULT.1
    unsafe { printf("%zu %08x %d\\n".ptr, CT_RESULT.0, CT_RESULT.1, if same { 1 } else { 0 }) }
    0
}
"""

COMPARE_SRC = """import std.collections.List
import std.compress.__MOD__
import std.heap

const DATA: []u8 = @embed_file("payload.bin")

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

const LEN: usize = comptime {
    let boxed = boxed_copy(DATA.len, DATA)
    let s: []u8 = __INPUT__
    var total: usize = 0
    for _ in 0usize..__REPS__usize {
        var out = List(u8).init(heap.page())
        if __MOD__.decompress(s, &mut out, 1 << 20).is_err() {
            @compile_error("decompress failed")
        }
        total +%= out.len()
        out.deinit()
    }
    total
}

pub fn main() void { _ = LEN }
"""

BYTE_HEAP_LOOP_SRC = """import std.collections.List
import std.heap

const CHUNK: []u8 = @embed_file("chunk.bin")
const ITERS: usize = __ITERS__

const TOTAL: usize = comptime {
    var sum: usize = 0
    var i: usize = 0
    while i < ITERS {
        var buf = List(u8).init(heap.page())
        if buf.extend_from_slice(CHUNK).is_err() {
            @compile_error("alloc failed")
        }
        sum +%= buf.len() +% (*(buf.as_slice().get(65535) ?? &0) as usize)
        buf.deinit()
        i +%= 1
    }
    sum
}

pub fn main() void { _ = TOTAL }
"""


def _run_check_stats(
    directory: str,
    program: str,
) -> tuple[int, int, int, int, float]:
    """Run `charmi check` with `CHARMI_MEM_STATS=1` and return
    `(sum_branches, max_branches, max_steps, sema_peak_mib, child_max_rss_mib)`.
    """
    src_path = os.path.join(directory, "main.charmi")
    with open(src_path, "w", encoding="utf-8") as f:
        f.write(program)
    env = dict(os.environ, CHARMI_MEM_STATS="1", CHARMI_NO_CACHE="1")
    out_path = os.path.join(directory, "check.stdout")
    err_path = os.path.join(directory, "check.stderr")
    with open(out_path, "wb") as out_f, open(err_path, "wb") as err_f:
        proc = subprocess.Popen(
            [*compiler.command(), "check", "main.charmi"],
            cwd=directory,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out_f,
            stderr=err_f,
        )
        _, status, rusage = os.wait4(proc.pid, 0)
    proc.returncode = os.waitstatus_to_exitcode(status)
    with open(out_path, "r", encoding="utf-8", errors="replace") as f:
        stdout = f.read()
    with open(err_path, "r", encoding="utf-8", errors="replace") as f:
        stderr = f.read()
    if proc.returncode != 0:
        raise AssertionError(f"charmi check failed (exit {proc.returncode}):\n{stdout}\n{stderr}")
    ct_matches = list(CT_STAT.finditer(stderr))
    if not ct_matches:
        raise AssertionError(f"missing CHARMI_MEM_STATS ct line:\n{stderr}")
    mem_match = SEMA_MEM.search(stderr)
    if mem_match is None:
        raise AssertionError(f"missing CHARMI_MEM_STATS sema mem line:\n{stderr}")
    max_steps = max(int(m.group(4)) for m in ct_matches)
    branches_list = [int(m.group(5)) for m in ct_matches]
    sum_branches = sum(branches_list)
    max_branches = max(branches_list)
    sema_peak_mib = int(mem_match.group(2))
    # ru_maxrss is bytes on macOS, KiB on Linux.
    rss_mib = rusage.ru_maxrss / (1024 * 1024) if sys.platform == "darwin" else rusage.ru_maxrss / 1024.0
    return sum_branches, max_branches, max_steps, sema_peak_mib, rss_mib


class ComptimeInflatePerfTest(unittest.TestCase):
    @gap("compiler/src/sema/consteval/TODO.md", "compile-time memory and values: C0003, T0011 where the program is valid")
    def test_scaled_gzip_templates_bounded_memory_and_bit_identity(self) -> None:
        # 400 templates * 28.5 KiB ~= 11.4 MiB inflated (matches a game server's 400-template benchmark).
        blob, want_len_400, want_crc_400 = _pack_templates(400, 29_184)
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "templates.bin"), "wb") as f:
                f.write(blob)

            sum_b_50, _, _, peak_50, _ = _run_check_stats(
                d, SCALED_TEMPLATE_SRC.replace("__LIMIT__", "50")
            )
            sum_b_400, _, steps_400, peak_400, rss_400 = _run_check_stats(
                d, SCALED_TEMPLATE_SRC.replace("__LIMIT__", "400")
            )

            # Bounded memory: inflating 11.4 MiB across 400 templates must stay well below 2 GiB
            # and grow flatly from 50 -> 400 (freed byte buffers are reused).
            self.assertLess(rss_400, 2048.0, f"400-template peak RSS exceeded 2 GiB: {rss_400:.1f} MiB")
            self.assertLess(peak_400, 512, f"400-template sema peak too high: {peak_400} MiB")
            self.assertLess(
                peak_400 - peak_50,
                64,
                f"memory grew too much from 50 to 400 templates: peak_50={peak_50} MiB, peak_400={peak_400} MiB",
            )
            # Linear eval counters: native gzip + crc32 charge 1 step / 64 bytes (~912/template),
            # vs ~200k branches/template when interpreted.
            self.assertLess(
                sum_b_400 - sum_b_50,
                500_000,
                f"expected <500k extra branches for +350 templates, got {sum_b_400 - sum_b_50}",
            )
            self.assertLess(steps_400, 200_000, f"expected inline-path steps < 200k, got {steps_400}")
            self.assertGreater(sum_b_400, sum_b_50)

            # Build and run the 400-template binary to verify bit-identity with run-time & Python gzip.
            bin_path = os.path.join(d, "check_bit_identity")
            build = subprocess.run(
                [*compiler.command(), "build", "main.charmi", "-o", bin_path],
                cwd=d,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=300,
            )
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run(
                [bin_path],
                cwd=d,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual(run.stdout.strip(), f"{want_len_400} {want_crc_400:08x} 1")

    @gap("compiler/src/sema/consteval/TODO.md", "compile-time memory and values: C0003, T0011 where the program is valid")
    def test_gzip_and_zlib_native_fewer_eval_steps_than_interpreted(self) -> None:
        raw = b"charmi comptime native inflate test payload! " * 12  # ~540 bytes
        cases = [
            ("gzip", gzip.compress(raw, compresslevel=6, mtime=0)),
            ("zlib", zlib.compress(raw, level=6)),
        ]
        for mod, payload in cases:
            with self.subTest(mod=mod), tempfile.TemporaryDirectory() as d:
                with open(os.path.join(d, "payload.bin"), "wb") as f:
                    f.write(payload)
                base = COMPARE_SRC.replace("__MOD__", mod)
                nat_1, _, nat_s1, _, _ = _run_check_stats(
                    d, base.replace("__INPUT__", "DATA").replace("__REPS__", "1")
                )
                nat_6, _, nat_s6, _, _ = _run_check_stats(
                    d, base.replace("__INPUT__", "DATA").replace("__REPS__", "6")
                )
                int_1, _, int_s1, _, _ = _run_check_stats(
                    d, base.replace("__INPUT__", "&boxed.data").replace("__REPS__", "1")
                )
                int_6, _, int_s6, _, _ = _run_check_stats(
                    d, base.replace("__INPUT__", "&boxed.data").replace("__REPS__", "6")
                )
                nat_db = nat_6 - nat_1
                int_db = int_6 - int_1
                nat_ds = nat_s6 - nat_s1
                int_ds = int_s6 - int_s1
                self.assertGreater(
                    int_db,
                    nat_db * 50,
                    f"{mod}: expected >50x branch reduction (native={nat_db}, interp={int_db})",
                )
                self.assertGreater(
                    int_ds,
                    nat_ds * 10,
                    f"{mod}: expected >10x step reduction (native={nat_ds}, interp={int_ds})",
                )

    @gap("compiler/src/sema/consteval/TODO.md", "compile-time memory and values: C0003, T0011 where the program is valid")
    def test_byte_heap_reuse_keeps_memory_flat(self) -> None:
        # 400 * 64 KiB = 25.6 MiB of byte-heap allocations freed each iteration.
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "chunk.bin"), "wb") as f:
                f.write(bytes((i * 13 + 7) & 0xFF for i in range(65536)))
            _, _, _, peak_20, _ = _run_check_stats(d, BYTE_HEAP_LOOP_SRC.replace("__ITERS__", "20"))
            _, _, _, peak_400, _ = _run_check_stats(d, BYTE_HEAP_LOOP_SRC.replace("__ITERS__", "400"))
            self.assertLess(
                peak_400 - peak_20,
                16,
                f"byte_heap did not reuse freed blocks: peak_20={peak_20} MiB, peak_400={peak_400} MiB",
            )


if __name__ == "__main__":
    unittest.main()
