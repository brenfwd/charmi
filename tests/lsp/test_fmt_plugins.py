"""fmt plugin findings in the language server (docs/tooling.md "fmt plugins", "In the editor"):
diagnostics with source `charmi-fmt`, the rule name as the code and the severity of the rule's action after
`[lints]`; the quick fixes "Apply fmt rule" (a rewrite) and "Allow NAME here" (`// fmt-allow: NAME`); the
findings cache in the build cache's `fmt` namespace; the `fmtPlugins: false` initialization option.

    uv run python -m unittest tests.lsp.test_fmt_plugins
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from lsp_client import ROOT, LspClient  # noqa: E402

RULES = os.path.join(ROOT, "tests", "fmt_plugins", "rules.charmi")
SOURCE = "charmi-fmt"

# The servers run with a private XDG_CACHE_HOME (the findings cache and the plugin programs' build cache); the
# programs link LLVM-libc, which is looked up in the caller's cache unless the environment names one.
LLVM_LIBC_CACHE = os.environ.get("CHARMI_LLVM_LIBC_CACHE") or os.path.join(
    os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "charmc", "llvm-libc")

SRC = """import std.heap
import std.io

fn f(out: Out, x: ?i32) void {
    let a = heap.page()
    io.println(out, x.unwrap())
}

test "page" {
    let a = heap.page()
}
"""

# (code, severity, start line, start character) of SRC's findings.
FINDINGS = [
    ("no-page-alloc", 1, 4, 12),
    ("println-method", 3, 5, 4),
    ("unwrap", 2, 5, 22),
]


# Rules with `where` and `fix` code: run by a program the server keeps.
CODE_RULES = """import std.syntax.Rule

pub const rules = [
    Rule {
        name: "two",
        on: .Call("f"),
        where: fn (n) { n.arg_count() == 2 },
        action: .Lint,
        message: "two arguments",
    },
    Rule {
        name: "size",
        on: .Method("size"),
        action: .Rewrite,
        message: "`len`",
        fix: fn (n, out) {
            out.add(n.recv().text)
            out.add(".len()")
        },
    },
]
"""

CODE_SRC = "fn f(a: i32, b: i32) i32 { a }\n\nfn g(xs: List(u8)) void {\n    f(1, 2)\n    f(3)\n    xs.size()\n}\n"


def programs(cache: str) -> list[int]:
    """The running processes whose command line names the build cache `cache`: the plugins' programs (/proc on Linux,
    `ps` where there is none, as on macOS)."""
    if not os.path.isdir("/proc"):
        ps = subprocess.run(["ps", "-ww", "-A", "-o", "pid=,args="], capture_output=True, text=True, check=True)
        return sorted(int(line.split(None, 1)[0]) for line in ps.stdout.splitlines() if cache in line)
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                if cache.encode() in f.read():
                    out.append(int(pid))
        except OSError:
            continue
    return sorted(out)


def plugin_diags(diags: list) -> list:
    return [d for d in diags if d.get("source") == SOURCE]


def summary(diags: list) -> list:
    return [(d["code"], d["severity"], d["range"]["start"]["line"], d["range"]["start"]["character"])
            for d in plugin_diags(diags)]


def apply(text: str, edit: dict) -> str:
    """`text` with one TextEdit applied (ASCII text: characters are bytes)."""
    lines = text.split("\n")

    def off(p: dict) -> int:
        return sum(len(ln) + 1 for ln in lines[:p["line"]]) + p["character"]
    r = edit["range"]
    return text[:off(r["start"])] + edit["newText"] + text[off(r["end"]):]


class FmtPluginsLspTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="charmi-fmt-lsp-")
        self.xdg = os.path.join(self.dir, "xdg")
        self.pkg = os.path.join(self.dir, "pkg")
        os.makedirs(os.path.join(self.pkg, "src"))
        shutil.copy(RULES, os.path.join(self.pkg, "rules.charmi"))
        self.manifest('[fmt]\nplugins = ["rules.charmi"]\n')
        self.path = os.path.join(self.pkg, "src", "main.charmi")
        self.uri = "file://" + self.path
        self.clients: list[LspClient] = []

    def tearDown(self) -> None:
        for c in self.clients:
            c.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def manifest(self, fmt: str) -> None:
        with open(os.path.join(self.pkg, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "p"\n\n' + fmt)

    def server(self, options: dict | None = None) -> LspClient:
        c = LspClient(env={"XDG_CACHE_HOME": self.xdg, "CHARMI_LLVM_LIBC_CACHE": LLVM_LIBC_CACHE})
        self.clients.append(c)
        c.initialize({"diagnosticsDelayMs": 0, **(options or {})})
        return c

    def open(self, c: LspClient, text: str = SRC) -> list:
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        return c.open(self.uri, text)

    def actions(self, c: LspClient, line: int, character: int) -> list:
        pos = {"line": line, "character": character}
        return c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})

    def entries(self) -> list[str]:
        out = []
        for d, _dirs, files in os.walk(os.path.join(self.xdg, "charmi", "fmt")):
            out += [os.path.join(d, f) for f in files if f.endswith(".entry")]
        return sorted(out)

    def test_findings_are_diagnostics(self) -> None:
        diags = self.open(self.server())
        self.assertEqual(summary(diags), FINDINGS)
        unwrap = plugin_diags(diags)[2]
        # From the method's name to the end of the call.
        self.assertEqual(unwrap["range"]["end"], {"line": 5, "character": 30})
        self.assertEqual(unwrap["message"], "`unwrap` panics on `None`\nhelp: match the option, or use `??`")
        rewrite = plugin_diags(diags)[1]
        self.assertEqual(rewrite["message"], "call `println` on the writer\nrewrite: out.println(x.unwrap())")

    def test_rule_levels_come_from_the_manifest(self) -> None:
        self.manifest('[fmt]\nplugins = ["rules.charmi"]\n\n[lints]\nunwrap = "forbid"\nno-page-alloc = "allow"\n')
        self.assertEqual(summary(self.open(self.server())), [("println-method", 3, 5, 4), ("unwrap", 1, 5, 22)])

    def test_unformatted_is_an_error_under_forbid_and_a_warning_otherwise(self) -> None:
        text = "pub fn   main() void {}\n"
        self.manifest('[lints]\nunformatted = "forbid"\n')
        diags = self.open(self.server(), text)
        self.assertEqual(summary(diags), [("unformatted", 1, 0, 0)])
        self.assertIn("this file is not formatted", plugin_diags(diags)[0]["message"])
        self.manifest("")
        self.assertEqual(summary(self.open(self.server(), text)), [("unformatted", 2, 0, 0)])

    def test_rewrite_quick_fix(self) -> None:
        c = self.server()
        self.open(c)
        acts = {a["title"]: a for a in self.actions(c, 5, 6)}
        fix = acts["Apply fmt rule `println-method`"]
        self.assertEqual(fix["kind"], "quickfix")
        self.assertTrue(fix.get("isPreferred"))
        self.assertEqual(fix["diagnostics"][0]["code"], "println-method")
        (edit,) = fix["edit"]["changes"][self.uri]
        self.assertEqual(apply(SRC, edit), SRC.replace("io.println(out, x.unwrap())", "out.println(x.unwrap())"))

    def test_allow_quick_fix_silences_the_finding(self) -> None:
        c = self.server()
        self.open(c)
        acts = {a["title"]: a for a in self.actions(c, 5, 24)}
        self.assertIn("Allow `println-method` on this line (// fmt-allow)", acts)
        (edit,) = acts["Allow `unwrap` on this line (// fmt-allow)"]["edit"]["changes"][self.uri]
        allowed = apply(SRC, edit)
        self.assertIn("    // fmt-allow: unwrap\n    io.println(out, x.unwrap())\n", allowed)
        c.change(self.uri, 2, [{"text": allowed}])
        codes = [code for code, *_ in summary(c.diagnostics_for(self.uri, 2))]
        self.assertEqual(codes, ["no-page-alloc", "println-method"])
        # A second allow on that line joins the comment.
        acts = {a["title"]: a for a in self.actions(c, 6, 6)}
        (edit,) = acts["Allow `println-method` on this line (// fmt-allow)"]["edit"]["changes"][self.uri]
        self.assertIn("    // fmt-allow: println-method, unwrap\n", apply(allowed, edit))

    def test_allow_joins_an_empty_comment_and_keeps_crlf(self) -> None:
        text = SRC.replace("    io.println", "    // fmt-allow:\n    io.println").replace("\n", "\r\n")
        c = self.server()
        self.open(c, text)
        line = text.split("\r\n").index("    io.println(out, x.unwrap())")
        acts = {a["title"]: a for a in self.actions(c, line, 24)}
        (edit,) = acts["Allow `unwrap` on this line (// fmt-allow)"]["edit"]["changes"][self.uri]
        self.assertEqual(edit["newText"], " unwrap")
        acts = {a["title"]: a for a in self.actions(c, 4, 14)}
        (edit,) = acts["Allow `no-page-alloc` on this line (// fmt-allow)"]["edit"]["changes"][self.uri]
        self.assertEqual(edit["newText"], "    // fmt-allow: no-page-alloc\r\n")

    def test_plugin_mistakes_are_logged_and_the_rest_runs(self) -> None:
        self.manifest('[fmt]\nplugins = ["rules.charmi", "missing.charmi"]\n')
        c = self.server()
        self.assertEqual(summary(self.open(c)), FINDINGS)
        logged = c.wait_notification("window/logMessage", lambda p: "fmt plugins of" in p.get("message", ""))
        self.assertEqual(logged["type"], 2)
        self.assertIn("missing.charmi", logged["message"])

    def test_findings_are_cached_by_text_and_rules(self) -> None:
        self.assertEqual(summary(self.open(self.server())), FINDINGS)
        self.assertEqual(len(self.entries()), 1)
        first = self.entries()[0]
        stored = os.stat(first)
        # The same text and rules in a new server: the entry is read, not stored again.
        self.assertEqual(summary(self.open(self.server())), FINDINGS)
        self.assertEqual(self.entries(), [first])
        again = os.stat(first)
        self.assertEqual((again.st_ino, again.st_mtime_ns), (stored.st_ino, stored.st_mtime_ns))
        # Another level for a rule is another entry.
        self.manifest('[fmt]\nplugins = ["rules.charmi"]\n\n[lints]\nunwrap = "forbid"\n')
        self.assertEqual(summary(self.open(self.server()))[2], ("unwrap", 1, 5, 22))
        self.assertEqual(len(self.entries()), 2)

    def test_code_rules_keep_their_program_running(self) -> None:
        with open(os.path.join(self.pkg, "rules.charmi"), "w", encoding="utf-8") as f:
            f.write(CODE_RULES)
        c = self.server()
        diags = self.open(c, CODE_SRC)
        self.assertEqual(summary(diags), [("two", 2, 3, 4), ("size", 3, 5, 7)])
        acts = {a["title"]: a for a in self.actions(c, 5, 6)}
        (edit,) = acts["Apply fmt rule `size`"]["edit"]["changes"][self.uri]
        self.assertEqual(apply(CODE_SRC, edit), CODE_SRC.replace("xs.size()", "xs.len()"))
        program = programs(self.xdg)
        self.assertEqual(len(program), 1)
        # Another text: the same program answers, no other starts.
        edited = CODE_SRC.replace("f(3)", "f(3, 2)")
        c.change(self.uri, 2, [{"text": edited}])
        self.assertEqual(summary(c.diagnostics_for(self.uri, 2)), [("two", 2, 3, 4), ("two", 2, 4, 4), ("size", 3, 5, 7)])
        self.assertEqual(programs(self.xdg), program)

    def test_a_corrupt_cache_entry_is_a_miss(self) -> None:
        # Offsets past the document or the entry's texts are not read: the findings are matched again and stored.
        self.assertEqual(summary(self.open(self.server())), FINDINGS)
        (entry,) = self.entries()
        with open(entry, "rb") as f:
            data = f.read()
        words = data.split(b"\0", 5)  # the header's four words, the body's sha256, the body
        body = bytearray(words[5])
        end_of_first = 4 + 1 + 3 * 8 + 4  # count, level, name/message/help, start
        body[end_of_first:end_of_first + 4] = b"\xf0\xff\xff\xff"
        digest = hashlib.sha256(bytes(body)).hexdigest().encode()
        with open(entry, "wb") as f:
            f.write(b"\0".join(words[:4] + [digest, bytes(body)]))
        stored = os.stat(entry)
        self.assertEqual(summary(self.open(self.server())), FINDINGS)
        again = os.stat(entry)
        self.assertNotEqual((again.st_ino, again.st_mtime_ns), (stored.st_ino, stored.st_mtime_ns))

    def test_each_finding_is_shown_once_with_sema_types(self) -> None:
        # The editor matches with sema's facts as `charmc check` does (a call's result is an option), and shows each
        # finding once: `charmc check`'s X0102/X0101 are not published beside the server's own `charmi-fmt` ones.
        with open(os.path.join(self.pkg, "rules.charmi"), "w", encoding="utf-8") as f:
            f.write('import std.syntax.Rule\n\npub const rules = [\n    Rule { name: "opt", on: .MethodOn("Option", '
                    '"is_some"), action: .Lint, message: "is_some on an option" },\n]\n')
        src = "fn maybe() ?i32 { Some(1) }\n\npub fn main() void {\n    let a = maybe().is_some()\n}\n"
        diags = self.open(self.server(), src)
        self.assertEqual(summary(diags), [("opt", 2, 3, 20)])
        self.assertEqual([d for d in diags if d.get("code") in ("X0102", "X0101")], [])

    def test_turned_off(self) -> None:
        diags = self.open(self.server({"fmtPlugins": False}))
        self.assertEqual(plugin_diags(diags), [])

    def test_without_plugins_nothing(self) -> None:
        self.manifest("")
        # no plugin findings; the built-in rules, on in every package, still run and cache theirs
        self.assertEqual(plugin_diags(self.open(self.server())), [])


if __name__ == "__main__":
    unittest.main()
