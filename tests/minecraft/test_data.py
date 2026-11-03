"""Offline checks of examples/minecraft's version data against the vendored
minecraft-data extract (tests/minecraft/data): every packet ID in
mc/proto/ids.charmi and every row of docs/minecraft-protocol.md's packet
table, the protocol version in mc/version.charmi, and the rule that version
numbers live in those two files only.
"""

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
        rows = re.findall(r"^\| (handshaking|status|login|configuration) \| (toServer|toClient) \| (0x[0-9A-F]+) \| "
                          r"(\w+) \| [^|]* \| [^|]* \|([^|]*)\|$", doc, re.MULTILINE)
        self.assertGreaterEqual(len(rows), 16)
        for state, direction, hexid, name, md_fields in rows:
            self.assertEqual(table(state, direction).get(name), int(hexid, 16), f"{state} {direction} {name}")
            self.assertRegex(ids, rf"= {hexid}\s+// {state} {direction} {name}\n", f"{name} not in ids.charmi")
            want = fields(state, direction, name)
            got = [x.strip() for x in md_fields.split(",") if x.strip()]
            self.assertEqual(got, want, f"fields of {state} {direction} {name}")


class VersionNumbersTest(unittest.TestCase):
    def test_numbers_live_in_two_files(self):
        for dirpath, _, filenames in os.walk(SRC):
            for name in filenames:
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, SRC)
                for i, line in enumerate(code_lines(path), 1):
                    if rel != os.path.join("mc", "proto", "ids.charmi"):
                        self.assertNotRegex(line, r"pub const ID: i32 = [-0-9]", f"{rel}:{i}: an ID outside ids.charmi")
                    if rel != os.path.join("mc", "version.charmi"):
                        self.assertNotRegex(line, r"\b(767|3955)\b", f"{rel}:{i}: a version number outside version.charmi")


if __name__ == "__main__":
    unittest.main()
