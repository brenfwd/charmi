"""A seeded differential fuzzer for the build cache (phase 7c, decisions
D-440; tests/unit/test_incremental.py's ``FuzzTests``, tests/perf/incremental_fuzz.py).

A small package of six modules -- a generic, a macro, an ``@embed_file``, a
comptime constant, a linear type and a ``test`` block -- is edited at random
(a body, a signature, a macro's expansion, the embedded file (same size, same
modification time), a comptime constant, a `test`, comments that move lines,
a shadowing module in a second root, a syntax error ...) and built with random
flags (``-O0 -O2 -g --main-stack --cpu``) or checked or tested.  After each
step the compile runs with the cache warm and with ``CHARMI_NO_CACHE=1``:
exit status, standard error, standard output, the ``--emit-llvm`` file and
the executable's output must be equal.  Whatever the cache serves is
therefore what a compile without it gives.

    uv run python tests/incremental_fuzz.py [--seeds A..B] [--steps N]
"""

from __future__ import annotations

import os
import random
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")))
from tests import compiler  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

MAIN = """\
import consts
import gen
import mac
import res

extern "c" { fn printf(fmt: *u8, ...) i32 }

const BLOB = @embed_file("../data/blob.txt")

pub fn main() i32 {
    let m = mac.add_k({ 41 })
    let h = res.Handle.open(consts.K)
    unsafe { printf("%d %d %d %d %d\\n".ptr, consts.K, gen.pick(i32, 7), BLOB[0] as i32, BLOB.len.truncate(i32), m) }
    h.close()
    0
}
"""

TOML = '[package]\nname = "fz"\nversion = "0.1.0"\n'

# The state the edits choose between; `render` turns it into files.
DEFAULTS = {
    "k": 21, "pick_extra": False, "mac_k": 1, "blob": "hello blob\n", "linear_ok": True, "test_ok": True,
    "comment_lines": 0, "shadow": False, "syntax_error": False, "blob_present": True, "toml_extra": "",
    "signature": 0,
}


def render(st: dict) -> dict[str, str]:
    consts = "\n" * st["comment_lines"] + f"pub const K: u32 = {st['k']}\n"
    pick = "pub fn pick(comptime T: type, x: T) T {\n" + ("    let y: T = x\n    y\n" if st["pick_extra"] else "    x\n") + "}\n"
    if st["signature"] == 1:
        pick = "pub fn pick(comptime T: type, x: T, y: T) T { x }\n"
    mac = f"pub fn add_k(comptime e: Ast(.Expr)) Tokens {{\n    return quote {{ $e + {st['mac_k']} }}\n}}\n"
    res = ("pub const Handle = linear struct {\n    id: u32,\n\n    pub fn open(id: u32) Handle { Handle { id: id } }\n\n"
           "    pub fn close(self: Self) void {\n        let Handle { id } = self\n    }\n}\n")
    main = MAIN
    if not st["linear_ok"]:
        main = main.replace("    h.close()\n", "")  # a handle that leaks: L0001 in main
    if st["syntax_error"]:
        consts += "pub const BAD = = 1\n"
    test = (f"import std.testing\nimport consts\n\ntest \"k\" {{\n    testing.expect(consts.K == {st['k'] if st['test_ok'] else st['k'] + 1})\n}}\n")
    files = {
        "pkg/charmi.toml": TOML + st["toml_extra"],
        "pkg/src/main.charmi": main,
        "pkg/src/consts.charmi": consts,
        "pkg/src/gen.charmi": pick,
        "pkg/src/mac.charmi": mac,
        "pkg/src/res.charmi": res,
        "pkg/src/checks.charmi": test,
    }
    if st["blob_present"]:
        files["pkg/data/blob.txt"] = st["blob"]
    if st["shadow"]:
        files["pkg/src2/consts.charmi"] = "pub const K: u32 = 99\n"
    return files


EDITS = ["k", "pick_extra", "mac_k", "blob_same_size", "blob_other_size", "linear", "test", "comment", "shadow",
         "syntax", "blob_present", "signature", "toml"]

FLAG_SETS = [[], [], ["-O2"], ["-g"], ["--main-stack", "1M"], ["--cpu", "x86-64-v2"], ["-O2", "-g"], ["--leak-check"]]


class Fuzz:
    def __init__(self, root: str, seed: int, runner) -> None:
        """``runner(args, env_extra, cache) -> (rc, stdout, stderr)`` runs ``charmi0`` in ``root/pkg``."""
        self.root = root
        self.rng = random.Random(seed)
        self.st = dict(DEFAULTS)
        self.runner = runner
        self.log: list[str] = []

    def path(self, rel: str) -> str:
        return os.path.join(self.root, rel)

    def write_all(self) -> None:
        files = render(self.st)
        for rel in ("pkg/data/blob.txt", "pkg/src2/consts.charmi"):
            if rel not in files and os.path.exists(self.path(rel)):
                os.unlink(self.path(rel))
        for rel, text in files.items():
            p = self.path(rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            old = os.stat(p) if os.path.exists(p) else None
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
            if rel == "pkg/data/blob.txt" and old is not None and self.same_mtime:
                os.utime(p, ns=(old.st_atime_ns, old.st_mtime_ns))
        # The source roots of the toml (the shadowing root is always listed).
        toml = self.path("pkg/charmi.toml")
        with open(toml, "w", encoding="utf-8") as f:
            f.write(TOML + '[source]\nroots = ["src", "src2"]\n' + self.st["toml_extra"])

    same_mtime = False
    last_flags: list[str] = []
    last_cmd = "build"

    def broken(self) -> list[str]:
        """The edits that undo what makes the program fail now."""
        st = self.st
        out: list[str] = []
        for flag, edit, bad in (("syntax_error", "syntax", True), ("linear_ok", "linear", False),
                                ("blob_present", "blob_present", False), ("signature", "signature", 1)):
            if st[flag] == bad:
                out.append(edit)
        return out

    def edit(self) -> str:
        st = self.st
        e = self.rng.choice(EDITS)
        heal = self.broken()
        if len(heal) > 0 and self.rng.random() < 0.6:
            e = self.rng.choice(heal)  # most steps get a program that builds
        elif e in ("syntax", "linear", "blob_present", "signature") and self.rng.random() < 0.5:
            e = "k"
        elif e == "repeat":
            pass
        self.same_mtime = False
        if self.rng.random() < 0.25:
            self.write_all()
            return "again"
        if e == "k":
            st["k"] = self.rng.randrange(1, 90)
        elif e == "pick_extra":
            st["pick_extra"] = not st["pick_extra"]
        elif e == "mac_k":
            st["mac_k"] = self.rng.randrange(1, 9)
        elif e == "blob_same_size":
            old = st["blob"]
            st["blob"] = chr(ord("a") + self.rng.randrange(26)) + old[1:]
            self.same_mtime = True
        elif e == "blob_other_size":
            st["blob"] = "x" * self.rng.randrange(1, 30) + "\n"
        elif e == "linear":
            st["linear_ok"] = not st["linear_ok"]
        elif e == "test":
            st["test_ok"] = not st["test_ok"]
        elif e == "comment":
            st["comment_lines"] = self.rng.randrange(0, 5)
        elif e == "shadow":
            st["shadow"] = not st["shadow"]
        elif e == "syntax":
            st["syntax_error"] = not st["syntax_error"]
        elif e == "blob_present":
            st["blob_present"] = not st["blob_present"]
        elif e == "signature":
            st["signature"] = 1 - st["signature"]
        elif e == "toml":
            st["toml_extra"] = self.rng.choice(["", "[build]\nleak_check = true\n"])
        self.write_all()
        return e

    def step(self) -> None:
        e = self.edit()
        flags = list(self.rng.choice(FLAG_SETS))
        cmd = self.rng.choice(["build", "build", "build", "check", "test"])
        if e == "again":
            flags = list(self.last_flags)
            cmd = self.last_cmd
        self.last_flags = flags
        self.last_cmd = cmd
        out = self.path("out")
        shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out)
        exe = os.path.join(out, "exe")
        if cmd == "build":
            args = ["build", "-o", exe, "--emit-llvm=" + exe + ".ll", "--error-format=short"] + flags
        elif cmd == "check":
            args = ["check", "--error-format=short"] + [f for f in flags if f not in ("-g",)]
        else:
            args = ["test", "--error-format=short"] + flags
        got = []
        for cache in (True, False):
            shutil.rmtree(out, ignore_errors=True)
            os.makedirs(out)
            rc, so, se = self.runner(args, cache)
            prog = None
            if cmd == "build" and rc == 0 and os.path.exists(exe):
                p = subprocess.run([exe], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
                prog = (p.returncode, p.stdout, p.stderr)
            ll = None
            if os.path.exists(exe + ".ll"):
                with open(exe + ".ll", encoding="utf-8") as f:
                    ll = f.read()
            got.append((rc, so, se, prog, ll))
        self.log.append(f"{e}: {' '.join(args)}")
        if got[0] != got[1]:
            raise AssertionError("warm differs from cache-off after:\n  " + "\n  ".join(self.log) + "\n"
                                 + f"warm: {got[0][:3]}\noff:  {got[1][:3]}\n"
                                 + f"programs: {got[0][3]} / {got[1][3]}; ir equal: {got[0][4] == got[1][4]}")


def run_seed(seed: int, steps: int, root: str, runner) -> None:
    f = Fuzz(root, seed, runner)
    f.write_all()
    for _ in range(steps):
        f.step()


def main(argv: list[str]) -> int:
    import tempfile
    lo, hi, steps = 0, 3, 30
    only = ""
    i = 0
    while i < len(argv):
        if argv[i] == "--only":
            # The warm compiles' CHARMI_CACHE_ONLY: `ast,check,obj` runs the front end every time, with the
            # CIR checkers' results from `check` (D-446).
            only = argv[i + 1]
            i += 1
        elif argv[i] == "--seeds":
            a, _, b = argv[i + 1].partition("..")
            lo, hi = int(a), int(b or a)
            i += 1
        elif argv[i] == "--steps":
            steps = int(argv[i + 1])
            i += 1
        i += 1
    failures = 0
    for seed in range(lo, hi + 1):
        root = os.path.realpath(tempfile.mkdtemp(prefix="charmi-fuzz-"))
        try:
            def runner(args, cache, root=root):
                env = dict(os.environ)
                env["PYTHONPATH"] = ROOT
                env["XDG_CACHE_HOME"] = os.path.join(root, "xdg")
                env.pop("CHARMI_NO_CACHE", None)
                env.pop("CHARMI_CACHE_ONLY", None)
                if not cache:
                    env["CHARMI_NO_CACHE"] = "1"
                elif only != "":
                    env["CHARMI_CACHE_ONLY"] = only
                p = subprocess.run(compiler.command() + args, cwd=os.path.join(root, "pkg"), env=env,
                                   capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
                return p.returncode, p.stdout, p.stderr
            run_seed(seed, steps, root, runner)
            print(f"seed {seed}: ok ({steps} steps)")
        except AssertionError as e:
            failures += 1
            print(f"seed {seed}: FAILED\n{e}")
        finally:
            shutil.rmtree(root, ignore_errors=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
