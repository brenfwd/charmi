"""WebAssembly: the wasm32-wasi target and the wasm bootstrap (decisions
D-1940..D-1950; docs/checklists/wasm.md).

Everything here needs the WASI SDK (``tools/wasi_sdk.py``; a test without it
is skipped with a printed reason).  A module runs under ``$CHARMI_WASM_RUNNER``
(a command prefix, e.g. ``wasmtime run --dir . --dir /``), else wasmtime on
PATH, else the bootstrap's own interpreter (bootstrap/wasm.c, built once with
``cc``): the corpus then exercises the trust root of the wasm bootstrap too.

* TripleTests: the spellings of the target, `target_supported`, the LLVM triple.
* LayoutTests: charmc's data-layout table (targets.data_layout, D-1946) is
  LLVM's, for every supported triple (needs a clang of LLVM 22 or later).
* FactsTests: std/sys/wasi.charmi's constants and charmc's fixed WASI C facts
  (D-1945) are the SDK's headers' values.
* BuildTests: a hello world with arguments, the environment and a file runs;
  importing std.thread for wasm is D005 at the import; a `usize` crosses the C
  boundary as `size_t` (saturated); the module needs nothing but WASI.
* InterpTests: bootstrap/wasm.c builds warning-free and runs a small Charmi
  program like wasmtime does (D-1948).
* WasmCorpusTests (the `cross` stage; the unit stage skips it with
  CHARMI_CROSS=skip): every tests/run program that does not keep itself off
  wasm (`// run-hosts:` without `wasm32` / `wasi`, D-1947) builds for
  wasm32-wasi and runs with the expected output and exit status; a program
  whose own modules import a module WASI cannot back (D005) is skipped.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

import targets
from tests import compiler
from tests.procs import corpus_slice, corpus_wide, scaled, workers
from tests.run_tests import parse_expectations

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TRIPLE = "wasm32-wasi"


def sdk() -> str | None:
    given = os.environ.get("CHARMI_WASI_SDK", "")
    if given:
        d = given
    else:
        base = os.environ.get("XDG_CACHE_HOME", "") or os.path.join(os.path.expanduser("~"), ".cache")
        d = os.path.join(base, "charmc", "wasi-sdk")
    return d if os.path.isfile(os.path.join(d, "bin", "clang")) else None


_interp_lock = threading.Lock()
_interp_path: list[str] = []


def interpreter() -> str:
    """bootstrap/wasm.c, built once per process."""
    with _interp_lock:
        if _interp_path:
            return _interp_path[0]
        out = os.path.join(tempfile.mkdtemp(prefix="charmi-wasm-interp-"), "wasm")
        cc = os.environ.get("CC", "cc")
        subprocess.run([cc, "-std=c99", "-O2", "-o", out, os.path.join(REPO, "bootstrap", "wasm.c")], check=True,
                       timeout=scaled(300))
        _interp_path.append(out)
        return out


def runner(dirs: list[str]) -> list[str]:
    """The argv prefix that runs a module with `dirs` preopened (as themselves)."""
    given = os.environ.get("CHARMI_WASM_RUNNER", "")
    if given:
        return given.split()
    wt = shutil.which("wasmtime")
    if wt is not None:
        out = [wt, "run"]
        for d in dirs:
            out += ["--dir", d]
        return out
    out = [interpreter()]
    for d in dirs:
        out += ["--dir", d]
    return out


def charmc(args: list[str], cwd: str | None = None, env: dict[str, str] | None = None,
           timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run(compiler.command() + args, capture_output=True, text=True, cwd=cwd, env=env,
                          timeout=scaled(timeout))


def build(src: str, out: str, extra: list[str] | None = None) -> subprocess.CompletedProcess:
    return charmc(["build", src, "--target", TRIPLE, "-o", out, "--error-format=short"] + (extra or []))


def run_module(wasm: str, args: list[str], cwd: str, env: dict[str, str] | None = None, stdin: str = "",
               timeout: float = 120) -> subprocess.CompletedProcess:
    # The module's current directory, preopened as `.` (relative paths), and /tmp, where the corpus puts its
    # scratch files.
    argv = runner([".", "/tmp"])
    if os.path.basename(argv[0]) == "wasmtime":
        for k, v in (env or {}).items():
            argv += ["--env", f"{k}={v}"]
    elif os.path.basename(argv[0]) == "wasm":
        for k, v in (env or {}).items():
            argv += ["--env", f"{k}={v}"]
    return subprocess.run(argv + [wasm] + args, input=stdin, capture_output=True, text=True, cwd=cwd,
                          timeout=scaled(timeout))


def need_sdk(t: unittest.TestCase) -> None:
    if sdk() is None:
        print("skip: no WASI SDK (install it with `uv run python tools/wasi_sdk.py`)", file=sys.stderr)
        t.skipTest("no WASI SDK")


class TripleTests(unittest.TestCase):
    def test_spellings(self):
        for text in ("wasm32-wasi", "wasm32-wasip1", "wasm32-unknown-wasi", "wasm32-unknown-wasip1"):
            t = targets.parse_triple(text)
            self.assertEqual((t.arch, t.os), ("wasm32", "wasi"), text)
            self.assertTrue(targets.target_supported(text), text)
            self.assertEqual(targets.llvm_triple(text), "wasm32-unknown-wasip1")
        for text in ("wasm32-wasip2", "wasm64-wasi", "wasm32-unknown-unknown", "wasm32-wasi-gnu"):
            self.assertFalse(targets.target_supported(text), text)

    def test_unsupported_wasm_triple_suggests_wasm32_wasi(self):
        # D005 for a wasm triple std does not support, with a did-you-mean (refused before any link: no SDK).
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "m.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.process\n\npub fn main() void { process.exit(0) }\n")
            for text in ("wasm32-wasip2", "wasm32-unknown-unknown"):
                r = charmc(["build", src, "--target", text, "-o", os.path.join(tmp, "m")], cwd=tmp)
                out = r.stdout + r.stderr
                self.assertNotEqual(r.returncode, 0, out)
                self.assertIn("D005", out)
                self.assertIn(f"the standard library does not support the target `{text}`", out)
                self.assertIn("did you mean `--target wasm32-wasi`? (WASI preview 1, decisions D-1940)", out)


# targets.data_layout (charmc/src/targets.charmi), the table D-1946 keeps.
LAYOUTS = {
    "x86_64-unknown-linux-gnu": "e-m:e-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128",
    "aarch64-unknown-linux-gnu":
        "e-m:e-p270:32:32-p271:32:32-p272:64:64-i8:8:32-i16:16:32-i64:64-i128:128-n32:64-S128-Fn32",
    "arm64-apple-macosx11.0.0": "e-m:o-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-n32:64-S128-Fn32",
    "wasm32-unknown-wasip1": "e-m:e-p:32:32-p10:8:8-p20:8:8-i64:64-i128:128-n32:64-S128-ni:1:10:20",
}


def clang22() -> str | None:
    """A clang of LLVM 22 or later (the layouts are LLVM 22's)."""
    for c in (os.environ.get("CLANG", ""), "clang-22", "clang"):
        if c and shutil.which(c):
            v = subprocess.run([c, "--version"], capture_output=True, text=True).stdout
            m = re.search(r"clang version (\d+)", v)
            if m and int(m.group(1)) >= 22:
                return c
    s = sdk()
    return os.path.join(s, "bin", "clang") if s else None


class LayoutTests(unittest.TestCase):
    def test_table_is_llvms(self):
        cc = clang22()
        if cc is None:
            self.skipTest("no clang of LLVM 22 or later")
        src = os.path.join(REPO, "charmc", "src", "targets.charmi")
        with open(src, encoding="utf-8") as f:
            text = f.read()
        for triple, want in LAYOUTS.items():
            self.assertIn('"' + want + '"', text, triple)
            p = subprocess.run([cc, "--target=" + triple, "-S", "-emit-llvm", "-x", "c", "/dev/null", "-o", "-"],
                               capture_output=True, text=True, timeout=scaled(60))
            m = re.search(r'target datalayout = "([^"]*)"', p.stdout)
            self.assertIsNotNone(m, p.stderr)
            self.assertEqual(m.group(1), want, triple)


FACTS_C = r"""
#define _GNU_SOURCE 1
#include <stdio.h>
#include <stddef.h>
#include <errno.h>
#include <fcntl.h>
#include <dirent.h>
#include <sys/stat.h>
#include <pthread.h>
#include <unistd.h>
#define P(n, v) printf("%s %ld\n", n, (long)(v));
int main(void) {
    P("O_RDONLY", O_RDONLY) P("O_WRONLY", O_WRONLY) P("O_RDWR", O_RDWR) P("O_CREAT", O_CREAT) P("O_EXCL", O_EXCL)
    P("O_TRUNC", O_TRUNC) P("O_APPEND", O_APPEND) P("O_NONBLOCK", O_NONBLOCK) P("F_GETFL", F_GETFL)
    P("F_SETFL", F_SETFL) P("DIRENT_TYPE", offsetof(struct dirent, d_type))
    P("DIRENT_NAME", offsetof(struct dirent, d_name)) P("DT_DIR", DT_DIR) P("DT_REG", DT_REG) P("DT_LNK", DT_LNK)
    P("EPERM", EPERM) P("ENOENT", ENOENT) P("ESRCH", ESRCH) P("EINTR", EINTR) P("EIO", EIO) P("EBADF", EBADF)
    P("ECHILD", ECHILD) P("ENOMEM", ENOMEM) P("EACCES", EACCES) P("EBUSY", EBUSY) P("EEXIST", EEXIST)
    P("EXDEV", EXDEV) P("ENOTDIR", ENOTDIR) P("EISDIR", EISDIR) P("EINVAL", EINVAL) P("ENFILE", ENFILE)
    P("EMFILE", EMFILE) P("ETXTBSY", ETXTBSY) P("ENOSPC", ENOSPC) P("EROFS", EROFS) P("EPIPE", EPIPE)
    P("EAGAIN", EAGAIN) P("ENAMETOOLONG", ENAMETOOLONG) P("ENOTEMPTY", ENOTEMPTY) P("EDQUOT", EDQUOT)
    P("ENOSYS", ENOSYS) P("EINPROGRESS", EINPROGRESS) P("ECONNREFUSED", ECONNREFUSED)
    P("ECONNRESET", ECONNRESET) P("EADDRINUSE", EADDRINUSE) P("EADDRNOTAVAIL", EADDRNOTAVAIL)
    P("ENOTCONN", ENOTCONN) P("ETIMEDOUT", ETIMEDOUT)
    P("layout0", offsetof(struct stat, st_mode)) P("layout1", offsetof(struct stat, st_size))
    P("layout2", offsetof(struct stat, st_mtim.tv_sec)) P("layout3", offsetof(struct stat, st_mtim.tv_nsec))
    P("layout4", sizeof(pthread_mutex_t)) P("layout5", sizeof(pthread_cond_t))
    return 0;
}
"""


class FactsTests(unittest.TestCase):
    def test_wasi_constants_are_the_sdks(self):
        need_sdk(self)
        with open(os.path.join(REPO, "std", "sys", "wasi.charmi"), encoding="utf-8") as f:
            std = {m.group(1): int(m.group(2), 0) for m in
                   re.finditer(r"^pub\(package\) const ([A-Z_0-9]+): [a-z0-9]+ = (0x[0-9a-f]+|-?[0-9]+)$", f.read(),
                               re.M)}
        with open(os.path.join(REPO, "charmc", "src", "targets.charmi"), encoding="utf-8") as f:
            m = re.search(r"WASI_C_LAYOUT: \[6\]i64 = \[([0-9, ]+)\]", f.read())
        self.assertIsNotNone(m)
        for k, v in enumerate(m.group(1).split(",")):
            std[f"layout{k}"] = int(v)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "facts.c")
            with open(src, "w", encoding="utf-8") as f:
                f.write(FACTS_C)
            wasm = os.path.join(tmp, "facts.wasm")
            p = subprocess.run([os.path.join(sdk(), "bin", "clang"), "--target=wasm32-wasip1", src, "-o", wasm],
                               capture_output=True, text=True, timeout=scaled(120))
            self.assertEqual(p.returncode, 0, p.stderr)
            r = run_module(wasm, [], tmp)
            self.assertEqual(r.returncode, 0, r.stderr)
        seen = 0
        for line in r.stdout.splitlines():
            name, value = line.split()
            with self.subTest(name=name):
                self.assertIn(name, std)
                self.assertEqual(std[name], int(value))
                seen += 1
        self.assertGreater(seen, 50)


HELLO = """\
import std.fs

pub fn main(env: Env) !void {
    errdefer env.finish()
    var out = env.stdout()
    out.print("hello from wasm\\n")?
    var first = true
    for a in env.args() {
        if not first {
            out.print(a)?
            out.print("\\n")?
        }
        first = false
    }
    out.print(env.vars().get("GREETING") ?? "none")?
    out.print("\\n")?
    env.fs().write_file("note.txt", "written by wasm\\n")?
    let back = env.fs().read_file("note.txt", env.allocator())?
    let r = out.print(back.as_slice())
    back.deinit()
    r?
    env.finish()
    Ok()
}
"""

THREADS = """\
import std.thread

pub fn main() void {}
"""


class BuildTests(unittest.TestCase):
    def test_hello_runs(self):
        need_sdk(self)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            wasm = os.path.join(tmp, "hello.wasm")
            r = build(src, wasm)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(wasm, "rb") as f:
                self.assertEqual(f.read(4), b"\0asm")
            p = run_module(wasm, ["one", "two"], tmp, {"GREETING": "hi"})
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout, "hello from wasm\none\ntwo\nhi\nwritten by wasm\n")

    def test_docs_hello_runs(self):
        # docs/llm.md's WebAssembly example, as written there.
        with open(os.path.join(REPO, "docs", "llm.md"), encoding="utf-8") as f:
            text = f.read()
        m = re.search(r"```charmi\n((?:(?!```).)*?comptime if target\.is_wasi\(\)(?:(?!```).)*)```", text, re.S)
        self.assertIsNotNone(m, "docs/llm.md has no WebAssembly example")
        need_sdk(self)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(m.group(1))
            wasm = os.path.join(tmp, "hello.wasm")
            r = build(src, wasm)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            p = run_module(wasm, ["a", "b"], tmp)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout.splitlines()[0], "hello from wasm")
            self.assertEqual(p.stdout.splitlines()[-2:], ["a", "b"])

    def test_threads_are_d005_at_the_import(self):
        need_sdk(self)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "t.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(THREADS)
            r = build(src, os.path.join(tmp, "t.wasm"))
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("D005", r.stdout + r.stderr)
            self.assertIn("`std.thread` is not available on `wasm32-wasi`", r.stdout + r.stderr)
            self.assertIn("t.charmi:1:", r.stdout + r.stderr)


CORPUS_SKIP_RE = re.compile(r"\bD005\b")


class InterpTests(unittest.TestCase):
    """bootstrap/wasm.c, the trust root of the wasm bootstrap (D-1948)."""

    def test_builds_warning_free(self):
        cc = os.environ.get("CC", "cc")
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([cc, "-std=c99", "-O2", "-Wall", "-Wextra", "-o", os.path.join(tmp, "wasm"),
                                os.path.join(REPO, "bootstrap", "wasm.c")], capture_output=True, text=True,
                               timeout=scaled(300))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stderr, "")
            r = subprocess.run([cc, "-std=c99", "-O1", "-DWASM_SWITCH", "-o", os.path.join(tmp, "wasm-switch"),
                                os.path.join(REPO, "bootstrap", "wasm.c")], capture_output=True, text=True,
                               timeout=scaled(300))
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_runs_a_charmi_program(self):
        need_sdk(self)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            wasm = os.path.join(tmp, "hello.wasm")
            r = build(src, wasm)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            p = subprocess.run([interpreter(), "--env", "GREETING=hi", wasm, "one", "two"], capture_output=True,
                               text=True, cwd=tmp, timeout=scaled(120))
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout, "hello from wasm\none\ntwo\nhi\nwritten by wasm\n")

    def test_exit_status_and_trap(self):
        need_sdk(self)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "x.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(EXIT_AND_TRAP)
            wasm = os.path.join(tmp, "x.wasm")
            r = build(src, wasm)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            p = subprocess.run([interpreter(), wasm], capture_output=True, text=True, cwd=tmp, timeout=scaled(60))
            self.assertEqual(p.returncode, 3, p.stderr)
            p = subprocess.run([interpreter(), wasm, "trap"], capture_output=True, text=True, cwd=tmp,
                               timeout=scaled(60))
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("wasm: trap: unreachable executed", p.stderr)


EXIT_AND_TRAP = """\
import std.process

pub fn main(env: Env) !void {
    errdefer env.finish()
    let trap = env.args().len() > 1
    env.finish()
    if trap {
        // SAFETY: the test wants the trap: wasi-libc's abort() is wasm's `unreachable`.
        unsafe { process.abort() }
    }
    process.exit(3)
}
"""


def corpus_programs() -> list[str]:
    out: list[str] = []
    d = os.path.join(REPO, "tests", "run")
    for name in sorted(os.listdir(d)):
        if not name.endswith(".charmi"):
            continue
        path = os.path.join(d, name)
        with open(path, encoding="utf-8") as f:
            exp = parse_expectations(f.read())
        if exp.output is None and not exp.has_exit:
            continue
        if len(exp.errors) > 0 or len(exp.bindgens) > 0 or len(exp.c_sources) > 0:
            continue
        if exp.hosts and not ("wasm32" in exp.hosts or "wasi" in exp.hosts):
            continue
        out.append(path)
    return out


def corpus_one(path: str) -> tuple[str, str]:
    with open(path, encoding="utf-8") as f:
        exp = parse_expectations(f.read())
    tmp = tempfile.mkdtemp(prefix="charmi-wasm-")
    try:
        wasm = os.path.join(tmp, "prog.wasm")
        r = build(path, wasm)
        if r.returncode != 0 or not os.path.exists(wasm):
            text = r.stdout + r.stderr
            if CORPUS_SKIP_RE.search(text) and "is not available on" in text:
                return ("skip", text[-500:])
            return ("build", text[-3000:])
        try:
            p = run_module(wasm, exp.run_args, tmp, dict(exp.run_env), exp.stdin if exp.stdin is not None else "")
        except subprocess.TimeoutExpired:
            return ("run", "timed out")
        want_out = exp.output if exp.output is not None else p.stdout
        if p.returncode != exp.exit_code or p.stdout != want_out:
            return ("run", f"exit {p.returncode} (want {exp.exit_code})\n--- got\n{p.stdout[-2000:]}\n--- want\n"
                           f"{want_out[-2000:]}\n--- stderr\n{p.stderr[-1000:]}")
        if exp.stderr is not None and p.stderr != exp.stderr:
            return ("run", f"stderr\n--- got\n{p.stderr[-2000:]}\n--- want\n{exp.stderr[-2000:]}")
        return ("ok", "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipIf(os.environ.get("CHARMI_CROSS", "") == "skip",
                 "CHARMI_CROSS=skip: ./ci.sh runs the wasm corpus in its `cross` stage")
class WasmCorpusTests(unittest.TestCase):
    @corpus_wide
    def test_corpus_runs_on_wasm(self):
        need_sdk(self)
        items = corpus_slice(corpus_programs())
        with ThreadPoolExecutor(max_workers=max(1, workers())) as pool:
            results = list(zip(items, pool.map(corpus_one, items)))
        skipped = [os.path.basename(p) for p, (s, _) in results if s == "skip"]
        if skipped:
            print(f"wasm corpus: {len(skipped)} programs import a module WASI cannot back (D005): "
                  + ", ".join(skipped), file=sys.stderr)
        for path, (status, detail) in results:
            with self.subTest(program=os.path.relpath(path, REPO)):
                self.assertIn(status, ("ok", "skip"), detail)


if __name__ == "__main__":
    unittest.main()
