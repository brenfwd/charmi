"""Std.llvm, the LLVM-C bindings and linear wrappers
.

Always run (no LLVM needed):

* std/llvm has no `test` blocks and no `@link` (so `charmi test std` never
  links LLVM); std/llvm/c.charmi is bindgen's output.
* tools/gen_std_llvm.sh replaces its output only when every step succeeded
  (bindgen and the patch run with stand-ins for `uv` and the compiler).

Only with ``CHARMI_LLVM_STAGE=1`` (ci.sh's `llvm` stage; it needs the
pinned LLVM 22.1 that tools/llvm_config.py finds):

* Regeneration: tools/gen_std_llvm.sh into a temporary file equals
  std/llvm/c.charmi.
* Hand declarations: every extern of std/llvm/heavy.charmi and
  std/llvm.charmi has bindgen's signature.

(The llvmlite parity, qemu, LeakSanitizer and fallback-21 tests of 8a compared
the self-hosted back end's LLVM with the Python compiler's; they went with it,
and the tests/llvm package's own `test` blocks, run by tools/ci_llvm.sh, cover
the wrappers.)
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

STAGE = os.environ.get("CHARMI_LLVM_STAGE", "") == "1"
LLVM_DIR = os.path.join(ROOT, "std", "llvm")

def llvm_config(args: list[str], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if env_extra is not None:
        env.update(env_extra)
    return subprocess.run([sys.executable, os.path.join(ROOT, "tools", "llvm_config.py")] + args,
                          capture_output=True, text=True, timeout=120, env=env)


def charmi(args: list[str], cwd: str | None = None, timeout: int = 900,
            unset: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in unset}
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = ROOT if old == "" else ROOT + os.pathsep + old
    return subprocess.run(compiler.command() + args, cwd=cwd or ROOT, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


def extern_signatures(text: str) -> dict[str, tuple[list[str], str]]:
    """``fn NAME(params) RET`` of every extern function in ``text``: the
    parameter types and the result, without names, whitespace, attributes
    or the `c.` module prefix."""
    out: dict[str, tuple[list[str], str]] = {}
    lines = [ln.split("//")[0] for ln in text.splitlines()]
    flat = " ".join(lines)
    flat = re.sub(r"@stack_hint\(\d+\)", " ", flat)
    flat = re.sub(r"\bc\.", "", flat)
    flat = re.sub(r"\*mut\s+", "*mut", flat)
    flat = re.sub(r"extern\s+\"c\"\s+fn\s*\(", "externfn(", flat)
    for m in re.finditer(r"\bfn\s+(\w+)\s*\(((?:[^()]|\([^()]*\))*)\)\s*((?!fn\b)[^\s{}]*)", flat):
        name = m.group(1)
        params = []
        depth = 0
        cur = ""
        for ch in m.group(2) + ",":
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            if ch == "," and depth == 0:
                p = cur.strip()
                cur = ""
                if p != "":
                    params.append(p.split(":", 1)[1].strip().replace(" ", ""))
                continue
            cur += ch
        ret = m.group(3).strip()
        if ret == "":
            ret = "void"
        out[name] = (params, ret)
    return out


def extern_blocks(text: str) -> str:
    """The bodies of the `extern "c" { .. }` blocks of ``text``."""
    out = []
    i = 0
    while True:
        j = text.find('extern "c" {', i)
        if j < 0:
            return "\n".join(out)
        k = text.index("\n}", j)
        out.append(text[j:k])
        i = k


class StaticTests(unittest.TestCase):
    """What holds without LLVM."""

    def test_lld_flags_probed_and_opt_out(self) -> None:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        try:
            import llvm_config
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as d:
            cfg = os.path.join(d, "llvm-config")
            ld_lld = os.path.join(d, "ld.lld")
            for p, body in ((cfg, "#!/bin/sh\necho " + d + "\n"), (ld_lld, "#!/bin/sh\necho 'LLD 22.1'\n")):
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write(body)
                os.chmod(p, 0o755)
            old_opt = os.environ.pop("CHARMI_USE_LLD", None)
            try:
                if sys.platform.startswith("linux"):
                    self.assertEqual(llvm_config.lld_flags(cfg), ["-B" + d, "-fuse-ld=lld"])
                    os.environ["CHARMI_USE_LLD"] = "0"
                    self.assertEqual(llvm_config.lld_flags(cfg), [])
                else:
                    self.assertEqual(llvm_config.lld_flags(cfg), [])
            finally:
                if old_opt is None:
                    os.environ.pop("CHARMI_USE_LLD", None)
                else:
                    os.environ["CHARMI_USE_LLD"] = old_opt

    def llvm_files(self) -> list[str]:
        files = [os.path.join(ROOT, "std", "llvm.charmi")]
        for n in sorted(os.listdir(LLVM_DIR)):
            if n.endswith(".charmi"):
                files.append(os.path.join(LLVM_DIR, n))
        return files

    def test_no_test_blocks_and_no_link(self) -> None:
        files = self.llvm_files()
        self.assertGreaterEqual(len(files), 6)
        for f in files:
            with open(f, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIsNone(re.search(r"^\s*test\s+\"", text, re.M), f)
            self.assertNotIn("@link(", text, f)

    def test_c_charmi_is_generated_and_package_private(self) -> None:
        with open(os.path.join(LLVM_DIR, "c.charmi"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("// generated by charmi bindgen from llvm_c.h; do not edit"))
        self.assertNotRegex(text, r"(?m)^pub (const|extern)")
        self.assertIn("pub(package) extern \"c\" {", text)
        # The heavy calls and the non-owning parse are not bound here.
        for name in ("LLVMParseIRInContext", "LLVMParseIRInContext2", "LLVMRunPasses", "LLVMDisposeModule",
                     "LLVMTargetMachineEmitToMemoryBuffer", "LLVMInitializeARMTarget"):
            self.assertNotRegex(text, r"\bfn " + name + r"\(", name)

    @gap("compiler/src/driver/build/TODO.md", "linking with the vendored libraries of a target (F0201, F0202)")
    @unittest.skipUnless(sys.platform.startswith("linux"), "the symbol check before the link is a static (Linux) build's")
    def test_link_without_llvm_words_names_llvm_config(self) -> None:
        # A std.llvm program linked without LLVM's libraries: F0202 (static builds check every symbol before the
        # link) says how to link them (was ld's raw undefined references only,
        # tests/backlog/8a_llvm_link_hint).
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "p.charmi")
            with open(src, "w", encoding="utf-8") as fh:
                fh.write("import std.heap\nimport std.llvm.ir\npub fn main() void {\n"
                         "    match ir.Context.init(heap.page()) { Ok(c) => { c.deinit() }, Err(_) => {} }\n}\n")
            p = charmi(["build", src, "-o", os.path.join(d, "p")])
            self.assertEqual(p.returncode, 1, p.stderr)
            if sys.platform == "darwin":
                # macOS checks no symbol before ld64.lld's link: its undefined `_LLVM...` symbols get the same hint
                self.assertIn("error[F0201]: linking failed", p.stderr)
            else:
                # One error naming the missing link input, with no caret into std/llvm (was one per function,
                # each under the extern's `@stack_hint`).
                self.assertIn("error[F0202]: LLVM's static libraries are not linked: `LLVM", p.stderr)
                self.assertEqual(p.stderr.count("error[F0202]"), 1, p.stderr)
                self.assertNotIn("std/llvm", p.stderr)
            self.assertIn("tools/llvm_config.py --link static", p.stderr)

    def test_skip_message_without_llvm(self) -> None:
        p = llvm_config(["--check"], {"CHARMI_LLVM_CONFIG": "/nonexistent"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("llvm: skipped (no LLVM 22.1; set CHARMI_LLVM_CONFIG)", p.stdout)
        p = llvm_config(["--check"], {"CHARMI_LLVM_CONFIG": "/nonexistent", "CHARMI_REQUIRE_LLVM": "1"})
        self.assertEqual(p.returncode, 1)


def need_stage(t: unittest.TestCase) -> None:
    if not STAGE:
        t.skipTest("std.llvm's LLVM tests run with CHARMI_LLVM_STAGE=1 (ci.sh's `llvm` stage)")


# Stand-ins for the tools gen_std_llvm.sh runs: `uv` answers the include query, names the compiler
# `$FAKE_BINDGEN`, and runs the script's patch with this Python.
FAKE_UV = """#!/bin/sh
case "$*" in
  *llvm_config.py*) echo /nonexistent ;;
  *tests/compiler.py*) echo "$FAKE_BINDGEN" ;;
  "run python - "*) shift 3; exec "$FAKE_PYTHON" - "$@" ;;
  *) exit 2 ;;
esac
"""
# A bindgen that writes part of its output, then fails.
FAILING_BINDGEN = """#!/bin/sh
echo 'partial output' > "$4"
exit 1
"""
# A bindgen that writes the one declaration the script patches.
GOOD_BINDGEN = """#!/bin/sh
printf 'extern {\n    fn LLVMCreateMemoryBufferWithMemoryRangeCopy(\n        InputData: *i8,\n        BufferName: *i8,\n    ) void\n}\n' > "$4"
"""


class RegenAtomicTests(unittest.TestCase):
    """The script writes its output only once bindgen and the patch have both succeeded."""

    def run_script(self, bindgen: str) -> tuple[subprocess.CompletedProcess, str, list[str]]:
        tmp = tempfile.mkdtemp(prefix="charmi-llvm-gen-")
        self.addCleanup(shutil.rmtree, tmp, True)
        bin_dir = os.path.join(tmp, "bin")
        os.mkdir(bin_dir)
        for name, text in (("uv", FAKE_UV), ("bindgen", bindgen)):
            path = os.path.join(bin_dir, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.chmod(path, 0o755)
        out_dir = os.path.join(tmp, "out")
        os.mkdir(out_dir)
        out = os.path.join(out_dir, "c.charmi")
        with open(out, "w", encoding="utf-8") as fh:
            fh.write("old bindings\n")
        env = dict(os.environ, PATH=bin_dir + os.pathsep + os.environ.get("PATH", ""),
                   FAKE_BINDGEN=os.path.join(bin_dir, "bindgen"), FAKE_PYTHON=sys.executable)
        p = subprocess.run(["sh", os.path.join(ROOT, "tools", "gen_std_llvm.sh"), out], cwd=ROOT,
                           env=env, capture_output=True, text=True, timeout=60)
        with open(out, encoding="utf-8") as fh:
            text = fh.read()
        return p, text, sorted(os.listdir(out_dir))

    def test_a_failed_bindgen_leaves_the_output_as_it_was(self) -> None:
        p, text, files = self.run_script(FAILING_BINDGEN)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(text, "old bindings\n")
        self.assertEqual(files, ["c.charmi"], "the temporary file is removed")

    def test_a_successful_run_replaces_the_output_with_the_patched_bindings(self) -> None:
        p, text, files = self.run_script(GOOD_BINDGEN)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("@noescape InputData: *i8", text)
        self.assertIn("@noescape BufferName: *i8", text)
        self.assertEqual(files, ["c.charmi"])

# The bindings are generated for x86_64-unknown-linux-gnu, against the host's glibc headers: only an x86-64
# Linux host has them (on macOS `inttypes.h` is not found).
@unittest.skipUnless(sys.platform.startswith("linux") and os.uname().machine == "x86_64",
                     "regenerating needs an x86-64 Linux host's headers")
class RegenTests(unittest.TestCase):
    def setUp(self) -> None:
        need_stage(self)

    def test_regenerated_bindings_equal_the_file(self) -> None:
        tmp = tempfile.mkdtemp(prefix="charmi-llvm-gen-")
        try:
            out = os.path.join(tmp, "c.charmi")
            p = subprocess.run(["sh", os.path.join(ROOT, "tools", "gen_std_llvm.sh"), out], cwd=ROOT,
                               capture_output=True, text=True, timeout=600)
            self.assertEqual(p.returncode, 0, p.stderr)
            with open(out, encoding="utf-8") as fh:
                theirs = fh.read()
            with open(os.path.join(LLVM_DIR, "c.charmi"), encoding="utf-8") as fh:
                ours = fh.read()
            self.assertEqual(ours, theirs, "std/llvm/c.charmi is stale: run tools/gen_std_llvm.sh")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_hand_declarations_match_bindgen(self) -> None:
        ours: dict[str, tuple[list[str], str]] = {}
        for f in (os.path.join(LLVM_DIR, "heavy.charmi"), os.path.join(ROOT, "std", "llvm.charmi")):
            with open(f, encoding="utf-8") as fh:
                ours.update(extern_signatures(extern_blocks(fh.read())))
        ours.pop("strlen", None)  # std.sys's, the same signature
        ours.pop("realloc", None)  # C's, for the diagnostic sink
        ours.pop("free", None)
        self.assertGreaterEqual(len(ours), 25)
        inc = llvm_config(["--include"])
        self.assertEqual(inc.returncode, 0, inc.stderr)
        p = charmi(["bindgen", os.path.join("std", "llvm", "llvm_c.h"), "--clang-arg", "-I" + inc.stdout.strip(),
                     "--target", "x86_64-unknown-linux-gnu", "--allow", "|".join(sorted(ours))])
        self.assertEqual(p.returncode, 0, p.stderr)
        theirs = extern_signatures(extern_blocks(p.stdout))
        for name, sig in ours.items():
            self.assertIn(name, theirs, "bindgen found no `%s`" % name)
            # A callback parameter is spelled through bindgen's typedef.
            if name == "LLVMInstallFatalErrorHandler":
                self.assertEqual(sig, (["?externfn(?*i8)"], "void"))
                continue
            self.assertEqual(sig, theirs[name], name)


if __name__ == "__main__":
    unittest.main()
