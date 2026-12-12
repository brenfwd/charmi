"""``charmi code mcp``: the verbs of ``charmi code`` as Model Context Protocol tools over stdio.

The server is started and spoken to over a pipe, one JSON message per line: protocol revision 2026-07-28 (every request
carries ``_meta``), an earlier revision after ``initialize``, the tool list against the docs table and ``charmi code
verbs``, every read verb against the CLI's own answer (text and ``--json`` records), a write verb on a scratch project,
the errors, a call after a file changed, and the warm path (a second call analyzes nothing).  Nothing here measures
time; a read that waits longer than ``TIMEOUT`` only stops a hung test.

    uv run python -m unittest tests.lsp.test_code_mcp
"""

from __future__ import annotations

import json
import os
import re
import selectors
import subprocess
import tempfile
import textwrap
import unittest

from tests.lsp import test_code_cli
from tests.lsp.lsp_client import server_argv

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TIMEOUT = 240
MODERN = "2026-07-28"
META = {
    "io.modelcontextprotocol/protocolVersion": MODERN,
    "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
FILES = {
    **test_code_cli.FILES,
    # An error in a file `main` imports: not in `main`'s own diagnostics.
    "src/lint.charmi": """\
        pub fn lint() i32 { "text" }
        """,
    "src/main.charmi": """\
        import lint
        import util

        pub fn main() i32 {
            util.helper(1) +% util.helper(2)
        }
        """,
}
# (tool, arguments, the CLI's words): every read verb.
READ_CALLS = [
    ("find", {"targets": ["src/util.charmi:helper"]}, ["find", "src/util.charmi:helper"]),
    ("refs", {"targets": "src/util.charmi:helper", "in": "src"}, ["refs", "src/util.charmi:helper", "--in", "src"]),
    ("hover", {"targets": ["src/util.charmi:2:helper"]}, ["hover", "src/util.charmi:2:helper"]),
    ("doc", {"targets": ["src/util.charmi:helper"]}, ["doc", "src/util.charmi:helper"]),
    ("members", {"target": "src/util.charmi:Point"}, ["members", "src/util.charmi:Point"]),
    ("outline", {"files": ["src/util.charmi"], "public": True}, ["outline", "src/util.charmi", "--pub"]),
    ("symbols", {"query": "point", "kind": "struct"}, ["symbols", "point", "--kind", "struct"]),
    ("diag", {"paths": ["src/bad.charmi"]}, ["diag", "src/bad.charmi"]),
    ("diag", {"paths": ["src/main.charmi"], "severity": "error"}, ["diag", "src/main.charmi", "--severity", "error"]),
    ("actions", {"target": "src/main.charmi:5:helper"}, ["actions", "src/main.charmi:5:helper"]),
    ("status", {}, ["status"]),
]


class Mcp:
    """A running ``charmi code mcp`` and the pipe to it."""

    def __init__(self, cwd: str, env: dict[str, str]):
        argv = server_argv()[:-1] + ["code", "mcp"]
        self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, bufsize=0)
        self.next_id = 1
        self.pending = b""  # bytes read past the last line returned
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.proc.stdout, selectors.EVENT_READ)

    def send(self, message: dict) -> None:
        self.write(json.dumps(message) + "\n")

    def write(self, text: str) -> None:
        self.proc.stdin.write(text.encode("utf-8"))
        self.proc.stdin.flush()

    def read_line(self) -> str:
        while b"\n" not in self.pending:
            if not self.selector.select(TIMEOUT):
                raise TimeoutError("no message from `charmi code mcp`")
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            if chunk == b"":
                raise EOFError("`charmi code mcp` closed its output: " + self.proc.stderr.read().decode())
            self.pending += chunk
        line, self.pending = self.pending.split(b"\n", 1)
        return line.decode("utf-8")

    def request(self, method: str, params: dict | None = None, meta: dict | None = META) -> dict:
        """One request and its reply (the whole message: ``result`` or ``error``)."""
        params = dict(params or {})
        if meta is not None:
            params["_meta"] = meta
        ident = self.next_id
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
        line = self.read_line()
        reply = json.loads(line)  # a line that is not JSON is a broken stdout
        assert reply["id"] == ident, reply
        return reply

    def call(self, tool: str, arguments: dict | None = None, **kw) -> dict:
        reply = self.request("tools/call", {"name": tool, "arguments": arguments or {}}, **kw)
        return reply["result"]

    def close(self) -> int:
        self.proc.stdin.close()
        code = self.proc.wait(TIMEOUT)
        assert self.pending == b"", self.pending
        self.selector.close()
        self.proc.stdout.close()
        self.proc.stderr.close()
        return code


def text_of(result: dict) -> str:
    return result["content"][0]["text"]


class CodeMcp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = cls.tmp.name
        write_project(cls.root)
        # No daemon: its socket and config live in an empty directory.
        cls.env = dict(os.environ, XDG_RUNTIME_DIR=os.path.join(cls.root, ".run"),
                       XDG_CONFIG_HOME=os.path.join(cls.root, ".config"))
        os.makedirs(cls.env["XDG_RUNTIME_DIR"], mode=0o700)
        cls.server = Mcp(cls.root, cls.env)

    @classmethod
    def tearDownClass(cls):
        status = cls.server.close()
        cls.tmp.cleanup()
        assert status == 0, f"`charmi code mcp` exited {status} when stdin closed"

    def cli(self, *words: str, cwd: str | None = None) -> subprocess.CompletedProcess:
        argv = server_argv()[:-1] + ["code", *words, "--no-daemon"]
        return subprocess.run(argv, cwd=cwd or self.root, env=self.env, capture_output=True, text=True,
                              timeout=TIMEOUT, check=False)

    # -- the protocol -----------------------------------------------------------------------------------------

    def test_discover_names_the_versions_and_the_tools_capability(self):
        r = self.server.request("server/discover")["result"]
        self.assertEqual(r["resultType"], "complete")
        self.assertEqual(r["supportedVersions"][0], MODERN)
        self.assertIn("tools", r["capabilities"])
        self.assertIn("io.modelcontextprotocol/serverInfo", r["_meta"])
        self.assertGreaterEqual(r["ttlMs"], 0)
        self.assertIn(r["cacheScope"], ("public", "private"))

    def test_a_request_needs_its_version_or_a_handshake(self):
        e = self.server.request("tools/list", meta=None)["error"]
        self.assertEqual(e["code"], -32602)
        e = self.server.request("tools/list", meta={"io.modelcontextprotocol/protocolVersion": MODERN})["error"]
        self.assertEqual(e["code"], -32602)  # the capabilities are required too
        self.assertIn("clientCapabilities", e["message"])

    def test_an_unsupported_version_names_the_supported_ones(self):
        meta = dict(META, **{"io.modelcontextprotocol/protocolVersion": "1900-01-01"})
        e = self.server.request("tools/list", meta=meta)["error"]
        self.assertEqual(e["code"], -32022)
        self.assertEqual(e["data"]["requested"], "1900-01-01")
        self.assertEqual(e["data"]["supported"][0], MODERN)

    def test_ping_and_unknown_methods_and_notifications(self):
        self.assertEqual(self.server.request("ping")["result"]["resultType"], "complete")
        self.assertEqual(self.server.request("resources/list")["error"]["code"], -32601)
        # Notifications are not answered: the next reply is the next request's.
        self.server.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}})
        self.server.send({"jsonrpc": "2.0", "method": "notifications/unheard-of"})
        self.assertIn("result", self.server.request("ping"))

    def test_garbage_lines_get_protocol_errors_and_the_server_goes_on(self):
        self.server.write("{not json\n[1]\n\n")
        self.assertEqual(json.loads(self.server.read_line())["error"]["code"], -32700)
        self.assertEqual(json.loads(self.server.read_line())["error"]["code"], -32600)
        self.assertIn("result", self.server.request("ping"))

    def test_an_earlier_revision_shakes_hands_first(self):
        for asked, agreed, structured in (
            ("2025-11-25", "2025-11-25", True),
            ("2025-06-18", "2025-06-18", True),
            ("2024-11-05", "2024-11-05", False),
            ("2099-01-01", "2025-11-25", True),  # unknown: the server's newest handshake revision
        ):
            with self.subTest(asked=asked):
                old = Mcp(self.root, self.env)
                try:
                    r = old.request("initialize", {"protocolVersion": asked, "capabilities": {},
                                                   "clientInfo": {"name": "old", "version": "1"}}, meta=None)["result"]
                    self.assertEqual(r["protocolVersion"], agreed)
                    self.assertIn("tools", r["capabilities"])
                    self.assertNotIn("resultType", r)
                    old.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
                    names = {t["name"] for t in old.request("tools/list", meta=None)["result"]["tools"]}
                    self.assertIn("find", names)
                    self.assertEqual(old.request("ping", meta=None)["result"], {})
                    result = old.call("find", {"targets": ["src/util.charmi:helper"]}, meta=None)
                    self.assertFalse(result["isError"])
                    self.assertEqual(text_of(result), self.cli("find", "src/util.charmi:helper").stdout)
                    self.assertEqual("structuredContent" in result, structured)
                    self.assertEqual(old.request("server/discover", meta=None)["error"]["code"], -32601)
                finally:
                    self.assertEqual(old.close(), 0)

    # -- the tools --------------------------------------------------------------------------------------------

    def test_tools_are_the_verb_table_and_the_docs_table(self):
        listed = self.server.request("tools/list")["result"]
        self.assertGreaterEqual(listed["ttlMs"], 0)
        tools = {t["name"]: t for t in listed["tools"]}
        table = self.cli("verbs").stdout
        rows = [line for line in table.splitlines() if line.startswith("| `")]
        kinds = {re.match(r"\| `(\w+)` \| (\w+) \|", row).groups() for row in rows}
        self.assertEqual({name for name, kind in kinds if kind in ("read", "write")}, set(tools))
        for name, kind in kinds:
            if name in tools:
                writes = kind == "write"
                self.assertEqual(tools[name]["annotations"]["readOnlyHint"], not writes)
                self.assertEqual("Edits files" in tools[name]["description"], writes, name)
        for tool in tools.values():
            schema = tool["inputSchema"]
            self.assertEqual(schema["type"], "object")
            self.assertFalse(schema["additionalProperties"])
            self.assertTrue(set(schema["required"]) <= set(schema["properties"]), tool["name"])
            for prop in schema["properties"].values():
                self.assertTrue(prop["description"])
        self.assertEqual(tools["find"]["inputSchema"]["required"], ["targets"])
        self.assertEqual(tools["refs"]["inputSchema"]["properties"]["in"]["type"], "string")
        self.assertEqual(tools["outline"]["inputSchema"]["properties"]["public"]["type"], "boolean")
        self.assertNotIn("q", tools)  # reads stdin
        self.assertNotIn("apply", tools)

    def test_the_docs_table_is_the_tools_listing(self):
        with open(os.path.join(ROOT, "docs", "tooling.md"), encoding="utf-8") as f:
            docs = f.read()
        m = re.search(r"<!-- code-verbs -->\n(.*?)<!-- /code-verbs -->", docs, re.S)
        self.assertIsNotNone(m, "docs/tooling.md lacks the <!-- code-verbs --> table")
        self.assertEqual(m.group(1), self.cli("verbs").stdout, "regenerate it: charmi code verbs")

    def test_every_read_verb_answers_as_the_cli_does(self):
        for tool, arguments, words in READ_CALLS:
            with self.subTest(tool=tool, arguments=arguments):
                result = self.server.call(tool, arguments)
                cli = self.cli(*words)
                self.assertEqual(text_of(result), cli.stdout)
                self.assertEqual(result["isError"], cli.returncode >= 2, cli.stderr)
                if tool == "status":
                    continue  # no records to compare: it reports where it runs
                records = self.cli(*words, "--json")
                got = result["structuredContent"]
                self.assertEqual(got["status"], cli.returncode)
                self.assertEqual(got["records"], [json.loads(line) for line in records.stdout.splitlines()])

    def test_what_the_cli_refuses_is_a_tool_error_with_its_message(self):
        result = self.server.call("hover", {"targets": ["src/util.charmi:2:nothere"]})
        cli = self.cli("hover", "src/util.charmi:2:nothere")
        self.assertEqual(cli.returncode, 2)
        self.assertTrue(result["isError"])
        self.assertEqual(text_of(result), cli.stderr)
        self.assertNotIn("structuredContent", result)

    def test_diag_of_a_file_does_not_report_other_files(self):
        # `lint.charmi` has an error; `main.charmi` imports it, and its answer does not list it.
        mine = text_of(self.server.call("diag", {"paths": ["src/main.charmi"]}))
        self.assertNotIn("T0001", mine)
        self.assertIn("error T0001", text_of(self.server.call("diag", {"paths": ["src/lint.charmi"]})))

    def test_bad_arguments_are_tool_errors_that_say_what_is_wrong(self):
        for tool, arguments, fragment in (
            ("find", {}, "`targets` is required"),
            ("find", {"targets": 3}, "`targets` must be a string or an array of strings"),
            ("find", {"targets": ["x"], "color": True}, "`color` is not an argument"),
            ("outline", {"files": ["src/util.charmi"], "public": "yes"}, "`public` must be true or false"),
            ("fix", {"rule": ["-"]}, "standard input carries the protocol"),
            ("rename", {"target": "src/util.charmi:helper"}, "`new_name` is required"),
        ):
            with self.subTest(tool=tool, arguments=arguments):
                result = self.server.call(tool, arguments)
                self.assertTrue(result["isError"])
                self.assertIn(fragment, text_of(result))

    def test_an_unknown_tool_and_a_malformed_call_are_protocol_errors(self):
        e = self.server.request("tools/call", {"name": "nope", "arguments": {}})["error"]
        self.assertEqual(e["code"], -32602)
        self.assertIn("Unknown tool: nope", e["message"])
        self.assertEqual(self.server.request("tools/call", {"name": "q"})["error"]["code"], -32602)
        self.assertEqual(self.server.request("tools/call", {"arguments": {}})["error"]["code"], -32602)
        self.assertEqual(self.server.request("tools/call", {"name": "find", "arguments": [1]})["error"]["code"], -32602)

    def test_a_second_call_is_warm_and_an_edit_is_seen(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_project(tmp)
            server = Mcp(tmp, self.env)
            try:
                diag = {"paths": ["src/util.charmi"], "stats": True}

                def analyses(result: dict) -> int:
                    return int(re.search(r"analyses=(\d+)", result["content"][-1]["text"]).group(1))

                first = server.call("diag", diag)
                second = server.call("diag", diag)
                self.assertGreaterEqual(analyses(first), 1)
                self.assertEqual(analyses(second), 0)  # the state of the first call answered
                self.assertEqual(text_of(first), text_of(second))
                # A file changes between calls: the next answer follows the disk, as the CLI's does.
                util = os.path.join(tmp, "src", "util.charmi")
                with open(util, "a", encoding="utf-8") as f:
                    f.write('\npub fn broken_now() i32 { "text" }\n')
                third = server.call("diag", diag)
                self.assertGreaterEqual(analyses(third), 1)
                self.assertIn("error T0001", text_of(third))
                self.assertEqual(text_of(third), self.cli("diag", "src/util.charmi", cwd=tmp).stdout)
                find = server.call("find", {"targets": ["src/util.charmi:broken_now"]})
                self.assertEqual(text_of(find), self.cli("find", "src/util.charmi:broken_now", cwd=tmp).stdout)
                self.assertFalse(find["isError"])
            finally:
                self.assertEqual(server.close(), 0)

    def test_write_verbs_edit_files_and_undo_restores_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_project(tmp)
            server = Mcp(tmp, self.env)
            util = os.path.join(tmp, "src", "util.charmi")
            before = open(util, encoding="utf-8").read()
            try:
                target = {"target": "src/util.charmi:helper", "new_name": "twice"}
                preview = server.call("rename", dict(target, dry_run=True))
                self.assertFalse(preview["isError"], preview)
                self.assertEqual(text_of(preview), self.cli("rename", "src/util.charmi:helper", "twice", "--dry-run",
                                                           cwd=tmp).stdout)
                self.assertEqual(open(util, encoding="utf-8").read(), before)  # a preview writes nothing
                done = server.call("rename", target)
                self.assertFalse(done["isError"], done)
                after = open(util, encoding="utf-8").read()
                self.assertIn("pub fn twice(", after)
                self.assertIn("util.twice(1)", open(os.path.join(tmp, "src", "main.charmi"), encoding="utf-8").read())
                # The warm state follows the write.
                found = server.call("find", {"targets": ["src/util.charmi:twice"]})
                self.assertFalse(found["isError"], found)
                undone = server.call("undo")
                self.assertFalse(undone["isError"], undone)
                self.assertEqual(open(util, encoding="utf-8").read(), before)
            finally:
                self.assertEqual(server.close(), 0)

    def test_a_name_a_package_re_exports_is_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "src"))
            with open(os.path.join(tmp, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write('[package]\nname = "demo"\n\n[dependencies]\nlinalg = "toolchain"\n')
            with open(os.path.join(tmp, "src", "main.charmi"), "w", encoding="utf-8") as f:
                f.write("import linalg\n\npub fn main() i32 { 0 }\n")
            for verb in ("find", "doc"):
                r = self.cli(verb, "linalg.Matrix", cwd=tmp)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("Matrix", r.stdout)
                self.assertNotIn("not visible", r.stderr)

    def test_stdin_closing_ends_the_server(self):
        server = Mcp(self.root, self.env)
        self.assertIn("result", server.request("ping"))
        self.assertEqual(server.close(), 0)


def write_project(root: str) -> None:
    for name, text in FILES.items():
        path = os.path.join(root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(text))
    # A real checkout root: one warm state per checkout.
    os.makedirs(os.path.join(root, ".git"), exist_ok=True)


if __name__ == "__main__":
    unittest.main()
