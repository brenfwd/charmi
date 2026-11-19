"""Build and run every example; check outputs and expected rejections.

Usage (from the repo root):  uv run python examples/check.py

* examples/*.charmi must compile and print exactly the `// expect-output:`
  block at the end of the file -- built at -O0 (the default), -O2 and -Os,
  and with DWARF debug information (-g), every build printing the same.
* examples/rejected/*.charmi must fail to compile with exactly the
  `// expect-error: CODE at line N` errors listed in their header.
* examples/packages/*/ are packages (a directory with charmi.toml + src/,
  spec 7.6): each is run without FILE from its own directory (so it builds
  its entry module, src/main.charmi), at the same optimization levels, and
  must print the `// expect-output:` block of src/main.charmi; a package with
  an `audit.expected.txt` must also print exactly that for `charmc audit
  --deny-unsafe --require-safety` run in its directory (phase 7b), and a
  package with a `test.expected.txt` must print exactly that for `charmc
  test` run in its directory (phase 7c).
* examples/protobuf (its README.md) is two packages: `demo` is checked like
  examples/packages/*, and `charmc test` must pass in `runtime` and
  `demo` (PROTOBUF_TESTED); tests/unit/test_protobuf_example.py checks the
  comptime macro schema compilation and interop with Google's protobuf.
* examples/orm (its README.md) is two packages: `demo` is checked like
  examples/packages/*; SQLite is the package's vendored amalgamation,
  compiled by `[build] c_sources` and linked statically (no libsqlite3);
  tests/unit/test_orm_example.py checks the query macro's compile errors.
* NETWORK_DEMOS (examples/dns, ...: std.wire / std.pipe protocol servers) are packages like those of
  examples/packages/*, and `charmc test` must pass in each.
* APPLICATIONS (examples/minecraft and its bots, spec 11 Phase 6.1) are
  packages too large for every variant: each is built at -O0 only (no
  cross builds), run from its directory with its arguments (`--port 0`;
  `--bots 0`) and stdin /dev/null (so it stops at once), must exit 0 with
  nothing on stderr and print its first and last expected lines; and
  `charmc test` in its directory must pass (decisions D-409, D-421).
* An example with `test` blocks (phase 5a, decisions D-216) is also run
  with `charmc test` at each of those builds: it must exit 0 and print
  exactly its `// expect-test-output:` block.
* Every example and package is also cross-built (phase 6h, decisions
  D-386) for `aarch64-unknown-linux-gnu` and `aarch64-apple-darwin`:
  `--emit-llvm` (its `target triple`) and an executable linked by `zig cc
  -target ...` (its ELF / Mach-O header), against stub libraries for the C
  libraries the host has and the targets lack (libcrypto, libz); nothing
  cross-built is run here (those compiles run with ``$CC`` set for the
  link).  Without `zig` on PATH the
  cross builds are skipped, and the report says so.

A block ends at the first line that is not a `//` comment or is another
`// expect-...:` directive.

The examples are checked ``CHARMI_EXAMPLES_JOBS`` at a time (default: the
CPU count; ``-j N`` overrides it), each example's builds in order, each
example with a token of ./ci.sh's job server when there is one
(tests/jobserver.py); the report is printed in the same fixed order
whatever the parallelism.

Each example's builds share one front end: ``charmc build|test --variants
"-O0;-O2;..." -o DIR`` checks the program once and generates it once per
flag set, writing what each set's own compile prints and exits with
(decisions D-098's variants are compared exactly as before); a built
program runs in the directory ``charmc run`` would run it in.  Every compile
is one charmc process.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
COMPILER = []  # set by main: HEAD's charmc (tests/compiler.py)
sys.path.insert(0, os.path.join(ROOT, "tests"))
import jobserver  # noqa: E402
import run_tests  # noqa: E402
TIMEOUT = 300 * max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1"))  # D-1478

# Extra `build` flags; each build of an example must print the expected output.
VARIANTS = [[], ["-O2"], ["-Os"], ["-g"], ["-O2", "-g"]]


def expected_output(text, directive="// expect-output:"):
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == directive:
            out = []
            for rest in lines[i + 1:]:
                if not rest.startswith("//") or re.match(r"^// expect-[a-z-]+:", rest):
                    break
                out.append(rest[3:] if rest.startswith("// ") else rest[2:])
            return "\n".join(out) + "\n"
    return None


def host_os():
    """"linux" or "macos": which `// expect-output-<os>:` block applies here."""
    return "macos" if sys.platform == "darwin" else "linux"


def expected_output_here(text):
    """The `// expect-output-<os>:` block for this host's OS when the example
    has one (its output differs per target, like 42_targets), else
    `// expect-output:` (decisions D-518)."""
    own = expected_output(text, "// expect-output-" + host_os() + ":")
    if own is not None:
        return own
    return expected_output(text)


CHECK_TARGET = re.compile(r"^// check-target: (\S+)\s*$", re.MULTILINE)


TEST_BLOCK = re.compile(r'^test\s+"', re.MULTILINE)


class Outcome:
    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def compile(args, cwd, timeout, tmp, env=None):
    """``charmc ARGS`` in ``cwd``: (exit status, stdout, stderr); ``env`` (a
    dict) is added to its environment.  A compile still running after ``timeout`` seconds
    raises ``subprocess.TimeoutExpired`` (as ``subprocess.run`` does)."""
    penv = package_env()
    penv.update(env or {})
    proc = subprocess.run(COMPILER + args, cwd=cwd, env=penv, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=timeout)
    return Outcome(proc.returncode, proc.stdout, proc.stderr)


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def variant_results(cmd, target, cwd, tmp):
    """``charmc CMD TARGET --variants VARIANTS -o DIR`` (one front end):
    per variant, what ``charmc CMD TARGET FLAGS`` would print and exit
    with, and for ``build`` the executable (None if it was not built)."""
    out_dir = os.path.join(tmp, "variants")
    sets = ";".join(" ".join(f) for f in VARIANTS)
    whole = compile([cmd] + target + ["--variants", sets, "-o", out_dir], cwd, TIMEOUT * len(VARIANTS), tmp)
    results = []
    for k in range(len(VARIANTS)):
        base = os.path.join(out_dir, str(k))
        status = read(base + ".status")
        if status is None:
            # Stopped before this set (a usage error, an unreadable
            # charmi.toml): what the compiler printed.
            results.append((whole, None))
            continue
        exe = None
        if os.path.isdir(base):
            for name in os.listdir(base):
                if not name.endswith(".dSYM"):  # macOS: a -g build's debug information beside it
                    exe = os.path.join(base, name)
        results.append((Outcome(int(status), read(base + ".stdout") or "", read(base + ".stderr") or ""), exe))
    return results


def run_like_charmc_run(comp, exe, cwd, env=None):
    """What ``charmc run`` prints and exits with, given its build
    ``comp``: the compiler's diagnostics, then (if it built) the program
    run in ``cwd`` with ``run``'s exit status (128 + N for a signal),
    stdin /dev/null and the environment ``env`` (None: this process's)
    the ``charmc run`` process would have passed on."""
    if comp.returncode != 0 or exe is None:
        return Outcome(comp.returncode if comp.returncode != 0 else 2, comp.stdout, comp.stderr)
    proc = subprocess.run([exe], cwd=cwd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          timeout=TIMEOUT)
    status = proc.returncode
    if status < 0:
        status = 128 - status
    return Outcome(status, comp.stdout + proc.stdout, comp.stderr + proc.stderr)


def check_tests(path, text):
    """`charmc test` of an example with `test` blocks: exit 0 and the
    `// expect-test-output:` block, at every variant."""
    want = expected_output(text, "// expect-test-output:")
    if want is None:
        return "has `test` blocks but no `// expect-test-output:` block"
    with tempfile.TemporaryDirectory(prefix="charmi-example-") as tmp:
        results = variant_results("test", [path], ROOT, tmp)
    for flags, (proc, _exe) in zip(VARIANTS, results):
        label = " ".join(flags) if flags else "-O0"
        if proc.returncode != 0:
            return f"[test {label}] exit status {proc.returncode}\n{proc.stdout}{proc.stderr}"
        if proc.stdout != want:
            return f"[test {label}] output differs\n--- expected\n{want}--- actual\n{proc.stdout}"
    return None


def expected_errors(text):
    """The `// expect-error:` lines as (file, code, location) the way tests/run_tests.py reads them: file
    "" for the example itself, `<std>/F` with a std function anchor (D-1482); and the header's problems."""
    exp = run_tests.parse_expectations(text)
    return {("", code, line) for code, line in exp.errors} | set(exp.other_errors), exp.problems


# The cross targets (phase 6h) linked by `zig cc` against stub libraries: the LLVM triple each
# `--emit-llvm` names and zig's target.  Only macOS: a Linux cross build is static (LLVM-libc and
# the vendored entries of its architecture, below), never a glibc link.
CROSS = [
    ("aarch64-apple-darwin", "arm64-apple-macosx11.0.0", "aarch64-macos"),
]
# Stub C libraries (directory per target), made once by `make_stubs`.
STUBS = {}


def extern_names(path):
    names = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^\s+fn (\w+)\(", line)
            if m:
                names.append(m.group(1))
    return names


def make_stubs(tmp):
    """Per cross target, a directory holding a do-nothing libcrypto, an
    empty libssl (std.awslc's `@link("ssl")`; its functions are in libcrypto's stub),
    libsqlite3 and libblake2 (every function std/awslc.charmi, std/sqlite3.charmi and
    std/blake2_raw.charmi declare): the macOS cross builds link on Linux, where the macOS entries cannot be built."""
    zig = shutil.which("zig")
    libs = {"crypto": extern_names(os.path.join(ROOT, "std", "awslc.charmi")),
            "sqlite3": extern_names(os.path.join(ROOT, "std", "sqlite3.charmi")),
            "blake2": extern_names(os.path.join(ROOT, "std", "blake2_raw.charmi")),
            "ssl": []}
    for triple, _llvm, zt in CROSS:
        d = os.path.join(tmp, triple)
        os.makedirs(d, exist_ok=True)
        zt_name = zt.split()[0]
        for lib, names in libs.items():
            src = os.path.join(d, lib + ".c")
            with open(src, "w", encoding="utf-8") as f:
                for n in names:
                    f.write(f"void {n}(void) {{}}\n")
            subprocess.run([zig, "cc", "-target", zt_name, "-shared", "-o", os.path.join(d, f"lib{lib}.dylib"),
                            src], check=True, capture_output=True, timeout=TIMEOUT)
        STUBS[triple] = d


def check_cross(target_args, cwd):
    """`charmc build TARGET --target T --emit-llvm=..` for each cross
    target, linked by `zig cc`: the IR's triple and the executable's
    header; None, or what went wrong."""
    zig = shutil.which("zig")
    if zig is None or len(STUBS) == 0:
        return None
    with tempfile.TemporaryDirectory(prefix="charmi-example-cross-") as tmp:
        for triple, llvm_triple, zt in CROSS:
            ll = os.path.join(tmp, triple + ".ll")
            exe = os.path.join(tmp, triple + ".exe")
            proc = compile(["build"] + target_args + ["--target", triple, "--emit-llvm=" + ll, "-o", exe,
                                                      "--link-arg", "-L" + STUBS[triple]],
                           cwd, TIMEOUT, tmp, {"CC": zig + " cc -target " + zt})
            if proc.returncode != 0:
                return f"[--target {triple}] exit status {proc.returncode}\n{proc.stdout}{proc.stderr}"
            ir = read(ll) or ""
            if f'target triple = "{llvm_triple}"' not in ir:
                return f"[--target {triple}] the IR does not name `{llvm_triple}`"
            with open(exe, "rb") as f:
                head = f.read(20)
            if not (head[:4] == b"\xcf\xfa\xed\xfe" and int.from_bytes(head[4:8], "little") == 0x0100000C):
                return f"[--target {triple}] the executable is not an aarch64 Mach-O"
    return None


# The examples also built `--static` (LLVM-libc, phase 7d) when the cache
# tools/llvm_libc_build.py fills exists.
STATIC_EXAMPLES = ("01_hello.charmi", "44_fibers.charmi")


def static_libc_note(name=""):
    """None when LLVM-libc is in the cache; else why the static builds are skipped."""
    import platform
    if sys.platform != "linux":
        return "static builds are Linux-only (decisions D-447)"
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    root = os.environ.get("CHARMI_LLVM_LIBC_CACHE", "").strip() or os.path.join(
        os.environ.get("XDG_CACHE_HOME", "") or os.path.expanduser("~/.cache"), "charmc", "llvm-libc")

    def entry():
        try:
            names = sorted(os.listdir(root))
        except OSError:
            return ""
        for n in names:
            if not n.startswith(("openssl-", "awslc-", "sqlite-")) and ("-" + arch + "-") in n and os.path.isfile(os.path.join(root, n, "COMPLETE")):
                return os.path.join(root, n)
        return ""

    if os.environ.get("CHARMI_LLVM_LIBC", "").strip() == "" and entry() == "":
        return "no LLVM-libc in `" + root + "` (`uv run python tools/llvm_libc_build.py`)"


def static_problem(exe):
    """Why the `--static` executable `exe` is not a static-PIE, or None (also when readelf is missing)."""
    if shutil.which("readelf") is None:
        return None
    hdr = subprocess.run(["readelf", "-l", exe], capture_output=True, text=True).stdout
    if "INTERP" in hdr:
        return "[--static] the executable has a program interpreter"
    head = subprocess.run(["readelf", "-h", exe], capture_output=True, text=True).stdout
    if "DYN (Position-Independent" not in head:
        return "[--static] the executable is not a static-PIE (phase 7f, D-503)"
    return None


def check_static(path):
    """`--static` build of ``path`` (one of STATIC_EXAMPLES): a real static
    executable that prints what the dynamic one does; None, or what went wrong."""
    if os.path.basename(path) not in STATIC_EXAMPLES:
        return None
    why = static_libc_note(os.path.basename(path))
    if why is not None:
        print(f"note: {os.path.basename(path)} not built --static: {why}", flush=True)
        return None
    text = open(path).read()
    want = expected_output_here(text)
    with tempfile.TemporaryDirectory(prefix="charmi-example-static-") as tmp:
        exe = os.path.join(tmp, "prog")
        comp = compile(["build", path, "--static", "-o", exe], ROOT, TIMEOUT, tmp)
        if comp.returncode != 0:
            return f"[--static] exit status {comp.returncode}\n{comp.stdout}{comp.stderr}"
        problem = static_problem(exe)
        if problem is not None:
            return problem
        proc = run_like_charmc_run(comp, exe, ROOT)
        if proc.returncode != 0:
            return f"[--static] exit status {proc.returncode}\n{proc.stderr}"
        if want is not None and proc.stdout != want:
            return f"[--static] output differs\n--- expected\n{want}--- actual\n{proc.stdout}"
    return None


def check_run(path):
    text = open(path).read()
    want = expected_output_here(text)
    if TEST_BLOCK.search(text) is not None:
        err = check_tests(path, text)
        if err is not None:
            return err
    err = check_cross([path], ROOT)
    if err is not None:
        return err
    err = check_static(path)
    if err is not None:
        return err
    with tempfile.TemporaryDirectory(prefix="charmi-example-") as tmp:
        for flags, (comp, exe) in zip(VARIANTS, variant_results("build", [path], ROOT, tmp)):
            proc = run_like_charmc_run(comp, exe, ROOT)
            label = " ".join(flags) if flags else "-O0"
            if proc.returncode != 0:
                return f"[{label}] exit status {proc.returncode}\n{proc.stderr}"
            if want is not None and proc.stdout != want:
                return f"[{label}] output differs\n--- expected\n{want}--- actual\n{proc.stdout}"
    return None


def package_env():
    """The environment of a package run: the repo on PYTHONPATH (tools the package calls)."""
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = ROOT if old == "" else ROOT + os.pathsep + old
    return env


def check_package(pkg_dir):
    want = expected_output(open(os.path.join(pkg_dir, "src", "main.charmi")).read())
    err = check_cross([], pkg_dir)
    if err is not None:
        return err
    with tempfile.TemporaryDirectory(prefix="charmi-example-") as tmp:
        for flags, (comp, exe) in zip(VARIANTS, variant_results("build", [], pkg_dir, tmp)):
            proc = run_like_charmc_run(comp, exe, pkg_dir, package_env())
            label = " ".join(flags) if flags else "-O0"
            if proc.returncode != 0:
                return f"[{label}] exit status {proc.returncode}\n{proc.stderr}"
            if proc.stderr != "":
                return f"[{label}] unexpected diagnostics\n{proc.stderr}"
            if want is not None and proc.stdout != want:
                return f"[{label}] output differs\n--- expected\n{want}--- actual\n{proc.stdout}"
    err = check_package_tests(pkg_dir)
    if err is not None:
        return err
    return check_audit(pkg_dir)


def check_package_tests(pkg_dir):
    """`charmc test` in a package with a `test.expected.txt` must exit 0 and
    print exactly that (phase 7c's examples/packages/incremental)."""
    path = os.path.join(pkg_dir, "test.expected.txt")
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        want = f.read()
    proc = subprocess.run(COMPILER + ["test"], cwd=pkg_dir, env=package_env(), capture_output=True, text=True,
                          timeout=TIMEOUT)
    if proc.returncode != 0 or proc.stderr != "":
        return f"[test] exit status {proc.returncode}\n{proc.stdout}{proc.stderr}"
    if proc.stdout != want:
        return f"[test] output differs\n--- expected\n{want}--- actual\n{proc.stdout}"
    return None


def check_audit(pkg_dir):
    """`audit --deny-unsafe --require-safety` in the package must
    exit 0 and print the package's `audit.expected.txt` (phase 7b)."""
    path = os.path.join(pkg_dir, "audit.expected.txt")
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        want = f.read()
    proc = subprocess.run(COMPILER + ["audit", "--deny-unsafe", "--require-safety"], cwd=pkg_dir, env=package_env(),
                          capture_output=True, text=True, timeout=TIMEOUT)
    if proc.returncode != 0 or proc.stderr != "":
        return f"[audit] exit status {proc.returncode}\n{proc.stdout}{proc.stderr}"
    if proc.stdout != want:
        return f"[audit] output differs\n--- expected\n{want}--- actual\n{proc.stdout}"
    return None


# Applications: (directory under examples/, run arguments, expected first-line
# prefix, expected last line).
APPLICATIONS = [
    ("minecraft", ["--port", "0"], "listening on 0.0.0.0:", "connections: opened 0, disconnected 0"),
    # the bots (phase 6.1c, decisions D-421): no bot, so no server is needed
    ("minecraft/bot", ["--bots", "0"], "bots: 0 ran",
     "bots: 0 ran, 0 failed; moves 0, chats sent 0 seen 0, blocks placed 0 broken 0, keep-alives 0"),
]


def check_application(app):
    name, args, first, last = app
    pkg_dir = os.path.join(HERE, name)
    with tempfile.TemporaryDirectory(prefix="charmi-example-") as tmp:
        exe = os.path.join(tmp, os.path.basename(name))
        comp = compile(["build", "-o", exe], pkg_dir, TIMEOUT, tmp)
        if comp.returncode != 0:
            return f"[build -O0] exit status {comp.returncode}\n{comp.stdout}{comp.stderr}"
        proc = subprocess.run([exe] + args, cwd=pkg_dir, env=package_env(), capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=TIMEOUT)
        if proc.returncode != 0 or proc.stderr != "":
            return f"[run] exit status {proc.returncode}\n{proc.stdout}{proc.stderr}"
        lines = proc.stdout.splitlines()
        if len(lines) == 0 or not lines[0].startswith(first) or lines[-1] != last:
            return f"[run] output differs: want a first line starting {first!r} and the last line {last!r}\n{proc.stdout}"
        test = compile(["test"], pkg_dir, TIMEOUT, tmp)
        if test.returncode != 0 or "test result: ok." not in test.stdout:
            return f"[test] exit status {test.returncode}\n{test.stdout}{test.stderr}"
    return None


# examples/notes: the notes service and its client (README.md), two programs over the `api` package.  Each is built
# with `--leak-check` and, where LLVM-libc is cached, `--static`; `charmc test` runs the store's tests.  Running them
# against each other (mTLS over loopback) is tests/unit/test_notes_example.py.
NOTES_PROGRAMS = ["notes/notesd", "notes/notes"]


def check_notes_program(pkg_dir):
    """`pkg_dir` builds with `--leak-check` and, when LLVM-libc is cached, `--static` into a static-PIE."""
    why = static_libc_note()
    with tempfile.TemporaryDirectory(prefix="charmi-example-notes-") as tmp:
        for flags in ([], ["--static"]):
            if flags and why is not None:
                print(f"note: {os.path.basename(pkg_dir)} not built --static: {why}", flush=True)
                continue
            exe = os.path.join(tmp, os.path.basename(pkg_dir) + "".join(flags))
            comp = compile(["build", "--leak-check", "-o", exe] + flags, pkg_dir, TIMEOUT, tmp)
            if comp.returncode != 0:
                return f"[build {' '.join(flags)}] exit status {comp.returncode}\n{comp.stdout}{comp.stderr}"
            problem = static_problem(exe) if flags else None
            if problem is not None:
                return problem
    return None


# examples/protobuf: packages whose `charmc test` must pass.
PROTOBUF_TESTED = ["protobuf/runtime", "protobuf/demo"]

# The network demos on std.wire / std.pipe (docs/checklists/phase11z-network-demos.md): packages checked like
# examples/packages/* (their `main` runs a loopback session and prints it) whose `charmc test` must pass too.
# raft_kv's `main` runs its deterministic simulation; tests/unit/test_raft_kv_example.py runs it as processes.
NETWORK_DEMOS = ["dns", "http", "raft_kv", "websocket"]


def check_tests_pass(job):
    """`charmc test` in examples/REL must exit 0 with an "ok" result (job: (label, REL))."""
    pkg_dir = os.path.join(HERE, job[1])
    proc = subprocess.run(COMPILER + ["test"], cwd=pkg_dir, env=package_env(), capture_output=True, text=True,
                          timeout=TIMEOUT)
    if proc.returncode != 0 or "test result: ok." not in proc.stdout:
        return f"[test] exit status {proc.returncode}\n{proc.stdout}{proc.stderr}"
    return None


def check_rejected(path):
    text = open(path).read()
    want, problems = expected_errors(text)
    if problems:
        return "malformed header:\n" + "\n".join(problems)
    args = ["check", path, "--error-format=short"]
    # `// check-target: TRIPLE`: the rejection is that target's (a branch
    # only it takes), checked for it on every host (decisions D-518).
    m = CHECK_TARGET.search(text)
    if m is not None:
        args += ["--target", m.group(1)]
    with tempfile.TemporaryDirectory(prefix="charmi-example-") as tmp:
        proc = compile(args, ROOT, TIMEOUT, tmp)
    me = os.path.basename(path)
    got = {("" if f == me else f, code, loc)
           for f, code, loc in run_tests.error_triples(run_tests.parse_short_diagnostics(proc.stderr),
                                                       os.path.dirname(os.path.abspath(path)))}
    if proc.returncode == 0:
        return "compiled, but it should have been rejected"
    if got != want:
        return (f"expected errors {sorted(want, key=run_tests.triple_key)}, "
                f"got {sorted(got, key=run_tests.triple_key)}\n{proc.stderr}")
    return None


def parse_cli_opts(argv):
    """Parse [-j N] and [--only SUBSTR]; return (workers, only)."""
    raw = os.environ.get("CHARMI_EXAMPLES_JOBS", "")
    only = None
    i = 0
    while i < len(argv):
        if argv[i] == "-j" and i + 1 < len(argv):
            raw = argv[i + 1]
            i += 2
        elif argv[i] == "--only" and i + 1 < len(argv):
            only = argv[i + 1]
            i += 2
        elif argv[i].startswith("--only="):
            only = argv[i].split("=", 1)[1]
            i += 1
        else:
            sys.exit("usage: check.py [--compiler charmc|CMD] [-j N] [--only SUBSTR]")
    try:
        n = int(raw)
    except ValueError:
        n = 0
    return (n if n > 0 else (os.cpu_count() or 1)), only


def main(argv=()):
    global COMPILER
    jobserver.nested()
    argv = list(argv)
    which = "charmc"
    if len(argv) >= 2 and argv[0] == "--compiler":
        which = argv[1]
        argv = argv[2:]
    if which == "charmc":
        # charmc is the compiler (D-1374): HEAD's charmc from the wasm route (D-1951).
        import compiler as charmc_compiler
        binary = os.environ.get("CHARMC") or charmc_compiler.charmc_binary()
        if not os.path.isfile(binary):
            sys.exit(f"check.py: no charmc at {binary}; build it with `{charmc_compiler.build_command()}`")
        COMPILER = [binary]
    else:
        COMPILER = which.split()
    workers, only = parse_cli_opts(argv)
    stub_dir = tempfile.mkdtemp(prefix="charmi-example-stubs-")
    if shutil.which("zig") is not None:
        make_stubs(stub_dir)
    else:
        print("note: zig is not on PATH: the aarch64 cross builds are skipped", flush=True)
    try:
        return check_all(workers, only)
    finally:
        shutil.rmtree(stub_dir, ignore_errors=True)


def timed(fn, path):
    """``fn(path)`` with a job server token (tests/jobserver.py); with
    ``CHARMI_SHARD_TIMES=FILE``, its seconds appended to FILE
    ("SECONDS<TAB>PATH"; an application's PATH is its directory)."""
    t0 = time.monotonic()
    try:
        with jobserver.token(low=True):  # ./ci.sh's job server (tests/jobserver.py)
            return fn(path)
    finally:
        out = os.environ.get("CHARMI_SHARD_TIMES", "")
        if out != "":
            with open(out, "a", encoding="utf-8") as f:
                rel = os.path.relpath(path if isinstance(path, str) else os.path.join(HERE, path[0]), HERE)
                f.write(f"{time.monotonic() - t0:.1f}\texamples/{rel}\n")


def job_rel(path):
    return os.path.relpath(path if isinstance(path, str) else os.path.join(HERE, path[0]), ROOT)


def check_all(workers, only=None):
    jobs = []
    for name in sorted(os.listdir(HERE)):
        if name.endswith(".charmi"):
            jobs.append((os.path.join(HERE, name), check_run))
    rej = os.path.join(HERE, "rejected")
    for name in sorted(os.listdir(rej)):
        if name.endswith(".charmi"):
            jobs.append((os.path.join(rej, name), check_rejected))
    pkgs = os.path.join(HERE, "packages")
    for name in sorted(os.listdir(pkgs)):
        if os.path.isfile(os.path.join(pkgs, name, "charmi.toml")):
            jobs.append((os.path.join(pkgs, name), check_package))
    jobs.append((os.path.join(HERE, "protobuf", "demo"), check_package))
    jobs.append((os.path.join(HERE, "orm", "demo"), check_package))
    for rel in PROTOBUF_TESTED:
        jobs.append(((rel + " [charmc test]", rel), check_tests_pass))
    for rel in NETWORK_DEMOS:
        jobs.append((os.path.join(HERE, rel), check_package))
        jobs.append(((rel + " [charmc test]", rel), check_tests_pass))
    for rel in NOTES_PROGRAMS:
        jobs.append((os.path.join(HERE, rel), check_notes_program))
    jobs.append((("notes/notesd [charmc test]", "notes/notesd"), check_tests_pass))
    for app in APPLICATIONS:
        jobs.append((app, check_application))
    if only is not None:
        jobs = [(path, fn) for path, fn in jobs if only in job_rel(path)]
    failed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        errs = [pool.submit(timed, fn, path) for path, fn in jobs]
        for (path, fn), fut in zip(jobs, errs):
            err = fut.result()
            rel = os.path.relpath(path if isinstance(path, str) else os.path.join(HERE, path[0]), ROOT)
            if err is None:
                print(f"PASS  {rel}", flush=True)
            else:
                failed += 1
                print(f"FAIL  {rel}\n{err}", flush=True)
    print(f"\n{len(jobs) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
