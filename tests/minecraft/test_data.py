"""Offline checks of examples/minecraft's version data against the vendored
minecraft-data extract (tests/minecraft/data): every packet ID in
mc/proto/ids.charmi and every row of docs/minecraft-protocol.md's packet
table, the protocol version, block states, items, entity types and
registries in mc/version.charmi and the generated mc/registries.charmi, and the rule
that version numbers and names live in those files only.
"""

import importlib.util
import json
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SRC = os.path.join(ROOT, "examples", "minecraft", "src")
IDS = os.path.join(SRC, "mc", "proto", "ids.charmi")
VERSION = os.path.join(SRC, "mc", "version.charmi")
DOC = os.path.join(ROOT, "docs", "minecraft-protocol.md")


def load(name):
    with open(os.path.join(HERE, "data", name), encoding="utf-8") as f:
        return json.load(f)


PROTO = load("protocol-1.21.1.json")
REGISTRIES = os.path.join(SRC, "mc", "registries.charmi")
GEN_REGISTRIES = os.path.join(ROOT, "examples", "minecraft", "scripts", "gen_registries.py")


def gen_registries():
    spec = importlib.util.spec_from_file_location("gen_registries", GEN_REGISTRIES)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def table(state, direction):
    """{name: id} of one packet table of the extract."""
    mapper = PROTO[state][direction]["types"]["packet"][1][0]["type"][1]["mappings"]
    return {name: int(hexid, 16) for hexid, name in mapper.items()}


def fields(state, direction, name):
    """The field names of a packet in the extract (None if not described)."""
    types = PROTO[state][direction]["types"]
    switch = types["packet"][1][1]["type"][1]["fields"]
    ref = switch[name]
    body = types.get(ref) or PROTO["types"].get(ref)
    if body is None:
        return None
    return [f["name"] for f in body[1]]


def code_lines(path):
    """The lines of a Charmi file with `//` comments and strings removed."""
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = re.sub(r'"(\\.|[^"\\])*"', '""', line)
            out.append(line.split("//")[0])
    return out


class IdsTest(unittest.TestCase):
    def test_every_id_matches_the_extract(self):
        n = 0
        with open(IDS, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"pub const (\w+): (?:i32|u8) = (0x[0-9A-Fa-f]+|\d+)\s+// (\w+) (toServer|toClient) (\w+)", line)
                if m is None:
                    self.assertNotRegex(line, r"^pub const", f"an ID line without its minecraft-data name: {line}")
                    continue
                const, value, state, direction, name = m.groups()
                want = table(state, direction).get(name)
                self.assertIsNotNone(want, f"{state} {direction} {name} is not in the extract")
                self.assertEqual(int(value, 0), want, f"{const}: {value} != {want:#04x}")
                n += 1
        self.assertGreaterEqual(n, 15)

    def test_protocol_version(self):
        version = load("version-1.21.1.json")
        with open(VERSION, encoding="utf-8") as f:
            text = f.read()
        self.assertIn(f"pub const PROTOCOL: i32 = {version['version']}\n", text)
        self.assertIn(f"pub const NAME: []u8 = \"{version['minecraftVersion']}\"\n", text)
        self.assertIn("pub const DATA_VERSION: i32 = 3955\n", text)

    def test_doc_table_matches_the_extract_and_ids(self):
        with open(DOC, encoding="utf-8") as f:
            doc = f.read()
        with open(IDS, encoding="utf-8") as f:
            ids = f.read()
        rows = re.findall(r"^\| (handshaking|status|login|configuration|play) \| (toServer|toClient) \| (0x[0-9A-F]+) \| "
                          r"(\w+) \| [^|]* \| [^|]* \|([^|]*)\|$", doc, re.MULTILINE)
        self.assertGreaterEqual(len(rows), 60)
        named = {(st, d, n) for st, d, _, n, _ in rows}
        for line in ids.splitlines():
            m = re.match(r"pub const \w+: i32 = 0x[0-9A-F]+\s+// (configuration|play) (toServer|toClient) (\w+)", line)
            if m and m.group(3) not in SKIPPED:
                self.assertIn(m.groups(), named, f"{m.groups()} has no row in docs/minecraft-protocol.md")
        for state, direction, hexid, name, md_fields in rows:
            self.assertEqual(table(state, direction).get(name), int(hexid, 16), f"{state} {direction} {name}")
            self.assertRegex(ids, rf"= {hexid}\s+// {state} {direction} {name}\n", f"{name} not in ids.charmi")
            want = fields(state, direction, name)
            got = [x.strip() for x in md_fields.split(",") if x.strip()]
            self.assertEqual(got, want, f"fields of {state} {direction} {name}")


# The serverbound play packets skipped by length (listed in a sentence of the
# doc, not in the table).
SKIPPED = set()


def _skipped():
    with open(os.path.join(SRC, "mc", "proto", "packets", "play.charmi"), encoding="utf-8") as f:
        text = f.read()
    block = text[text.index("pub const SKIP"):]
    block = block[:block.index("]\n")]
    consts = re.findall(r"ids\.(\w+)", block)
    with open(IDS, encoding="utf-8") as f:
        ids = f.read()
    for c in consts:
        m = re.search(rf"pub const {c}: i32 = 0x[0-9A-F]+\s+// play toServer (\w+)", ids)
        SKIPPED.add(m.group(1))
    return consts


SKIP_CONSTS = _skipped()


class TablesTest(unittest.TestCase):
    def version_text(self):
        with open(VERSION, encoding="utf-8") as f:
            return f.read()

    def test_block_states(self):
        data = load("blocks-1.21.1.json")
        by_name = {b["name"]: b for b in data["blocks"]}
        last = max(data["blocks"], key=lambda b: b["maxStateId"])
        text = self.version_text()
        self.assertIn(f"pub const STATE_COUNT: u32 = {last['maxStateId'] + 1}\n", text)
        self.assertEqual(last["maxStateId"] + 1, 26684)
        rows = re.findall(r"pub const STATE_\w+: u16 = (\d+)  // block (\w+) id (\d+) state (\d+)", text)
        self.assertGreaterEqual(len(rows), 11)
        for value, name, bid, state in rows:
            b = by_name[name]
            self.assertEqual(int(bid), b["id"], name)
            self.assertEqual(int(value), int(state), name)
            self.assertTrue(b["minStateId"] <= int(state) <= b["maxStateId"], name)
            if name == "grass_block":
                # snowy=false is the second of its two states
                self.assertEqual(int(state), b["minStateId"] + 1)
            elif name != "oak_log":
                self.assertEqual(int(state), b["defaultState"], name)
            else:
                self.assertEqual(int(state), b["defaultState"])  # axis=y
        # the table repeats the constants with the block IDs, and the
        # namespaced names the world files use (6.1c, decisions D-420)
        infos = re.findall(r'BlockInfo \{\s*name: "(\w+)",\s*id: (\d+),\s*state: \w+,\s*ident: "([\w:]+)",?\s*\}',
                           text)
        self.assertEqual(len(infos), 11)
        for name, bid, ident in infos:
            self.assertEqual(int(bid), by_name[name]["id"], name)
            self.assertEqual(ident, "minecraft:" + name)
        # the one property of the two states that have properties
        props = re.findall(r'BlockProp \{ state: STATE_(\w+), key: "(\w+)", value: "(\w+)" \}', text)
        self.assertEqual(sorted(props), [("GRASS_BLOCK", "snowy", "false"), ("OAK_LOG", "axis", "y")])

    def test_items_and_item_to_block(self):
        data = load("items-1.21.1.json")
        by_name = {i["name"]: i for i in data["items"]}
        text = self.version_text()
        self.assertIn(f"pub const ITEM_COUNT: usize = {data['count']}\n", text)
        rows = re.findall(r"pub const ITEM_(\w+): i32 = (\d+)  // item (\w+) id (\d+)", text)
        self.assertGreaterEqual(len(rows), 10)
        states = dict(re.findall(r"pub const (STATE_\w+): u16 = \d+  // block (\w+)", text))
        for const, value, name, iid in rows:
            self.assertEqual(int(value), by_name[name]["id"], name)
            self.assertEqual(int(iid), by_name[name]["id"], name)
            # an item places the block of its name
            self.assertIn(f"ItemInfo {{ name: \"{name}\", id: ITEM_{const}, block: STATE_{const} }}", text)
            self.assertEqual(states[f"STATE_{const}"], name)

    def test_entity_types(self):
        data = load("entities-1.21.1.json")
        player = [e for e in data["entities"] if e["name"] == "player"][0]
        self.assertIn(f"pub const ENTITY_PLAYER: i32 = {player['id']}  // entity player id {player['id']}\n",
                      self.version_text())

    def test_registries(self):
        extract = load("registries-1.21.1.json")
        want = extract["registries"]
        with open(REGISTRIES, encoding="utf-8") as f:
            got = f.read()
        # the committed table is what the script writes from the extract
        self.assertEqual(got, gen_registries().render(extract),
                         "mc/registries.charmi is stale: run examples/minecraft/scripts/gen_registries.py")
        ids = re.findall(r'Registry \{ id: "([^"]+)", first: \d+, count: (\d+) \}', got)
        self.assertEqual([(r["id"], str(len(r["entries"]))) for r in want], ids)
        sizes = {r["id"].split(":")[1]: len(r["entries"]) for r in want}
        self.assertEqual(sizes, {"worldgen/biome": 64, "chat_type": 7, "trim_pattern": 18, "trim_material": 10,
                                 "wolf_variant": 9, "painting_variant": 50, "dimension_type": 4, "damage_type": 47,
                                 "banner_pattern": 43, "enchantment": 42, "jukebox_song": 19})
        biomes = [r for r in want if r["id"] == "minecraft:worldgen/biome"][0]["entries"]
        self.assertEqual(biomes.index("minecraft:plains"), 39)
        dims = [r for r in want if r["id"] == "minecraft:dimension_type"][0]["entries"]
        self.assertEqual(dims.index("minecraft:overworld"), 0)

    def test_skip_lists_every_unhandled_serverbound_play_packet(self):
        handled = set()
        with open(os.path.join(SRC, "mc", "proto", "packets", "play.charmi"), encoding="utf-8") as f:
            text = f.read()
        for c in re.findall(r"^@wire\.packet\(ids\.(PLAY_SB_\w+)\)", text, re.M):
            handled.add(c)
        with open(IDS, encoding="utf-8") as f:
            ids = f.read()
        every = set(re.findall(r"pub const (PLAY_SB_\w+): i32", ids))
        self.assertEqual(handled | set(SKIP_CONSTS), every)
        self.assertEqual(handled & set(SKIP_CONSTS), set())
        self.assertEqual(len(every), len(table("play", "toServer")))


class VersionNumbersTest(unittest.TestCase):
    def test_numbers_live_in_two_files(self):
        for dirpath, _, filenames in os.walk(SRC):
            for name in filenames:
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, SRC)
                for i, line in enumerate(code_lines(path), 1):
                    if rel != os.path.join("mc", "proto", "ids.charmi"):
                        self.assertNotRegex(line, r"@wire\.packet\(\s*[-0-9]", f"{rel}:{i}: an ID outside ids.charmi")
                    if rel != os.path.join("mc", "version.charmi"):
                        self.assertNotRegex(line, r"\b(767|3955|26684|1333)\b",
                                            f"{rel}:{i}: a version number outside version.charmi")
                        self.assertNotRegex(line, r"pub const (STATE|ITEM|ENTITY)_\w+: \w+ = \d",
                                            f"{rel}:{i}: a block, item or entity ID outside version.charmi")

    def test_names_live_in_version_charmi(self):
        # registry, pack and feature names (string literals) only in
        # version.charmi and the generated registries.charmi
        for dirpath, _, filenames in os.walk(SRC):
            for name in filenames:
                if not name.endswith(".charmi"):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, SRC)
                if rel in (os.path.join("mc", "version.charmi"), os.path.join("mc", "registries.charmi")):
                    continue
                with open(path, encoding="utf-8") as f:
                    for i, line in enumerate(f, 1):
                        if line.startswith("// -- tests"):
                            break  # test blocks may name what they check
                        code = line.split("//")[0]
                        self.assertNotRegex(code, r'"minecraft:(worldgen|dimension_type|core|vanilla|overworld|plains)',
                                            f"{rel}:{i}: a registry or pack name outside version.charmi")


if __name__ == "__main__":
    unittest.main()
