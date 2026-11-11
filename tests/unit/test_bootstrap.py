"""scripts/bootstrap.sh (phase 8z item 1, decisions D-1361) against a fake
3-line "compiler": argument handling, `--stage1`, the report, a stage-2 /
stage-3 mismatch (exit 1) and a killed stage reported as a crash.  No charmc
is built; CHARMI_BOOTSTRAP_SCOPE= runs the stages without a systemd scope and
CHARMI_BOOTSTRAP_LINK= passes no LLVM link words."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SCRIPT = os.path.join(ROOT, "scripts", "bootstrap.sh")

# Writes its arguments to the `-o` file (so every stage's output is the same)
# and the IR file; mode "differ" makes the output depend on the compiler's
# own path, mode "irdiffer" only the IR (D-1872), mode "kill" makes it die by
# SIGKILL.
FAKE = """#!/bin/sh
case "@MODE@" in kill) kill -9 $$ ;; esac
out=""; ll=""; prev=""
for a in "$@"; do
    case "$a" in --emit-llvm=*) ll=${a#--emit-llvm=} ;; esac
    [ "$prev" = "-o" ] && out=$a
    prev=$a
done
if [ "@MODE@" = irdiffer ]; then echo "fake compiler $1 $2 $3 $0" > "$ll"; else echo "fake compiler $1 $2 $3" > "$ll"; fi
if [ "@MODE@" = differ ]; then { cat "$0"; echo "# $0"; } > "$out"; else cat "$0" > "$out"; fi
chmod +x "$out"
"""


class BootstrapScriptTests(unittest.TestCase):
    def run_script(self, mode: str, *args: str) -> tuple[subprocess.CompletedProcess[str], str]:
        d = tempfile.mkdtemp()
        fake = os.path.join(d, "fake")
        with open(fake, "w") as f:
            f.write(FAKE.replace("@MODE@", mode))  # stages 2-3 run under `env -i`
        os.chmod(fake, 0o755)
        out = os.path.join(d, "out")
        env = dict(os.environ, CHARMI_BOOTSTRAP_SCOPE="", CHARMI_BOOTSTRAP_LINK="", TMPDIR=d)
        p = subprocess.run(["sh", SCRIPT, "--stage1", fake, "--out", out, *args], env=env,
                           capture_output=True, text=True, timeout=120)
        return p, out

    def report(self, out: str) -> str:
        with open(os.path.join(out, "report.txt")) as f:
            return f.read()

    def test_match(self) -> None:
        p, out = self.run_script("", "--level", "O0")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rep = self.report(out)
        self.assertIn("stage2: ok", rep)
        self.assertIn("stage3: ok", rep)
        self.assertIn("bootstrap: PASS (stage 2 == stage 3, -O0)", rep)
        with open(os.path.join(out, "stage2", "charmc.ll")) as f:
            self.assertIn("build src/main.charmi -O0", f.read())

    def test_default_level_and_debug(self) -> None:
        p, out = self.run_script("", "-g")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("-O2 -g", self.report(out))

    def test_mismatch(self) -> None:
        p, out = self.run_script("differ", "--level=Os")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("stage 2 and stage 3 differ", self.report(out))

    def test_ir_mismatch(self) -> None:
        # identical binaries, different unoptimized IR: at -O2 LLVM could hide such a difference (D-1872)
        p, out = self.run_script("irdiffer")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("stage 2 and stage 3 differ", self.report(out))
        self.assertIn("charmc.ll", self.report(out))

    def test_killed_stage(self) -> None:
        p, out = self.run_script("kill")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("stage2: FAIL (killed by signal 9", self.report(out))

    def test_usage(self) -> None:
        p = subprocess.run(["sh", SCRIPT, "--level", "O3"], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--level takes O0, O2 or Os", p.stderr)
        p = subprocess.run(["sh", SCRIPT, "--bogus"], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 2)


if __name__ == "__main__":
    unittest.main()


class BootstrapDiffTests(unittest.TestCase):
    """tools/bootstrap_diff.py on two hand-made stage directories."""

    IR = "target triple = \"x\"\n\ndefine i32 @f() {\n  ret i32 1\n}\n\ndefine i32 @g() {\n  ret i32 %s\n}\n"

    def stage(self, root: str, name: str, ret: str, exe: bytes) -> str:
        d = os.path.join(root, name)
        os.makedirs(d)
        with open(os.path.join(d, "charmc.ll"), "w") as f:
            f.write(self.IR % ret)
        with open(os.path.join(d, "charmc"), "wb") as f:
            f.write(exe)
        return d

    def run_diff(self, a: str, b: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["python3", "-I", os.path.join(ROOT, "tools", "bootstrap_diff.py"), a, b],
                              capture_output=True, text=True, timeout=60)

    def test_identical(self) -> None:
        d = tempfile.mkdtemp()
        p = self.run_diff(self.stage(d, "a", "2", b"xyz"), self.stage(d, "b", "2", b"xyz"))
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("identical", p.stdout)

    def test_one_function_differs(self) -> None:
        d = tempfile.mkdtemp()
        p = self.run_diff(self.stage(d, "a", "2", b"xyz"), self.stage(d, "b", "3", b"xyw /tmp/q"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("first difference in chunk", p.stdout)
        self.assertIn("@g", p.stdout)
        self.assertIn("ret i32 3", p.stdout)
        self.assertIn("first difference at offset 2", p.stdout)
        self.assertIn("'/tmp/'", p.stdout)


def built_charmc() -> str | None:
    """The newest charmc 8b's charmc-build made, if any."""
    base = os.path.join(ROOT, "build", "charmc")
    best: tuple[float, str] | None = None
    if os.path.isdir(base):
        for d in os.listdir(base):
            p = os.path.join(base, d, "charmc")
            if os.path.isfile(p) and os.access(p, os.X_OK):
                t = os.path.getmtime(p)
                if best is None or t > best[0]:
                    best = (t, p)
    return None if best is None else best[1]


@unittest.skipIf(built_charmc() is None, "no charmc built (tools/ci_charmc.sh build)")
class DebugPrefixMapTests(unittest.TestCase):
    """charmc's `--debug-prefix-map OLD=NEW` (D-1364): DIFile directories."""

    def ir(self, *flags: str) -> tuple[subprocess.CompletedProcess[str], str]:
        d = tempfile.mkdtemp()
        src = os.path.join(d, "sub", "m.charmi")
        os.makedirs(os.path.dirname(src))
        with open(src, "w") as f:
            f.write("pub fn main() i32 {\n    let x: i32 = 1\n    x\n}\n")
        ll = os.path.join(d, "m.ll")
        p = subprocess.run([built_charmc() or "", "build", src, "-g", "-o", os.path.join(d, "m"),
                            "--emit-llvm=" + ll, *[f.replace("@D", d) for f in flags]],
                           capture_output=True, text=True, timeout=300)
        text = ""
        if os.path.exists(ll):
            with open(ll) as f:
                text = f.read()
        return p, text.replace(d, "@D")

    def test_unmapped(self) -> None:
        p, text = self.ir()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('DIFile(filename: "m.charmi", directory: "@D/sub")', text)

    def test_mapped_longest_prefix(self) -> None:
        p, text = self.ir("--debug-prefix-map=@D=.", "--debug-prefix-map=@D/sub=<sub>")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('DIFile(filename: "m.charmi", directory: "<sub>")', text)
        p, text = self.ir("--debug-prefix-map=@D=.")
        self.assertIn('DIFile(filename: "m.charmi", directory: "./sub")', text)

    def test_prefix_at_a_boundary(self) -> None:
        p, text = self.ir("--debug-prefix-map=@D/su=X")
        self.assertIn('directory: "@D/sub"', text)

    def test_usage(self) -> None:
        p, _ = self.ir("--debug-prefix-map=nothing")
        self.assertEqual(p.returncode, 2)
        self.assertIn("--debug-prefix-map", p.stderr + p.stdout)


class CiOptionLoopTests(unittest.TestCase):
    """ci.sh takes --quick, --charmc-only, --charmc-full and --bootstrap from
    any position and passes every other argument through in order (8z item 9).
    The loop is cut out of ci.sh and run on its own."""

    def loop(self, *args: str) -> str:
        with open(os.path.join(ROOT, "ci.sh")) as f:
            text = f.read()
        start = text.index('quick=""; charmc_only=""')
        end = text.index("\ndone\n", start) + len("\ndone\n")
        script = text[start:end] + 'echo "q=$quick o=$charmc_only f=$charmc_full b=$bootstrap rest=$*"\n'
        p = subprocess.run(["sh", "-c", script, "ci.sh", *args], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def test_any_position(self) -> None:
        self.assertEqual(self.loop("--quick", "-k", "run/"), "q=1 o= f= b= rest=-k run/")
        self.assertEqual(self.loop("-k", "run/", "--quick"), "q=1 o= f= b= rest=-k run/")
        self.assertEqual(self.loop("--bootstrap", "--charmc-full"), "q= o= f=1 b=1 rest=")
        self.assertEqual(self.loop("--charmc-full", "--bootstrap", "--keep"), "q= o= f=1 b=1 rest=--keep")
        self.assertEqual(self.loop("-x", "--charmc-only", "a b"), "q= o=1 f= b= rest=-x a b")
        self.assertEqual(self.loop(), "q= o= f= b= rest=")


class BootstrapDocTests(unittest.TestCase):
    """docs/bootstrap.md's fenced commands (phase 8za item 9): every
    scripts/bootstrap.sh option they use exists, and the last bootstrap run,
    if there is one, passed.  Nothing is rebuilt."""

    def doc(self) -> str:
        with open(os.path.join(ROOT, "docs", "bootstrap.md")) as f:
            return f.read()

    def test_commands_use_real_options(self) -> None:
        with open(SCRIPT) as f:
            script = f.read()
        text = self.doc()
        blocks = text.split("```")[1::2]
        self.assertGreater(len(blocks), 0)
        seen = 0
        for block in blocks:
            for line in block.split("\n"):
                words = line.split()
                if len(words) == 0 or words[0] != "scripts/bootstrap.sh":
                    continue
                seen += 1
                for w in words[1:]:
                    if w.startswith("-"):
                        self.assertIn(f"    {w.split('=')[0]})", script, f"{w} in docs/bootstrap.md")
        self.assertGreaterEqual(seen, 2, "the clean-clone and seed commands")
        self.assertIn("./ci.sh --bootstrap", text)

    @unittest.skipUnless(os.environ.get("CHARMC_FULL") == "1", "./ci.sh --charmc-full only")
    def test_last_report_passed(self) -> None:
        rep = os.path.join(ROOT, "build", "bootstrap", "report.txt")
        if not os.path.exists(rep):
            self.skipTest("no bootstrap run in build/bootstrap")
        with open(rep) as f:
            text = f.read()
        if "bootstrap:" not in text:
            self.skipTest("the bootstrap in build/bootstrap has not finished")
        self.assertIn("bootstrap: PASS (stage 2 == stage 3", text)


class BootstrapChainTests(unittest.TestCase):
    """scripts/bootstrap_chain.sh (D-1374): the recorded chain and the usage."""

    CHAIN = os.path.join(ROOT, "scripts", "bootstrap_chain.sh")

    def test_chain_file_starts_at_the_python_seed(self) -> None:
        with open(os.path.join(ROOT, "bootstrap", "chain.txt")) as f:
            refs = [x.split()[0] for x in f if x.strip() and not x.lstrip().startswith("#")]
        self.assertGreaterEqual(len(refs), 1)
        self.assertEqual(refs[0], "charmi0-seed-1")
        for r in refs[1:]:
            self.assertRegex(r, r"^charmc-seed-[0-9]+$")

    def test_the_wasm_seed_is_the_last_link(self) -> None:
        # D-2029: a new construct refreshes the wasm seed instead of cutting a link, so the seed's commit comes at or
        # after the chain's last tag; scripts/bootstrap_chain.sh then builds it as the last link and the wasm route
        # builds no link after it.
        with open(os.path.join(ROOT, "bootstrap", "chain.txt")) as f:
            last = [x.split()[0] for x in f if x.strip() and not x.lstrip().startswith("#")][-1]
        with open(os.path.join(ROOT, "bootstrap", "charmc.wasm.txt")) as f:
            commit = re.search(r"(?m)^commit ([0-9a-f]{40})$", f.read()).group(1)
        lsha = subprocess.run(["git", "rev-parse", "-q", "--verify", last + "^{commit}"], cwd=ROOT,
                              capture_output=True, text=True).stdout.strip()
        if not lsha or subprocess.run(["git", "cat-file", "-e", commit + "^{commit}"], cwd=ROOT,
                                      capture_output=True).returncode != 0:
            self.skipTest("no git history with the chain's last link or the seed's commit")
        p = subprocess.run(["git", "merge-base", "--is-ancestor", lsha, commit], cwd=ROOT)
        self.assertEqual(p.returncode, 0, f"the chain's last link {last} comes after the wasm seed's commit "
                         f"{commit[:12]}: refresh the seed instead of cutting a link (docs/bootstrap.md)")

    def test_usage(self) -> None:
        p = subprocess.run(["sh", self.CHAIN, "--bogus"], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertIn("unknown option", p.stderr)
        p = subprocess.run(["sh", self.CHAIN, "--level", "O3"], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 2)


class WasmRouteTests(unittest.TestCase):
    """The tests' charmc from the wasm route (D-1951): tests/compiler.py's choice and keys, and
    bootstrap/wasm_bootstrap.sh's `--stop-after` (nothing is built)."""

    WASM = os.path.join(ROOT, "bootstrap", "wasm_bootstrap.sh")

    def compiler(self, **env: str) -> str:
        e = {k: v for k, v in os.environ.items() if k not in ("CHARMC", "CHARMI_HEAD_ROUTE", "CHARMI_WASM_HEAD")}
        e.update(env)
        p = subprocess.run(["python3", "-I", os.path.join(ROOT, "tests", "compiler.py")], env=e, capture_output=True,
                           text=True, timeout=60, check=True)
        return p.stdout.strip()

    def test_the_wasm_route_is_the_default_and_shared_by_checkouts(self) -> None:
        # The tests run the checkout's link (build/wasm-bin/<key>/charmc, so that charmc finds this checkout's std);
        # the binary it links to is shared in $CHARMI_WASM_HEAD/<key>/charmc.
        with tempfile.TemporaryDirectory() as d:
            b = self.compiler(CHARMI_HEAD_ROUTE="wasm", CHARMI_WASM_HEAD=d)
            key = os.path.basename(os.path.dirname(b))
            self.assertRegex(key, r"^[0-9a-f]{16}$")
            self.assertEqual(os.path.dirname(os.path.dirname(b)), os.path.join(ROOT, "build", "wasm-bin"))
            e = {k: v for k, v in os.environ.items() if k != "CHARMI_HEAD_ROUTE"}
            e["CHARMI_WASM_HEAD"] = d
            shared = subprocess.run(["python3", "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                                     "from tests import compiler; print(compiler.wasm_binary())", ROOT],
                                    env=e, capture_output=True, text=True, timeout=60, check=True).stdout.strip()
            self.assertEqual(shared, os.path.join(d, key, "charmc"))
            if os.uname().sysname != "Darwin":
                self.assertEqual(self.compiler(CHARMI_WASM_HEAD=d), b)

    def test_the_chain_route_and_charmc_override(self) -> None:
        self.assertIn(os.path.join("build", "chain", "head"), self.compiler(CHARMI_HEAD_ROUTE="chain"))
        self.assertEqual(self.compiler(CHARMC="/x/charmc"), "/x/charmc")

    def test_the_wasm_key_names_the_seed_not_the_chain(self) -> None:
        import sys
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import chain_hash
        self.assertNotEqual(chain_hash.wasm_head_hash(), chain_hash.chain_hash())
        self.assertNotEqual(chain_hash.wasm_head_hash("O0"), chain_hash.wasm_head_hash("O2"))

    def test_stop_after_usage(self) -> None:
        p = subprocess.run(["sh", self.WASM, "--stop-after", "2"], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--stop-after takes 0, 1 or head", p.stderr)
