"""charmc's own dump goldens (M4, D-1475/D-1476, D-2483): the token, AST, module-graph and lowered-CIR dumps of every
corpus case (tests/run, tests/reject, tests/test, package tests) and of every std module, as one digest per `MODE CASE`,
one small file per case under tests/charmc/goldens/dumps/.

For non-`std/` corpus cases, `modules` and `cir` dumps exclude `<std>` internal modules/functions/vtables/unused libc
externs (`filter_user_dump`), since `std/*.charmi` has its own dedicated golden files; this keeps `std` internal edits
from dirtying 450–730 unrelated user corpus golden files (D-2483).

    uv run python tests/charmc/golden.py                # check (exit 1 on a difference or a missing / extra case)
    uv run python tests/charmc/golden.py --update       # rewrite goldens/dumps/ from charmc's current output
    uv run python tests/charmc/golden.py -k NAME        # only cases whose name contains NAME
    uv run python tests/charmc/golden.py --show NAME MODE [--raw]
    uv run python tests/charmc/golden.py --diff NAME MODE --against OTHER_CHARMC

The compiler is tests/compiler.py's (charmc by default, `$CHARMC`)."""

from __future__ import annotations

import argparse
import concurrent.futures
import difflib
import hashlib
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import run_tests  # noqa: E402
from tests import compiler, jobserver  # noqa: E402

GOLDENS = os.path.join(HERE, "goldens", "dumps")  # one CASE.txt per case
MODES = {
    "tokens": ["check", "--emit-tokens"],
    "ast": ["check", "--emit-ast"],
    "modules": ["check", "--dump-modules"],
    "cir": ["check", "--dump-cir=lowered", "--target", "x86_64-unknown-linux-llvm"],
}
TIMEOUT = 300 * max(1.0, run_tests.TIMEOUT_SCALE)

LINUX_HOST_ONLY = {"cir std/heap/cexport.charmi", "cir reject/n002_export_reserved.charmi"}
EXTERN_SYM_RE = re.compile(r'extern\s+"[^"]*"\s+fn\s+@([A-Za-z0-9_$.:]+)\s*\(')
IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
SYMBOL_END_RE = re.compile(r"\((?:%|\))")  # where a cir fn's parameter list starts
CONST_DECL_RE = re.compile(r"^\s*(?:pub\s+)?const\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=\n]*)?=", re.M)


def linux_host() -> bool:
    return sys.platform.startswith("linux")


class Case:
    def __init__(self, name: str, path: str, cwd: str, package: bool) -> None:
        self.name, self.path, self.cwd, self.package = name, path, cwd, package

    def argv(self, mode: str, cc: list[str] | None = None) -> list[str]:
        f = [] if self.package else [os.path.relpath(self.path, self.cwd)]
        cmd = cc if cc is not None else compiler.command()
        return [*cmd, *MODES[mode], *f]

    def is_std(self) -> bool:
        return self.name.startswith("std/")


def cases() -> list[Case]:
    out = []
    for tc in run_tests.discover(run_tests.TESTS_DIR):
        if tc.multi:
            out.append(Case(tc.name, tc.root, tc.cwd, True))
        else:
            out.append(Case(tc.name, tc.path, tc.cwd, False))
    std = os.path.join(ROOT, "std")
    for d, dirs, files in os.walk(std):
        dirs.sort()
        for fn in sorted(files):
            if fn.endswith(".charmi"):
                p = os.path.join(d, fn)
                out.append(Case(os.path.relpath(p, ROOT), p, ROOT, False))
    return out


def normalize(text: str) -> str:
    tmp = os.environ.get("TMPDIR", "/tmp").rstrip("/")
    text = text.replace(ROOT + "/", "")
    return re.sub(re.escape(tmp) + r"/charm(?:i0|c)-[A-Za-z0-9_-]+/", "<tmp>/", text)


def _user_source_texts(c: Case) -> list[str]:
    """The text of the user case's own `.charmi` file(s)."""
    paths: list[str] = []
    if c.package and os.path.isdir(c.path):
        for d, _, files in os.walk(c.path):
            paths.extend(os.path.join(d, fn) for fn in sorted(files) if fn.endswith(".charmi"))
    elif os.path.isfile(c.path):
        paths.append(c.path)
    texts = []
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as fh:
            texts.append(fh.read())
    return texts


def user_identifiers(c: Case) -> set[str]:
    """Identifiers appearing in the user case's own `.charmi` file(s)."""
    return {ident for text in _user_source_texts(c) for ident in IDENT_RE.findall(text)}


def user_type_names(c: Case) -> set[str]:
    """Names the user case declares with `const NAME =` (its types among them)."""
    return {name for text in _user_source_texts(c) for name in CONST_DECL_RE.findall(text)}


def is_user_instance(first_line: str, user_types: set[str]) -> bool:
    """True for a std generic instantiated with a user type (`fn @charmi.std.collections:...List(P).init(...)`)."""
    symbol = SYMBOL_END_RE.split(first_line, maxsplit=1)[0]  # the name with its type arguments, not the signature
    return not user_types.isdisjoint(IDENT_RE.findall(symbol))


def _strip_cir_comment_prefix(block: str) -> str:
    if block.startswith("; not reachable at run time\n"):
        return block[len("; not reachable at run time\n") :]
    return block


def filter_user_dump(c: Case, mode: str, stdout: str, user_idents: set[str] | None = None,
                     user_types: set[str] | None = None) -> str:
    """Exclude `<std>` internal modules/items from `modules` and `cir` dumps for non-`std/` corpus cases (D-2483)."""
    if c.is_std() or not stdout:
        return stdout
    if mode == "modules":
        kept = [ln for ln in stdout.splitlines() if " path=$STD/" not in ln]
        return "\n".join(kept) + ("\n" if stdout.endswith("\n") and kept else "")
    if mode == "cir":
        raw_blocks = [b for b in stdout.rstrip("\n").split("\n\n") if b.strip()]
        types = user_types if user_types is not None else user_type_names(c)
        extern_blocks: list[tuple[str, str]] = []
        kept_body_blocks: list[str] = []
        for blk in raw_blocks:
            body = _strip_cir_comment_prefix(blk)
            m_ext = EXTERN_SYM_RE.search(body.splitlines()[0]) if body else None
            if m_ext and "{" not in body.splitlines()[0]:
                extern_blocks.append((m_ext.group(1), blk))
                continue
            first_line = body.splitlines()[0] if body else ""
            # Drop std functions (`fn @charmi.std.<mod>:...`, optionally preceded by `@attr(...) `), except
            # std generics monomorphized for a user type: they are part of what the user program compiles to.
            if "fn @charmi.std." in first_line and not is_user_instance(first_line, types):
                continue
            # Drop pure std-internal vtables (`vtable @... = std.<Concrete> as std.<Iface> {`),
            # while preserving user types implementing std interfaces (`= MyType as std.io.Writer {`).
            if first_line.startswith("vtable @") and " = std." in first_line and " as std." in first_line:
                continue
            kept_body_blocks.append(blk)
        body_text = "\n\n".join(kept_body_blocks)
        idents = user_idents if user_idents is not None else user_identifiers(c)
        kept_externs = [
            blk for sym, blk in extern_blocks
            if f"@{sym}" in body_text or sym in idents
        ]
        all_kept = kept_externs + kept_body_blocks
        return ("\n\n".join(all_kept) + "\n") if all_kept else ""
    return stdout


def dump(c: Case, mode: str, raw: bool = False, cc: list[str] | None = None) -> str:
    with jobserver.token():
        return dump_one(c, mode, raw=raw, cc=cc)


def dump_one(c: Case, mode: str, raw: bool = False, cc: list[str] | None = None) -> str:
    try:
        p = subprocess.run(c.argv(mode, cc=cc), cwd=c.cwd, capture_output=True, text=True, timeout=TIMEOUT,
                           stdin=subprocess.DEVNULL, errors="replace")
        out = normalize(p.stdout)
        if not raw:
            out = filter_user_dump(c, mode, out)
        return f"status {p.returncode}\n{out}\n--- stderr\n{normalize(p.stderr)}"
    except subprocess.TimeoutExpired:
        return "timeout"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def golden_file(case: str) -> str:
    return os.path.join(GOLDENS, case + ".txt")


def read_goldens() -> dict[str, str]:
    out: dict[str, str] = {}
    if not os.path.isdir(GOLDENS):
        return out
    for d, _, files in os.walk(GOLDENS):
        for fn in files:
            if not fn.endswith(".txt"):
                continue
            path = os.path.join(d, fn)
            case = os.path.relpath(path, GOLDENS)[: -len(".txt")]
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        mode, _, h = line.rstrip("\n").partition(" ")
                        out[f"{mode} {case}"] = h
    return out


def write_goldens(digests: dict[str, str]) -> None:
    by_case: dict[str, list[str]] = {}
    for key, h in sorted(digests.items()):
        mode, _, case = key.partition(" ")
        by_case.setdefault(case, []).append(f"{mode} {h}")
    keep = set()
    for case, lines in by_case.items():
        path = golden_file(case)
        keep.add(path)
        text = "\n".join(lines) + "\n"
        if os.path.exists(path) and open(path, encoding="utf-8").read() == text:
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    if os.path.isdir(GOLDENS):
        for d, _, files in os.walk(GOLDENS, topdown=False):
            for fn in files:
                if fn.endswith(".txt") and os.path.join(d, fn) not in keep:
                    os.remove(os.path.join(d, fn))
            if d != GOLDENS and not os.listdir(d):
                os.rmdir(d)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--raw", action="store_true", help="with --show/--diff: include unfiltered `<std>` items")
    ap.add_argument("-k", action="append", default=[])
    ap.add_argument("-j", type=int, default=min(8, os.cpu_count() or 2))
    ap.add_argument("--show", nargs=2, metavar=("CASE", "MODE"))
    ap.add_argument("--diff", nargs=2, metavar=("CASE", "MODE"),
                    help="print unified diff for CASE MODE against --against CHARMC")
    ap.add_argument("--against", default="", metavar="CHARMC",
                    help="baseline charmc binary for --diff (default: master's cached wasm-head or charmc-O2)")
    a = ap.parse_args(argv)
    cs = cases()
    if a.show:
        for c in cs:
            if c.name == a.show[0]:
                print(dump(c, a.show[1], raw=a.raw))
                return 0
        print("no such case", file=sys.stderr)
        return 2
    if a.diff:
        target = next((c for c in cs if c.name == a.diff[0]), None)
        if target is None:
            print("no such case", file=sys.stderr)
            return 2
        other = a.against or os.path.expanduser("~/.cache/charmi-ci/charmc-O2/latest/charmc")
        if not os.path.isfile(other):
            print(f"golden --diff: baseline compiler not found at {other} (pass --against PATH)", file=sys.stderr)
            return 2
        before = dump(target, a.diff[1], raw=a.raw, cc=[other]).splitlines(keepends=True)
        after = dump(target, a.diff[1], raw=a.raw).splitlines(keepends=True)
        sys.stdout.writelines(difflib.unified_diff(before, after, fromfile=f"baseline ({other})", tofile="current"))
        return 0
    sel = [c for c in cs if not a.k or any(k in c.name for k in a.k)]
    jobs = [(c, m) for c in sel for m in MODES]
    with concurrent.futures.ThreadPoolExecutor(a.j) as ex:
        got = list(ex.map(lambda cm: digest(dump(*cm)), jobs))
    now = {f"{m} {c.name}": h for (c, m), h in zip(jobs, got)}
    old = read_goldens()
    if a.update:
        if a.k:
            old.update(now)
            now = old
        write_goldens(now)
        print(f"golden: {len(now)} digests written")
        return 0
    bad = [k for k, v in now.items() if k in old and old[k] != v and not (k in LINUX_HOST_ONLY and not linux_host())]
    new = [k for k in now if k not in old]
    gone = [] if a.k else [k for k in old if k not in now]
    baseline = os.path.expanduser("~/.cache/charmi-ci/charmc-O2/latest/charmc")
    by_name = {c.name: c for c in cs}
    shown_diffs = 0
    for k in bad:
        mode_k, case_k = k.split(" ", 1)
        print(f"FAIL {k}: expected {old[k]}, got {now[k]} "
              f"(show: `golden.py --show {case_k} {mode_k}`; update: `./x regen`)")
        if shown_diffs < 3 and os.path.isfile(baseline) and os.path.abspath(baseline) != os.path.abspath(compiler.charmc_binary()):
            c_obj = by_name.get(case_k)
            if c_obj is not None:
                b_lines = dump_one(c_obj, mode_k, cc=[baseline]).splitlines(keepends=True)
                a_lines = dump_one(c_obj, mode_k).splitlines(keepends=True)
                diff = list(difflib.unified_diff(b_lines, a_lines, fromfile="master", tofile="current", n=2))
                if diff:
                    shown_diffs += 1
                    for dl in diff[:30]:
                        sys.stdout.write("  " + dl)
                    if len(diff) > 30:
                        print(f"  ... ({len(diff) - 30} more diff lines)")
    for k in new:
        print(f"FAIL {k}: no golden (run `./x regen` or `uv run python tests/charmc/golden.py --update`)")
    for k in gone:
        print(f"FAIL {k}: golden for a case that is gone")
    print(f"golden: {len(now) - len(bad) - len(new)} of {len(now)} match; {len(bad)} changed, {len(new)} new, {len(gone)} gone")
    return 1 if bad or new or gone else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
