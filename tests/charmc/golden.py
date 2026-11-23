"""charmc's readable dump goldens (M4, D-1475/D-1476, D-2483; cut to a curated set in w23): the token, AST,
module-graph and lowered-CIR dumps (for a rejected program, its diagnostics) of about 40 chosen corpus cases, as plain
text under tests/charmc/goldens/dumps/MODE/CASE.txt.  A change in what charmc emits for them shows as a readable diff
in review.  The lane that changes the output runs `--update` and commits the diff; the train does not regenerate them.
That every other corpus case still compiles and runs is the corpus' job (tests/run_tests.py).

For non-`std/` cases, `modules` and `cir` dumps exclude `<std>` internal modules/functions/vtables/unused libc
externs (`filter_user_dump`), so `std` edits do not dirty user goldens (D-2483).

    uv run python tests/charmc/golden.py                # check (exit 1 on a difference or a missing golden)
    uv run python tests/charmc/golden.py --update       # rewrite goldens/dumps/ from charmc's current output
    uv run python tests/charmc/golden.py -k NAME        # only cases whose name contains NAME
    uv run python tests/charmc/golden.py --show NAME MODE [--raw]
    uv run python tests/charmc/golden.py --diff NAME MODE --against OTHER_CHARMC

The compiler is tests/compiler.py's (charmc by default, `$CHARMC`)."""

from __future__ import annotations

import argparse
import concurrent.futures
import difflib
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

GOLDENS = os.path.join(HERE, "goldens", "dumps")  # MODE/CASE.txt
MODES = {
    "tokens": ["check", "--emit-tokens"],
    "ast": ["check", "--emit-ast"],
    "modules": ["check", "--dump-modules"],
    "cir": ["check", "--dump-cir=lowered", "--target", "x86_64-unknown-linux-llvm"],
}
TIMEOUT = 300 * max(1.0, run_tests.TIMEOUT_SCALE)


# The curated goldens, (mode, case): small cases spread over the language, the module graph and the diagnostics.
# A rejected case's golden is its `cir` run (status and stderr); packages are directories.
GOLDEN_CASES = [
    *[("cir", f"run/{n}.charmi") for n in (
        "main_void", "comptime_self_ref", "defer_block_argument", "errdefer_nullable_ptr", "fn_type_param_names",
        "underscore_discard", "match_arm_ctor_type", "error_set_type_args", "try_from_keeps_facts", "array_len_const",
        "fib_iter", "while_is_bind", "pattern_var_bindings", "dyn_constants", "list_indices",
        "map_str_insert", "generics_linear", "interfaces_comptime", "slices_strings", "structs")],
    *[("ast", f"run/{n}.charmi") for n in ("structs", "match_arm_ctor_type", "closure_result_unbound",
                                           "pattern_var_bindings")],
    *[("tokens", f"run/{n}.charmi") for n in ("main_void", "defer_block_argument")],
    *[("modules", f"run/{n}/") for n in ("modules_basic", "modules_cycle", "pkg_visibility", "modules_interfaces",
                                        "dep_path")],
    *[("cir", f"reject/{n}.charmi") for n in (
        "s0001_linear_dyn_args", "t0706_extern_scalar", "t0001_generic_args", "b0103_iface_default_escapes",
        "t0002_match_bare_constructors", "pipe_no_switch", "l0105_linear_capture_nonlinear",
        "t0001_closure_bound_mismatch")],
]
EXTERN_SYM_RE = re.compile(r'extern\s+"[^"]*"\s+fn\s+@([A-Za-z0-9_$.:]+)\s*\(')
IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
SYMBOL_END_RE = re.compile(r"\((?:%|\))")  # where a cir fn's parameter list starts
CONST_DECL_RE = re.compile(r"^\s*(?:pub\s+)?const\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=\n]*)?=", re.M)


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


def golden_file(mode: str, case: str) -> str:
    return os.path.join(GOLDENS, mode, case.rstrip("/") + ".txt")


def check_or_update(selected: list[tuple[str, str]], by_name: dict[str, Case], update: bool, jobs: int,
                    prune: bool = True) -> int:
    """Compare (or rewrite) the readable golden of every selected (mode, case); 1 when any differs.

    An update with `prune` also deletes the goldens of cases no longer selected; a `-k` update does not prune,
    since the cases it filtered out are not stale."""
    missing = [case for _, case in selected if case not in by_name]
    if missing:
        print(f"FAIL golden case(s) not in the corpus: {', '.join(missing)}")
        return 1
    with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
        got = list(ex.map(lambda mc: dump(by_name[mc[1]], mc[0]), selected))
    bad = 0
    for (mode, case), text in zip(selected, got):
        path = golden_file(mode, case)
        if update:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            continue
        want = open(path, encoding="utf-8").read() if os.path.exists(path) else None
        if want == text:
            continue
        bad += 1
        print(f"FAIL {mode} {case}: " + ("no golden" if want is None else "differs") +
              f" (show: `golden.py --show {case} {mode}`; update: `golden.py --update`)")
        if want is not None:
            diff = list(difflib.unified_diff(want.splitlines(keepends=True), text.splitlines(keepends=True),
                                             fromfile="golden", tofile="current", n=2))
            sys.stdout.writelines("  " + dl for dl in diff[:30])
            if len(diff) > 30:
                print(f"  ... ({len(diff) - 30} more diff lines)")
    if update:
        if prune:
            _remove_stale_goldens(selected)
        print(f"golden: {len(selected)} goldens written")
        return 0
    print(f"golden: {len(selected) - bad} of {len(selected)} match; {bad} differ")
    return 1 if bad else 0


def _remove_stale_goldens(selected: list[tuple[str, str]]) -> None:
    keep = {golden_file(mode, case) for mode, case in selected}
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
    by_name = {c.name: c for c in cases()}
    if a.show:
        if a.show[0] not in by_name:
            print("no such case", file=sys.stderr)
            return 2
        print(dump(by_name[a.show[0]], a.show[1], raw=a.raw))
        return 0
    if a.diff:
        target = by_name.get(a.diff[0])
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
    selected = [(m, c) for m, c in GOLDEN_CASES if not a.k or any(k in c for k in a.k)]
    return check_or_update(selected, by_name, a.update, a.j, prune=not a.k)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
