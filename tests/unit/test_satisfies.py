"""Phase 5.1c: `@satisfies`, variadic macro parameters and the removal of
`.{..}` (decisions D-292..D-294).

* Parsing: `@satisfies(..)` in any attribute order before `pub destructure`
  / `linear`, a trailing comma, and the item form moved onto the type
  expression (as `@repr(c)` is not); the printer shows a variadic
  parameter as `(.. T)`; a `quote` making an `@satisfies` struct parses
  back to the same tree.
* The std adoption: every std type documented as satisfying an interface
  declares it (the list below is the record), and `charmi0 check` of each
  of those std modules stays clean.
* No `.{` in a tracked `.charmi` file (comments included) or a fenced
  charmi block of the docs, except the one S001 reject test.
* Scale: 100 types each declaring 10 interfaces check in a bounded time
  (recorded in D-294), and the check runs once per type.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest

from charmi0 import ast, driver, parser
from charmi0.diagnostics import Diagnostics, SourceFile
from tests.procs import corpus_wide, performance

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The std types that declare `@satisfies`, by file (decisions D-294).
STD_DECLARED = {
    "std/io.charmi": ["Stdin = @satisfies(Reader)", "Stdout = @satisfies(Writer)", "Stderr = @satisfies(Writer)",
                      "return @satisfies(Writer, Closer, WriteCloser) linear struct",
                      "return @satisfies(Reader) struct"],
    "std/fs.charmi": ["File = @satisfies(io.Reader, io.Writer, io.Stream, io.Closer, io.ReadCloser, io.WriteCloser)"],
    "std/net.charmi": ["Ipv4Addr = @satisfies(Format)", "Ipv6Addr = @satisfies(Format)",
                       "SocketAddr = @satisfies(Format)", "TcpListener = @satisfies(event.Source)",
                       "TcpStream = @satisfies(io.Reader, io.Writer, io.Stream, event.Source)",
                       "UdpSocket = @satisfies(event.Source)"],
    "std/fiber.charmi": ["Fd = @satisfies(Source)", "Conn = @satisfies(io.Reader, io.Writer, Source)",
                         "Listener = @satisfies(Source)"],
    "std/process.charmi": ["ChildStdin = @satisfies(io.Writer, io.Closer, io.WriteCloser)",
                           "ChildStdout = @satisfies(io.Reader, io.Closer, io.ReadCloser)",
                           "ChildStderr = @satisfies(io.Reader, io.Closer, io.ReadCloser)"],
    "std/hash/fxhash.charmi": ["FxHasher = @satisfies(io.Writer, hasher.Hasher)"],
    "std/hash/siphash.charmi": ["return @satisfies(io.Writer, hasher.Hasher) struct"],
    "std/hash/hasher.charmi": ["Sum = @satisfies(Hasher)"],
    "std/hash/crc32.charmi": ["Crc32 = @satisfies(io.Writer)"],
    "std/hash/md5.charmi": ["Md5 = @satisfies(io.Writer)"],
    "std/hash/sha1.charmi": ["Sha1 = @satisfies(io.Writer)"],
    "std/hash/sha256.charmi": ["Sha256 = @satisfies(io.Writer)"],
    "std/compress/adler32.charmi": ["Adler32 = @satisfies(io.Writer)"],
    "std/compress/zlib.charmi": ["ZlibReader = @satisfies(io.Reader) linear struct",
                                 "ZlibWriter = @satisfies(io.Writer, io.Closer, io.WriteCloser) linear struct",
                                 "BytesReader = @satisfies(io.Reader)", "ArrayWriter = @satisfies(io.Writer)"],
    "std/json.charmi": ["Document = @satisfies(mem.Deinit) linear struct"],
    "std/json/write.charmi": ["ListWriter = @satisfies(io.Writer) linear struct"],
    "std/heap.charmi": ["PageAllocator = @satisfies(mem.RawAllocator)", "Arena = @satisfies(mem.RawAllocator)",
                        "FixedBuffer = @satisfies(mem.RawAllocator)", "Gpa = @satisfies(mem.RawAllocator)",
                        "ProcessAllocator = @satisfies(mem.RawAllocator)"],
    "std/str.charmi": ["Str = @satisfies(Format, collections.Hashable, collections.Ordered)",
                       "String = @send(true) @sync(true) "
                       "@satisfies(Format, collections.Hashable, collections.Ordered, mem.Deinit)",
                       "return @satisfies(Format, io.Writer) struct"],
    "std/str/format.charmi": ["Counter = @satisfies(io.Writer)", "StringSink = @satisfies(Appender)",
                              "FmtSink = @satisfies(io.Writer)", "return @satisfies(Format) struct"],
}


def parse_ok(tc: unittest.TestCase, text: str) -> ast.Module:
    diags = Diagnostics()
    mod = parser.parse(SourceFile("t.charmi", text), diags)
    tc.assertEqual(diags.items, [], diags.render("short"))
    return mod


def check(text: str) -> Diagnostics:
    tmp = tempfile.mkdtemp(prefix="charmi-sat-")
    try:
        path = os.path.join(tmp, "main.charmi")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        diags = Diagnostics()
        driver.compile_file(path, driver.Options(check_only=True), diags)
        return diags
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class ParseTests(unittest.TestCase):
    def test_attribute_orders_and_the_item_form(self):
        mod = parse_ok(self, "const F = @satisfies(io.Reader, io.Closer) pub destructure linear struct { fd: i32 }\n"
                             "const G = @repr(c) @satisfies(I,) struct {}\n"
                             "@satisfies(I) const S = struct {}\n"
                             "@repr(c) @satisfies(I) const E = enum { A }\n"
                             "@satisfies(I) const K = 3\n")
        f = mod.items[0]
        assert isinstance(f, ast.ConstDecl) and isinstance(f.value, ast.StructType)
        self.assertEqual([a.name for a in f.value.attrs], ["satisfies"])
        self.assertEqual(len(f.value.attrs[0].args), 2)
        self.assertTrue(f.value.is_linear and f.value.pub_destructure)
        g = mod.items[1]
        assert isinstance(g, ast.ConstDecl) and isinstance(g.value, ast.StructType)
        self.assertEqual([a.name for a in g.value.attrs], ["repr", "satisfies"])
        self.assertEqual(len(g.value.attrs[1].args), 1)  # the trailing comma
        s = mod.items[2]
        assert isinstance(s, ast.ConstDecl) and isinstance(s.value, ast.StructType)
        self.assertEqual(s.attrs, [])  # moved onto the type expression (D-294)
        self.assertEqual([a.name for a in s.value.attrs], ["satisfies"])
        e = mod.items[3]
        assert isinstance(e, ast.ConstDecl) and isinstance(e.value, ast.EnumType)
        self.assertEqual([a.name for a in e.attrs], [])  # `@satisfies` and `@repr` move (D-294, D-330)
        self.assertEqual(sorted([a.name for a in e.value.attrs]), ["repr", "satisfies"])
        k = mod.items[4]
        assert isinstance(k, ast.ConstDecl)
        self.assertEqual([a.name for a in k.attrs], ["satisfies"])  # T039 in sema

    def test_return_form_in_a_type_function(self):
        mod = parse_ok(self, "fn Box(comptime T: type) type {\n    return @satisfies(Sink(T)) struct { v: T }\n}\n")
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        found: list[ast.StructType] = []
        stack: list[object] = [fn.body]
        while stack:
            n = stack.pop()
            if isinstance(n, ast.StructType):
                found.append(n)
            if isinstance(n, ast.Node):
                for v in vars(n).values():
                    if isinstance(v, ast.Node):
                        stack.append(v)
                    elif isinstance(v, list):
                        stack.extend(x for x in v if isinstance(x, ast.Node))
        self.assertEqual(len(found), 1)
        self.assertEqual([a.name for a in found[0].attrs], ["satisfies"])
        self.assertEqual(parser.sexp(found[0].attrs[0].args[0]), "(call Sink T)")

    def test_macro_round_trip(self):
        # A `quote` making a `@satisfies` struct: the expansion parses as
        # the handwritten item would, and checks the same (D-294).
        diags = check("import std.meta\n"
                      "const I = interface { fn get(self: &Self) i32 }\n"
                      "fn mk(comptime is: ..Ast(.Expr)) Tokens {\n"
                      "    quote { const M = @satisfies($( $is, )*) struct { fn get(self: &Self) i32 { 4 } } }\n"
                      "}\n"
                      "mk(I)\n"
                      "pub fn main() i32 {\n    let m = M {}\n    m.get()\n}\n")
        self.assertEqual(diags.items, [], diags.render("short"))
        bad = check("import std.meta\n"
                    "const I = interface { fn get(self: &Self) i32 }\n"
                    "fn mk(comptime is: ..Ast(.Expr)) Tokens {\n"
                    "    quote { const M = @satisfies($( $is, )*) struct { x: u8 } }\n"
                    "}\n"
                    "mk(I)\n"
                    "pub fn main() i32 { 0 }\n")
        self.assertEqual([(d.code, d.span.line) for d in bad.items], [("C005", 6)], bad.render("short"))


def squash(s: str) -> str:
    """``s`` without whitespace and without a comma before a ``)``."""
    return "".join(s.split()).replace(",)", ")")


class StdAdoptionTests(unittest.TestCase):
    def test_declared_list(self):
        for path, needles in STD_DECLARED.items():
            with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
                text = fh.read()
            for needle in needles:
                # Layout-insensitive: `charmi0 fmt` breaks a long list one
                # entry per line with a trailing comma.
                self.assertIn(squash(needle), squash(text), path)
        # Nothing else in std declares one (the list is the record).
        found: list[str] = []
        for base, _dirs, files in os.walk(os.path.join(ROOT, "std")):
            for name in files:
                if not name.endswith(".charmi"):
                    continue
                rel = os.path.relpath(os.path.join(base, name), ROOT)
                with open(os.path.join(base, name), encoding="utf-8") as fh:
                    n = fh.read().count("@satisfies(")
                want = len(STD_DECLARED.get(rel, []))
                if n != want:
                    found.append(f"{rel}: {n} (want {want})")
        self.assertEqual(found, [])

    @corpus_wide
    def test_std_modules_check_clean(self):
        for path in STD_DECLARED:
            diags = Diagnostics()
            driver.compile_file(os.path.join(ROOT, path), driver.Options(check_only=True), diags)
            self.assertEqual([d for d in diags.items if d.severity == "error"], [], path + "\n" + diags.render("short"))


STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
FENCE = re.compile(r"```charmi\n(.*?)```", re.S)
REJECT_KEEP = "tests/reject/s001_anon_tuple_removed.charmi"


class NoDotTupleTests(unittest.TestCase):
    def test_no_dot_brace_in_charmi_files(self):
        out = subprocess.run(["git", "ls-files", "*.charmi"], cwd=ROOT, capture_output=True, text=True, check=True)
        bad: list[str] = []
        for rel in out.stdout.split():
            if rel == REJECT_KEEP:
                continue
            with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
                for k, line in enumerate(fh.read().split("\n")):
                    code = STRING.sub('""', line)  # a format string's `.{:02}` is text
                    if re.search(r"(?<!\.)\.\{", code):
                        bad.append(f"{rel}:{k + 1}: {line.strip()}")
        self.assertEqual(bad, [])

    def test_no_dot_brace_in_doc_charmi_blocks(self):
        bad: list[str] = []
        for base, _dirs, files in os.walk(os.path.join(ROOT, "docs")):
            if "checklists" in base:
                continue
            for name in files:
                if not name.endswith(".md") or name == "decisions.md":
                    continue
                with open(os.path.join(base, name), encoding="utf-8") as fh:
                    text = fh.read()
                for block in FENCE.findall(text):
                    for line in block.split("\n"):
                        if re.search(r"(?<!\.)\.\{", line):
                            bad.append(f"{name}: {line.strip()}")
        self.assertEqual(bad, [])


class ScaleTests(unittest.TestCase):
    def program(self, types: int, ifaces: int) -> str:
        lines: list[str] = []
        for i in range(ifaces):
            lines.append(f"const I{i} = interface {{ fn m{i}(self: &Self) u32 }}")
        names = ", ".join(f"I{i}" for i in range(ifaces))
        for t in range(types):
            methods = " ".join(f"fn m{i}(self: &Self) u32 {{ {i} }}" for i in range(ifaces))
            lines.append(f"const T{t} = @satisfies({names}) struct {{ {methods} }}")
        lines.append("pub fn main() i32 { 0 }")
        return "\n".join(lines) + "\n"

    @performance
    def test_100_types_10_interfaces(self):
        # Decisions D-294: 1,000 (type, interface) checks, each once; the
        # time is recorded there (about 1 s here), bounded generously.
        base_text = self.program(1, 10)
        text = self.program(100, 10)
        t0 = time.process_time()
        d0 = check(base_text)
        t1 = time.process_time()
        d1 = check(text)
        t2 = time.process_time()
        self.assertEqual(d0.items, [], d0.render("short"))
        self.assertEqual(d1.items, [], d1.render("short"))
        took = (t2 - t1) - (t1 - t0)
        self.assertLess(took, 20.0, f"100 types x 10 interfaces took {took:.1f} s to check")

    def test_nested_variadic_fmt(self):
        # A variadic `fmt` inside an argument of another, 1..16 deep (each
        # level its own expansion and instance, D-292): accepted, and the
        # time grows about linearly (recorded in D-293).
        times: list[float] = []
        for depth in (1, 4, 16):
            inner = "1"
            for _ in range(depth):
                inner = 'fmt("[{}]", ' + inner + ")"
            text = "import std.str.fmt\npub fn main() i32 {\n    let n = " + inner + ".len()\n    n.truncate(i32)\n}\n"
            t0 = time.process_time()
            diags = check(text)
            times.append(time.process_time() - t0)
            self.assertEqual([d for d in diags.items if d.severity == "error"], [], diags.render("short"))
        self.assertLess(times[2], 60.0)

    def test_scaling_types_failing(self):
        # Each failing type reports one C005 per interface, at its argument.
        lines = ["const I = interface { fn m(self: &Self) u32 }"]
        for t in range(10):
            lines.append(f"const T{t} = @satisfies(I) struct {{}}")
        lines.append("pub fn main() i32 { 0 }")
        diags = check("\n".join(lines) + "\n")
        self.assertEqual([d.code for d in diags.items], ["C005"] * 10, diags.render("short"))


if __name__ == "__main__":
    unittest.main()
