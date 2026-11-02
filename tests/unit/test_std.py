"""Rules for every file of the standard library (phase 5b, decisions D-222)
and checks of std.mem / std.heap that need the compiler as a whole:

* each `unsafe { }` block and `unsafe fn` has a `// SAFETY:` comment in the
  three lines before it, or in the comment block directly above it (spec
  7.1);
* no `abort`, `exit`, `_exit` or `@recursive` outside std/sys.charmi's
  `extern` declarations (and Phase 5f's std/process.charmi wrappers);
* no mutable global state: no module-level `var`;
* D005 for an unsupported `--target` with std.sys in the module graph;
* the mmap constants are the same in the IR for x86-64 and aarch64 Linux;
* `import std.heap` keeps `charmi0 check` of a hello world fast;
* `--emit-llvm` of a std.heap program is byte-identical under two hash seeds.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest

from charmi0 import project
from tests.procs import performance  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

UNSAFE = re.compile(r"\bunsafe\s*(\{|fn\b)")
FORBIDDEN = re.compile(r"\b(abort|exit|_exit)\s*\(|@recursive")

HEAP_PROGRAM = """import std.heap
import std.mem
extern "c" { fn printf(fmt: *u8, ...) i32 }
fn work(a: mem.Allocator) mem.AllocError!u32 {
    let b = mem.Box(u32).new(a, 7)?
    let v = *b.get()
    b.deinit()
    Ok(v)
}
pub fn main() void {
    var gpa = match heap.Gpa.init(heap.page()) { Ok(g) => g, Err(_) => return }
    let r = work(gpa.allocator())
    match r { Ok(v) => { unsafe { let _ = printf("%u\\n".ptr, v) } }, Err(_) => {} }
    match gpa.deinit() { Ok(_) => {}, Err(_) => {} }
}
"""


def std_files() -> list[str]:
    return project.module_files_under(project.default_stdlib())


def code_part(line: str) -> str:
    """The line without its `//` comment (std has no `//` inside strings
    on lines that matter here)."""
    k = line.find("//")
    if k < 0:
        return line
    return line[:k]


def has_safety_comment(lines: list[str], i: int) -> bool:
    if "SAFETY:" in lines[i]:
        return True
    k = i - 1
    while k >= 0 and k >= i - 3:
        if "SAFETY:" in lines[k]:
            return True
        k -= 1
    # The comment block directly above.
    k = i - 1
    while k >= 0 and lines[k].strip().startswith("//"):
        if "SAFETY:" in lines[k]:
            return True
        k -= 1
    return False


def charmi0(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "charmi0"] + args, cwd=REPO, capture_output=True, text=True,
                          env=env, timeout=600)


class StdRulesTests(unittest.TestCase):
    def test_safety_comments(self):
        missing: list[str] = []
        for path in std_files():
            with open(path, encoding="utf-8") as f:
                lines = f.read().split("\n")
            i = 0
            while i < len(lines):
                if UNSAFE.search(code_part(lines[i])) and not has_safety_comment(lines, i):
                    missing.append(f"{os.path.relpath(path, REPO)}:{i + 1}")
                i += 1
        self.assertEqual(missing, [], "`unsafe` without a `// SAFETY:` comment (spec 7.1)")

    def test_no_process_ending_or_recursion(self):
        found: list[str] = []
        for path in std_files():
            base = os.path.basename(path)
            with open(path, encoding="utf-8") as f:
                lines = f.read().split("\n")
            in_extern = False
            i = 0
            while i < len(lines):
                code = code_part(lines[i])
                stripped = code.strip()
                if stripped.startswith("extern") or stripped.startswith("pub(package) extern"):
                    in_extern = True
                if in_extern and stripped == "}":
                    in_extern = False
                # The one sanctioned process end (phase 5f, D-256): std.sys's
                # `exit_now`, a call of `_exit` (exit_group), never libc `exit`.
                allowed = (in_extern and base == "sys.charmi") or (base == "sys.charmi" and "unsafe { _exit(" in code)
                if FORBIDDEN.search(code) and not allowed and base != "process.charmi":
                    found.append(f"{os.path.relpath(path, REPO)}:{i + 1}")
                i += 1
        self.assertEqual(found, [])

    def test_sys_binds_exit_group_not_libc_exit(self):
        # Phase 5f (D-256): std.sys declares `_exit` and never libc `exit`.
        with open(os.path.join(REPO, "std", "sys.charmi"), encoding="utf-8") as f:
            text = f.read()
        self.assertRegex(text, r"\bfn _exit\(status: i32\) never")
        self.assertIsNone(re.search(r"\bfn exit\(", text))

    def test_no_mutable_globals(self):
        found: list[str] = []
        for path in std_files():
            with open(path, encoding="utf-8") as f:
                lines = f.read().split("\n")
            i = 0
            while i < len(lines):
                if lines[i].startswith("var ") or lines[i].startswith("pub var "):
                    found.append(f"{os.path.relpath(path, REPO)}:{i + 1}")
                i += 1
        self.assertEqual(found, [])


class StdCompileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, "heap_prog.charmi")
        with open(self.src, "w", encoding="utf-8") as f:
            f.write(HEAP_PROGRAM)

    def tearDown(self):
        self.tmp.cleanup()

    def test_d005_for_darwin(self):
        # Phase 6h (D-383): aarch64 macOS is supported; x86-64 macOS and
        # Windows stay D005 (driver-level, no span).
        obj = os.path.join(self.tmp.name, "x.o")
        r = charmi0(["build", self.src, "--target", "aarch64-apple-darwin", "--emit-obj", obj])
        self.assertEqual(r.returncode, 0, r.stderr)
        for triple in ("x86_64-apple-darwin", "x86_64-pc-windows-msvc"):
            r = charmi0(["build", self.src, "--target", triple, "--emit-obj", obj])
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("error[D005]", r.stderr)

    def test_same_constants_on_aarch64(self):
        ll = []
        for triple in ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu"):
            out = os.path.join(self.tmp.name, triple + ".ll")
            r = charmi0(["build", self.src, "--target", triple, "--emit-llvm=" + out, "-o",
                         os.path.join(self.tmp.name, triple)])
            self.assertTrue(os.path.exists(out), r.stderr)
            with open(out, encoding="utf-8") as f:
                text = f.read()
            calls = re.findall(r"call [^\n]*@mmap\([^\n]*", text)
            self.assertTrue(len(calls) > 0)
            ll.append(re.sub(r"%[\w.\"]+", "%v", calls[0]))
        self.assertEqual(ll[0], ll[1])

    @performance
    def test_import_budget(self):
        hello = os.path.join(self.tmp.name, "hello.charmi")
        with open(hello, "w", encoding="utf-8") as f:
            f.write("pub fn main() void {}\n")
        heap = os.path.join(self.tmp.name, "hello_heap.charmi")
        with open(heap, "w", encoding="utf-8") as f:
            f.write("import std.heap\npub fn main() void {}\n")
        # Child CPU time, best of 3, so a loaded CI host or parallel test shards do not fail it.
        def cost(path: str) -> float:
            best = float("inf")
            for _ in range(3):
                before = os.times()
                r = charmi0(["check", path])
                after = os.times()
                self.assertEqual(r.returncode, 0, r.stderr)
                used = (after.children_user - before.children_user) + (after.children_system - before.children_system)
                best = min(best, used)
            return best
        base = cost(hello)
        # 1 s on an idle host, scaled up when the empty program itself is slow (load slows both alike)
        budget = 1.0 * max(1.0, base / 0.3)
        self.assertLess(cost(heap) - base, budget, f"hello {base:.2f} s")

    def test_deterministic_ir(self):
        texts = []
        for seed in ("1", "2"):
            out = os.path.join(self.tmp.name, "seed" + seed + ".ll")
            env = dict(os.environ)
            env["PYTHONHASHSEED"] = seed
            r = charmi0(["build", self.src, "--emit-llvm=" + out, "-o", os.path.join(self.tmp.name, "s" + seed)],
                        env)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out, encoding="utf-8") as f:
                texts.append(f.read())
        self.assertEqual(texts[0], texts[1])


if __name__ == "__main__":
    unittest.main()
