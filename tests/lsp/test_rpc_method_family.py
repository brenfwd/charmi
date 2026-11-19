"""The language server on std.rpc's client method family (decision method-family): `kv.get` shows the real signature
with parameter names and the field's doc, though the service struct is anonymous and inline in `rpc.Service`."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.env.Env
import std.rpc

pub const KvError = enum { NotFound }
pub const KvRole = enum { Reader, Writer }

pub const Kv = rpc.Service(
    struct {
        /// Reads one key.
        @rpc.requires(.Reader) pub get: fn(key: []u8) KvError![]u8,
        @rpc.requires(.Writer) pub put: fn(key: []u8, n: u64) KvError!u64,
    },
    KvRole,
)

const Store = struct {
    pub fn get(self: &Store, auth: rpc.Auth(KvRole, .Reader), key: []u8) KvError![]u8 { Err(KvError.NotFound) }
    pub fn put(self: &mut Store, auth: rpc.Auth(KvRole, .Writer), key: []u8, n: u64) KvError!u64 { Ok(n) }
}

fn run(env: &Env, server: &mut rpc.Server(rpc.Bound(Kv, Store))) !void {
    var kv = rpc.connect(env, server)?
    let _ = kv.get("k1")
    Ok()
}
"""

SIGNATURE = "get(key: []u8) KvError![]u8"


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    return contents.get("value", "") if isinstance(contents, dict) else str(contents)


class RpcMethodFamilyLspTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("rpc_method_family.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def test_completion_shows_signature_and_doc(self) -> None:
        line, ch = find(PROGRAM, "kv.get(", 0, 3)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        items = {i["label"]: i for i in (r["items"] if isinstance(r, dict) else r)}
        self.assertIn("get", items, sorted(items))
        self.assertIn("put", items)
        shown = str(items["get"])
        self.assertIn(SIGNATURE, shown)
        self.assertIn("Reads one key.", shown)

    def test_hover_shows_signature_and_doc(self) -> None:
        line, ch = find(PROGRAM, "kv.get(", 0, 4)
        text = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))
        self.assertIn(SIGNATURE, text)
        self.assertIn("Reads one key.", text)

    def test_hover_on_server_shows_nominal_service_name(self) -> None:
        line, ch = find(PROGRAM, "server: &mut rpc.Server", 0, 1)
        text = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))
        self.assertIn("std.rpc.Server(std.rpc.Bound(Kv, Store))", text)
        self.assertNotIn("{struct@", text)


if __name__ == "__main__":
    unittest.main()
