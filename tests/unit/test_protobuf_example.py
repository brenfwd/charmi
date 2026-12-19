"""examples/protobuf: the protobuf runtime and comptime `proto.schema` macro (examples/protobuf/README.md).

* The `.proto` files in `examples/protobuf/demo/proto/` are the single source of truth:
  each module in `examples/protobuf/demo/src/pb/` invokes `proto.schema(@embed_file(...))`
  (or `proto.schema_with`) with zero duplicate `struct`, `enum` or `fn` definitions.
* `proto.schema_named`'s compile-time errors: each bad `.proto` produces `C0005` with its
  exact `file:line:col: error: ...` message.
* Interop with Google's protobuf runtime (the `protobuf-interop` dependency group:
  `protobuf`, and `grpcio-tools`, which bundles protoc and compiles the same .proto
  files to Python): the demo's `--samples` messages parse in Python and re-encode to
  the same bytes; messages built in Python (fixed ones and seeded random ones) survive
  a Charmi decode and encode unchanged; unknown fields survive; nesting past the
  limit is an error; mutated encodings are rejected or accepted, never a crash.
  Skipped, with the reason, when the group is not installed.

Maps: Python's runtime (upb) writes integer and bool map keys in descending order in
its deterministic mode, Charmi in ascending order (as C++ and Go do); both are valid
encodings, so messages with maps are compared by value, everything else byte for byte.
"""

from __future__ import annotations

import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLE = os.path.join(ROOT, "examples", "protobuf")
RUNTIME = os.path.join(EXAMPLE, "runtime")
DEMO = os.path.join(EXAMPLE, "demo")
PROTOS = ["addressbook.proto", "alltypes.proto", "kv.proto", "legacy.proto", "timestamp.proto"]
BUILD_TIMEOUT = 900
RUN_TIMEOUT = 60

_built: dict[str, str] = {}
_tmp: tempfile.TemporaryDirectory | None = None


def setUpModule() -> None:
    global _tmp
    _tmp = tempfile.TemporaryDirectory(prefix="charmi-protobuf-")


def tearDownModule() -> None:
    if _tmp is not None:
        _tmp.cleanup()


def built(package: str) -> str:
    """The executable of examples/protobuf/PACKAGE, built once per run."""
    if package not in _built:
        assert _tmp is not None
        exe = os.path.join(_tmp.name, package)
        proc = subprocess.run(compiler.command() + ["build", "-o", exe], cwd=os.path.join(EXAMPLE, package),
                              capture_output=True, text=True, timeout=BUILD_TIMEOUT)
        if proc.returncode != 0:
            raise AssertionError(f"building examples/protobuf/{package} failed:\n{proc.stdout}{proc.stderr}")
        _built[package] = exe
    return _built[package]


class GeneratedCodeTests(unittest.TestCase):
    def test_pb_modules_are_dry_macro_invocations(self) -> None:
        self.assertFalse(os.path.exists(os.path.join(EXAMPLE, "gen")),
                         "examples/protobuf/gen should be removed; schema translation runs in the proto.schema macro")
        pb_dir = os.path.join(DEMO, "src", "pb")
        want = sorted(p.replace(".proto", ".charmi") for p in PROTOS)
        self.assertEqual(sorted(os.listdir(pb_dir)), want)
        for proto_name in PROTOS:
            mod_name = proto_name.replace(".proto", ".charmi")
            path = os.path.join(pb_dir, mod_name)
            with open(path, encoding="utf-8") as f:
                src = f.read()
            self.assertIsNone(re.search(r"\b(struct|enum|fn)\b", src),
                              f"{mod_name} must not contain manual or generated struct/enum/fn definitions")
            self.assertIn(f'@embed_file("../../proto/{proto_name}")', src)
            self.assertRegex(src, r"\bproto\.schema(_with)?\(")
            self.assertLessEqual(len(src.splitlines()), 10, f"{mod_name} should be a thin macro invocation")


# (file text, the error line proto.schema_named reports via @compile_error for x.proto)
BAD = [
    ('syntax = "proto3";\nmessage M {\n  Missing m = 1;\n}\n',
     "x.proto:3:3: error: unknown type `Missing`"),
    ('syntax = "proto3";\nmessage M {\n  int32 a = 1;\n  int32 b = 1;\n}\n',
     "x.proto:4:3: error: field `b` reuses an earlier field's number"),
    ('syntax = "proto3";\nmessage M {\n  reserved 2 to 4;\n  int32 a = 3;\n}\n',
     "x.proto:4:3: error: field `a` uses a reserved number or name"),
    ('syntax = "proto2";\nmessage M {\n  optional group G = 1 { optional int32 a = 2; }\n}\n',
     "x.proto:3:12: error: groups are not supported (a deprecated proto2 encoding); use a nested message"),
    ('syntax = "proto3";\nenum E {\n  A = 1;\n}\n',
     "x.proto:3:3: error: the first value of a proto3 enum must be 0 (`A = 0`)"),
    ('syntax = "proto3";\nmessage M {\n  required int32 a = 1;\n}\n',
     "x.proto:3:3: error: `required` is not allowed in proto3"),
    ('syntax = "proto3";\nmessage M {\n  map<double, int32> m = 1;\n}\n',
     "x.proto:3:7: error: a map key must be an integer, `bool` or `string`"),
    ('syntax = "proto3";\nmessage M {\n  int32 a = 0;\n}\n',
     "x.proto:3:13: error: a field number must be between 1 and 536870911"),
    ('syntax = "proto3";\nmessage M {\n  int32 a = 19001;\n}\n',
     "x.proto:3:13: error: field numbers 19000 to 19999 are reserved for the protobuf implementation"),
    ('syntax = "proto3";\nmessage M {\n  string s = 1 [default = "x;\n}\n',
     "x.proto:3:27: error: unterminated string"),
    ('syntax = "proto3";\nimport "nowhere.proto";\n',
     "x.proto:2:1: error: cannot find import `nowhere.proto`"),
    ('syntax = "proto3";\nmessage M {}\nmessage M {}\n',
     "x.proto:3:9: error: `M` is already defined"),
    ('syntax = "proto3";\nenum E {\n  A = 0;\n  B = 0;\n}\n',
     "x.proto:4:3: error: `B` repeats an earlier value's number; add `option allow_alias = true;`"),
    ('syntax = "proto3";\nmessage M {\n  int32 a = 1\n}\n',
     "x.proto:4:1: error: expected `;`, found `}`"),
    ('edition = "2023";\n',
     "x.proto:1:1: error: editions are not supported; use `syntax = \"proto3\";`"),
    # a pool limit names the limit (it used to be a blank C0005)
    ('syntax = "proto3";\n' + "".join(f"message M{i} {{}}\n" for i in range(33)),
     "schema too large: more than 32 messages"),
    ('syntax = "proto3";\nmessage M {\n' + "".join(f"  int32 f{i} = {i + 1};\n" for i in range(129)) + "}\n",
     "schema too large: more than 128 fields"),
    ('syntax = "proto3";\nenum E {\n' + "".join(f"  V{i} = {i};\n" for i in range(65)) + "}\n",
     "schema too large: more than 64 enum values"),
]


class GeneratorErrorTests(unittest.TestCase):
    @gap("compiler/src/sema/macro/TODO.md", "not implemented: a macro whose parameters need type arguments")
    def test_errors(self) -> None:
        for text, want in BAD:
            with self.subTest(want=want), tempfile.TemporaryDirectory() as d:
                with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
                    f.write(f'[package]\nname = "bad_proto"\nversion = "0.1.0"\n\n'
                            f'[dependencies]\nprotobuf = {{ path = "{RUNTIME}" }}\n')
                src_dir = os.path.join(d, "src")
                os.makedirs(src_dir)
                with open(os.path.join(src_dir, "x.proto"), "w", encoding="utf-8") as f:
                    f.write(text)
                with open(os.path.join(src_dir, "main.charmi"), "w", encoding="utf-8") as f:
                    f.write('import protobuf.proto\n\nproto.schema_named("x.proto", @embed_file("x.proto"))\n')
                proc = subprocess.run(compiler.command() + ["check", "src/main.charmi"], cwd=d,
                                      capture_output=True, text=True, timeout=RUN_TIMEOUT)
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("error[C0005]: " + want, proc.stderr)


def python_protobuf():
    """The generated Python modules for demo/proto, or the reason they are not available."""
    try:
        import google.protobuf  # noqa: F401
        from grpc_tools import protoc
    except ImportError as e:
        return None, f"the protobuf-interop dependency group is not installed ({e}); `uv sync --group protobuf-interop`"
    assert _tmp is not None
    out = os.path.join(_tmp.name, "py")
    if not os.path.isdir(out):
        os.makedirs(out)
        proto_dir = os.path.join(DEMO, "proto")
        args = ["protoc", f"-I{proto_dir}", f"--python_out={out}"] + [os.path.join(proto_dir, p) for p in PROTOS]
        if protoc.main(args) != 0:
            return None, "grpc_tools.protoc failed on examples/protobuf/demo/proto"
    if out not in sys.path:
        sys.path.insert(0, out)
    import addressbook_pb2
    import alltypes_pb2
    import kv_pb2
    import legacy_pb2
    return {
        "AddressBook": addressbook_pb2.AddressBook,
        "Person": addressbook_pb2.Person,
        "Scalars": alltypes_pb2.Scalars,
        "Composite": alltypes_pb2.Composite,
        "Tree": alltypes_pb2.Tree,
        "Request": kv_pb2.Request,
        "Response": kv_pb2.Response,
        "Record": legacy_pb2.Record,
    }, ""


def has_maps(m) -> bool:
    """Whether `m` or a message inside it has a non-empty map field."""
    for fd, value in m.ListFields():
        if fd.message_type is not None and fd.message_type.GetOptions().map_entry:
            return True
        if fd.message_type is not None:
            items = value if fd.is_repeated else [value]
            if any(has_maps(v) for v in items):
                return True
    return False


class InteropTests(unittest.TestCase):
    types: dict = {}

    @classmethod
    def setUpClass(cls) -> None:
        types, why = python_protobuf()
        if types is None:
            raise unittest.SkipTest(why)
        cls.types = types

    def roundtrip(self, name: str, data: bytes) -> subprocess.CompletedProcess:
        return subprocess.run([built("demo"), "--roundtrip", name], input=data, capture_output=True,
                              timeout=RUN_TIMEOUT)

    def assert_survives(self, name: str, msg) -> None:
        """Python's encoding of `msg`, decoded and encoded by Charmi: the same message,
        and the same bytes when it has no maps."""
        data = msg.SerializeToString(deterministic=True)
        proc = self.roundtrip(name, data)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors="replace"))
        back = self.types[name]()
        back.ParseFromString(proc.stdout)
        self.assertEqual(back, msg)
        if not has_maps(msg):
            self.assertEqual(proc.stdout.hex(), data.hex())

    @gap("compiler/src/sema/macro/TODO.md", "not implemented: a macro whose parameters need type arguments")
    def test_charmi_samples_parse_in_python(self) -> None:
        out = subprocess.run([built("demo"), "--samples"], capture_output=True, text=True, timeout=RUN_TIMEOUT)
        self.assertEqual(out.returncode, 0, out.stderr)
        seen = set()
        for line in out.stdout.splitlines():
            name, hexed = line.split()
            data = bytes.fromhex(hexed)
            m = self.types[name]()
            m.ParseFromString(data)
            self.assertEqual(m, sample(self.types, name), name)
            if not has_maps(m):
                self.assertEqual(m.SerializeToString(deterministic=True).hex(), data.hex(), name)
            seen.add(name)
        self.assertEqual(seen, {"AddressBook", "Scalars", "Composite", "Tree", "Request", "Response", "Record"})

    @gap("compiler/src/sema/macro/TODO.md", "not implemented: a macro whose parameters need type arguments")
    def test_python_samples_survive_charmi(self) -> None:
        for name in ["AddressBook", "Scalars", "Composite", "Tree", "Request", "Response", "Record"]:
            with self.subTest(name=name):
                self.assert_survives(name, sample(self.types, name))

    @gap("compiler/src/sema/macro/TODO.md", "not implemented: a macro whose parameters need type arguments")
    def test_random_messages_survive_charmi(self) -> None:
        rng = random.Random(20261110)
        for name in ["Scalars", "Composite", "Record"]:
            for i in range(25):
                with self.subTest(name=name, i=i):
                    self.assert_survives(name, random_message(self.types, name, rng))

    @gap("compiler/src/sema/macro/TODO.md", "not implemented: a macro whose parameters need type arguments")
    def test_unknown_fields_are_kept(self) -> None:
        # Fields 21..39 of a Scalars mean nothing to a Person: all of them are unknown.
        s = random_message(self.types, "Scalars", random.Random(7))
        for fd in list(s.DESCRIPTOR.fields):
            if fd.number < 21:
                s.ClearField(fd.name)
        data = s.SerializeToString(deterministic=True)
        proc = self.roundtrip("Person", data)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.hex(), data.hex())

    @gap("compiler/src/sema/macro/TODO.md", "not implemented: a macro whose parameters need type arguments")
    def test_nesting_past_the_limit_is_an_error(self) -> None:
        tree = self.types["Tree"]
        root = tree()
        node = root
        for _ in range(150):
            node = node.left
            node.value = 1
        data = root.SerializeToString()
        proc = self.roundtrip("Tree", data)
        self.assertEqual(proc.returncode, 1)
        self.assertIn(b"messages nested too deeply", proc.stderr)
        shallow = tree()
        node = shallow
        for _ in range(90):
            node = node.left
            node.value = 2
        self.assert_survives("Tree", shallow)

    @gap("compiler/src/sema/macro/TODO.md", "not implemented: a macro whose parameters need type arguments")
    def test_mutated_input_never_crashes(self) -> None:
        rng = random.Random(1110)
        seeds = [sample(self.types, n).SerializeToString() for n in ["AddressBook", "Scalars", "Composite"]]
        for i in range(300):
            data = bytearray(rng.choice(seeds))
            for _ in range(rng.randint(1, 4)):
                op = rng.randrange(3)
                if op == 0 and data:
                    data[rng.randrange(len(data))] ^= 1 << rng.randrange(8)
                elif op == 1 and data:
                    del data[rng.randrange(len(data)):]
                else:
                    data.insert(rng.randrange(len(data) + 1), rng.randrange(256))
            name = rng.choice(["AddressBook", "Scalars", "Composite"])
            proc = self.roundtrip(name, bytes(data))
            with self.subTest(i=i, name=name, data=bytes(data).hex()):
                self.assertIn(proc.returncode, (0, 1), proc.stderr)
                if proc.returncode == 1:
                    self.assertTrue(b"at byte" in proc.stderr or b"nested too deeply" in proc.stderr,
                                    proc.stderr)
                else:
                    # What Charmi accepts, Python accepts too, as the same message.
                    m = self.types[name]()
                    m.ParseFromString(bytes(data))
                    back = self.types[name]()
                    back.ParseFromString(proc.stdout)
                    self.assertEqual(back, m)


# -- the samples of examples/protobuf/demo/src/samples.charmi, built in Python --------

def sample(types: dict, name: str):
    m = types[name]()
    if name == "AddressBook":
        m.people.append(alice(types))
        bob = m.people.add()
        bob.name = "Björn"
        bob.id = -2
    elif name == "Scalars":
        fill_scalars(m)
    elif name == "Composite":
        m.scalars.f_int32 = 1
        m.many.add().f_string = "first"
        m.many.add()
        m.inner.label = "in"
        m.inner.values.extend([0, 10, 20])
        m.nested.label = "oneof"
        m.nested.values.extend([0])
        m.counts["b"] = 2
        m.counts["a"] = 1
        m.counts["zero"] = 0
        m.by_id[-5].label = "minus five"
        m.by_id[10].label = "ten"
        m.by_id[10].values.extend([0, 10])
        m.flags[True] = "yes"
        m.flags[False] = "no"
        m.colors[1] = 1
        m.colors[0] = 0
        m.tree.CopyFrom(chain(types, 3))
    elif name == "Tree":
        m.CopyFrom(chain(types, 4))
    elif name == "Request":
        m.id = 7
        m.put.key = "color"
        m.put.value = b"\x01\x02\x03"
        m.put.ttl_seconds = 60
    elif name == "Response":
        m.id = 7
        m.status = 1
        m.metadata["server"] = "charmi"
    elif name == "Record":
        m.id = 0
        m.samples.extend([1, 2, 3])
        m.packed_samples.extend([1, 2, 3])
        m.kind = 2
    return m


def alice(types: dict):
    p = types["Person"]()
    p.name = "Alice"
    p.id = 150
    p.email = "alice@example.com"
    p.phones.add(number="+1-555-0100", type=1)
    p.phones.add(number="+1-555-0199", type=3)
    p.last_updated.seconds = 1700000000
    p.last_updated.nanos = 5
    return p


def fill_scalars(s) -> None:
    s.f_double = -2.5
    s.f_float = 0.15625
    s.f_int32 = -1
    s.f_int64 = -9223372036854775808
    s.f_uint32 = 4294967295
    s.f_uint64 = 18446744073709551615
    s.f_sint32 = -2147483648
    s.f_sint64 = 9223372036854775807
    s.f_fixed32 = 305419896
    s.f_fixed64 = 1
    s.f_sfixed32 = -3
    s.f_sfixed64 = -4
    s.f_bool = True
    s.f_string = "héllo \U0001f600"
    s.f_bytes = b"\x00\x01\xff"
    s.f_color = 2
    s.o_int32 = 0
    s.o_string = ""
    s.o_color = -1
    s.o_double = -0.0
    s.r_int32.extend([1, -1, 300, 0])
    s.r_sint64.extend([-1, 1, -9223372036854775808])
    s.r_fixed32.extend([7, 4294967295])
    s.r_double.extend([1.5, -0.0])
    s.r_bool.extend([True, False, True])
    s.r_string.extend(["a", ""])
    s.r_bytes.extend([b""])
    s.r_color.extend([1, 77, -1])
    s.r_unpacked.extend([1, 18446744073709551615])


def chain(types: dict, depth: int):
    """samples.tree: node `depth` has node `depth - 1` as its only child, and a leaf as `left`."""
    cur = types["Tree"]()
    cur.value = 1
    for level in range(2, depth + 1):
        node = types["Tree"]()
        node.value = level
        node.left.SetInParent()
        node.children.add().CopyFrom(cur)
        cur = node
    return cur


# -- random messages ------------------------------------------------------------------

INT_RANGES = {
    "int32": (-2**31, 2**31 - 1), "sint32": (-2**31, 2**31 - 1), "sfixed32": (-2**31, 2**31 - 1),
    "int64": (-2**63, 2**63 - 1), "sint64": (-2**63, 2**63 - 1), "sfixed64": (-2**63, 2**63 - 1),
    "uint32": (0, 2**32 - 1), "fixed32": (0, 2**32 - 1), "uint64": (0, 2**64 - 1), "fixed64": (0, 2**64 - 1),
}


def random_int(rng: random.Random, kind: str) -> int:
    lo, hi = INT_RANGES[kind]
    return rng.choice([lo, hi, 0, 1, -1 if lo < 0 else 2, rng.randint(lo, hi), rng.randint(-300, 300) if lo < 0 else rng.randint(0, 300)])


def random_value(rng: random.Random, fd):
    t = fd.type
    if t == fd.TYPE_DOUBLE:
        return rng.choice([0.0, -0.0, 1e308, -1.5, rng.uniform(-1e9, 1e9)])
    if t == fd.TYPE_FLOAT:
        return rng.choice([0.0, -0.0, 0.5, -1024.0, 3.0])
    if t == fd.TYPE_BOOL:
        return rng.random() < 0.5
    if t == fd.TYPE_STRING:
        return "".join(rng.choice(["a", "é", "中", "\U0001f600", " ", "z"]) for _ in range(rng.randint(0, 6)))
    if t == fd.TYPE_BYTES:
        return bytes(rng.randrange(256) for _ in range(rng.randint(0, 6)))
    if t == fd.TYPE_ENUM:
        known = [v.number for v in fd.enum_type.values]
        # proto3 enums are open: values the schema does not name must survive too.
        return rng.choice(known if fd.enum_type.is_closed else known + [5, 1000, -7])
    name = fd.type_name if hasattr(fd, "type_name") else ""
    for kind in INT_RANGES:
        if getattr(fd, "TYPE_" + kind.upper()) == t:
            return random_int(rng, kind)
    raise AssertionError(f"no random value for {fd.full_name} {name}")


def random_message(types: dict, name: str, rng: random.Random, depth: int = 0):
    m = types[name]()
    fill_random(m, rng, depth)
    return m


def fill_random(m, rng: random.Random, depth: int) -> None:
    oneof_done = set()
    for fd in m.DESCRIPTOR.fields:
        if rng.random() < 0.3:
            continue
        if fd.containing_oneof is not None:
            if fd.containing_oneof.name in oneof_done:
                continue
            oneof_done.add(fd.containing_oneof.name)
        if fd.message_type is not None and fd.message_type.GetOptions().map_entry:
            key_fd = fd.message_type.fields_by_name["key"]
            val_fd = fd.message_type.fields_by_name["value"]
            for _ in range(rng.randint(0, 3)):
                k = random_value(rng, key_fd)
                if val_fd.message_type is not None:
                    if depth < 3:
                        fill_random(getattr(m, fd.name)[k], rng, depth + 1)
                else:
                    getattr(m, fd.name)[k] = random_value(rng, val_fd)
            continue
        if fd.message_type is not None:
            if depth >= 3:
                continue
            if fd.is_repeated:
                for _ in range(rng.randint(0, 2)):
                    fill_random(getattr(m, fd.name).add(), rng, depth + 1)
            else:
                getattr(m, fd.name).SetInParent()
                fill_random(getattr(m, fd.name), rng, depth + 1)
            continue
        if fd.is_repeated:
            getattr(m, fd.name).extend(random_value(rng, fd) for _ in range(rng.randint(0, 4)))
        else:
            setattr(m, fd.name, random_value(rng, fd))
    if m.DESCRIPTOR.name == "Record" and not m.HasField("id"):
        m.id = 0


if __name__ == "__main__":
    unittest.main()
