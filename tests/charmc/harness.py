"""The differential harness: charmc against charmi0 (phase 8b, decisions
D-485; docs/internals.md "charmc and the differential harness").

Every case runs under charmi0 (the reference: forked through
tests/forkserver.py, cached in ``build/charmc/ref/``) and under the compiler
being tested (``--compiler charmc``: ``build/charmc/<hash>/charmc``, or any
command); their standard output, standard error and exit status must be
equal byte for byte after ``normalize``, and the case's ``// expect-*``
lines must hold.  A case is compared only once it is *eligible*: every stage
its charmi0 run reached (``CHARMI0_PHASES_REACHED``, charmi0/phases.py) is
ported (tests/charmc/stages.txt names the slice of each stage,
charmc/PORTED.md the slices done), and charmc did not stop at I002 ("not
ported yet").  charmi0's I001 and charmc's I001 / I002 are never a pass.

Modes: ``tokens`` (``check --emit-tokens``), ``ast`` (``check --emit-ast``),
``modules`` (``check --dump-modules``), ``hir`` (``check --dump-hir``,
8g's dump; compared from 8i), ``check``, ``cir`` (``check
--dump-cir``), ``run`` (``run`` at -O0), ``cli`` (tests/charmc/cli/*.txt);
``ir`` (``build --emit-llvm=PATH --stop-after=llvm-ir``) arrives with 8v,
``layouts`` with 8i.  Per corpus case the harness compares
``check``, the deepest eligible dump mode and, for a run test, ``run``.

tests/charmc/parity.txt is a ratchet: each listed ``MODE CASE`` must pass
(a failure or an ineligible listed case fails the run); a new pass is
printed and ``--update-parity`` adds it.  tests/charmc/divergences.txt lists
``MODE CASE  # reason (D-NNN)`` pairs that are known to differ: they are not
compared, and one that matches fails as stale.

    uv run python tests/charmc/harness.py [--compiler charmi0|charmc|CMD] [--mode M]... [-k TEXT]...
                                          [-j N] [--update-parity] [--no-ref-cache]

Each charmc compile runs in a subprocess with ``RLIMIT_AS`` 1.5 GiB plus its
4 GiB pipeline stack reservation (an
inner ``systemd-run`` scope would leave ci.sh's memory-capped one) and a
timeout; ``CHARMI_CHARMC_PROCS`` of them at a time (default a quarter of the
CPUs, at most 6 GiB / 1.5 GiB = 4).  A compile the cap kills is FAIL
"memory cap", one past its time FAIL "timeout".  ``tokens`` / ``ast`` cases
go 50 FILEs to a process (``== PATH`` lines split its output); a batch that
fails is run again file by file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import resource
import shlex
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.dirname(HERE)
ROOT = os.path.dirname(TESTS)
if TESTS not in sys.path:
    sys.path.insert(0, TESTS)  # run_tests (discovery, expectations) and forkserver
BUILD = os.path.join(ROOT, "build", "charmc")
REF_DIR = os.path.join(BUILD, "ref")
STAGES_FILE = os.path.join(HERE, "stages.txt")
PARITY_FILE = os.path.join(HERE, "parity.txt")
DIVERGENCES_FILE = os.path.join(HERE, "divergences.txt")
PORTED_FILE = os.path.join(ROOT, "charmc", "PORTED.md")
CLI_DIR = os.path.join(HERE, "cli")
STD_DIR = os.path.join(ROOT, "std")

# What one charmc compile may use besides its pipeline stack: heap and
# LLVM's mappings (decisions D-485); the procs budget counts this.
CHARMC_AS_LIMIT = 1536 * 1024 * 1024
# The pipeline thread's stack reservation (charmc/src/main.charmi
# PIPELINE_STACK, 8 GiB: the comptime evaluator (D-1260) and -g frames (D-1364)):
# address space only, touched as deep as a compile goes, so it is added to
# the RLIMIT_AS cap but not to the procs budget.
PIPELINE_STACK_RESERVE = 8 * 1024 * 1024 * 1024
# What every charmc compile at once may take: ci.sh's scope is 8G and the
# rest of the run needs some of it.
CHARMC_TOTAL = 6 * 1024 * 1024 * 1024
COMPILE_TIMEOUT = 120.0
BATCH_TIMEOUT = 30.0
BATCH_SIZE = 50

MODES = ("tokens", "ast", "modules", "hir", "check", "cir", "run", "cli", "ir", "ir-raw")
# The dump modes from the shallowest to the deepest.
DUMP_ORDER = ("tokens", "ast", "modules", "hir", "cir")
# The stages every case of a mode reaches: a mode none of whose cases can
# be eligible needs no reference run (8b: `lex` is not ported, so nothing
# of the corpus is).
MODE_MIN_STAGES = {
    "tokens": ["lex"],
    "ast": ["parse_user"],
    "modules": ["parse_user", "resolve"],
    "hir": ["parse_user", "resolve", "sema"],
    "check": ["parse_user", "resolve", "sema"],
    "cir": ["parse_user", "resolve", "sema", "lower"],
    "run": ["parse_user", "resolve", "sema", "lower", "cg_irbuild", "link"],
    "ir": ["parse_user", "resolve", "sema", "lower", "cg_irbuild"],
    # `generate()`'s raw text (phase 8v, D-982): the hidden flags both
    # compilers take; the IR goes to standard output.
    "ir-raw": ["parse_user", "resolve", "sema", "lower", "cg_irbuild"],
    "cli": [],
}
# Environment variables that change what charmi0 prints (part of a
# reference's cache key).
OUTPUT_ENV = ("CHARMI_MAX_NESTING", "CC")
# The environment of every compile: no build cache, no colours.
COMPILE_ENV = {"CHARMI0_NO_CACHE": "1"}


# ---------------------------------------------------------------------------
# Source digests and the charmc build


def tree_files(top: str, skip_dirs: tuple[str, ...] = ()) -> list[str]:
    """Every file below ``top`` (sorted, relative to ROOT), leaving out the
    directories named in ``skip_dirs`` (relative to ``top``) and caches."""
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(top):
        rel = os.path.relpath(dirpath, top)
        keep: list[str] = []
        for d in sorted(dirnames):
            r = d if rel == "." else os.path.join(rel, d)
            if d == "__pycache__" or r in skip_dirs:
                continue
            keep.append(d)
        dirnames[:] = keep
        for fn in sorted(filenames):
            if fn.endswith(".pyc"):
                continue
            out.append(os.path.relpath(os.path.join(dirpath, fn), ROOT))
    out.sort()
    return out


def digest_files(paths: list[str]) -> str:
    """sha256 over each file's path and bytes (uncommitted changes count)."""
    h = hashlib.sha256()
    for p in paths:
        h.update(p.encode() + b"\0")
        try:
            with open(os.path.join(ROOT, p), "rb") as f:
                h.update(hashlib.sha256(f.read()).digest())
        except OSError:
            h.update(b"!missing")
    return h.hexdigest()


CHARMI0_SKIP = ("lsp", "fmt", "bindgen")


def charmc_sources() -> list[str]:
    """What a charmc build depends on: charmc/, std/ and charmi0/ (the
    compiler that builds it) without lsp/, fmt/, bindgen/."""
    return (tree_files(os.path.join(ROOT, "charmc")) + tree_files(STD_DIR)
            + tree_files(os.path.join(ROOT, "charmi0"), CHARMI0_SKIP))


def charmc_hash() -> str:
    return digest_files(charmc_sources())[:16]


def charmc_binary() -> str:
    """HEAD's charmc as scripts/bootstrap_chain.sh builds it (charmi0-seed-1's
    charmc, then the recorded links, build it; D-1374)."""
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import chain_hash  # noqa: E402
    return os.path.join(ROOT, "build", "chain", "head", chain_hash.chain_hash("O0"), "charmc")


def charmi0_built_binary() -> str:
    """charmc built by HEAD's charmi0 (`tests/charmc/build.py --charmi0`, the
    quicker build while charmi0 is in the tree)."""
    return os.path.join(BUILD, charmc_hash(), "charmc")


def charmi0_digest() -> str:
    """The reference compiler's sources: a change invalidates every cached
    reference."""
    return digest_files(tree_files(os.path.join(ROOT, "charmi0"), CHARMI0_SKIP))


# ---------------------------------------------------------------------------
# Bookkeeping files


def read_lines(path: str) -> list[str]:
    """The non-comment, non-blank lines of ``path`` ([] if missing)."""
    out: list[str] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if s == "" or s.startswith("#"):
                    continue
                out.append(s)
    except OSError:
        pass
    return out


def read_stages(path: str = STAGES_FILE) -> dict[str, str]:
    """tests/charmc/stages.txt: stage -> the slice its port begins in."""
    out: dict[str, str] = {}
    for line in read_lines(path):
        parts = line.split()
        if len(parts) >= 2:
            out[parts[0]] = parts[1]
    return out


def done_slices(path: str = PORTED_FILE) -> set[str]:
    """The slices charmc/PORTED.md lists (its table's second column)."""
    out: set[str] = set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                if len(cells) >= 2 and re.fullmatch(r"8[a-z]+|tool", cells[1]) is not None:
                    out.add(cells[1])
    except OSError:
        pass
    return out


def ported_stages(stages: dict[str, str], done: set[str]) -> set[str]:
    out: set[str] = set()
    for name, slice_ in stages.items():
        if slice_ in done:
            out.add(name)
    return out


# Phase 8z/8za (D-1372): the whole pipeline is ported; see Harness.__init__.
ALL_STAGES_PORTED = True


def stage_ported(stage: str, ported: set[str]) -> bool:
    """A stage is ported if it, or (for a dotted sub-stage not listed
    itself) its parent, is."""
    if stage in ported:
        return True
    return False


def eligible(reached: list[str], ported: set[str]) -> bool:
    for s in reached:
        if not stage_ported(s, ported):
            return False
    return True


def read_parity(path: str = PARITY_FILE) -> list[str]:
    return read_lines(path)


def read_divergences(path: str = DIVERGENCES_FILE) -> dict[str, str]:
    """``MODE CASE`` -> its reason."""
    out: dict[str, str] = {}
    for line in read_lines(path):
        head, _, reason = line.partition("#")
        key = " ".join(head.split())
        out[key] = reason.strip()
    return out


# ---------------------------------------------------------------------------
# Normalization


USAGE_START = re.compile(r"^usage: (python -m charmi0|charmi0|charmc|<compiler>) <command>", re.M)
USAGE_END = "exit status: 0 success, 1 compile errors, 2 usage or internal errors\n"
# The compiler's name as a word, never inside a path (`$XDG_CACHE_HOME/charmi0`).
NAME_RE = re.compile(r"(?<![/\w.-])(python -m charmi0|charmi0|charmc)(?![\w/])")
DRIVER_LINE = re.compile(r"^(error\[(D003|I001)\]: .*|\s*= help: this is a bug in .*)$", re.M)


def normalize(text: str, tmpdir: str | None = None) -> str:
    """What the comparison sees (decisions D-485): temporary paths
    ``$TMPDIR/charmi0-XXX/`` or ``$TMPDIR/charmc-XXX/`` (``-run-``,
    ``-test-`` included) become ``<tmp>/``;
    the compiler's name becomes ``<compiler>`` in the usage text and in the
    driver's errors that name it (D003, I001), never in a path; D003's note
    is kept up to "(innermost frames):" (the frames differ by design)."""
    if tmpdir is None:
        tmpdir = tempfile.gettempdir()
    text = re.sub(re.escape(tmpdir.rstrip("/")) + r"/charm(?:i0|c)-[A-Za-z0-9_-]+/", "<tmp>/", text)
    # A cached charmi0 reference may come from a run under another TMPDIR (each ci.sh run makes its
    # own), so a compiler's temporary directory under any absolute directory is one too (D-1372).
    text = re.sub(r"(?<![\w.-])(?:/[\w.+-]+)+/charm(?:i0|c)-[A-Za-z0-9_-]+/", "<tmp>/", text)
    m = USAGE_START.search(text)
    if m is not None:
        end = text.find(USAGE_END, m.start())
        stop = len(text) if end < 0 else end + len(USAGE_END)
        text = text[:m.start()] + NAME_RE.sub("<compiler>", text[m.start():stop]) + text[stop:]
    text = DRIVER_LINE.sub(lambda mm: NAME_RE.sub("<compiler>", mm.group(0)), text)
    text = cut_d003_frames(text)
    return text


def cut_d003_frames(text: str) -> str:
    """D003's note up to "(innermost frames):"; the frames after it (to the
    diagnostic's blank line) are dropped."""
    marker = "(innermost frames):"
    out: list[str] = []
    i = 0
    while True:
        j = text.find(marker, i)
        if j < 0:
            out.append(text[i:])
            break
        out.append(text[i:j + len(marker)])
        k = text.find("\n\n", j)
        if k < 0:
            break
        out.append("\n")
        i = k + 1
    return "".join(out)


# ---------------------------------------------------------------------------
# Cases


class Case:
    """One comparison: ``name`` (``run/x.charmi``, ``cli/help.txt``), the
    compiler ``argv`` per mode, the working directory, the files a dump
    depends on, and for a cli case its set-up."""

    def __init__(self, name: str, kind: str, path: str, cwd: str):
        self.name = name
        self.kind = kind  # run | reject | test | std | cli
        self.path = path  # the FILE (absolute), the package dir, or the cli case file
        self.cwd = cwd
        self.package = False
        self.cli_args: list[str] = []
        self.cli_setup: list[tuple[str, str]] = []

    def file_arg(self) -> list[str]:
        if self.package:
            return []
        return [os.path.relpath(self.path, self.cwd)]

    def argv(self, mode: str) -> list[str]:
        f = self.file_arg()
        if mode == "tokens":
            return ["check", "--emit-tokens"] + f
        if mode == "ast":
            return ["check", "--emit-ast"] + f
        if mode == "modules":
            return ["check", "--dump-modules"] + f
        if mode == "hir":
            return ["check", "--dump-hir"] + f
        if mode == "check":
            return ["check"] + f
        if mode == "cir":
            # The CIR as lowered (phase 8m, D-802): before the checkers
            # change it; the checked dump is a later mode (8u).
            return ["check", "--dump-cir=lowered"] + f
        if mode == "run":
            return ["run"] + f
        if mode == "cli":
            return list(self.cli_args)
        if mode == "ir-raw":
            return ["build", "--emit-llvm-raw=/dev/stdout", "--stop-after=irbuild"] + f
        return ["build", "--emit-llvm=" + os.devnull, "--stop-after=llvm-ir"] + f

    def dep_files(self) -> list[str]:
        """The files besides std a reference depends on (relative to ROOT)."""
        if self.package:
            return tree_files(self.path)
        return [os.path.relpath(self.path, ROOT)]


def charmc_only(path: str) -> bool:
    """The case's entry file says `// expect-compiler: charmc`: language the
    frozen charmi0 does not accept, so it has no parity reference and is
    checked only against its own expectations (run_tests.py)."""
    import run_tests  # noqa: E402
    try:
        with open(path, encoding="utf-8") as f:
            return run_tests.parse_expectations(f.read()).compiler == "charmc"
    except OSError:
        return False


def corpus_cases() -> list[Case]:
    """tests/run, tests/reject and tests/test (run_tests.py's discovery) and
    every std module."""
    import run_tests  # noqa: E402
    out: list[Case] = []
    for tc in run_tests.discover(run_tests.TESTS_DIR):
        if charmc_only(tc.path):
            continue  # no charmi0 reference exists (phase 8za, D-1368)
        c = Case(tc.name, tc.kind, tc.path, tc.cwd)
        if tc.multi:
            c.package = True
            c.path = tc.root
        out.append(c)
    for rel in tree_files(STD_DIR):
        if rel.endswith(".charmi"):
            out.append(Case(rel, "std", os.path.join(ROOT, rel), ROOT))
    return out


def example_cases() -> list[Case]:
    """examples/*.charmi (run) and examples/rejected/*.charmi (reject);
    the packages and applications come with 8x's `build` of a package."""
    out: list[Case] = []
    ex = os.path.join(ROOT, "examples")
    for sub, kind in (("", "run"), ("rejected", "reject")):
        d = os.path.join(ex, sub)
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".charmi"):
                rel = os.path.relpath(os.path.join(d, fn), ROOT)
                out.append(Case(rel, kind, os.path.join(d, fn), ROOT))
    return out


SUITES = ("cli", "corpus", "examples")


def suite_cases(suites: list[str]) -> list[Case]:
    out: list[Case] = []
    if "cli" in suites:
        out.extend(cli_cases())
    if "corpus" in suites:
        out.extend(corpus_cases())
    if "examples" in suites:
        out.extend(example_cases())
    return out


def cli_cases(directory: str = CLI_DIR) -> list[Case]:
    """tests/charmc/cli/*.txt: ``args: ...`` (shell words), optional set-up
    lines ``mkdir: DIR``, ``file: PATH`` (an empty file), ``chmod000:
    PATH``, run in a fresh empty directory."""
    out: list[Case] = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return out
    for fn in names:
        if not fn.endswith(".txt"):
            continue
        path = os.path.join(directory, fn)
        c = Case("cli/" + fn, "cli", path, "")
        with open(path, encoding="utf-8") as f:
            for line in f:
                s = line.rstrip("\n")
                if s.startswith("#") or s.strip() == "":
                    continue
                key, _, value = s.partition(":")
                value = value.strip()
                if key == "args":
                    c.cli_args = shlex.split(value)
                else:
                    c.cli_setup.append((key.strip(), value))
        out.append(c)
    return out


def setup_cli_dir(c: Case) -> str:
    """A fresh directory holding the cli case's set-up."""
    d = tempfile.mkdtemp(prefix="charmc-cli-")
    for key, value in c.cli_setup:
        p = os.path.join(d, value)
        if key == "mkdir":
            os.makedirs(p, exist_ok=True)
        elif key == "file":
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8"):
                pass
        elif key == "chmod000":
            os.chmod(p, 0)
    return d


def remove_tree(d: str) -> None:
    for dirpath, dirnames, filenames in os.walk(d):
        for n in dirnames + filenames:
            try:
                os.chmod(os.path.join(dirpath, n), 0o700)
            except OSError:
                pass
    import shutil
    shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------------------
# Running the compilers


class Outcome:
    """One compile: status (negative: killed by that signal), stdout,
    stderr, the stages charmi0 reached and the codes it printed, and
    ``failure`` ("timeout", "memory cap", "" otherwise)."""

    def __init__(self, status: int = 0, stdout: str = "", stderr: str = ""):
        self.status = status
        self.stdout = stdout
        self.stderr = stderr
        self.reached: list[str] = []
        self.codes: list[list[str]] = []
        self.failure = ""

    def to_json(self) -> dict:
        return {"status": self.status, "stdout": self.stdout, "stderr": self.stderr, "reached": self.reached,
                "codes": self.codes, "failure": self.failure}

    @staticmethod
    def from_json(d: dict) -> "Outcome":
        o = Outcome(d["status"], d["stdout"], d["stderr"])
        o.reached = list(d.get("reached", []))
        o.codes = list(d.get("codes", []))
        o.failure = d.get("failure", "")
        return o


def charmc_procs() -> int:
    """``CHARMI_CHARMC_PROCS`` (default a quarter of the CPUs), lowered so
    that the compiles' caps fit in CHARMC_TOTAL."""
    text = os.environ.get("CHARMI_CHARMC_PROCS", "")
    n = (os.cpu_count() or 4) // 4
    if text.isdigit() and int(text) > 0:
        n = int(text)
    return clamp_procs(n, CHARMC_AS_LIMIT)


def clamp_procs(n: int, cap: int) -> int:
    most = CHARMC_TOTAL // cap
    if n > most:
        n = most
    if n < 1:
        n = 1
    return n


def limit_memory() -> None:
    """``preexec_fn`` of a charmc compile: the address-space cap."""
    resource.setrlimit(resource.RLIMIT_AS, (CHARMC_AS_LIMIT + PIPELINE_STACK_RESERVE,
                                            CHARMC_AS_LIMIT + PIPELINE_STACK_RESERVE))


MEMORY_SIGNS = ("out of memory", "OutOfMemory", "MemoryError", "cannot start the compiler thread", "std::bad_alloc")


def run_under_test(cmd: list[str], argv: list[str], cwd: str, timeout: float,
                   preexec=limit_memory) -> Outcome:
    """The compiler under test, in a subprocess with the memory cap."""
    env = dict(os.environ)
    env.update(COMPILE_ENV)
    try:
        p = subprocess.run(cmd + argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=timeout, preexec_fn=preexec)
    except subprocess.TimeoutExpired as exc:
        o = Outcome(-9, decode(exc.stdout), decode(exc.stderr))
        o.failure = "timeout"
        return o
    except OSError as exc:
        o = Outcome(-1, "", str(exc))
        o.failure = "cannot start: " + str(exc)
        return o
    o = Outcome(p.returncode, decode(p.stdout), decode(p.stderr))
    if p.returncode < 0 or any(s in o.stderr for s in MEMORY_SIGNS):
        o.failure = "memory cap"
    return o


def decode(b: object) -> str:
    if isinstance(b, bytes):
        return b.decode("utf-8", "replace")
    if isinstance(b, str):
        return b
    return ""


class Reference:
    """charmi0's runs: forked (tests/forkserver.py) and cached in REF_DIR
    by sha256 of argv, the working directory, the output-relevant
    environment and charmi0's sources; an entry is valid while the
    dependencies it lists (``--emit-deps`` of a successful check, else the
    case's files and std) are unchanged."""

    def __init__(self, use_cache: bool = True, fork: bool = True):
        self.use_cache = use_cache
        self.lock = threading.Lock()
        self.server = None
        self.tmp = tempfile.mkdtemp(prefix="charmc-ref-")
        self.c0 = charmi0_digest()
        self.std_files = tree_files(STD_DIR)
        self.std_digest = digest_files(self.std_files)
        self.runs = 0
        self.hits = 0
        if fork:
            import forkserver  # noqa: E402
            if forkserver.available():
                env = dict(os.environ)
                env.update(COMPILE_ENV)
                self.server = forkserver.CompileServer(env)

    def close(self) -> None:
        if self.server is not None:
            self.server.close()
        remove_tree(self.tmp)

    def key(self, argv: list[str], cwd: str) -> str:
        env = [os.environ.get(k, "") for k in OUTPUT_ENV]
        rel = os.path.relpath(cwd, ROOT) if cwd.startswith(ROOT) else "<outside>"
        return hashlib.sha256(json.dumps([argv, rel, env, self.c0]).encode()).hexdigest()

    def deps_digest(self, deps: list[str]) -> str:
        return hashlib.sha256((digest_files(deps) + self.std_digest).encode()).hexdigest()

    def get(self, argv: list[str], cwd: str, deps: list[str], cacheable: bool = True) -> Outcome:
        key = self.key(argv, cwd)
        path = os.path.join(REF_DIR, key[:2], key + ".json")
        if self.use_cache and cacheable:
            try:
                with open(path, encoding="utf-8") as f:
                    entry = json.load(f)
                if entry.get("digest") == self.deps_digest(entry.get("deps", [])):
                    with self.lock:
                        self.hits += 1
                    return Outcome.from_json(entry["outcome"])
            except (OSError, ValueError, KeyError):
                pass
        o, got_deps = self.run(argv, cwd)
        if got_deps is not None:
            deps = got_deps
        if self.use_cache and cacheable and o.failure == "":
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp" + str(threading.get_ident())
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"argv": argv, "deps": deps, "digest": self.deps_digest(deps), "outcome": o.to_json()}, f)
            os.replace(tmp, path)
        return o

    def run(self, argv: list[str], cwd: str, want_deps: bool = True) -> tuple[Outcome, list[str] | None]:
        with self.lock:
            self.runs += 1
            n = self.runs
        phases_path = os.path.join(self.tmp, f"phases-{n}.jsonl")
        deps_path = ""
        full = list(argv)
        if want_deps and len(argv) >= 2 and argv[0] == "check" and argv[1] != "--emit-tokens" and argv[1] != "--emit-ast" \
                and argv[1] != "--dump-modules":
            deps_path = os.path.join(self.tmp, f"deps-{n}.d")
            full = argv + ["--emit-deps", deps_path]
        if self.server is not None:
            r = self.server.run(full, cwd, COMPILE_TIMEOUT, self.tmp, phases_path=phases_path)
            o = Outcome(r.returncode, r.stdout, r.stderr)
            if r.timed_out:
                o.failure = "timeout"
            elif r.start_error != "":
                o.failure = r.start_error
        else:
            env = dict(os.environ)
            env.update(COMPILE_ENV)
            env["CHARMI0_PHASES_REACHED"] = phases_path
            try:
                p = subprocess.run([sys.executable, "-m", "charmi0"] + full, cwd=cwd, env=env,
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=COMPILE_TIMEOUT)
                o = Outcome(p.returncode, decode(p.stdout), decode(p.stderr))
            except subprocess.TimeoutExpired:
                o = Outcome(-9)
                o.failure = "timeout"
        o.reached, o.codes = read_phases(phases_path)
        deps: list[str] | None = None
        if deps_path != "":
            deps = read_depfile(deps_path)
        return o, deps


def read_phases(path: str) -> tuple[list[str], list[list[str]]]:
    """The reached stages and codes of the last line charmi0 appended."""
    reached: list[str] = []
    codes: list[list[str]] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip() == "":
                    continue
                d = json.loads(line)
                reached = list(d.get("reached", []))
                codes = list(d.get("codes", []))
    except (OSError, ValueError):
        pass
    return reached, codes


def read_depfile(path: str) -> list[str] | None:
    """The dependencies of a `--emit-deps` file, relative to ROOT where they
    are below it (None if it was not written)."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read().replace("\\\n", " ")
    except OSError:
        return None
    _, _, rest = text.partition(":")
    out: list[str] = []
    for w in rest.split():
        p = os.path.abspath(w)
        if p.startswith(ROOT + os.sep):
            p = os.path.relpath(p, ROOT)
        out.append(p)
    out.sort()
    return out


# ---------------------------------------------------------------------------
# Comparing


class Verdict:
    def __init__(self, mode: str, case: str, status: str, detail: str = ""):
        self.mode = mode
        self.case = case
        self.status = status  # PASS | FAIL | INELIGIBLE | DIVERGENT | STALE
        self.detail = detail

    def key(self) -> str:
        return self.mode + " " + self.case


def internal_codes(text: str, codes: tuple[str, ...]) -> bool:
    for c in codes:
        if f"[{c}]" in text:
            return True
    return False


def compare(ref: Outcome, got: Outcome) -> str:
    """"" if equal after normalization, else what differs."""
    if got.failure != "":
        return got.failure
    if internal_codes(ref.stderr, ("I001",)):
        return "charmi0 reported I001"
    if internal_codes(got.stderr, ("I001", "I002")):
        return "charmc reported I001/I002"
    diffs: list[str] = []
    if ref.status != got.status:
        diffs.append(f"status {ref.status} != {got.status}")
    for what, a, b in (("stdout", ref.stdout, got.stdout), ("stderr", ref.stderr, got.stderr)):
        na = normalize(a)
        nb = normalize(b)
        if na != nb:
            diffs.append(what + ": " + first_difference(na, nb))
    return "; ".join(diffs)


def first_difference(a: str, b: str) -> str:
    la = a.split("\n")
    lb = b.split("\n")
    i = 0
    while i < len(la) and i < len(lb) and la[i] == lb[i]:
        i += 1
    x = la[i] if i < len(la) else "<end>"
    y = lb[i] if i < len(lb) else "<end>"
    return f"line {i + 1}: charmi0 {x!r} vs {y!r}"


def expectations_hold(c: Case, mode: str, got: Outcome) -> str:
    """The case's `// expect-error` lines against what the tested compiler
    printed ("" when they hold): every expected (code, line) appears."""
    if c.kind != "reject" or mode != "check" or c.package or "error[" not in got.stderr:
        return ""
    import run_tests  # noqa: E402
    try:
        with open(c.path, encoding="utf-8") as f:
            exp = run_tests.parse_expectations(f.read())
    except OSError:
        return "cannot read the case"
    for code, line in exp.errors:
        if re.search(r"error\[" + code + r"\]: .*\n\s*--> [^\n]*:" + str(line) + r":", got.stderr) is None:
            return f"expected {code} at line {line}"
    return ""


# ---------------------------------------------------------------------------
# The run


class Harness:
    def __init__(self, compiler: list[str], use_ref_cache: bool = True, fork: bool = True):
        self.compiler = compiler
        self.stages = read_stages()
        self.done = done_slices()
        # Every stage is ported: charmc builds itself (phase 8z, D-1361) and charmi0 is frozen
        # (8za), so eligibility is "charmc reports no I002" alone (D-1372).  PORTED.md's slice
        # list now only drives check_port.py's bookkeeping, which 8zb item 6 retires.
        self.ported = set(self.stages) if ALL_STAGES_PORTED else ported_stages(self.stages, self.done)
        self.ref = Reference(use_ref_cache, fork)
        self.parity = read_parity()
        self.parity_set = set(self.parity)
        self.divergences = read_divergences()

    def close(self) -> None:
        self.ref.close()

    def mode_possible(self, mode: str) -> bool:
        """Some case of ``mode`` can be eligible (its minimum stages are
        ported)."""
        for s in MODE_MIN_STAGES.get(mode, []):
            if s not in self.ported:
                return False
        return True

    def reference(self, c: Case, mode: str) -> Outcome:
        if c.kind == "cli":
            d = setup_cli_dir(c)
            try:
                o, _ = self.ref.run(c.argv(mode), d, False)
            finally:
                remove_tree(d)
            return o
        deps = c.dep_files()
        return self.ref.get(c.argv(mode), c.cwd, deps)

    def tested(self, c: Case, mode: str) -> Outcome:
        if c.kind == "cli":
            d = setup_cli_dir(c)
            try:
                return run_under_test(self.compiler, c.argv(mode), d, COMPILE_TIMEOUT)
            finally:
                remove_tree(d)
        return run_under_test(self.compiler, c.argv(mode), c.cwd, COMPILE_TIMEOUT)

    def judge(self, c: Case, mode: str, got: Outcome | None = None) -> Verdict:
        key = mode + " " + c.name
        ref = self.reference(c, mode)
        if not eligible(ref.reached, self.ported):
            missing = [s for s in ref.reached if not stage_ported(s, self.ported)]
            return Verdict(mode, c.name, "INELIGIBLE", "reaches " + ", ".join(missing))
        if got is None:
            got = self.tested(c, mode)
        if (got.failure == "memory cap" and got.status >= 0
                and any(sig in ref.stderr for sig in MEMORY_SIGNS)):
            got.failure = ""  # the program itself prints OutOfMemory (run/env_main), as under charmi0
        if internal_codes(got.stderr, ("I002",)):
            return Verdict(mode, c.name, "INELIGIBLE", "charmc: I002")
        diff = compare(ref, got)
        if diff == "":
            diff = expectations_hold(c, mode, got)
        if key in self.divergences:
            if diff == "":
                return Verdict(mode, c.name, "STALE", "listed in divergences.txt but matches")
            return Verdict(mode, c.name, "DIVERGENT", self.divergences[key])
        if diff != "":
            return Verdict(mode, c.name, "FAIL", diff)
        return Verdict(mode, c.name, "PASS")

    def judge_batch(self, cases: list[Case], mode: str) -> list[Verdict]:
        """``tokens`` / ``ast``: one charmc process for up to BATCH_SIZE
        eligible files of ROOT, split at ``== PATH``; a failed batch runs
        again file by file."""
        out: list[Verdict] = []
        todo: list[Case] = []
        for c in cases:
            ref = self.reference(c, mode)
            if not eligible(ref.reached, self.ported):
                missing = [s for s in ref.reached if not stage_ported(s, self.ported)]
                out.append(Verdict(mode, c.name, "INELIGIBLE", "reaches " + ", ".join(missing)))
            elif c.package or c.cwd != ROOT:
                out.append(self.judge(c, mode))
            else:
                todo.append(c)
        i = 0
        while i < len(todo):
            chunk = todo[i:i + BATCH_SIZE]
            i += BATCH_SIZE
            pieces = run_batch(self.compiler, mode, chunk)
            for k, c in enumerate(chunk):
                got = pieces[k] if pieces is not None else None
                out.append(self.judge(c, mode, got))
        return out


def run_batch(cmd: list[str], mode: str, chunk: list[Case]) -> list[Outcome] | None:
    """The outcomes of one batched run, or None if it must be redone file
    by file (any error output, a nonzero status, or a missing piece)."""
    flag = "--emit-tokens" if mode == "tokens" else "--emit-ast"
    files = [os.path.relpath(c.path, ROOT) for c in chunk]
    if len(files) == 1:
        return None
    o = run_under_test(cmd, ["check", flag] + files, ROOT, BATCH_TIMEOUT)
    if o.failure != "" or o.status != 0 or o.stderr != "":
        return None
    return split_batch(o.stdout, files)


def split_batch(stdout: str, files: list[str]) -> list[Outcome] | None:
    """A batch's stdout cut at its ``== PATH`` lines, one Outcome per file
    (status 0, no error output); None unless every header is there in order."""
    out: list[Outcome] = []
    pos = 0
    starts: list[int] = []
    for f in files:
        h = "== " + f + "\n"
        j = stdout.find(h, pos)
        if j < 0 or (j > 0 and stdout[j - 1] != "\n"):
            return None
        starts.append(j)
        pos = j + len(h)
    if len(starts) == 0 or starts[0] != 0:
        return None
    for k, f in enumerate(files):
        a = starts[k] + len("== " + f + "\n")
        b = starts[k + 1] if k + 1 < len(starts) else len(stdout)
        out.append(Outcome(0, stdout[a:b], ""))
    return out


def resolve_compiler(text: str) -> list[str]:
    if text == "" or text == "charmi0":
        return [sys.executable, "-m", "charmi0"]
    if text == "charmc":
        return [charmc_binary()]
    words = shlex.split(text)
    if len(words) > 0 and os.sep in words[0] and os.path.exists(words[0]):
        words[0] = os.path.abspath(words[0])  # cli cases run in their own directory
    return words


def modes_for(c: Case, h: Harness, wanted: list[str]) -> list[str]:
    """``check``, the deepest dump mode that can be eligible, and ``run`` for
    a run test (each only if asked for and possible)."""
    if c.kind == "cli":
        return ["cli"] if "cli" in wanted else []
    out: list[str] = []
    if c.kind != "std" and "check" in wanted and h.mode_possible("check"):
        out.append("check")
    deepest = ""
    for m in DUMP_ORDER:
        if m in wanted and h.mode_possible(m) and not (c.kind == "std" and m == "cir"):
            deepest = m
    # A shallower dump mode parity.txt lists for the case keeps being
    # compared (the ratchet never silently drops a pair).
    for m in DUMP_ORDER:
        if m == deepest:
            break
        if m in wanted and h.mode_possible(m) and f"{m} {c.name}" in h.parity_set:
            out.append(m)
    if deepest != "":
        out.append(deepest)
    if c.kind == "run" and "run" in wanted and h.mode_possible("run"):
        out.append("run")
    return out


def run(compiler: list[str], wanted: list[str], filters: list[str], jobs: int, update: bool,
        use_ref_cache: bool = True, quiet: bool = False, suites: list[str] | None = None) -> int:
    h = Harness(compiler, use_ref_cache)
    try:
        cases = suite_cases(list(SUITES) if suites is None else suites)
        if len(filters) > 0:
            cases = [c for c in cases if any(f in c.name for f in filters)]
        jobs_by_mode: dict[str, list[Case]] = {}
        single: list[tuple[Case, str]] = []
        for c in cases:
            for m in modes_for(c, h, wanted):
                if m == "tokens" or m == "ast":
                    jobs_by_mode.setdefault(m, []).append(c)
                else:
                    single.append((c, m))
        verdicts: list[Verdict] = []
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futs = [pool.submit(h.judge, c, m) for c, m in single]
            for m, cs in jobs_by_mode.items():
                futs.append(pool.submit(h.judge_batch, cs, m))
            for f in futs:
                r = f.result()
                if isinstance(r, list):
                    verdicts.extend(r)
                else:
                    verdicts.append(r)
        return report(h, verdicts, wanted, filters, update, quiet, list(SUITES) if suites is None else suites)
    finally:
        h.close()


def suite_of(name: str) -> str:
    """The suite a case name belongs to."""
    if name.startswith("cli/"):
        return "cli"
    if name.startswith("examples/"):
        return "examples"
    return "corpus"


def report(h: Harness, verdicts: list[Verdict], wanted: list[str], filters: list[str], update: bool,
           quiet: bool, ran_suites: tuple[str, ...] | list[str] = SUITES) -> int:
    verdicts.sort(key=lambda v: v.key())
    listed = set(h.parity)
    passed: set[str] = set()
    counts: dict[str, dict[str, int]] = {}
    failed = 0
    seen: set[str] = set()
    for v in verdicts:
        seen.add(v.key())
        per = counts.setdefault(v.mode, {})
        per[v.status] = per.get(v.status, 0) + 1
        if v.status == "PASS":
            passed.add(v.key())
        bad = v.status == "FAIL" or v.status == "STALE" or (v.status == "INELIGIBLE" and v.key() in listed)
        if bad:
            failed += 1
            print(f"FAIL {v.key()}: {v.detail}" if v.status != "INELIGIBLE" else
                  f"FAIL {v.key()}: listed in parity.txt but ineligible ({v.detail})")
        elif not quiet and v.status == "PASS" and v.key() not in listed:
            print(f"new pass: {v.key()}")
    # A listed pair of a mode and suite that ran but was not judged (its
    # case is gone, or no longer gets that mode).
    whole = len(filters) == 0
    for k in sorted(listed):
        mode, _, name = k.partition(" ")
        if whole and mode in wanted and suite_of(name) in ran_suites and k not in seen:
            failed += 1
            print(f"FAIL {k}: listed in parity.txt but not run (case or mode gone)")
    for mode in sorted(counts):
        parts = ", ".join(f"{n} {s.lower()}" for s, n in sorted(counts[mode].items()))
        print(f"harness: {mode}: {parts}")
    print("harness: eligible per mode: " + ", ".join(
        f"{m} {sum(n for st, n in counts.get(m, {}).items() if st != 'INELIGIBLE')}" for m in wanted))
    print(f"harness: charmi0 references: {h.ref.runs} run, {h.ref.hits} cached")
    if update:
        write_parity(sorted(listed | passed))  # a listed entry that fails stays (and fails)
    if failed > 0:
        print(f"harness: {failed} FAILED")
        return 1
    print("harness: ok")
    return 0


def write_parity(lines: list[str], path: str = PARITY_FILE) -> None:
    head: list[str] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("#"):
                    head.append(line)
                else:
                    break
    except OSError:
        pass
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(head))
        for line in lines:
            f.write(line + "\n")


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="charmc against charmi0 (decisions D-485)")
    ap.add_argument("--compiler", default="charmc", help="charmi0, charmc (build/charmc/<hash>/charmc) or a command")
    ap.add_argument("--mode", action="append", default=[], choices=MODES, help="modes to compare (default: all)")
    ap.add_argument("-k", dest="filters", action="append", default=[], help="only cases whose name contains TEXT")
    ap.add_argument("-j", "--jobs", type=int, default=0, help="cases at once (default CHARMI_CHARMC_PROCS)")
    ap.add_argument("--update-parity", action="store_true", help="add the new passes to parity.txt")
    ap.add_argument("--no-ref-cache", action="store_true", help="run every charmi0 reference again")
    ap.add_argument("--print-binary", action="store_true", help="print charmc's build path and exit")
    ap.add_argument("-q", "--quiet", action="store_true", help="do not list new passes")
    ap.add_argument("--suite", action="append", default=[], choices=SUITES,
                    help="case sets (default: all): cli (tests/charmc/cli), corpus (tests/ and std), examples")
    return ap


def main(argv: list[str]) -> int:
    args = build_arg_parser().parse_args(argv)
    if args.print_binary:
        print(charmc_binary())
        return 0
    compiler = resolve_compiler(args.compiler)
    if args.compiler == "charmc" and not os.path.isfile(compiler[0]):
        print(f"harness: {compiler[0]} is not built (tests/charmc/build.py)", file=sys.stderr)
        return 2
    wanted = args.mode if len(args.mode) > 0 else [m for m in MODES if m != "ir" and m != "ir-raw"]
    jobs = args.jobs if args.jobs > 0 else charmc_procs()
    suites = args.suite if len(args.suite) > 0 else list(SUITES)
    return run(compiler, wanted, args.filters, jobs, args.update_parity, not args.no_ref_cache, args.quiet, suites)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
