"""A mutation fuzzer for charmc's front end: the lexer, parser, checker, formatter and language server.

It takes real Charmi sources (tests/run, docs/by-example, examples), mutates and recombines them -- token
deletion and duplication, statements spliced between files, swapped literals and operators, deep nesting, unicode
in strings and identifiers, truncation -- and runs the compiler on each input against four oracles:

  check  `charmc check FILE` exits 0 or 1: no internal error (I0001, exit 2), no signal, no hang;
  idem   on an input `charmc fmt -` accepts, fmt(fmt(x)) == fmt(x);
  same   fmt's output still checks, with the same diagnostic codes as the input;
  lsp    `charmc lsp --stdio` answers didOpen with diagnostics and textDocument/documentSymbol without dying.

A finding is deduplicated by a signature (the oracle and the normalized first line of the failure), shrunk with
delta debugging (lines, then tokens) to a minimal input with the same signature, and written to
OUT/<signature-hash>/ (input.charmi, min.charmi, info.txt).

    ./x run -- uv run python tools/fuzz/front.py --count 200 --seed 1 [--out build/fuzz/front] [--no-lsp]
    ./x run -- uv run python tools/fuzz/front.py --replay FILE.charmi   # run the oracles on one file

Run it inside the memory slice (`./x run --`): every charmc child also gets an address-space limit and a timeout.
The fuzzer is deterministic for a seed: input N of seed S is always the same text.  docs/tooling.md describes it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import resource
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

CORPUS_DIRS = ("tests/run", "docs/by-example", "examples")
# Per-child limits.  The timeout only stops a hang: a slow answer under machine load (gates run at load 40-100) is
# not a finding, so it is far above any loaded run.  The address-space cap is wide because charmc reserves a large
# stack for its pipeline thread up front -- the memory slice (`./x run --`) is what bounds resident memory.
CHILD_TIMEOUT = 600.0
CHILD_MEMORY = 64 << 30
# The exit status `charmc check` gives after an internal error (diagnostics.exit_status).
EXIT_INTERNAL = 2
# Oracle names, used in signatures and reports.
ORACLE_CHECK, ORACLE_IDEM, ORACLE_SAME, ORACLE_LSP = "check", "idem", "same", "lsp"

# --- tokens --------------------------------------------------------------------------------------------------------

TOKEN_RE = re.compile(r"""
    (?P<ws>[ \t\r\n]+)
  | (?P<comment>//[^\n]*)
  | (?P<str>"(?:\\.|[^"\\\n])*"?)
  | (?P<char>'(?:\\.|[^'\\\n])'?)
  | (?P<num>0[xob][0-9a-fA-F_]+|[0-9][0-9_]*(?:\.[0-9][0-9_]*)?(?:[eE][+-]?[0-9]+)?)
  | (?P<ident>[A-Za-z_@][A-Za-z0-9_]*)
  | (?P<op>\.\.=|\.\.|=>|->|==|!=|<=|>=|&&|\|\||<<|>>|\+%|-%|\*%|\+=|-=|\*=|/=|::|[-+*/%<>=!&|^~?:;,.(){}\[\]#$\\])
  | (?P<other>.)
""", re.VERBOSE | re.DOTALL)

BINOPS = ["+", "-", "*", "/", "%", "==", "!=", "<", ">", "<=", ">=", "and", "or", "&", "|", "^", "<<", ">>",
          "+%", "-%", "*%", "orelse", "catch", "..", "..=", "=", "+=", "=>", "->", "::", "?", "!", "."]
LITERALS = ["0", "1", "-1", "255", "256", "0x7fffffffffffffff", "18446744073709551616", "1.5", "1e308", "1e999",
            "0.0", "true", "false", "null", "undefined", "None", "'a'", "'\\n'", "'\\u{10FFFF}'", "\"\"",
            "\"x\"", "\"\\u{0}\"", "\"\\xff\"", "'ab'", "\"{}\"", "\"{\"", "0b102", "0x", "1_", "__", "_"]
UNICODE = ["é", "ß", "Ω", "ﬁ", "\u200b", "\u202e", "😀", "\U0001F468\u200D\U0001F469", "𝔘", "\u0301", "\ufeff",
           "日本", "\u00a0", "\u2028", "\U0010FFFF", "Ⅻ", "ǅ"]
OPENERS = [("(", ")"), ("{", "}"), ("[", "]"), ("if true { ", " }"), ("{ ", " }"), ("-", ""), ("!", ""),
           ("&", ""), ("(1 + ", ")"), ("[", "][0]"), ("Some(", ")"), ("fn() i32 { ", " }")]


def tokenize(text: str) -> list[str]:
    return [m.group(0) for m in TOKEN_RE.finditer(text)]


def kind(tok: str) -> str:
    m = TOKEN_RE.fullmatch(tok)
    return m.lastgroup if m else "other"


# --- corpus and mutators -------------------------------------------------------------------------------------------

def load_corpus(root: str = ROOT, limit_bytes: int = 24_000) -> list[tuple[str, str]]:
    """[(relative path, text)] of the seed files, sorted, smaller than `limit_bytes` (the shrinker's cost grows
    with the input)."""
    out = []
    for d in CORPUS_DIRS:
        base = os.path.join(root, d)
        for dirpath, _dirs, files in os.walk(base):
            for f in files:
                if not f.endswith(".charmi"):
                    continue
                p = os.path.join(dirpath, f)
                try:
                    with open(p, encoding="utf-8") as fh:
                        text = fh.read()
                except (OSError, UnicodeDecodeError):
                    continue
                if 0 < len(text) <= limit_bytes:
                    out.append((os.path.relpath(p, root), text))
    out.sort()
    return out


def _significant(toks: list[str]) -> list[int]:
    return [i for i, t in enumerate(toks) if kind(t) not in ("ws", "comment")]


def m_delete(rng: random.Random, toks: list[str], _corpus) -> list[str]:
    idx = _significant(toks)
    for _ in range(rng.randint(1, 3)):
        if idx:
            toks[rng.choice(idx)] = ""
    return toks


def m_duplicate(rng: random.Random, toks: list[str], _corpus) -> list[str]:
    idx = _significant(toks)
    if idx:
        i = rng.choice(idx)
        n = rng.randint(1, 6)
        toks[i] = toks[i] + (" " if kind(toks[i]) in ("ident", "num") else "") + " ".join([toks[i]] * n)
    return toks


def m_swap_literal(rng: random.Random, toks: list[str], _corpus) -> list[str]:
    idx = [i for i, t in enumerate(toks) if kind(t) in ("num", "str", "char") or t in ("true", "false")]
    for _ in range(rng.randint(1, 3)):
        if idx:
            toks[rng.choice(idx)] = rng.choice(LITERALS)
    return toks


def m_swap_operator(rng: random.Random, toks: list[str], _corpus) -> list[str]:
    idx = [i for i, t in enumerate(toks) if kind(t) == "op" and t not in "(){}[]" or t in ("and", "or")]
    for _ in range(rng.randint(1, 3)):
        if idx:
            toks[rng.choice(idx)] = " " + rng.choice(BINOPS) + " "
    return toks


def m_nest(rng: random.Random, toks: list[str], _corpus) -> list[str]:
    """Wrap one token in many openers: deep expressions, blocks and unary chains."""
    idx = [i for i, t in enumerate(toks) if kind(t) in ("ident", "num", "str")]
    if idx:
        i = rng.choice(idx)
        op, cl = rng.choice(OPENERS)
        depth = rng.choice([8, 64, 300, 2000])
        toks[i] = op * depth + toks[i] + cl * depth
    return toks


def m_unicode(rng: random.Random, toks: list[str], _corpus) -> list[str]:
    idx = [i for i, t in enumerate(toks) if kind(t) in ("ident", "str", "char", "comment")]
    for _ in range(rng.randint(1, 3)):
        if idx:
            i = rng.choice(idx)
            t = toks[i]
            at = rng.randint(1 if kind(t) in ("str", "char") else 0, max(1, len(t) - 1))
            toks[i] = t[:at] + rng.choice(UNICODE) + t[at:]
    return toks


def m_truncate(rng: random.Random, toks: list[str], _corpus) -> list[str]:
    return toks[:rng.randint(0, len(toks))]


def m_splice(rng: random.Random, toks: list[str], corpus) -> list[str]:
    """Insert a run of lines from another corpus file at a line boundary of this one."""
    _path, other = rng.choice(corpus)
    lines = other.splitlines(keepends=True)
    if not lines:
        return toks
    a = rng.randrange(len(lines))
    b = min(len(lines), a + rng.randint(1, 8))
    chunk = "".join(lines[a:b])
    if not chunk.endswith("\n"):
        chunk += "\n"
    breaks = [i for i, t in enumerate(toks) if "\n" in t]
    at = rng.choice(breaks) if breaks else len(toks) - 1
    toks.insert(at + 1, chunk)
    return toks


def m_swap_lines(rng: random.Random, toks: list[str], _corpus) -> list[str]:
    lines = "".join(toks).splitlines(keepends=True)
    if len(lines) > 2:
        i, j = rng.randrange(len(lines)), rng.randrange(len(lines))
        lines[i], lines[j] = lines[j], lines[i]
    return ["".join(lines)]


MUTATORS = [m_delete, m_duplicate, m_swap_literal, m_swap_operator, m_nest, m_unicode, m_truncate, m_splice,
            m_swap_lines]


def generate(seed: int, n: int, corpus: list[tuple[str, str]]) -> tuple[str, str, list[str]]:
    """Input `n` of campaign `seed`: (source path, text, mutator names).  Deterministic."""
    rng = random.Random(f"{seed}:{n}")
    path, text = rng.choice(corpus)
    toks = tokenize(text)
    names = []
    for _ in range(rng.choice([1, 1, 1, 2, 2, 3])):
        m = rng.choice(MUTATORS)
        names.append(m.__name__[2:])
        toks = m(rng, toks, corpus)
    return path, "".join(toks), names


# --- running charmc ------------------------------------------------------------------------------------------------

def _limit_child() -> None:
    # RLIMIT_DATA, not RLIMIT_AS: a static charmc's allocator (LLVM-libc's Scudo) reserves about
    # 180 GiB of address space up front and aborts with "internal map failure" when an address-space
    # cap refuses it; the data limit counts only the writable private memory a child really uses.
    # macOS refuses such a limit below its reserved address space (EINVAL): there the child runs
    # uncapped (the fuzzer runs inside charmi.slice's cap on Linux, where this limit applies).
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_DATA, (CHILD_MEMORY, CHILD_MEMORY))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


@dataclass
class Run:
    status: int | None  # None: timed out
    out: str  # standard output: fmt's result
    err: str  # standard error: diagnostics and crash reports

    @property
    def codes(self) -> list[str]:
        return sorted(set(re.findall(r"(?:error|warning)\[([A-Z]\d{4})\]", self.out + self.err)))


def run(argv: list[str], stdin: str | None = None, cwd: str | None = None, timeout: float = CHILD_TIMEOUT) -> Run:
    try:
        p = subprocess.run(argv, input=stdin.encode("utf-8", "surrogatepass") if stdin is not None else None,
                           capture_output=True, cwd=cwd, timeout=timeout, preexec_fn=_limit_child)
    except subprocess.TimeoutExpired as e:
        return Run(None, (e.stdout or b"").decode("utf-8", "replace"), (e.stderr or b"").decode("utf-8", "replace"))
    return Run(p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace"))


def failure_line(r: Run) -> str:
    """The line of `r`'s standard error (`check` prints diagnostics on standard output) that says what went
    wrong."""
    text = r.err + ("\n" + r.out if r.status != 0 else "")
    for pat in (r"I0001.*", r"(?i)panic.*", r"(?i)internal.*", r"(?i)unreachable.*", r"(?i)assert.*",
                r"(?i)error.*"):
        m = re.search(pat, text)
        if m:
            return m.group(0)
    return text.strip().splitlines()[-1] if text.strip() else ""


def crash_kind(r: Run) -> str | None:
    """Why `r` is a crash of `charmc check`/`fmt`, or None."""
    if r.status is None:
        return "timeout"
    if r.status < 0:
        return f"signal {-r.status}"
    if r.status == EXIT_INTERNAL or re.search(r"\b(?:error|warning)\[I0001\]", r.err):
        return "internal"
    if r.status not in (0, 1):
        return f"exit {r.status}"
    return None


def normalize(line: str) -> str:
    """A failure line without the parts that vary between inputs (numbers, quoted text, paths)."""
    line = re.sub(r"`[^`]*`", "`_`", line)
    line = re.sub(r"'[^']*'", "'_'", line)
    line = re.sub(r"\"[^\"]*\"", '"_"', line)
    line = re.sub(r"\S*/\S*", "PATH", line)
    line = re.sub(r"\d+", "N", line)
    return line.strip()[:160]


@dataclass
class Finding:
    oracle: str
    detail: str  # crash kind or a short description of the mismatch
    line: str  # the raw failure line

    @property
    def signature(self) -> str:
        return f"{self.oracle}|{self.detail}|{normalize(self.line)}"


class Charmc:
    """The compiler under test, with a scratch directory for its input files."""

    def __init__(self, binary: str, scratch: str):
        self.binary = binary
        self.scratch = scratch
        os.makedirs(scratch, exist_ok=True)

    def _write(self, text: str, name: str = "fuzz.charmi") -> str:
        p = os.path.join(self.scratch, name)
        with open(p, "w", encoding="utf-8", errors="surrogatepass") as f:
            f.write(text)
        return p

    def check(self, text: str, name: str = "fuzz.charmi") -> Run:
        return run([self.binary, "check", "--error-format=short", self._write(text, name)], cwd=self.scratch)

    def fmt(self, text: str) -> Run:
        return run([self.binary, "fmt", "-"], stdin=text, cwd=self.scratch)


def check_oracles(cc: Charmc, text: str, lsp: "Lsp | None" = None, stats: dict | None = None) -> list[Finding]:
    """Every oracle's finding on `text` (empty: all pass).  `stats` counts which oracles the input reached."""
    found = []
    stats = stats if stats is not None else {}
    chk = cc.check(text)
    stats["checked clean" if chk.status == 0 else "checked with errors"] = stats.get(
        "checked clean" if chk.status == 0 else "checked with errors", 0) + 1
    k = crash_kind(chk)
    if k:
        found.append(Finding(ORACLE_CHECK, k, failure_line(chk)))
    f1 = cc.fmt(text)
    k = crash_kind(f1)
    if k:
        found.append(Finding(ORACLE_CHECK, "fmt " + k, failure_line(f1)))
    elif f1.status == 0:
        stats["formatted"] = stats.get("formatted", 0) + 1
        f2 = cc.fmt(f1.out)
        if crash_kind(f2) or f2.status != 0:
            found.append(Finding(ORACLE_SAME, "fmt output does not parse", failure_line(f2)))
        elif f2.out != f1.out:
            found.append(Finding(ORACLE_IDEM, "fmt not idempotent", _first_diff(f1.out, f2.out)))
        if not k and chk.status is not None and not crash_kind(chk):
            chk2 = cc.check(f1.out)
            if crash_kind(chk2):
                found.append(Finding(ORACLE_CHECK, "after fmt " + crash_kind(chk2), failure_line(chk2)))
            elif chk2.codes != chk.codes:
                found.append(Finding(ORACLE_SAME, "fmt changed diagnostics",
                                     f"{' '.join(chk.codes)} -> {' '.join(chk2.codes)}"))
    if lsp is not None:
        err = lsp.probe(text)
        if err:
            found.append(Finding(ORACLE_LSP, err[0], err[1]))
    return found


def _first_diff(a: str, b: str) -> str:
    al, bl = a.splitlines(), b.splitlines()
    for i, (x, y) in enumerate(zip(al, bl)):
        if x != y:
            return f"line {i + 1}: {x!r} -> {y!r}"
    return f"length {len(al)} -> {len(bl)} lines"


# --- the language server -------------------------------------------------------------------------------------------

class Lsp:
    """One long-lived `charmc lsp --stdio`; each input is opened as a new document, its diagnostics awaited and its
    document symbols requested.  A dead or silent server is a finding, and a fresh server takes its place."""

    TIMEOUT = 600.0  # hang-only, like CHILD_TIMEOUT

    def __init__(self, binary: str, timeout: float | None = None):
        self.binary = binary
        self.TIMEOUT = timeout if timeout is not None else self.TIMEOUT
        self.client = None
        self.n = 0

    def _start(self):
        from tests.lsp.lsp_client import LspClient
        self.client = LspClient(argv=[self.binary, "lsp", "--stdio"])
        self.client.initialize(timeout=self.TIMEOUT)

    def probe(self, text: str) -> tuple[str, str] | None:
        from tests.lsp.lsp_client import ResponseError, uri_for
        self.n += 1
        uri = uri_for(f"fuzz{self.n}.charmi")
        try:
            if self.client is None:
                self._start()
            c = self.client
            c.notify("textDocument/didOpen", {"textDocument": {
                "uri": uri, "languageId": "charmi", "version": 1, "text": text}})
            c.diagnostics_for(uri, 1, timeout=self.TIMEOUT)
            c.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}}, timeout=self.TIMEOUT)
            c.notify("textDocument/didClose", {"textDocument": {"uri": uri}})
            return None
        except ResponseError as e:
            return ("error response", str(e))
        except TimeoutError:
            res = ("timeout", "no answer")
        except (EOFError, BrokenPipeError, OSError):
            res = (f"exit {self.client.proc.poll()}", "")
        c = self.client
        with c.lock:
            tail = [ln for ln in c.stderr_lines[-40:] if ln.strip()]
        line = next((ln for ln in tail if re.search(r"(?i)panic|I0001|internal|unreachable|assert", ln)),
                    tail[-1] if tail else "")
        self.close()
        return (res[0], res[1] + " " + line.strip())

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None


# --- shrinking -----------------------------------------------------------------------------------------------------

def ddmin(items: list[str], keep, budget: int = 400) -> list[str]:
    """Zeller's delta debugging: a 1-minimal (within `budget` tests) sublist of `items` for which `keep` holds."""
    n = 2
    tests = 0
    while len(items) >= 2 and tests < budget:
        chunk = max(1, len(items) // n)
        reduced = False
        for i in range(0, len(items), chunk):
            cand = items[:i] + items[i + chunk:]
            tests += 1
            if cand and keep(cand):
                items = cand
                n = max(n - 1, 2)
                reduced = True
                break
            if tests >= budget:
                break
        if not reduced:
            if chunk == 1:
                break
            n = min(len(items), n * 2)
    return items


def shrink(text: str, keep_text) -> str:
    """`text` reduced by lines, then by tokens, keeping `keep_text`."""
    lines = text.splitlines(keepends=True)
    lines = ddmin(lines, lambda ls: keep_text("".join(ls)))
    toks = tokenize("".join(lines))
    toks = ddmin(toks, lambda ts: keep_text("".join(ts)))
    return "".join(toks)


def same_signature(cc: Charmc, sig: str, lsp: "Lsp | None"):
    oracle = sig.split("|", 1)[0]

    def keep(t: str) -> bool:
        fs = check_oracles(cc, t, lsp if oracle == ORACLE_LSP else None)
        return any(f.signature == sig for f in fs)
    return keep


# --- campaigns -----------------------------------------------------------------------------------------------------

def dev_charmc() -> str:
    for p in (os.environ.get("CHARMC", ""), os.path.join(ROOT, "build", "dev", "charmc")):
        if p and os.path.isfile(p):
            return os.path.abspath(p)
    from tests import compiler
    return compiler.charmc_binary()


@dataclass
class Campaign:
    seed: int
    count: int
    out: str
    lsp: bool = True
    shrink: bool = True
    start: int = 0
    findings: dict = field(default_factory=dict)  # signature -> info
    stats: dict = field(default_factory=dict)  # what the inputs reached (check_oracles)

    def run(self, cc: Charmc, corpus, log=print) -> dict:
        lsp = Lsp(cc.binary) if self.lsp else None
        try:
            for n in range(self.start, self.start + self.count):
                path, text, muts = generate(self.seed, n, corpus)
                for f in check_oracles(cc, text, lsp, self.stats):
                    sig = f.signature
                    if sig in self.findings:
                        self.findings[sig]["count"] += 1
                        continue
                    log(f"[{n}] NEW {sig}  ({path}; {'+'.join(muts)})")
                    info = {"signature": sig, "line": f.line, "source": path, "mutators": muts, "seed": self.seed,
                            "index": n, "count": 1}
                    self.findings[sig] = info
                    self._save(sig, text, info, cc, lsp)
                if (n + 1) % 100 == 0:
                    log(f"[{n + 1}] {len(self.findings)} distinct findings; {self.stats}", flush=True)
        finally:
            if lsp:
                lsp.close()
        return self.findings

    def _save(self, sig: str, text: str, info: dict, cc: Charmc, lsp) -> None:
        d = os.path.join(self.out, hashlib.sha1(sig.encode()).hexdigest()[:10])
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "input.charmi"), "w", encoding="utf-8", errors="surrogatepass") as f:
            f.write(text)
        if self.shrink:
            small = shrink(text, same_signature(cc, sig, lsp))
            with open(os.path.join(d, "min.charmi"), "w", encoding="utf-8", errors="surrogatepass") as f:
                f.write(small)
            info["min"] = small if len(small) < 400 else small[:400] + "..."
        with open(os.path.join(d, "info.json"), "w") as f:
            json.dump(info, f, indent=1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--count", type=int, default=200)
    ap.add_argument("--start", type=int, default=0, help="first input index (resume a campaign)")
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "fuzz", "front"))
    ap.add_argument("--charmc", default="", help="compiler (default: build/dev/charmc, else HEAD's)")
    ap.add_argument("--no-lsp", action="store_true")
    ap.add_argument("--no-shrink", action="store_true")
    ap.add_argument("--replay", default="", help="run the oracles on this file and print the findings")
    ap.add_argument("--print", type=int, default=-1, metavar="N", help="print input N of --seed and exit")
    a = ap.parse_args(argv)
    corpus = load_corpus()
    if a.print >= 0:
        sys.stdout.write(generate(a.seed, a.print, corpus)[1])
        return 0
    binary = os.path.abspath(a.charmc) if a.charmc else dev_charmc()
    scratch = tempfile.mkdtemp(prefix="front-", dir=os.path.join(ROOT, "build")) if os.path.isdir(
        os.path.join(ROOT, "build")) else tempfile.mkdtemp(prefix="front-")
    try:
        cc = Charmc(binary, scratch)
        if a.replay:
            with open(a.replay, encoding="utf-8", errors="surrogatepass") as f:
                text = f.read()
            fs = check_oracles(cc, text, None if a.no_lsp else Lsp(binary))
            for f in fs:
                print(f.signature, "::", f.line)
            return 1 if fs else 0
        print(f"charmc {binary}; corpus {len(corpus)} files; seed {a.seed}; inputs {a.start}..{a.start + a.count}")
        camp = Campaign(a.seed, a.count, a.out, lsp=not a.no_lsp, shrink=not a.no_shrink, start=a.start)
        found = camp.run(cc, corpus)
        print(f"done: {a.count} inputs, {len(found)} distinct findings in {a.out}")
        for sig, info in sorted(found.items()):
            print(f"  {info['count']:4}  {sig}")
        return 1 if found else 0
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
