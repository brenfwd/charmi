"""The packet codec's compile-time errors (examples/minecraft's
mc.proto.codec on std.wire, decisions D-403, D-1767): a packet field with no
wire form, a packet type that reaches itself, a dispatch enum carrying a
struct that is no packet, and two packets with one id are each a C0005 naming
the struct and the field (no cascade, no internal names), checked by
compiling small programs against the package's source root (`-I`)."""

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
import mc.proto.types.ProtoError
import std.wire
import std.wire.Out
import std.heap
"""


def check(body):
    """(exit status, the error lines) of `charmc check` of PRELUDE + body."""
    with tempfile.TemporaryDirectory(prefix="charmi-mc-codec-") as tmp:
        path = os.path.join(tmp, "t.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(PRELUDE + body)
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        import compiler
        proc = subprocess.run([*compiler.command(), "check", path, "-I", SRC, "--error-format=short"],
                              cwd=tmp, capture_output=True, text=True, timeout=300,
                              stdin=subprocess.DEVNULL)
    errors = [line for line in proc.stderr.splitlines() if re.search(r"error\[\w+\]", line)]
    return proc.returncode, errors, proc.stderr


class CodecErrorTest(unittest.TestCase):
    def test_a_field_with_no_wire_form(self):
        rc, errors, text = check("""
@wire.packet(0x01)
const Bad = struct {
    @wire.field(.Varint) pub ok: i32,
    pub p: *u8,
}

pub fn main() i32 {
    var out = Out.init(heap.page())
    let b = Bad { ok: 1, p: "x".ptr }
    let r = codec.encode_packet(Bad, &b, &mut out)
    out.deinit()
    if r.is_ok() { 0 } else { 1 }
}
""")
        self.assertNotEqual(rc, 0)
        self.assertEqual(len(errors), 1, text)
        self.assertIn("C0005", errors[0])
        self.assertIn("`Bad.p` is a `*u8`, which has no wire form", text)
        self.assertNotIn("$", errors[0])

    def test_a_recursive_packet_type(self):
        rc, errors, text = check("""
@wire.packet(0x01)
const Node = struct {
    @wire.field(.List, max = 4) pub kids: []Node,
}

pub fn main() i32 {
    var out = Out.init(heap.page())
    let n = Node { kids: &[] }
    let r = codec.encode_packet(Node, &n, &mut out)
    out.deinit()
    if r.is_ok() { 0 } else { 1 }
}
""")
        self.assertNotEqual(rc, 0)
        self.assertEqual(len(errors), 1, text)
        # One C0005 at the field (lane std-wire), not the instantiation limit.
        self.assertIn("C0005", errors[0])
        self.assertIn("`Node.kids` holds a `Node` again", text)
        self.assertNotIn("nested instantiations", text)

    def test_a_dispatch_of_a_struct_that_is_no_packet(self):
        rc, errors, text = check("""
const NotAPacket = struct { pub x: u8 }

const Wrong = enum {
    Thing(NotAPacket),

    pub const SKIP: [0]i32 = []
}

pub fn main() i32 {
    match codec.dispatch(Wrong, "\\x01") {
        Ok(_) => 0,
        Err(_) => 1,
    }
}
""")
        self.assertNotEqual(rc, 0)
        self.assertEqual(len(errors), 1, text)
        self.assertIn("`Wrong.Thing` carries a `NotAPacket`, which has no `@wire.packet(id)`", text)

    def test_two_packets_with_one_id(self):
        rc, errors, text = check("""
import mc.proto.packets.status.PingRequest
import mc.proto.packets.login.LoginAcknowledged

const Wrong = enum {
    Ping(PingRequest),
    Ack(LoginAcknowledged),
    Ping2(PingRequest),

    pub const SKIP: [0]i32 = []
}

pub fn main() i32 {
    match codec.dispatch(Wrong, "\\x01") {
        Ok(_) => 0,
        Err(_) => 1,
    }
}
""")
        self.assertNotEqual(rc, 0)
        self.assertEqual(len(errors), 1, text)
        self.assertIn("C0005", errors[0])
        # One type in two variants names the variants (lane std-wire), not the type twice.
        self.assertIn("`Wrong.Ping` and `Wrong.Ping2` both carry a", text)


if __name__ == "__main__":
    unittest.main()
