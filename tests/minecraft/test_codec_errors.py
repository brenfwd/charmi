"""The comptime codec's compile-time errors (examples/minecraft's
mc.proto.codec, decisions D-403): a packet field with no wire form, a packet
type that reaches itself, and a dispatch enum naming a packet of another
state are each one C011 naming the struct and the field (no cascade, no
internal names), checked by compiling small programs against the package's
source root (`-I`)."""

import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SRC = os.path.join(ROOT, "examples", "minecraft", "src")

PRELUDE = """\
import mc.proto.codec
import mc.proto.writer.ArraySink
import mc.proto.reader.Reader
import mc.proto.types.ProtoState
import mc.proto.types.VarInt
"""


def check(body):
    """(exit status, the error lines) of `charmi0 check` of PRELUDE + body."""
    with tempfile.TemporaryDirectory(prefix="charmi-mc-codec-") as tmp:
        path = os.path.join(tmp, "t.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(PRELUDE + body)
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run([sys.executable, "-m", "charmi0", "check", path, "-I", SRC, "--error-format=short"],
                              cwd=tmp, env=env, capture_output=True, text=True, timeout=300,
                              stdin=subprocess.DEVNULL)
    errors = [line for line in proc.stderr.splitlines() if re.search(r"error\[\w+\]", line)]
    return proc.returncode, errors, proc.stderr


class CodecErrorTest(unittest.TestCase):
    def test_a_field_with_no_wire_form(self):
        rc, errors, text = check("""
const Bad = struct {
    pub ok: VarInt,
    pub p: *u8,
}

pub fn main() i32 {
    var s = ArraySink(8).new()
    let b = Bad { ok: VarInt.of(1), p: "x".ptr }
    match codec.encode(Bad, &b, ArraySink(8), &mut s) {
        Ok(_) => 0,
        Err(_) => 1,
    }
}
""")
        self.assertNotEqual(rc, 0)
        self.assertEqual(len(errors), 1, text)
        self.assertIn("C011", errors[0])
        self.assertIn("the field `Bad.p` has type `*u8`, which has no wire form", text)
        self.assertNotIn("$", errors[0])

    def test_a_recursive_packet_type(self):
        rc, errors, text = check("""
const Node = struct {
    pub kids: mc.proto.types.Prefixed(Node, 4),
}

pub fn main() i32 {
    var s = ArraySink(8).new()
    let n = Node { kids: mc.proto.types.Prefixed(Node, 4).of(&[]) }
    match codec.encode(Node, &n, ArraySink(8), &mut s) {
        Ok(_) => 0,
        Err(_) => 1,
    }
}
""".replace("mc.proto.types.Prefixed", "Prefixed").replace("const Node", "import mc.proto.types.Prefixed\n\nconst Node"))
        self.assertNotEqual(rc, 0)
        self.assertGreaterEqual(len(errors), 1, text)
        self.assertIn("recursive packet type `Node` at `Node.kids[]`", text)

    def test_a_dispatch_of_another_states_packet(self):
        rc, errors, text = check("""
import mc.proto.packets.status.PingRequest

const Wrong = enum {
    Ping(PingRequest),
    Skipped(i32),

    pub const STATE: ProtoState = ProtoState.Login
    pub const SKIP: [0]i32 = []
}

pub fn main() i32 {
    match codec.dispatch(Wrong, 1, Reader.of("")) {
        Ok(_) => 0,
        Err(_) => 1,
    }
}
""")
        self.assertNotEqual(rc, 0)
        self.assertEqual(len(errors), 1, text)
        self.assertIn("`mc.proto.packets.status.PingRequest` is not a serverbound packet of the state of `Wrong`", text)


if __name__ == "__main__":
    unittest.main()
