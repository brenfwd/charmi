"""Phase 8a: std.llvm, the LLVM-C bindings and linear wrappers (decisions
D-470 .. D-479; docs/checklists/phase8a-std-llvm.md).

Always run (no LLVM needed):

* std/llvm has no `test` blocks and no `@link` (so `charmi0 test std` never
  links LLVM); std/llvm/c.charmi is bindgen's output.

Only with ``CHARMI_LLVM_STAGE=1`` (ci.sh's `llvm` stage; it needs the
pinned LLVM 22.1 that tools/llvm_config.py finds):

* Regeneration: tools/gen_std_llvm.sh into a temporary file equals
  std/llvm/c.charmi.
* Hand declarations: every extern of std/llvm/heavy.charmi and
  std/llvm.charmi has bindgen's signature.
* Parity with llvmlite (charmi0's own back end) on run-corpus programs at
  -O0, -O2, -Os and -O0 -g on x86-64, and -O0 / -O2 on aarch64: the input
  is the raw llvmlite.ir text of codegen's IR generator, before any
  parsing.  tests/llvm's tool (built once) prints the parsed module, the
  optimized module, the frame sizes and the object; each must equal what
  charmi0 makes from the same text.  Objects are compared byte for byte
  only when the two LLVMs are the same version or the patch skew was
  measured harmless (`SKEW_OK`, D-478).
* The aarch64 object of a program links with `zig cc` (static, musl) and
  runs under qemu-aarch64 with the expected output (`CHARMI_LLVM_FULL=1`,
  with the larger parity programs: `./ci.sh --charmc-full`).
* LeakSanitizer: the tool built with `-fsanitize=leak` runs `obj` with no
  leak outside tests/llvm/lsan.supp (LLVM's process-lifetime statics).
* With ``CHARMI_LLVM_FALLBACK_TEST=1`` (`./ci.sh --charmc-full`): the tool
  built against the fallback LLVM 21 parses and emits charmi0's IR text.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

STAGE = os.environ.get("CHARMI_LLVM_STAGE", "") == "1"
FALLBACK_TEST = os.environ.get("CHARMI_LLVM_FALLBACK_TEST", "") == "1"
LLVM_DIR = os.path.join(ROOT, "std", "llvm")
TOOL_PKG = os.path.join(ROOT, "tests", "llvm")

# Run-corpus programs compared with llvmlite (single files, no C sources,
# no inline assembly on aarch64).  `CHARMI_LLVM_FULL=1` (`./ci.sh
# --charmc-full`) adds the large ones; the `llvm` stage's budget is 90 s.
FULL = os.environ.get("CHARMI_LLVM_FULL", "") == "1"
PROGRAMS = ("arrays", "closures", "enums", "pipeline", "interfaces_static", "std_math_float", "collections_list",
            "std_str_fmt")
AARCH64_PROGRAMS = ("arrays", "closures", "enums")
if FULL:
    PROGRAMS = PROGRAMS + ("collections_map_set", "std_hash_kat", "std_json_interactions")
    AARCH64_PROGRAMS = AARCH64_PROGRAMS + ("collections_map_set", "std_str_fmt")
LEVELS = (("0", False), ("2", False), ("s", False), ("0", True))

# The patch skews between the pinned LLVM and llvmlite's that item 8
# measured to change no output, as (ours, llvmlite's).  Ubuntu's 22.1.2
# against llvmlite's 22.1.0 changes objects (register assignment at -O0,
# D-478), so none is listed: objects are compared only with an exact
# version match (upstream 22.1.0, D-470).
SKEW_OK: tuple = ()


def llvm_config(args: list[str], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if env_extra is not None:
        env.update(env_extra)
    return subprocess.run([sys.executable, os.path.join(ROOT, "tools", "llvm_config.py")] + args,
                          capture_output=True, text=True, timeout=120, env=env)


def charmi0(args: list[str], cwd: str | None = None, timeout: int = 900) -> subprocess.CompletedProcess:
    env = dict(os.environ)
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

    def test_a_missing_absolute_static_system_library_uses_the_runtime_one(self) -> None:
        # An upstream LLVM release's `llvm-config --system-libs` names the
        # build host's /usr/lib/x86_64-linux-gnu/libzstd.a; without the -dev
        # package only libzstd.so.N exists.
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        try:
            import llvm_config
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "libcharmifake.so.7"), "w").close()
            words = llvm_config.system_lib_words("/nonexistent-charmi/libcharmifake.a", d)
            self.assertEqual(words, ["-L" + d, "-Wl,-rpath," + d, "-l:libcharmifake.so.7"])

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
        self.assertTrue(text.startswith("// generated by charmi0 bindgen from llvm_c.h; do not edit"))
        self.assertNotRegex(text, r"(?m)^pub (const|extern)")
        self.assertIn("pub(package) extern \"c\" {", text)
        # The heavy calls and the non-owning parse are not bound here.
        for name in ("LLVMParseIRInContext", "LLVMParseIRInContext2", "LLVMRunPasses", "LLVMDisposeModule",
                     "LLVMTargetMachineEmitToMemoryBuffer", "LLVMInitializeARMTarget"):
            self.assertNotRegex(text, r"\bfn " + name + r"\(", name)

    def test_skip_message_without_llvm(self) -> None:
        p = llvm_config(["--check"], {"CHARMI_LLVM_CONFIG": "/nonexistent"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("llvm: skipped (no LLVM 22.1; set CHARMI_LLVM_CONFIG)", p.stdout)
        p = llvm_config(["--check"], {"CHARMI_LLVM_CONFIG": "/nonexistent", "CHARMI_REQUIRE_LLVM": "1"})
        self.assertEqual(p.returncode, 1)

    def test_check_without_llvmlite_has_no_traceback(self) -> None:
        # `-S`: no site-packages, so llvmlite cannot be imported (as when the
        # tool is run outside `uv run`); a message, not a traceback (D-480).
        p = subprocess.run([sys.executable, "-S", os.path.join(ROOT, "tools", "llvm_config.py"), "--check"],
                           capture_output=True, text=True, timeout=60)
        self.assertNotIn("Traceback", p.stderr)
        if p.returncode != 0:
            self.assertIn("--check needs llvmlite", p.stderr)


def need_stage(t: unittest.TestCase) -> None:
    if not STAGE:
        t.skipTest("std.llvm's LLVM tests run with CHARMI_LLVM_STAGE=1 (ci.sh's `llvm` stage)")


def link_words(env_extra: dict[str, str] | None = None) -> list[str]:
    p = llvm_config(["--link", "static"], env_extra)
    if p.returncode != 0:
        raise unittest.SkipTest("no LLVM: " + p.stderr.strip())
    return p.stdout.split()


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
        ours.pop("realloc", None)  # C's, for the diagnostic sink (D-480)
        ours.pop("free", None)
        self.assertGreaterEqual(len(ours), 25)
        inc = llvm_config(["--include"])
        self.assertEqual(inc.returncode, 0, inc.stderr)
        p = charmi0(["bindgen", os.path.join("std", "llvm", "llvm_c.h"), "--clang-arg", "-I" + inc.stdout.strip(),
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


class ToolCase(unittest.TestCase):
    tool: str = ""
    tmp: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        if not STAGE:
            return
        cls.tmp = tempfile.mkdtemp(prefix="charmi-llvm-tool-")
        cls.tool = os.path.join(cls.tmp, "llvm_tool")
        words = link_words()
        p = charmi0(["build", "-o", cls.tool] + words, cwd=TOOL_PKG)
        if p.returncode != 0:
            raise AssertionError("building tests/llvm failed:\n" + p.stdout + p.stderr)

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.tmp != "":
            shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self) -> None:
        need_stage(self)

    def run_tool(self, args: list[str], text: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run([self.tool] + args, capture_output=True, text=text, timeout=600)


def versions() -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    import llvmlite.binding as llvm
    p = llvm_config(["--version"])
    ours = tuple(int(x) for x in p.stdout.strip().split("."))
    v = llvm.llvm_version_info
    return ((ours[0], ours[1], ours[2]), (int(v[0]), int(v[1]), int(v[2])))


def objects_comparable() -> bool:
    ours, theirs = versions()
    if ours == theirs:
        return True
    return (ours, theirs) in SKEW_OK


class Reference:
    """What charmi0 (llvmlite) makes from one program at one level."""

    def __init__(self, ir_text: str, printed: str, optimized: str, obj: bytes, frames: dict[str, int],
                 leftover: list[str], cpu: str, features: str):
        self.ir_text = ir_text
        self.printed = printed
        self.optimized = optimized
        self.obj = obj
        self.frames = frames
        self.leftover = leftover
        self.cpu = cpu
        self.features = features


def front_end(name: str, triple: str) -> object:
    """charmi0's front end of run-corpus program ``name`` for ``triple``."""
    from charmi0 import driver
    from charmi0.diagnostics import Diagnostics
    path = os.path.join(ROOT, "tests", "run", name + ".charmi")
    d = Diagnostics()
    front = driver.compile_front(path, driver.Options(target_triple=triple), d)
    if not front.ok:
        raise AssertionError(f"{name}: charmi0's front end failed: " + d.render("short"))
    return front


def reference(front: object, level: str, debug: bool) -> Reference:
    """What charmi0 (llvmlite) makes of ``front`` at one level: the raw
    llvmlite.ir text codegen generates, before any parsing (the input of
    every comparison), then parse_and_verify with the machine's triple and
    data layout (the `--emit-llvm` text), optimize, and emit_object."""
    import copy
    from charmi0 import codegen, driver
    import llvmlite.binding as llvm
    opts = driver.variant_options(front.opts, driver.Variant(opt_level=level, debug=debug))
    res = copy.copy(front.res)
    driver.choose_main_stack(res, opts)
    cg = opts.codegen_options(res.main_stack)
    ir_text = codegen.generate(front.res.program, cg)
    tm = codegen.create_target_machine(cg)
    ctx = llvm.create_context()
    mod = codegen.parse_and_verify(ir_text, ctx)
    mod.triple = tm.triple
    mod.data_layout = str(tm.target_data)
    printed = str(mod)
    codegen.optimize(mod, tm, cg.opt_level, cg.debug)
    optimized = str(mod)
    mod.close()
    frames: dict[str, int] = {}
    leftover: list[str] = []
    obj = codegen.emit_object(ir_text, cg, frames, leftover)
    cpu = ""
    features = ""
    if cg.target is not None:
        cpu = cg.target.llvm_cpu
        features = cg.target.llvm_features
    return Reference(ir_text, printed, optimized, obj, frames, leftover, cpu, features)


def tool_args(ref: Reference, triple: str, level: str, debug: bool) -> list[str]:
    a = ["--target", triple, "-O" + level, "--cpu", ref.cpu, "--features", ref.features]
    if debug:
        a.append("-g")
    return a


def read(path: str, binary: bool = False) -> object:
    with open(path, "rb" if binary else "r", encoding=None if binary else "utf-8") as fh:
        return fh.read()


def parity_one(item: tuple) -> list[tuple[str, str]]:
    """One program's comparison at each level (a worker process of
    tests/procs.py's pool): (label, "" or what differed) per level."""
    tool, tmp, name, triple, levels, objects = item
    out: list[tuple[str, str]] = []
    front = front_end(name, triple)
    for level, debug in levels:
        label = f"{name} -O{level}{' -g' if debug else ''} {triple}"
        out.append((label, compare_level(tool, tmp, front, name, triple, level, debug, objects)))
    return out


def compare_level(tool: str, tmp: str, front: object, name: str, triple: str, level: str, debug: bool,
                  objects: bool) -> str:
    """"" when tests/llvm's tool makes what charmi0 makes, else what differs."""
    ref = reference(front, level, debug)
    stem = os.path.join(tmp, f"{name}-{level}{'g' if debug else ''}-{triple}")
    with open(stem + ".ll", "w", encoding="utf-8") as fh:
        fh.write(ref.ir_text)
    try:
        p = subprocess.run([tool, "all", stem + ".ll", "-o", stem] + tool_args(ref, triple, level, debug),
                           capture_output=True, text=True, timeout=600)
        if p.returncode != 0:
            return "the tool failed: " + p.stderr[-2000:]
        if read(stem + ".print.ll") != ref.printed:
            return "printed module differs"
        if read(stem + ".opt.ll") != ref.optimized:
            return "optimized module differs"
        head, _, rest = str(read(stem + ".frames")).partition("leftover:\n")
        frames = {}
        for line in head.splitlines():
            n, _, size = line.rpartition(" ")
            frames[n] = int(size)
        if frames != ref.frames:
            return f"frame sizes differ: {sorted(frames.items())[:20]} vs {sorted(ref.frames.items())[:20]}"
        if rest != "" or len(ref.leftover) != 0:
            return f"leftover diagnostics: {rest!r} vs {ref.leftover!r}"
        if objects and read(stem + ".o", True) != ref.obj:
            return "object differs"
        return ""
    finally:
        for ext in (".ll", ".print.ll", ".opt.ll", ".frames", ".o"):
            try:
                os.unlink(stem + ext)
            except OSError:
                pass


class ParityTests(ToolCase):
    def compare_all(self, items: list[tuple]) -> None:
        from tests.procs import each_result
        for item, get in each_result(parity_one, items):
            with self.subTest(program=item[2], triple=item[3]):
                for label, problem in get():
                    self.assertEqual(problem, "", label)

    def test_x86_64(self) -> None:
        objects = objects_comparable()
        self.compare_all([(self.tool, self.tmp, n, "x86_64-unknown-linux-gnu", LEVELS, objects) for n in PROGRAMS])

    def test_aarch64(self) -> None:
        objects = objects_comparable()
        levels = (("0", False), ("2", False))
        self.compare_all([(self.tool, self.tmp, n, "aarch64-unknown-linux-gnu", levels, objects)
                          for n in AARCH64_PROGRAMS])

    def test_objects_are_byte_compared(self) -> None:
        """Reports (as a skip, so it shows in the stage's output) when the
        object byte-compare of test_x86_64 / test_aarch64 is off: the pinned
        LLVM is not llvmlite's exact version and the skew is not in SKEW_OK
        (item 1 of the 8a checklist; D-478)."""
        if not objects_comparable():
            ours, theirs = versions()
            self.skipTest("objects not byte-compared: LLVM %s vs llvmlite's %s (patch skew not in SKEW_OK; point "
                          "CHARMI_LLVM_CONFIG at upstream %s)" % (".".join(str(x) for x in ours),
                                                                  ".".join(str(x) for x in theirs),
                                                                  ".".join(str(x) for x in theirs)))

    def test_aarch64_object_runs_under_qemu(self) -> None:
        if not FULL:
            self.skipTest("the qemu run is in `./ci.sh --charmc-full` (CHARMI_LLVM_FULL=1): its `zig cc` static "
                          "link takes about 30 s, a third of the `llvm` stage's budget (D-479)")
        z = shutil.which("zig")
        q = shutil.which("qemu-aarch64")
        if z is None or (q is None and not os.path.exists("/proc/sys/fs/binfmt_misc/qemu-aarch64")):
            self.skipTest("needs zig and qemu-aarch64")
        from tests.run_tests import parse_expectations
        name = "closures"
        triple = "aarch64-unknown-linux-gnu"
        ref = reference(front_end(name, triple), "2", False)
        ll = os.path.join(self.tmp, "qemu.ll")
        with open(ll, "w", encoding="utf-8") as fh:
            fh.write(ref.ir_text)
        p = self.run_tool(["obj", ll] + tool_args(ref, triple, "2", False), text=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        obj = os.path.join(self.tmp, "qemu.o")
        with open(obj, "wb") as fh:
            fh.write(p.stdout)
        exe = os.path.join(self.tmp, "qemu.exe")
        lk = subprocess.run([z, "cc", "-target", "aarch64-linux-musl", "-static", obj, "-o", exe, "-pthread", "-lm"],
                            capture_output=True, text=True, timeout=600)
        self.assertEqual(lk.returncode, 0, lk.stderr)
        argv = [exe] if q is None else [q, exe]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        with open(os.path.join(ROOT, "tests", "run", name + ".charmi"), encoding="utf-8") as fh:
            exp = parse_expectations(fh.read())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, exp.output)


class LeakTests(ToolCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Only the LSan build below: not the plain tool.
        if STAGE:
            cls.tmp = tempfile.mkdtemp(prefix="charmi-llvm-lsan-")

    def test_tool_under_leak_sanitizer(self) -> None:
        exe = os.path.join(self.tmp, "llvm_tool_lsan")
        p = charmi0(["build", "-o", exe] + link_words() + ["--link-arg=-fsanitize=leak"], cwd=TOOL_PKG)
        if p.returncode != 0:
            self.skipTest("cannot link with -fsanitize=leak: " + (p.stdout + p.stderr)[-400:])
        ll = os.path.join(self.tmp, "lsan.ll")
        ref = reference(front_end("collections_list", "x86_64-unknown-linux-gnu"), "2", False)
        with open(ll, "w", encoding="utf-8") as fh:
            fh.write(ref.ir_text)
        env = dict(os.environ)
        env["LSAN_OPTIONS"] = "suppressions=" + os.path.join(TOOL_PKG, "lsan.supp") + ":exitcode=23"
        for cmd in ("print", "obj"):
            r = subprocess.run([exe, cmd, ll, "-O2", "--target", "x86_64-unknown-linux-gnu"],
                               capture_output=True, timeout=600, env=env)
            self.assertEqual(r.returncode, 0, cmd + ": " + r.stderr.decode("utf-8", "replace")[-2000:])


class FallbackTests(unittest.TestCase):
    def test_llvm21_parses_charmi0_ir(self) -> None:
        if not FALLBACK_TEST:
            self.skipTest("the fallback-21 test runs with CHARMI_LLVM_FALLBACK_TEST=1 (./ci.sh --charmc-full)")
        env = {"CHARMI_LLVM_FALLBACK": "21"}
        tmp = tempfile.mkdtemp(prefix="charmi-llvm21-")
        try:
            exe = os.path.join(tmp, "llvm_tool21")
            p = charmi0(["build", "-o", exe] + link_words(env), cwd=TOOL_PKG)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            for name in ("arrays", "std_str_fmt", "collections_map_set"):
                front = front_end(name, "x86_64-unknown-linux-gnu")
                for level, debug in LEVELS:
                    ref = reference(front, level, debug)
                    ll = os.path.join(tmp, "in.ll")
                    with open(ll, "w", encoding="utf-8") as fh:
                        fh.write(ref.ir_text)
                    a = ["--target", "x86_64-unknown-linux-gnu", "-O" + level] + (["-g"] if debug else [])
                    r = subprocess.run([exe, "obj", ll] + a, capture_output=True, timeout=600)
                    self.assertEqual(r.returncode, 0, f"{name} -O{level}: " +
                                     r.stderr.decode("utf-8", "replace")[-1000:])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
