"""The Minecraft server's configuration and play states (slice 6.1b), driven
by the independent client (tests/minecraft/mcclient.py) over loopback.

Clients join offline, unencrypted, at compression threshold 256, with Client
Information view distance 2 (25 chunks); one encrypted join (the fake
session server of test_protocol.py) also uses view distance 2.  Each test
ends the server with `stop`: exit 0, equal connection counters, no leak line
(the binary is built with --leak-check).
"""

import json
import os
import shutil
import socket
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _build  # noqa: E402
import mcclient  # noqa: E402
from mcclient import Disconnected, Player, varint  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DATA = os.path.join(HERE, "data")

STONE, GRASS_ITEM, DIRT_ITEM = 1, 27, 28
STATE_AIR, STATE_STONE, STATE_GRASS, STATE_DIRT, STATE_BEDROCK = 0, 1, 9, 10, 79
PLAYER_TYPE = 128


def setUpModule():
    _build.binary()


def load(name):
    with open(os.path.join(DATA, name), encoding="utf-8") as f:
        return json.load(f)


def join(port, name, view=2, **kw):
    p = Player(port, name, view=view, **kw)
    p.joined = p.enter()
    return p


def entity_of(payload):
    e, _ = mcclient.read_varint(payload, 0)
    return e


class JoinTest(unittest.TestCase):
    def test_full_join(self):
        regs = load("registries-1.21.1.json")["registries"]
        with _build.Server() as s:
            p = join(s.port, "Alice")
            self.assertEqual(p.res.compression, 256)
            # configuration
            self.assertEqual(p.config[:2], ["feature_flags", "select_known_packs"])
            self.assertEqual(p.feature_flags, ["minecraft:vanilla"])
            self.assertEqual(p.known_packs, [("minecraft", "core", "1.21.1")])
            self.assertEqual(p.config[2:13], ["registry_data"] * 11)
            self.assertEqual(p.config[-1], "finish_configuration")
            self.assertEqual(list(p.registries), [r["id"] for r in regs])
            for r in regs:
                self.assertEqual(p.registries[r["id"]], r["entries"], r["id"])
            self.assertEqual(p.registries["minecraft:worldgen/biome"].index("minecraft:plains"), 39)
            # play: the order of the join
            names = p.joined
            self.assertEqual(names[:3], ["login", "game_state_change", "update_view_position"])
            self.assertLess(names.index("chunk_batch_start"), names.index("map_chunk"))
            self.assertLess(names.index("spawn_position"), names.index("position"))
            self.assertLess(names.index("position"), names.index("player_info"))
            self.assertLess(names.index("player_info"), names.index("window_items"))
            lp = p.login_play
            self.assertEqual(lp["game_mode"], 1)
            self.assertTrue(lp["flat"])
            self.assertFalse(lp["secure_chat"])
            self.assertEqual(lp["dimension_type"], 0)
            self.assertEqual(lp["dimension"], "minecraft:overworld")
            self.assertEqual(lp["view_distance"], 2)
            self.assertEqual(lp["hashed_seed"], 0)
            # every chunk in view: 24 sections, the flat world, plains
            p.drain(0.3)
            self.assertEqual(len(p.chunks), 25)
            self.assertEqual(set(p.chunks), {(x, z) for x in range(-2, 3) for z in range(-2, 3)})
            for ch in p.chunks.values():
                self.assertEqual(len(ch.sections), 24)
                self.assertEqual(ch.block(3, -64, 5), STATE_BEDROCK)
                self.assertEqual(ch.block(3, -63, 5), STATE_DIRT)
                self.assertEqual(ch.block(3, -62, 5), STATE_DIRT)
                self.assertEqual(ch.block(3, -61, 5), STATE_GRASS)
                self.assertEqual(ch.block(3, -60, 5), STATE_AIR)
                self.assertEqual(ch.counts[0], 1024)
                self.assertEqual(ch.bits[0], 4)
                self.assertEqual(ch.counts[1:], [0] * 23)
                self.assertEqual(set(ch.heights), {4})
                self.assertTrue(all(b == [39] * 64 for b in ch.biomes))
                self.assertEqual(len(ch.sky), 26)
                self.assertTrue(all(a == b"\xff" * 2048 for a in ch.sky))
                self.assertEqual(ch.masks, [[0x3FFFFFF], [], [], [0x3FFFFFF]])
            # the hotbar: 9 blocks in slots 36..44
            window, slots = p.hotbar
            self.assertEqual(window, 0)
            self.assertEqual(len(slots), 46)
            self.assertEqual(slots[36:39], [(STONE, 64), (GRASS_ITEM, 64), (DIRT_ITEM, 64)])
            self.assertTrue(all(x is not None for x in slots[36:45]))
            self.assertTrue(all(x is None for x in slots[:36]))
            p.close()
            _build.check_clean_exit(self, s.stop())

    def test_view_distance_is_the_smaller(self):
        with _build.Server("--view-distance", "2") as s:
            p = join(s.port, "Far", view=32)
            p.drain(0.4)
            self.assertEqual(p.login_play["view_distance"], 2)
            self.assertEqual(len(p.chunks), 25)
            p.close()
            _build.check_clean_exit(self, s.stop())

    def test_without_the_core_pack(self):
        with _build.Server() as s:
            with self.assertRaises(Disconnected) as cm:
                Player(s.port, "NoCore", packs=[("minecraft", "other", "1.21.1")])
            self.assertIn("minecraft:core", cm.exception.reason)
            _build.check_clean_exit(self, s.stop())

    def test_second_login_kicks_the_first(self):
        with _build.Server() as s:
            a = join(s.port, "Twin")
            b = join(s.port, "Twin")
            with self.assertRaises(Disconnected) as cm:
                a.until("never", timeout=3)
            self.assertEqual(cm.exception.reason, "You logged in from another location")
            b.drain(0.2)
            a.close()
            b.close()
            _build.check_clean_exit(self, s.stop())

    def test_stop_kicks_the_players(self):
        with _build.Server() as s:
            ps = [join(s.port, f"P{i}") for i in range(3)]
            t0 = time.time()
            s.command("stop")
            for p in ps:
                with self.assertRaises(Disconnected) as cm:
                    p.until("never", timeout=5)
                self.assertEqual(cm.exception.reason, "Server closed")
            rc = s._finish(10)
            self.assertLess(time.time() - t0, 3.0)
            self.assertEqual(_build.check_clean_exit(self, rc), 3)
            for p in ps:
                p.close()


@unittest.skipIf(shutil.which("curl") is None, "online mode runs `curl`, which is not on PATH")
class EncryptedJoinTest(unittest.TestCase):
    def test_encrypted_join(self):
        from test_protocol import FakeSession
        fake = FakeSession()
        try:
            with _build.Server("--online", "--session-url", fake.url) as s:
                p = join(s.port, "Notch", join=lambda h: fake.join("Notch", h))
                self.assertTrue(p.res.encrypted)
                self.assertEqual(p.uuid.hex(), "069a79f444e94726a5befca90e38aaf5")
                p.drain(0.5)
                self.assertEqual(len(p.chunks), 25)
                p.close()
                _build.check_clean_exit(self, s.stop())
        finally:
            fake.close()


class MultiplayerTest(unittest.TestCase):
    def test_two_players(self):
        with _build.Server() as s:
            a = join(s.port, "Ann")
            b = join(s.port, "Bob")
            # Ann sees Bob: Player Info Update first, then Spawn Entity
            got = a.drain(0.5)
            names = [n for n, _ in got]
            self.assertIn("spawn_entity", names, names)
            spawn = [pl for n, pl in got if n == "spawn_entity"][0]
            bob_entity = entity_of(spawn)
            self.assertEqual(spawn[varint_len(spawn):][:16], b.uuid)
            kind, _ = mcclient.read_varint(spawn, varint_len(spawn) + 16)
            self.assertEqual(kind, PLAYER_TYPE)
            infos = [i for i, (n, pl) in enumerate(got) if n == "player_info" and b.uuid in pl]
            self.assertTrue(infos)
            self.assertLess(infos[0], names.index("spawn_entity"))
            got_b = b.drain(0.3)
            ann_spawns = [pl for n, pl in got_b if n == "spawn_entity"]
            self.assertEqual(len(ann_spawns), 1)
            self.assertIn(b.joined.count("player_info") + [n for n, _ in got_b].count("player_info"), (2, 3, 4))
            # Bob moves 1 block: a relative move; 20 blocks: a teleport
            b.move(9.5, -60.0, 8.5)
            moves = [pl for n, pl in a.drain(0.3) if n in ("rel_entity_move", "entity_move_look")]
            self.assertTrue(moves)
            self.assertEqual(entity_of(moves[0]), bob_entity)
            dx, = struct.unpack(">h", moves[0][varint_len(moves[0]):][:2])
            self.assertEqual(dx, 4096)
            b.move(29.5, -60.0, 8.5)
            tps = [pl for n, pl in a.drain(0.3) if n == "entity_teleport"]
            self.assertTrue(tps)
            x, = struct.unpack(">d", tps[0][varint_len(tps[0]):][:8])
            self.assertEqual(x, 29.5)
            # chat reaches both as a System Chat Message
            t0 = time.time()
            b.chat("hello there")
            n, pl = a.until("system_chat", timeout=2)
            self.assertLess(time.time() - t0, 0.5)
            self.assertEqual(mcclient.text_of(pl)[0], "<Bob> hello there")
            n, pl = b.until("system_chat", timeout=2)
            self.assertEqual(mcclient.text_of(pl)[0], "<Bob> hello there")
            # supplementary-plane text: 128 emoji are 256 UTF-16 units, sent
            # in NBT as modified UTF-8 surrogate pairs
            b.chat("\U0001F600" * 128)
            n, pl = a.until("system_chat", timeout=2)
            self.assertIn(b"\xed\xa0\xbd\xed\xb8\x80", pl)
            self.assertEqual(mcclient.text_of(pl)[0], "<Bob> " + "\U0001F600" * 128)
            b.until("system_chat", timeout=2)
            # a command is answered "Unknown command"
            b.send("chat_command", mcclient.string("gamemode survival"))
            n, pl = b.until("system_chat", timeout=2)
            self.assertEqual(mcclient.text_of(pl)[0], "Unknown command")
            # Ann breaks a block: both get a Block Update, Ann the acknowledgement
            a.send("block_dig", varint(0) + mcclient.position(8, -61, 9) + b"\x01" + varint(7))
            n, pl = a.until("block_change", timeout=2)
            self.assertEqual(mcclient.parse_position(pl), (8, -61, 9))
            self.assertEqual(mcclient.read_varint(pl, 8)[0], STATE_AIR)
            n, pl = a.until("acknowledge_player_digging", timeout=2)
            self.assertEqual(mcclient.read_varint(pl, 0)[0], 7)
            n, pl = b.until("block_change", timeout=2)
            self.assertEqual(mcclient.parse_position(pl), (8, -61, 9))
            # Bob leaves: Ann gets Remove Entities and Player Info Remove
            b.close()
            n, pl = a.until("entity_destroy", timeout=3)
            k, pos = mcclient.read_varint(pl, 0)
            self.assertEqual((k, mcclient.read_varint(pl, pos)[0]), (1, bob_entity))
            n, pl = a.until("player_remove", timeout=3)
            self.assertEqual(pl[1:17], b.uuid)
            a.close()
            _build.check_clean_exit(self, s.stop())

    def test_out_of_view_players_are_not_spawned(self):
        with _build.Server("--view-distance", "2") as s:
            a = join(s.port, "Near")
            b = join(s.port, "Away")
            a.drain(0.3)
            b.drain(0.1)
            # Away walks 4 chunks off (in steps under 100 blocks): Near
            # removes it, then sees it again on the way back
            for x in (24.5, 40.5, 56.5, 72.5):
                b.move(x, -60.0, 8.5)
                time.sleep(0.06)
            got = [n for n, _ in a.drain(0.4)]
            self.assertIn("entity_destroy", got)
            b.move(8.5, -60.0, 8.5)
            got = a.drain(0.4)
            self.assertIn("spawn_entity", [n for n, _ in got])
            a.close()
            b.close()
            _build.check_clean_exit(self, s.stop())


def varint_len(b):
    _, pos = mcclient.read_varint(b, 0)
    return pos


class BlocksTest(unittest.TestCase):
    def test_acknowledgements_and_the_held_slot(self):
        with _build.Server() as s:
            p = join(s.port, "Builder")
            p.drain(0.2)
            # place dirt (slot 2) on top of the grass at (5, -61, 5): face 1 (+y)
            p.send("held_item_slot", struct.pack(">h", 2))
            place = lambda x, y, z, face, seq: p.send(  # noqa: E731
                "block_place", varint(0) + mcclient.position(x, y, z) + varint(face) + struct.pack(">fff?", 0.5, 1.0, 0.5,
                                                                                                    False) + varint(seq))
            place(5, -61, 5, 1, 1)
            n, pl = p.until("block_change", timeout=2)
            self.assertEqual(mcclient.parse_position(pl), (5, -60, 5))
            self.assertEqual(mcclient.read_varint(pl, 8)[0], STATE_DIRT)
            n, pl = p.until("acknowledge_player_digging", timeout=2)
            self.assertEqual(mcclient.read_varint(pl, 0)[0], 1)
            # slot 9 is out of range: ignored, still dirt
            p.send("held_item_slot", struct.pack(">h", 9))
            p.send("held_item_slot", struct.pack(">h", -1))
            place(6, -61, 5, 1, 2)
            n, pl = p.until("block_change", timeout=2)
            self.assertEqual(mcclient.read_varint(pl, 8)[0], STATE_DIRT)
            n, pl = p.until("acknowledge_player_digging", timeout=2)
            self.assertEqual(mcclient.read_varint(pl, 0)[0], 2)
            # slot 0 is stone; a place out of reach is acknowledged and not done
            p.send("held_item_slot", struct.pack(">h", 0))
            place(40, -61, 5, 1, 3)
            got = p.drain(0.3)
            names = [n for n, _ in got]
            self.assertNotIn("block_change", names)
            acks = [mcclient.read_varint(pl, 0)[0] for n, pl in got if n == "acknowledge_player_digging"]
            self.assertEqual(acks, [3])
            # a place on an occupied block is acknowledged and not done
            place(5, -61, 5, 0, 4)  # below the grass is dirt
            got = p.drain(0.3)
            self.assertNotIn("block_change", [n for n, _ in got])
            # digging below the world is acknowledged only
            p.send("block_dig", varint(0) + mcclient.position(5, -65, 5) + b"\x01" + varint(5))
            n, pl = p.until("acknowledge_player_digging", timeout=2)
            self.assertEqual(mcclient.read_varint(pl, 0)[0], 5)
            # dig the dirt placed first
            p.send("block_dig", varint(0) + mcclient.position(5, -60, 5) + b"\x01" + varint(6))
            n, pl = p.until("block_change", timeout=2)
            self.assertEqual((mcclient.parse_position(pl), mcclient.read_varint(pl, 8)[0]), ((5, -60, 5), STATE_AIR))
            # creative slots are ignored (no decode of item components)
            p.send("set_creative_slot", struct.pack(">h", 36) + varint(1) + varint(STONE) + varint(1) + varint(0)
                   + b"\x00\x00")
            p.drain(0.1)
            p.close()
            _build.check_clean_exit(self, s.stop())


class RulesTest(unittest.TestCase):
    def test_keep_alive_timeout(self):
        # The server kicks a client whose keep-alive is unanswered for 3 x
        # --keepalive-ms.  The joining "Sleepy" client must answer its
        # keep-alives while it reads its chunks, so the interval is long
        # enough (2 s, a 6 s limit) that a starved client under CI load (35-60
        # on 16 cores) still answers in time (D-460); the test asserts on
        # the kick reason, not on how long it took, and the 60 s read bound
        # only stops a hung test.
        with _build.Server("--keepalive-ms", "2000") as s:
            p = join(s.port, "Sleepy")
            p.keep_alive = False
            p.c.sock.settimeout(60)  # the kick comes after 6 s; the client's 5 s read bound would end first
            with self.assertRaises(Disconnected) as cm:
                p.until("never", timeout=60)
            self.assertEqual(cm.exception.reason, "Timed out")
            ok = join(s.port, "Awake")
            ok.drain(1.0)  # answers its keep-alives: still in
            ok.chat("still here")
            n, pl = ok.until("system_chat", timeout=2)
            p.close()
            ok.close()
            _build.check_clean_exit(self, s.stop())

    def test_bad_moves(self):
        with _build.Server() as s:
            p = join(s.port, "Mover")
            p.drain(0.2)
            # over 100 blocks: teleported back to where it was
            before = p.teleports
            p.move(500.0, -60.0, 8.5)
            p.until("position", timeout=2)
            p.drain(0.2)
            self.assertEqual(p.pos, (8.5, -60.0, 8.5))
            self.assertEqual(p.teleports, before + 1)
            # NaN kicks
            p.send("position", struct.pack(">ddd?", float("nan"), -60.0, 8.5, True))
            with self.assertRaises(Disconnected) as cm:
                p.until("never", timeout=3)
            self.assertIn("Invalid move", cm.exception.reason)
            p.close()
            _build.check_clean_exit(self, s.stop())

    def test_crossing_a_chunk_border(self):
        with _build.Server() as s:
            p = join(s.port, "Walker")
            p.drain(0.3)
            self.assertEqual(len(p.chunks), 25)
            p.move(24.5, -60.0, 8.5)  # chunk (1, 0)
            got = p.drain(0.4)
            names = [n for n, _ in got]
            self.assertIn("update_view_position", names)
            self.assertEqual(names.count("unload_chunk"), 5)
            self.assertEqual(set(p.chunks), {(x, z) for x in range(-1, 4) for z in range(-2, 3)})
            p.close()
            _build.check_clean_exit(self, s.stop())


class BackpressureTest(unittest.TestCase):
    def test_a_player_who_stops_reading(self):
        # Compression off: a compressed chunk is about 300 bytes, so the
        # kernel's socket buffers (megabytes on loopback) would take minutes
        # to fill before a write stalls (decisions D-415).
        with _build.Server("--compression-threshold", "-1") as s:
            fast = join(s.port, "Fast")
            slow = Player(s.port, "Slow", view=8)
            # Slow stops reading and walks back and forth 90 blocks: each
            # step asks for a whole view of new chunks (16 per tick)
            slow.c.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            fast.drain(0.2)
            kicked = False
            t0 = time.time()
            x = 8.5
            while time.time() - t0 < 15:
                x = 98.5 if x == 8.5 else 8.5
                try:
                    slow.send("teleport_confirm", varint(1))
                    slow.move(x, -60.0, 8.5)
                except OSError:
                    kicked = True
                    break
                # the other player's chat still arrives within 200 ms
                t1 = time.time()
                fast.chat("ping")
                fast.until("system_chat", timeout=2)
                self.assertLess(time.time() - t1, 0.2)
                if any(n == "player_remove" for n, _ in fast.drain(0.05)):
                    kicked = True
                    break
            self.assertTrue(kicked, "the slow player was never kicked")
            slow.close()
            fast.close()
            rc = s.stop()
            self.assertIn("Slow lost connection: too slow\n", rc[1])
            _build.check_clean_exit(self, rc)


if __name__ == "__main__":
    unittest.main()
