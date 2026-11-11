"""charmc's tools against their goldens (phase 8, the tooling port;
decisions D-1400..): ``charmc audit`` on tests/audit/* (the goldens
tests/unit/test_audit.py checks charmi0 against, D-1400); ``charmc fmt``
through tests/charmc/test_fmt_charmc.py (D-1417); ``charmc bindgen`` on tests/bindgen/*.h and
tests/charmc/goldens/bindgen/*.h, then tests/charmc/test_bindgen_charmc.py
(D-1430..D-1435).  Each tool that
is ported adds its golden suite here, so the tooling runs on charmc alone.

    uv run python tests/charmc/tooling.py [--compiler charmc|CMD] [--suite audit|bindgen]...
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from tests import compiler as _compiler  # noqa: E402


class Outcome:
    """One run of the compiler under test."""

    def __init__(self, status: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.status, self.stdout, self.stderr = status, stdout, stderr
        self.failure = ""


def _decode(b: object) -> str:
    if isinstance(b, bytes):
        return b.decode("utf-8", "replace")
    return b if isinstance(b, str) else ""


def run_under_test(cmd: list[str], argv: list[str], cwd: str, timeout: float) -> Outcome:
    try:
        p = subprocess.run(cmd + argv, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        o = Outcome(-9, _decode(exc.stdout), _decode(exc.stderr))
        o.failure = "timeout"
        return o
    except OSError as exc:
        o = Outcome(-1, "", str(exc))
        o.failure = "cannot start: " + str(exc)
        return o
    return Outcome(p.returncode, _decode(p.stdout), _decode(p.stderr))


def resolve_compiler(text: str) -> list[str]:
    if text in ("", "charmc"):
        return [_compiler.charmc_binary()]
    words = shlex.split(text)
    if len(words) > 0 and os.sep in words[0] and os.path.exists(words[0]):
        words[0] = os.path.abspath(words[0])
    return words

SUITES = ["audit", "fmt", "bindgen"]
SCALE = max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1"))  # hang guards, scaled (D-1478)
TIMEOUT = 600.0 * SCALE


def read_text(path: str, default: str = "") -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return default


def audit_suite(cmd: list[str]) -> list[str]:
    """tests/audit/*: ``cmd`` holds the arguments, ``exit`` the status
    (default 0), audit.json / audit.txt the output with the case's
    directory removed (test_audit.GoldenTests' rules)."""
    fails: list[str] = []
    root = os.path.join(ROOT, "tests", "audit")
    for name in sorted(os.listdir(root)):
        d = os.path.join(root, name)
        if not os.path.isfile(os.path.join(d, "cmd")):
            continue
        args = read_text(os.path.join(d, "cmd")).split()
        want_exit = int(read_text(os.path.join(d, "exit"), "0").strip())
        for extra, golden in (["--format=json"], "audit.json"), ([], "audit.txt"):
            got = run_under_test(cmd, ["audit"] + args + extra, d, TIMEOUT)
            text = got.stdout.replace(os.path.realpath(d) + os.sep, "")
            what = f"audit {name} {golden}"
            if got.status != want_exit:
                fails.append(f"{what}: exit {got.status}, want {want_exit}\n{got.stderr}")
            elif "I001" in got.stderr:
                fails.append(f"{what}: {got.stderr}")
            elif text != read_text(os.path.join(d, golden)):
                fails.append(f"{what}: output differs from the golden")
    return fails


def fmt_suite(cmd: list[str]) -> list[str]:
    """``charmc fmt``: tests/charmc/test_fmt_charmc.py (goldens, the recorded
    unit-test cases, the command line, the performance budget) against
    ``cmd``'s binary (D-1417)."""
    import subprocess
    env = dict(os.environ)
    env["CHARMC"] = cmd[0]
    p = subprocess.run([sys.executable, "-m", "unittest", "tests.charmc.test_fmt_charmc"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=1800 * SCALE)
    if p.returncode != 0:
        return ["fmt: tests.charmc.test_fmt_charmc failed\n" + p.stderr[-4000:]]
    return []


def bindgen_suite(cmd: list[str]) -> list[str]:
    """Every tests/bindgen/NAME.h binds to NAME.x86_64.charmi and
    NAME.aarch64.charmi (charmi0's goldens), tests/charmc/goldens/bindgen
    likewise for the targets it has goldens for; then the unit tests of
    tests/charmc/test_bindgen_charmc.py with this compiler."""
    fails: list[str] = []
    dirs = [os.path.join(ROOT, "tests", "bindgen"), os.path.join(HERE, "goldens", "bindgen")]
    for d in dirs:
        for n in sorted(os.listdir(d)):
            if not n.endswith(".h"):
                continue
            name = n[:-2]
            for arch in ("x86_64", "aarch64"):
                golden = os.path.join(d, f"{name}.{arch}.charmi")
                if not os.path.isfile(golden):
                    continue
                got = run_under_test(cmd, ["bindgen", os.path.join(d, n), "--target", f"{arch}-linux-gnu"],
                                             ROOT, TIMEOUT)
                what = f"bindgen {name} {arch}"
                if got.status != 0:
                    fails.append(f"{what}: exit {got.status}\n{got.stderr}")
                elif got.stdout != read_text(golden):
                    fails.append(f"{what}: output differs from {os.path.relpath(golden, ROOT)}")
    env = dict(os.environ)
    env["CHARMC"] = cmd[0]
    p = subprocess.run([sys.executable, "-m", "unittest", "tests.charmc.test_bindgen_charmc"], cwd=ROOT,
                       env=env, capture_output=True, text=True, timeout=1800 * SCALE)
    if p.returncode != 0:
        fails.append("tests/charmc/test_bindgen_charmc.py:\n" + p.stderr[-4000:])
    return fails


def main(argv: list[str]) -> int:
    compiler = "charmc"
    suites: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--compiler" and i + 1 < len(argv):
            compiler = argv[i + 1]
            i += 2
        elif a == "--suite" and i + 1 < len(argv) and argv[i + 1] in SUITES:
            suites.append(argv[i + 1])
            i += 2
        else:
            print(f"usage: tooling.py [--compiler charmc|CMD] [--suite {'|'.join(SUITES)}]...", file=sys.stderr)
            return 2
    cmd = resolve_compiler(compiler)
    if not os.path.exists(cmd[0]):
        print(f"tooling: FAIL: no compiler at {cmd[0]}")
        return 1
    status = 0
    for s in suites or SUITES:
        fails = {"audit": audit_suite, "fmt": fmt_suite, "bindgen": bindgen_suite}[s](cmd)
        for f in fails:
            print(f"tooling: FAIL: {f}")
        print(f"tooling: {s}: {'ok' if not fails else f'{len(fails)} failed'}")
        if fails:
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
