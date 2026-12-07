"""The Minecraft server's world persistence (slice 6.1c):
the Anvil region files, decoded here independently (struct, zlib and
mcclient's NBT reader, standard library only).

* A placed block is saved by `stop`, decodes from `region/r.0.0.mca` and is
  served again by a restarted server.
* A region truncated at 20 offsets, and regions with a corrupt chunk, are
  logged and regenerated, never a crash; the next save leaves a readable
  region.
* The fatal path (accept failing 101 times: the file descriptor limit)
  exits 1 and still leaves a readable region.
"""

import os
import resource
import shutil
import signal
import socket
import struct
import sys
import tempfile
import time
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _build  # noqa: E402
import mcclient  # noqa: E402
from mcclient import Player, varint  # noqa: E402

STATE_AIR, STATE_STONE = 0, 1
DATA_VERSION = 3955


def setUpModule():
    _build.binary()


def join(port, name, view=2):
    # 30 s hang guard (same as place_stone); enter() returns on window_items, after chunk_batch_finished.
    p = Player(port, name, view=view, timeout=30)
    p.joined = p.enter(timeout=30)
    return p


def place_stone(p, x, y, z, seq=1):
    """Places the held stone (slot 0) on top of (x, y, z); the Block Update."""
    p.send("block_place", varint(0) + mcclient.position(x, y, z) + varint(1) + struct.pack(">fff?", 0.5, 1.0, 0.5,
                                                                                            False) + varint(seq))
    n, pl = p.until("block_change", timeout=30)
    return mcclient.parse_position(pl), mcclient.read_varint(pl, 8)[0]


def read_region(path):
    """{(local x, local z): (nbt root, timestamp)} of a region file, checked:
    a whole number of sectors, slots inside the file, zlib, one root tag."""
    with open(path, "rb") as f:
        data = f.read()
    assert len(data) >= 8192 and len(data) % 4096 == 0, f"region of {len(data)} bytes"
    out = {}
    for slot in range(1024):
        loc = struct.unpack(">I", data[slot * 4:slot * 4 + 4])[0]
        if loc == 0:
            continue
        off, count = loc >> 8, loc & 255
        assert off >= 2 and count >= 1 and (off + count) * 4096 <= len(data), f"slot {slot}: {off}/{count}"
        (stamp,) = struct.unpack(">I", data[4096 + slot * 4:4096 + slot * 4 + 4])
        length, kind = struct.unpack(">IB", data[off * 4096:off * 4096 + 5])
        assert kind == 2 and 1 <= length and length + 4 <= count * 4096, f"slot {slot}: {length} {kind}"
        raw = zlib.decompress(data[off * 4096 + 5:off * 4096 + 4 + length])
        _, root, end = mcclient.read_nbt_file(raw)
        assert end == len(raw), "bytes after the chunk's root tag"
        out[(slot % 32, slot // 32)] = (root, stamp)
    return out


def section_blocks(section):
    """The 4,096 block names (with properties) of a saved section."""
    pal = section["block_states"]["palette"]
    names = []
    for e in pal:
        props = e.get("Properties", {})
        names.append(e["Name"] + "".join(f"[{k}={v}]" for k, v in sorted(props.items())))
    if len(pal) == 1:
        assert "data" not in section["block_states"]
        return [names[0]] * 4096
    bits = max(4, (len(pal) - 1).bit_length())
    per = 64 // bits
    longs = section["block_states"]["data"]
    assert len(longs) == (4096 + per - 1) // per, "data length"
    out = []
    for i in range(4096):
        word = longs[i // per] & 0xFFFFFFFFFFFFFFFF
        out.append(names[(word >> ((i % per) * bits)) & ((1 << bits) - 1)])
    return out


def block_at(root, x, y, z):
    for sec in root["sections"]:
        if sec["Y"] == (y + 64) // 16 - 4:
            blocks = section_blocks(sec)
            return blocks[((y + 64) % 16) * 256 + (z & 15) * 16 + (x & 15)]
    return None


def stop_clean(test, s):
    res = s.stop()
    _build.check_clean_exit(test, res)
    return res[1]


class SaveRestartTest(unittest.TestCase):
    def test_a_placed_block_survives_a_restart(self):
        world = tempfile.mkdtemp(prefix="charmi-mc-persist-")
        try:
            with _build.Server("--world", world) as s:
                p = join(s.port, "Mason")
                self.assertEqual(place_stone(p, 5, -61, 5), ((5, -60, 5), STATE_STONE))
                # one in another region too (chunk -1, -1: region -1, -1)
                p.send("position", struct.pack(">ddd?", -1.5, -60.0, -1.5, True))
                p.until("update_view_position", timeout=30)  # the server has seen the move
                self.assertEqual(place_stone(p, -2, -61, -2, 2), ((-2, -60, -2), STATE_STONE))
                out = stop_clean(self, s)
                p.close()
            self.assertRegex(out, r"world: chunks loaded 0 \(regenerated 0\), saved 2 in 2 region writes \(0 failed\)")
            region = os.path.join(world, "region", "r.0.0.mca")
            chunks = read_region(region)
            self.assertEqual(sorted(chunks), [(0, 0)])
            root, stamp = chunks[(0, 0)]
            self.assertGreater(stamp, 1600000000)
            self.assertEqual((root["DataVersion"], root["xPos"], root["zPos"], root["yPos"], root["Status"]),
                             (DATA_VERSION, 0, 0, -4, "minecraft:full"))
            self.assertEqual(len(root["sections"]), 24)
            self.assertEqual([s["Y"] for s in root["sections"]], list(range(-4, 20)))
            self.assertEqual(len(root["Heightmaps"]["MOTION_BLOCKING"]), 37)
            self.assertEqual(root["sections"][0]["biomes"]["palette"], ["minecraft:plains"])
            self.assertEqual(block_at(root, 5, -60, 5), "minecraft:stone")
            self.assertEqual(block_at(root, 5, -61, 5), "minecraft:grass_block[snowy=false]")
            self.assertEqual(block_at(root, 6, -60, 5), "minecraft:air")
            self.assertEqual(block_at(root, 0, -64, 0), "minecraft:bedrock")
            far = read_region(os.path.join(world, "region", "r.-1.-1.mca"))
            self.assertEqual(sorted(far), [(31, 31)])
            self.assertEqual(block_at(far[(31, 31)][0], -2, -60, -2), "minecraft:stone")
            self.assertFalse(os.path.exists(region + ".tmp"))
            # a restart serves the saved blocks
            with _build.Server("--world", world) as s:
                p = join(s.port, "Mason")
                self.assertEqual(p.chunks[(0, 0)].block(5, -60, 5), STATE_STONE)
                self.assertEqual(p.chunks[(-1, -1)].block(-2, -60, -2), STATE_STONE)
                self.assertEqual(p.chunks[(1, 0)].block(20, -60, 5), STATE_AIR)
                # nothing changed: nothing is written at stop
                before = os.stat(region).st_mtime_ns
                out = stop_clean(self, s)
                p.close()
            self.assertRegex(out, r"world: chunks loaded 2 \(regenerated 0\), saved 0 in 0 region writes")
            self.assertEqual(os.stat(region).st_mtime_ns, before)
        finally:
            shutil.rmtree(world, ignore_errors=True)

    def test_autosave(self):
        with _build.Server("--autosave-ticks", "10") as s:
            p = join(s.port, "Saver")
            place_stone(p, 5, -61, 5)
            region = os.path.join(s.world, "region", "r.0.0.mca")
            # synchronize on the file appearing; the poll only ends by it (a hung server hangs the
            # test, which the stage's timeout reports as hung, never as slow)
            while not os.path.exists(region):
                time.sleep(0.05)
            self.assertEqual(block_at(read_region(region)[(0, 0)][0], 5, -60, 5), "minecraft:stone")
            out = stop_clean(self, s)
            p.close()
        self.assertRegex(out, r"saved 1 in 1 region writes \(0 failed\), saves 1\n")


def saved_region(test):
    """The bytes of a region holding chunk (0, 0) with a stone at (5, -60, 5)."""
    with _build.Server() as s:
        p = join(s.port, "Mason")
        place_stone(p, 5, -61, 5)
        stop_clean(test, s)
        p.close()
        with open(os.path.join(s.world, "region", "r.0.0.mca"), "rb") as f:
            return f.read()


def serve_region(test, data):
    """Starts a server on a world whose r.0.0.mca is `data`, joins, stops;
    (the block at (5, -60, 5) as served, the server's output, the region
    rewritten at stop or None)."""
    world = tempfile.mkdtemp(prefix="charmi-mc-corrupt-")
    try:
        os.makedirs(os.path.join(world, "region"))
        path = os.path.join(world, "region", "r.0.0.mca")
        with open(path, "wb") as f:
            f.write(data)
        with _build.Server("--world", world) as s:
            p = join(s.port, "Fixer")
            got = p.chunks[(0, 0)].block(5, -60, 5)
            res = s.stop()
            p.close()
        rc, out, err = res
        test.assertEqual((rc, err), (0, ""), out)
        after = read_region(path)  # always readable again
        return got, out, after
    finally:
        shutil.rmtree(world, ignore_errors=True)


class CorruptRegionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.good = saved_region(cls())

    def test_truncated_at_20_offsets(self):
        (loc,) = struct.unpack(">I", self.good[:4])
        at = (loc >> 8) * 4096
        (length,) = struct.unpack(">I", self.good[at:at + 4])
        end = at + 4 + length  # every cut is inside the chunk's data
        cuts = sorted({0, 1, 4, 100, 4095, 4096, 8191, 8192, 8193, 8196, 8197, 8200} |
                      {8200 + (end - 8200) * k // 9 for k in range(1, 9)})
        self.assertEqual(len(cuts), 20)

        def one(cut):
            return cut, serve_region(self, self.good[:cut])

        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(one, cuts))
        for cut, (got, out, after) in results:
            # the chunk's data is cut short: regenerated as the flat chunk
            # (a cut header also makes the slots past the cut unreadable:
            # those of the 9 chunks of the view in the region are
            # regenerated too, and every regenerated chunk is saved)
            self.assertEqual(got, STATE_AIR, f"cut at {cut}")
            self.assertIn("world: chunk 0 0 in ", out, f"cut at {cut}")
            view = [(x, z) for x in range(3) for z in range(3)]
            want = 1 + sum(1 for (x, z) in view if (x, z) != (0, 0) and (z * 32 + x) * 4 + 4 > cut)
            self.assertRegex(out, rf"chunks loaded 0 \(regenerated {want}\), saved {want} in 1 region writes",
                             f"cut at {cut}")
            self.assertEqual(len(after), want, f"cut at {cut}")
            self.assertEqual(block_at(after[(0, 0)][0], 5, -60, 5), "minecraft:air")

    def test_a_corrupt_chunk(self):
        good = self.good
        (loc,) = struct.unpack(">I", good[:4])
        at = (loc >> 8) * 4096
        flipped = bytearray(good)
        for i in range(at + 20, at + 40):
            flipped[i] ^= 0x5A
        gzip_kind = bytearray(good)
        gzip_kind[at + 4] = 1
        long_len = bytearray(good)
        long_len[at:at + 4] = struct.pack(">I", 10 ** 6)
        bad_slot = bytearray(good)
        bad_slot[0:4] = struct.pack(">I", (0x7FFF << 8) | 1)
        zero_count = bytearray(good)
        zero_count[3] = 0
        # a valid zlib stream of NBT that is not a chunk (a byte tag)
        not_chunk = bytearray(good[:at])
        body = zlib.compress(b"\x01\x00\x01x\x05")
        not_chunk += struct.pack(">IB", len(body) + 1, 2) + body
        not_chunk += b"\x00" * (-len(not_chunk) % 4096)
        # a zlib bomb: 10 MB of zeros (inflate stops at its limit)
        bomb = bytearray(good[:at])
        body = zlib.compress(b"\x0a\x00\x00" + b"\x00" * 10_000_000, 9)
        bomb += struct.pack(">IB", len(body) + 1, 2) + body
        bomb += b"\x00" * (-len(bomb) % 4096)
        for label, data in (("flipped", flipped), ("gzip", gzip_kind), ("length", long_len), ("slot", bad_slot),
                            ("count", zero_count), ("not a chunk", not_chunk), ("bomb", bomb)):
            got, out, after = serve_region(self, bytes(data))
            self.assertEqual(got, STATE_AIR, label)
            self.assertRegex(out, r"world: chunk 0 0 in .*/region is unreadable \(.*\); regenerated", label)
            self.assertEqual(block_at(after[(0, 0)][0], 5, -60, 5), "minecraft:air", label)


class FatalPathTest(unittest.TestCase):
    def test_exit_1_still_saves(self):
        # 24 descriptors: enough for the server and one player; the
        # connections opened next exhaust it, so `accept` fails (EMFILE)
        # 101 times in a row: the fatal path.
        def limit():
            resource.setrlimit(resource.RLIMIT_NOFILE, (24, 24))

        with _build.Server(preexec=limit) as s:
            p = join(s.port, "Doomed")
            place_stone(p, 5, -61, 5)
            socks = []
            # XNU drops the pending connection an `accept` that fails with EMFILE took (Linux leaves it queued and
            # fails again), so on macOS each of the 101 failures needs a connection of its own (backlog 128).
            n = 40 if sys.platform.startswith("linux") else 125
            try:
                for _ in range(n):
                    socks.append(socket.create_connection(("127.0.0.1", s.port), timeout=5))
            except OSError:
                pass
            # stdin stays open (its end would be a clean stop)
            try:
                rc = s.proc.wait(timeout=15)
            except Exception:
                rc = None
            out, err = s.proc.communicate(timeout=10) if rc is not None else ("", "")
            for c in socks:
                c.close()
            p.close()
            self.assertEqual(rc, 1, out + err)
            # `NetError.Accept(IoError)` prints its payload (std-error-context): the errno, not the doc.
            self.assertIn("error: too many open files", err)
            chunks = read_region(os.path.join(s.world, "region", "r.0.0.mca"))
            self.assertEqual(block_at(chunks[(0, 0)][0], 5, -60, 5), "minecraft:stone")


class SignalStopTest(unittest.TestCase):
    """Ctrl-C, SIGTERM and SIGHUP stop the server as `stop` does: the world is
    saved, every connection closed, exit 0 (std.os.signal).
    The handlers are installed before `listening on` is printed, so the
    signal is sent once that line has been read (no sleep)."""

    def test_ctrl_c_saves_the_world(self):
        world = tempfile.mkdtemp(prefix="charmi-mc-signal-")
        try:
            with _build.Server("--world", world) as s:
                p = join(s.port, "Mason")
                self.assertEqual(place_stone(p, 5, -61, 5), ((5, -60, 5), STATE_STONE))
                s.proc.send_signal(signal.SIGINT)
                res = s.wait_exit(15)
                p.close()
            _build.check_clean_exit(self, res)
            self.assertIn("Stopping the server (SIGINT)", res[1])
            self.assertRegex(res[1], r"world: chunks loaded 0 \(regenerated 0\), saved 1 in 1 region writes \(0 failed\)")
            chunks = read_region(os.path.join(world, "region", "r.0.0.mca"))
            self.assertEqual(block_at(chunks[(0, 0)][0], 5, -60, 5), "minecraft:stone")
        finally:
            shutil.rmtree(world, ignore_errors=True)

    def test_sigterm_and_sighup_stop_cleanly(self):
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig=sig.name), _build.Server() as s:
                s.proc.send_signal(sig)
                res = s.wait_exit(15)
                _build.check_clean_exit(self, res)
                self.assertIn(f"Stopping the server ({sig.name})", res[1])


if __name__ == "__main__":
    unittest.main()
