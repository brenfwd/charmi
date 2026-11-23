"""The per-function checkers on worker threads (decision stack-plan-and-threaded-checkers): the diagnostics
and the code do not depend on ``--threads`` -- the threaded run and the serial one (``=1``) print the
same diagnostics, byte for byte, stop at the error limit at the same one, and emit the same LLVM IR (the range
checks' ``proven`` flags decide which checks codegen leaves in; linearity's errdefer rewrite, which blocks
run)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Programs whose range checks prove, fail and run over the error limit (50) in many functions; whose
# errdefers run or are disarmed (linearity's rewrite); with linearity errors and warnings; with borrow errors
# (and their notes, which read the callees' escape summaries).
CORPUS = [
    "tests/run/slicing_proven.charmi",
    "tests/run/mut_slice_bounds.charmi",
    "tests/run/simd_mem.charmi",
    "tests/run/errdefer_exits.charmi",
    "tests/reject/l0202_errdefer_mix.charmi",
    "tests/reject/l0004_wild_part_spans.charmi",
    "tests/reject/b_closure_borrows.charmi",
    "tests/reject/b_collections_borrows.charmi",
    "tests/reject/b0001_kept_arg_destinations.charmi",
]


def many_functions(n: int, failing_every: int) -> str:
    """`n` functions with an index each; every `failing_every`th (none for 0) is not proven in range
    (P0001)."""
    out = []
    for k in range(n):
        if failing_every and k % failing_every == 0:
            out.append(f"fn check{k}(xs: []u8, i: usize) u8 {{ xs[i +% {k}] }}\n")
        else:
            out.append(f"fn check{k}(xs: []u8, i: usize) u8 {{ if i < xs.len {{ xs[i] }} else {{ {k % 256}u8 }} }}\n")
    calls = " +% ".join(f"check{k}(xs, i)" for k in range(n))
    out.append(f"pub fn main() i32 {{\n    let xs: []u8 = \"abc\"\n    let i: usize = 1\n    ({calls}) as i32\n}}\n")
    return "".join(out)


def many_linear(n: int, leaking_every: int) -> str:
    """`n` functions with a linear `Ticket` each; every `leaking_every`th leaks it (L0001)."""
    out = ["const Ticket = linear struct { id: u32 }\n"]
    for k in range(n):
        if k % leaking_every == 0:
            out.append(f"fn take{k}(n: u32) u32 {{\n    let t = Ticket {{ id: n +% {k} }}\n    n\n}}\n")
        else:
            out.append(f"fn take{k}(n: u32) u32 {{\n    let t = Ticket {{ id: n +% {k} }}\n"
                       f"    let Ticket {{ id }} = t\n    id\n}}\n")
    calls = " +% ".join(f"take{k}(1)" for k in range(n))
    out.append(f"pub fn main() void {{\n    let _ = {calls}\n}}\n")
    return "".join(out)


def read(path: str) -> str | None:
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return f.read()


def run(args: list[str], threads: str) -> subprocess.CompletedProcess:
    return subprocess.run(compiler.command() + args + ["--threads", threads], cwd=ROOT, capture_output=True,
                          text=True, timeout=600)


class CheckThreadsTests(unittest.TestCase):
    def same(self, args: list[str]) -> subprocess.CompletedProcess:
        serial = run(args, "1")
        for threads in ("2", "4"):
            threaded = run(args, threads)
            self.assertEqual((serial.returncode, serial.stdout, serial.stderr),
                             (threaded.returncode, threaded.stdout, threaded.stderr),
                             f"--threads {threads} differs from 1 on {args}")
        return serial

    def test_diagnostics_do_not_depend_on_the_threads(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            for name, src in (("few.charmi", many_functions(120, 7)), ("over.charmi", many_functions(200, 2))):
                path = os.path.join(d, name)
                with open(path, "w") as f:
                    f.write(src)
                r = self.same(["check", path, "--no-cache", "--error-format=short"])
                self.assertIn("P0001", r.stdout + r.stderr)
            # Over the limit: the serial run stops at the 50th error, and so does the threaded one.
            self.assertEqual((r.stdout + r.stderr).count(": error"), 50, r.stdout + r.stderr)

    def test_linearity_diagnostics_do_not_depend_on_the_threads(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            for name, src in (("few.charmi", many_linear(120, 7)), ("over.charmi", many_linear(200, 2))):
                path = os.path.join(d, name)
                with open(path, "w") as f:
                    f.write(src)
                r = self.same(["check", path, "--no-cache", "--error-format=short"])
                self.assertIn("L0001", r.stdout + r.stderr)
            self.assertEqual((r.stdout + r.stderr).count(": error"), 50, r.stdout + r.stderr)

    def test_corpus_diagnostics_and_code_do_not_depend_on_the_threads(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            ok = os.path.join(d, "ok.charmi")
            with open(ok, "w") as f:
                f.write(many_functions(150, 0))
            for path in CORPUS + [ok]:
                self.same(["check", path, "--no-cache", "--error-format=short"])
                self.same_code(path, d, must_build=path == ok)

    def same_code(self, path: str, d: str, must_build: bool) -> None:
        """The LLVM IR of `path` (`--emit-llvm=FILE`) is the same with 1, 2 and 4 threads."""
        texts = []
        for threads in ("1", "2", "4"):
            ll = os.path.join(d, f"out-{threads}.ll")
            r = run(["build", path, "--no-cache", f"--emit-llvm={ll}", "-o", os.path.join(d, "bin")], threads)
            if must_build:
                self.assertEqual(r.returncode, 0, r.stderr)
            texts.append(read(ll))
            if os.path.exists(ll):
                os.remove(ll)
        self.assertEqual(texts[0], texts[1], f"{path}: --threads 2 changes the code")
        self.assertEqual(texts[0], texts[2], f"{path}: --threads 4 changes the code")
        if must_build:
            self.assertIn("define", texts[0] or "")

if __name__ == "__main__":
    unittest.main()
