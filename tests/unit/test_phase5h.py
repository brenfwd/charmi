"""Phase 5h (catch-up: slice 5b's open items, D-233, the backlog; decisions
D-279..D-283):

* the layered-allocator stack bound (D-224 (f), D-130): 14 unchecked
  activations of a layer's deepest chain stay under 4 KiB at -O0 and -O2;
* the linear pre-check of a `pub` generic guarded by `comptime if
  mem.disposable(T)` checks both branches (D-159), and the real guards of
  std.mem / std.collections pass it;
* the note a std borrow error carries when a user type keeps a reference;
* `Allocator.depth` is a `u8` (D-279);
* the type walks of this slice finish on a self-referential struct and on
  a 64-deep nest of generic boxes.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest

from charmi0 import driver
from charmi0.diagnostics import Diagnostics

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Budget of 5b's layered frames (checklist 5b): 14 activations under 4 KiB.
LAYER_BUDGET = 4096
UNCHECKED_LAYERS = 14

HEAP = "charmi.std.heap:std.heap."
MEM = "charmi.std.mem:std.mem.Allocator."


def charmi0(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "charmi0"] + args, cwd=REPO, capture_output=True, text=True,
                          timeout=600)


def frames_of(path: str, level: int) -> dict[str, int]:
    diags = Diagnostics()
    res = driver.compile_file(path, driver.Options(opt_level=level), diags)
    assert res.ok, diags.render("short")
    return res.frame_sizes


def frame(frames: dict[str, int], name: str) -> int:
    # -O2 may inline a helper away: its frame is then 0.
    return frames.get(name, 0)


class LayerStackTests(unittest.TestCase):
    """5b's layered frames (D-224 (f)): a layer is an `Allocator` call
    (`bytes` / `free_bytes` / `resize_bytes`) into the layer's own
    `alloc_bytes` / `free_bytes` / `resize_bytes` (and, for Gpa, its
    helper); the calls into the backing are in `unsafe { }`, so the cycle
    counts once and 14 activations are unchecked."""

    def chains(self, frames: dict[str, int]) -> dict[str, int]:
        out: dict[str, int] = {}
        for op, helper in (("alloc", "gpa_alloc"), ("free", "gpa_free"), ("resize", "gpa_resize")):
            view = frame(frames, MEM + ("bytes" if op == "alloc" else op + "_bytes"))
            arena = frame(frames, HEAP + "Arena." + op + "_bytes") + view
            gpa = frame(frames, HEAP + "Gpa." + op + "_bytes") + frame(frames, HEAP + helper) + view
            out["Arena." + op] = arena
            out["Gpa." + op] = gpa
        return out

    def test_fourteen_unchecked_layers_fit_4k(self):
        path = os.path.join(REPO, "tests", "run", "std_layers_stack.charmi")
        for level in (0, 2):
            with self.subTest(level=level):
                frames = frames_of(path, level)
                chains = self.chains(frames)
                deepest = max(chains.values())
                self.assertGreater(deepest, 0, chains)
                self.assertLess(UNCHECKED_LAYERS * deepest, LAYER_BUDGET, f"-O{level}: {chains}")
                # The layers' own frames never grow a local buffer.
                for name in ("Arena.alloc_bytes", "Gpa.alloc_bytes"):
                    self.assertLessEqual(frame(frames, HEAP + name), 512, name)


def precheck(src: str) -> tuple[int, str]:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "p.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)
        r = charmi0(["check", path, "--error-format=short"])
    return r.returncode, r.stderr


GUARDED = """import std.mem
pub fn drop_or_keep(comptime T: type, x: T) ?T {
    comptime if mem.disposable(T) {
%s
    } else {
%s
    }
}
pub fn main() void {}
"""


class DisposablePrecheckTests(unittest.TestCase):
    """D-159: the 6.2 pre-check of a `pub` generic guarded by `comptime if
    mem.disposable(T)` checks both branches for linearity (D-279: the call
    is an unknown condition, not a silently erroneous one)."""

    def test_both_branches_consume(self):
        code, err = precheck(GUARDED % ("        mem.dispose(T, x)\n        None", "        Some(x)"))
        self.assertEqual(code, 0, err)
        self.assertNotIn("C003", err)

    def test_false_branch_without_hand_back(self):
        code, err = precheck(GUARDED % ("        mem.dispose(T, x)\n        None", "        None"))
        self.assertNotEqual(code, 0)
        self.assertEqual(err.count("error[C003]"), 1, err)
        self.assertRegex(err, r"p\.charmi:\d+:\d+: error\[C003\]: `drop_or_keep` fails the linear pre-check \(L00\d\)")
        # The L-code is the one of the `else` branch: x is consumed on one path only.
        self.assertIn("(L003)", err)

    def test_true_branch_without_dispose(self):
        code, err = precheck(GUARDED % ("        None", "        Some(x)"))
        self.assertNotEqual(code, 0)
        self.assertEqual(err.count("error[C003]"), 1, err)
        self.assertIn("(L003)", err)

    def test_discard_in_a_branch_is_l006(self):
        src = GUARDED % ("        mem.dispose(T, x)\n        None", "        let _ = x\n        None")
        code, err = precheck(src)
        self.assertNotEqual(code, 0)
        self.assertEqual(err.count("error[C003]"), 1, err)
        self.assertIn("(L006)", err)

    def test_real_guards_pass_alone(self):
        src = """import std.mem
import std.collections
pub fn boxed(comptime T: type, a: mem.Allocator, x: T) mem.AllocError!mem.Box(T) { mem.Box(T).new(a, x) }
pub fn free_box(comptime T: type, b: mem.Box(T)) void { b.deinit() }
pub fn drop_list(comptime T: type, l: collections.List(T)) void { l.deinit() }
pub fn drop_map(comptime K: type, comptime V: type, m: collections.Map(K, V)) void { m.deinit() }
pub fn drop_set(comptime K: type, s: collections.Set(K)) void { s.deinit() }
pub fn main() void {}
"""
        code, err = precheck(src)
        self.assertEqual(code, 0, err)
        self.assertNotIn("C003", err)

    def test_guard_through_a_second_module_and_a_test_block(self):
        # The same generic used from a `test` block of its own file.
        src = (GUARDED % ("        mem.dispose(T, x)\n        None", "        Some(x)")).replace(
            "pub fn main() void {}", 'test "uses it" {\n    let r = drop_or_keep(u32, 5)\n    let _ = r\n}\npub fn main() void {}')
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "p.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            r = charmi0(["test", path])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class StoredReferenceNoteTests(unittest.TestCase):
    def test_note_names_the_user_type_and_field(self):
        r = charmi0(["check", os.path.join(REPO, "tests", "reject", "b003_user_writer_keeps_buf.charmi")])
        self.assertNotEqual(r.returncode, 0)
        notes = re.findall(r"note: (`Keep` keeps a reference in its field `last` \(`\[\]u8`\)[^\n]*)", r.stderr)
        # One note per std error located in an instance for `Keep`.
        self.assertGreaterEqual(len(notes), 5, r.stderr)
        self.assertNotIn("$", r.stderr)


class AllocatorDepthTests(unittest.TestCase):
    def test_depth_is_a_u8(self):
        with open(os.path.join(REPO, "std", "mem.charmi"), encoding="utf-8") as f:
            text = f.read()
        self.assertRegex(text, r"\n    depth: u8,\n")
        self.assertNotIn("u16", text)


NEST = """import std.mem
import std.heap

const Node = struct { next: ?*mut Node, v: u8 }

// A view whose `write` keeps its argument, with a pointer to itself.
const Keeper = struct {
    me: ?*mut Keeper,
    node: ?*mut Node,
    last: []u8,
}

fn Nest(comptime K: u32) type {
    comptime if K == 0 {
        return u32
    } else {
        return mem.Box(Nest(K - 1))
    }
}

fn build(comptime K: u32, a: mem.Allocator) mem.AllocError!Nest(K) {
    comptime if K == 0 {
        return Ok(7)
    } else {
        let inner = build(K - 1, a)?
        return mem.Box(Nest(K - 1)).new(a, inner)
    }
}

pub fn main() void {
    var n = Node { next: None, v: 0 }
    n.next = Some(&mut n as *mut Node)
    var k = Keeper { me: None, node: Some(&mut n as *mut Node), last: "" }
    k.me = Some(&mut k as *mut Keeper)
    var gpa = match heap.Gpa.init(heap.page()) { Ok(g) => g, Err(_) => return }
    match build(%d, gpa.allocator()) { Ok(b) => b.deinit(), Err(_) => {} }
    match gpa.deinit() { Ok(_) => {}, Err(_) => {} }
}
"""


LDYN_NEST = """
import std.heap
import std.mem
const Job = interface {
    fn get(self: &Self) &u32
    fn done(self: Self) u32
}
const Step = struct {
    n: u32,
    pub fn get(self: &Step) &u32 { &self.n }
    pub fn done(self: Step) u32 { self.n }
}
const H0 = linear struct { j: linear dyn Job }
%s
fn peek(h: &H%d) &u32 { h%s.j.get() }
fn eat(h: H%d) void {
    let %s = h
    let _ = k.done()
}
fn bad() u32 {
    let b = match mem.Box(Step).new(heap.page(), Step { n: 41 }) { Ok(b) => b, Err(_) => return 0 }
    let h = %s
    let r = peek(&h)
    %s
    *r
}
pub fn main() i32 { (bad() & 0xff).truncate(i32) }
"""


def ldyn_nest(depth: int, consume: bool) -> str:
    """A `linear dyn Job` wrapped in ``depth`` linear structs `H1 { h: H0 }`
    .. ; `peek` returns a `&u32` into the boxed `Step` through all of them."""
    decls = []
    for k in range(1, depth + 1):
        decls.append("const H%d = linear struct { h: H%d }" % (k, k - 1))
    path = ".h" * depth
    make = "H0 { j: linear dyn Job(b) }"
    for k in range(1, depth + 1):
        make = "H%d { h: %s }" % (k, make)
    pat = "H0 { j: k }"
    for k in range(1, depth + 1):
        pat = "H%d { h: %s }" % (k, pat)
    use = "eat(h)"
    if not consume:
        use = "let v = *r\n    eat(h)\n    return v"
    return LDYN_NEST % ("\n".join(decls), depth, path, depth, pat, make, use)


class LinearDynBoxInlineTests(unittest.TestCase):
    """D-281: the box a `linear dyn I` owns counts as the erased value stored
    inline in `borrow.has_component`, so a `&u32` into the boxed `Step`
    returned through holders nested 0..32 deep keeps the outermost holder
    borrowed (L008 when it is consumed), and reading the reference first
    is accepted."""

    def test_nested_holders(self):
        for depth in (0, 1, 8, 32):
            for consume in (True, False):
                with self.subTest(depth=depth, consume=consume):
                    with tempfile.TemporaryDirectory() as tmp:
                        path = os.path.join(tmp, "n.charmi")
                        with open(path, "w", encoding="utf-8") as f:
                            f.write(ldyn_nest(depth, consume))
                        r = charmi0(["check", path])
                    if consume:
                        self.assertNotEqual(r.returncode, 0)
                        self.assertEqual(r.stderr.count("error[L008]"), 1, r.stderr)
                        self.assertNotIn("$", r.stderr.replace("$ ", ""))
                    else:
                        self.assertEqual(r.returncode, 0, r.stderr)

    def test_is_owned_box_is_gone(self):
        from charmi0 import borrow
        self.assertFalse(hasattr(borrow, "is_owned_box"))


class RobustnessTests(unittest.TestCase):
    """The walks of this slice (the pointee rules of `borrow`, the reference
    keeper of a std error's note) keep a visited set: a struct that points
    to itself through a raw pointer and a nest of generic boxes of depth
    1..64 finish, and compile."""

    def test_self_referential_and_deep_nests_finish(self):
        for depth in (1, 8, 64):
            with self.subTest(depth=depth):
                with tempfile.TemporaryDirectory() as tmp:
                    path = os.path.join(tmp, "n.charmi")
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(NEST % depth)
                    r = charmi0(["run", path])
                self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
