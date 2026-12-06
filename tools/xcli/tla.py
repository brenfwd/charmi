"""./x tla: model-check a TLA+ spec (skill charmi-tla) with TLC or Apalache, inside charmi.slice.

    ./x tla check specs/tla/sync/MCChannel.tla --cfg specs/tla/sync/MCChannel_select.cfg
    ./x tla check SPEC.tla                       # every SPEC_*.cfg (or SPEC.cfg) next to it, one verdict each
    ./x tla check SPEC.tla --apalache --length 10
    ./x tla sany SPEC.tla | pcal SPEC.tla | install

The registry entry has `needs_slice`, so the checker runs under charmi.slice's 8G cap; the JVM heap is capped
at 4G (`--heap`) and TLC runs 4 workers by default.  Output: one verdict line per model (states, depth, time);
on a violation, the invariant and the counterexample trace, state by state, only the variables that changed.
Full checker output goes to build/tla/<model>.log.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time

from xcli.common import ROOT

TLA_HOME = os.path.expanduser("~/.local/opt/charmi-tla")  # tools/tla/install.sh puts it there
INSTALL = os.path.join(ROOT, "tools", "tla", "install.sh")
LOG_DIR = os.path.join(ROOT, "build", "tla")
DEFAULT_WORKERS = 4
DEFAULT_HEAP = "4g"
DEFAULT_TIMEOUT = 1800
EXIT_TIMEOUT = 124
# A trace state is printed whole once, then only the variables that changed.
MAX_TRACE_STATES = 60


def tool_paths() -> tuple[str, str, str]:
    """java, tla2tools.jar and apalache-mc, or exit with the install hint."""
    java = os.path.join(TLA_HOME, "java")
    jar = os.path.join(TLA_HOME, "tla2tools.jar")
    apalache = os.path.join(TLA_HOME, "apalache", "bin", "apalache-mc")
    if not (os.path.exists(java) and os.path.exists(jar)):
        sys.exit(f"tla: no toolchain in {TLA_HOME}; run `./x tla install` (tools/tla/install.sh)")
    return java, jar, apalache


DEEP_SUFFIX = "_deep.cfg"


def configs_for(spec: str, cfg: str | None, deep: bool = False) -> list[str]:
    """The model configs to check: `--cfg`, else SPEC_*.cfg, else SPEC.cfg next to the spec.

    A `*_deep.cfg` (large constants, liveness; idle or overnight runs) is checked only with `deep`,
    and then alone."""
    if cfg:
        return [cfg]
    base = spec[:-4] if spec.endswith(".tla") else spec
    folder = os.path.dirname(base) or "."
    stem = os.path.basename(base)
    found = sorted(os.path.join(folder, f) for f in os.listdir(folder) if f.startswith(stem + "_") and f.endswith(".cfg"))
    found = [f for f in found if f.endswith(DEEP_SUFFIX) == deep]
    if found:
        return found
    if os.path.exists(base + ".cfg"):
        return [base + ".cfg"]
    sys.exit(f"tla: no config for {spec}: pass --cfg, or write {stem}.cfg / {stem}_<model>.cfg")


def model_name(cfg: str) -> str:
    return os.path.splitext(os.path.basename(cfg))[0]


def tlc_command(java: str, jar: str, spec: str, cfg: str, workers: int, heap: str, metadir: str) -> list[str]:
    return [java, f"-Xmx{heap}", "-XX:+UseParallelGC", "-cp", jar, "tlc2.TLC", "-workers", str(workers),
            "-config", os.path.abspath(cfg), "-metadir", metadir, "-cleanup", "-noGenerateSpecTE",
            os.path.basename(spec)]


def apalache_command(apalache: str, spec: str, cfg: str, length: int, outdir: str) -> list[str]:
    return [apalache, f"--out-dir={outdir}", "check", f"--config={os.path.abspath(cfg)}", f"--length={length}",
            os.path.basename(spec)]


# ---- reading TLC's output -------------------------------------------------------------------------------------

STATE_HEAD = re.compile(r"^State (\d+): (.*)$")
VIOLATION = re.compile(r"^Error: (Invariant \S+ is violated|Deadlock reached|Action property \S+ is violated|"
                       r"Temporal properties were violated|The behavior up to this point is:|.*)")


def parse_states(lines: list[str]) -> list[tuple[str, dict[str, str]]]:
    """The trace TLC prints after an error: [(header, {var: value})], values joined across lines."""
    states: list[tuple[str, dict[str, str]]] = []
    current: dict[str, str] | None = None
    var = None
    for line in lines:
        m = STATE_HEAD.match(line)
        if m:
            current = {}
            states.append((f"{m.group(1)}: {m.group(2)}", current))
            var = None
            continue
        if current is None:
            continue
        if not line.strip():
            current = None
            continue
        vm = re.match(r"^/\\ (\w+) = (.*)$", line)
        if vm:
            var = vm.group(1)
            current[var] = vm.group(2).strip()
        elif var is not None:
            current[var] += " " + line.strip()
    return states


def format_trace(states: list[tuple[str, dict[str, str]]]) -> list[str]:
    """Each state's header and the variables that changed from the previous state (all of them for the first)."""
    out: list[str] = []
    prev: dict[str, str] = {}
    for i, (head, vals) in enumerate(states):
        if i == MAX_TRACE_STATES:
            out.append(f"... {len(states) - i} more states (see the log)")
            break
        out.append("State " + head)
        for k, v in vals.items():
            if prev.get(k) != v:
                out.append(f"  {k} = {v}")
        prev = vals
    return out


def tlc_verdict(text: str) -> tuple[bool, list[str]]:
    """(ok, lines to print) from TLC's whole output."""
    lines = text.splitlines()
    stats = [ln for ln in lines if re.match(r"^\d+ states generated|^The depth of the complete state graph", ln)]
    if "Model checking completed. No error has been found." in text:
        return True, ["OK: no error found. " + " ".join(stats)]
    errors = [ln for ln in lines if ln.startswith("Error:") and "The behavior up to this point is" not in ln]
    head = errors[0] if errors else "no verdict from TLC (see the log)"
    kind = "SPEC ERROR" if "Parsing or semantic analysis failed" in text or "TLC threw" in text else "VIOLATION"
    out = [kind + ": " + head.removeprefix("Error: ")]
    out += [ln for ln in errors[1:4]]
    states = parse_states(lines)
    if states:
        out.append(f"Trace ({len(states)} states):")
        out += format_trace(states)
    else:  # a parse or semantic error: TLC's own lines around it
        out += [ln for ln in lines if ln.strip() and not ln.startswith(("TLC2", "Running", "Starting", "Parsing", "Semantic"))][:30]
    out += stats
    return False, out


def apalache_verdict(text: str, outdir: str) -> tuple[bool, list[str]]:
    if "Checker reports no error up to computation length" in text or re.search(r"The outcome is: NoError", text):
        line = next((ln for ln in text.splitlines() if "no error up to" in ln), "no error")
        return True, ["OK: " + line.strip()]
    lines = [ln for ln in text.splitlines() if re.search(r"error|violat|counterexample", ln, re.I)][:20]
    traces = []
    for dirpath, _, files in os.walk(outdir):
        traces += [os.path.join(dirpath, f) for f in files if f.startswith("violation") and f.endswith(".tla")]
    if traces:
        lines.append("counterexample: " + os.path.relpath(sorted(traces)[0], ROOT))
    # Apalache exits 12 on a counterexample; anything else is an error in the spec or its annotations
    kind = "VIOLATION" if "EXITCODE: ERROR (12)" in text else "SPEC ERROR"
    return False, [kind + ":"] + lines


# ---- commands -------------------------------------------------------------------------------------------------

def run_logged(cmd: list[str], cwd: str, log: str, timeout: int, env: dict | None = None) -> tuple[int, str]:
    os.makedirs(os.path.dirname(log), exist_ok=True)
    with open(log, "w", encoding="utf-8") as f:
        f.write("$ " + " ".join(cmd) + "\n")
        f.flush()
        try:
            proc = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                  timeout=timeout, check=False, env=env)
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            f.write(out)
            return EXIT_TIMEOUT, out
        f.write(proc.stdout)
    return proc.returncode, proc.stdout


def check(args: argparse.Namespace) -> int:
    java, jar, apalache = tool_paths()
    spec = os.path.abspath(args.spec)
    if not os.path.exists(spec):
        sys.exit(f"tla: no such spec: {args.spec}")
    failed = 0
    for cfg in configs_for(spec, args.cfg, args.deep):
        name = model_name(cfg)
        log = os.path.join(LOG_DIR, name + ".log")
        scratch = os.path.join(LOG_DIR, name + ".states")
        if args.apalache:
            cmd = apalache_command(apalache, spec, cfg, args.length, scratch)
        else:
            cmd = tlc_command(java, jar, spec, cfg, args.workers, args.heap, scratch)
        # apalache-mc takes its heap and JDK from the environment
        jdk = os.path.dirname(os.path.dirname(os.path.realpath(java)))
        env = {**os.environ, "JVM_ARGS": f"-Xmx{args.heap}", "JAVA_HOME": jdk,
               "PATH": os.path.join(jdk, "bin") + os.pathsep + os.environ.get("PATH", "")}
        start = time.monotonic()
        code, text = run_logged(cmd, os.path.dirname(spec), log, args.timeout, env)
        took = time.monotonic() - start
        rel_log = os.path.relpath(log, ROOT)
        if code == EXIT_TIMEOUT:
            print(f"== {name}: TIMEOUT after {args.timeout} s (shrink the model's constants); log {rel_log}")
            failed += 1
            continue
        ok, lines = apalache_verdict(text, scratch) if args.apalache else tlc_verdict(text)
        print(f"== {name} ({'apalache' if args.apalache else 'tlc'}, {took:.0f} s): " + lines[0])
        for ln in lines[1:]:
            print(ln)
        if not ok:
            print(f"log: {rel_log}")
            failed += 1
    return 1 if failed else 0


def sany(args: argparse.Namespace) -> int:
    java, jar, _ = tool_paths()
    spec = os.path.abspath(args.spec)
    proc = subprocess.run([java, "-cp", jar, "tla2sany.SANY", os.path.basename(spec)], cwd=os.path.dirname(spec),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False)
    errs = [ln for ln in proc.stdout.splitlines() if re.search(r"error|line \d+|Fatal|Unknown operator", ln, re.I)]
    print("OK: parsed" if proc.returncode == 0 and not errs else "\n".join(errs or proc.stdout.splitlines()[-20:]))
    return 0 if proc.returncode == 0 and not errs else 1


def pcal(args: argparse.Namespace) -> int:
    java, jar, _ = tool_paths()
    spec = os.path.abspath(args.spec)
    proc = subprocess.run([java, "-cp", jar, "pcal.trans", "-nocfg", os.path.basename(spec)], cwd=os.path.dirname(spec),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False)
    print("\n".join(proc.stdout.splitlines()[-10:]))
    return proc.returncode


def install(args: argparse.Namespace) -> int:
    return subprocess.run(["bash", INSTALL, *args.rest], check=False).returncode


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="./x tla", description="Model-check TLA+ specs (skill charmi-tla).")
    sub = p.add_subparsers(dest="action", required=True)
    c = sub.add_parser("check", help="TLC (default) or Apalache on SPEC with each of its configs")
    c.add_argument("spec")
    c.add_argument("--cfg", help="one model config (default: SPEC_*.cfg, else SPEC.cfg)")
    c.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    c.add_argument("--heap", default=DEFAULT_HEAP, help="JVM heap cap (default 4g)")
    c.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="seconds per model (default 1800)")
    c.add_argument("--deep", action="store_true", help="only the *_deep.cfg models (larger, with liveness)")
    c.add_argument("--apalache", action="store_true", help="symbolic, bounded: Apalache instead of TLC")
    c.add_argument("--length", type=int, default=10, help="Apalache: steps to explore (default 10)")
    c.set_defaults(fn=check)
    for name, fn, what in (("sany", sany, "parse and check the module only"), ("pcal", pcal, "translate PlusCal in place")):
        s = sub.add_parser(name, help=what)
        s.add_argument("spec")
        s.set_defaults(fn=fn)
    i = sub.add_parser("install", help="tools/tla/install.sh (pinned TLC, Apalache, JDK)")
    i.add_argument("rest", nargs=argparse.REMAINDER)
    i.set_defaults(fn=install)
    return p


def main(cmd: str, argv: list[str]) -> int:
    args = parser().parse_args(argv)
    return args.fn(args)
