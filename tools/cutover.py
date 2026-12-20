"""The mechanical half of the compiler cutover: `charmc2/` becomes `compiler/`, the old compiler `charmc/` and what
only served it are deleted, and the names that follow (paths, `./x next X`, the `charmc` command name) are rewritten.

    uv run python tools/cutover.py            rewrite the working tree (refuses a tree that is already cut over)
    uv run python tools/cutover.py --dry-run  print what would move, be deleted and be rewritten (counts per rule)

It only touches files; the VCS (git or jj) sees the result as edits.  The hand-written commits on top of it do what a
rule cannot (the ./x commands, stage 0, docs that need new prose).  Re-run on a new base: check the base out, run
this, commit, then rebase the hand-written commits onto that commit.  docs/decisions/ is history and is never
rewritten.

Porting a branch made before the cutover (jj; PRE is the cutover's base, CUT this commit, GEN the generated one on it):
    jj new LANE PRE -m "merge the cutover's base"      (just `jj new LANE` when LANE already contains PRE)
    jj restore --from CUT tools/cutover.py; uv run python tools/cutover.py; jj commit -m "LANE: codemod"   -> P
    jj new GEN; jj restore --from P; jj commit -m "LANE across the cutover"; jj rebase -r @- -d rewrite@origin
The restore makes the lane's own change the only difference from GEN, under the new paths; the rebase replays it on
the cut tree like any other change."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OLD_TREE, NEW_TREE = "charmc2", "compiler"

# Everything that exists only to build, test, gate, seed or document the old compiler.  The frozen bootstrap still
# builds it from the pinned commit (`git archive`), so nothing here is needed for that.
DELETED = (
    "charmc",
    "ci.sh",  # the old compiler's CI tiers; `./x gate` is the gate
    "docs/internals",  # the old compiler's internals
    "tests/charmc",
    "tests/fmt_builtin",  # inputs of tests/charmc/test_builtin_lints.py
    "tools/affected.py",  # ci.sh --affected stage map
    "tools/irhash.py",  # ci.sh --affected IR-hash oracle
    "tools/ci_charmc.sh",
    "tools/ci_llvm.sh",
    "tools/ci_next.sh",
    "tools/ci_static.sh",
    "tools/chain_hash.py",  # the wasm route's key over charmc/
    "tools/toolchain_index.py",  # hash -> commit index of the wasm route's builds
    "tools/wasm_seed.py",  # builds a seed of charmc/src/main_wasm.charmi: the seed is frozen
    "tools/coord/devbuild.sh",  # build/dev/charmc
    "tools/coord/seed_step.py",  # `./x seed-step`
    "tools/coord/charmc-slot",  # build slots of the old -O2 HEAD builds
    # baselines that may only shrink (no ratchets: a lint lands with every violation fixed), run by the old compiler
    "tools/ratchet.py", "tools/ratchet.json", "tools/style_lint.py", "tools/style-lint-baseline.tsv",
    "tools/style-lint-allow.tsv",
    "bootstrap/verify.sh",  # the old compiler's own stage 2 == stage 3
    ".agents/skills/charmi-seed",  # the old seed's phase A / phase B
    # tests/unit modules that test the old compiler's sources or the tools above
    *(f"tests/unit/test_{name}.py" for name in (
        "affected", "ast_parens", "check_threads", "ratchet", "style_lint", "xcli_build", "bootstrap", "charmc_support", "ci_discover", "cli_flags", "codes",
        "core_layering", "dev_stamp", "diag_help_coverage", "dumps", "first_party_table", "irhash",
        "static_charmc_crypto", "toolchain_index", "wasm_place_local")),
    # stray binaries committed at the root by accident
    "h1", "h4", "h5", "m1", "m2", "m3", "q", "q2",
)

# The modules of `./x next X` named after their command (tools/xcli/next_X.py, tests/unit/test_xcli_next_X.py).
NEXT_MODULES = ("affected", "gate", "land", "reasons", "smoke")

# Moves after the tree's own: `./x next X` becomes `./x X`, so its modules lose the `next` in their names.
MOVED = (
    ("tools/xcli/next.py", "tools/xcli/compiler.py"),
    *((f"tools/xcli/next_{m}.py", f"tools/xcli/compiler_{m}.py") for m in NEXT_MODULES),
    ("tests/unit/test_xcli_next.py", "tests/unit/test_xcli_compiler.py"),
    *((f"tests/unit/test_xcli_next_{m}.py", f"tests/unit/test_xcli_compiler_{m}.py")
      for m in NEXT_MODULES),
    *((f"tests/unit/test_next_{m}.py", f"tests/unit/test_compiler_{m}.py") for m in ("source_checks", "own_paths")),
)

NEVER_REWRITTEN = (
    "docs/decisions/",  # history
    "tools/cutover.py",
    "bootstrap/charmc.wasm.txt",  # the frozen seed's manifest
    "third_party/patches/",
)

TEXT_SUFFIXES = (".py", ".sh", ".md", ".charmi", ".toml", ".json", ".jsonl", ".tsv", ".txt", ".ts", ".tla", ".cfg",
                 ".yml", ".yaml", ".h", ".c", ".cpp", ".lock", ".patch", ".cir", "")

SUBCOMMANDS = "check|build|test|corpus|lint|fmt|gate|selfhost|selfbuild|smoke|land"
CHARMI_VERBS = "build|run|test|check|fmt|bench|bindgen|lsp|doc|explain|code|lint|pkg|dump-syntax|cache"


class Rule:
    """One regex rewrite; `count` totals its replacements over the run."""

    def __init__(self, name: str, pattern: str, replacement, only: tuple[str, ...] = ()):
        self.name, self.regex, self.replacement, self.only = name, re.compile(pattern), replacement, only
        self.count = 0

    def applies_to(self, path: str) -> bool:
        return not self.only or path.startswith(self.only)

    def apply(self, text: str) -> str:
        new, n = self.regex.subn(self.replacement, text)
        self.count += n
        return new


RULES = (
    Rule("tree path", r"\bcharmc2/", f"{NEW_TREE}/"),
    Rule("sibling tree path", r"\.\./charmc2\b", f"../{NEW_TREE}"),
    Rule("binary path", r"\bbuild/next/charmc\b", "build/bin/charmi"),
    Rule("state path", r"\bbuild/next/", "build/compiler/"),
    Rule("./x next X", rf"\bx next ({SUBCOMMANDS})\b", r"x \1"),
    Rule("x(\"next\", X)", r"""(x\(|["']\./x["'],\s*)["']next["'],\s*""", r"\1", ("tools/", "tests/unit/")),
    Rule("next modules", rf"\bnext_({'|'.join(NEXT_MODULES)})\b", r"compiler_\1"),
    Rule("next module", r"\bxcli([. ]import |\.)next\b", r"xcli\1compiler"),
    Rule("xnext", r"\bxnext\b", "xcompiler"),
    Rule("next module files", r"\bxcli/next(_\w+)?\.py\b", r"xcli/compiler\1.py"),
    Rule("next test files", r"\btest_(xcli_)?next(_\w+)?\b", r"test_\1compiler\2"),
    Rule("std stamp", r"\bCHARMC2_STD_STAMP\b", "CHARMI_STD_STAMP"),
    Rule("test drivers' compiler", r"\b(charmc_binary|skip_without_charmc|REQUIRES_CHARMC|CHARMI_REQUIRE_CHARMC)\b",
         lambda m: m.group(1).replace("charmc", "charmi").replace("CHARMC", "CHARMI")),
    Rule("quoted tree", r"([\"'])charmc2\1", rf"\g<1>{NEW_TREE}\g<1>"),
    Rule("the charmc2", r"\b([Tt]he) charmc2\b", rf"\1 {NEW_TREE}"),
    Rule("charmc2 prose", r"(?<![\w/.-])charmc2(?![\w/-])", "charmi"),
    Rule("compiler messages", r"\"charmc: ", "\"charmi: ", (f"{NEW_TREE}/",)),
    Rule("charmc VERB", rf"\bcharmc ({CHARMI_VERBS})\b", r"charmi \1"),
    Rule("package name", r'name = "charmc-next"', 'name = "charmi"', (f"{NEW_TREE}/charmi.toml",)),
    Rule("bin name", r'(\[\[bin\]\]\nname = )"charmc"', r'\1"charmi"', (f"{NEW_TREE}/charmi.toml",)),
)


def listed_files() -> list[str]:
    """Tracked and untracked files that are not ignored (the same list under git and jj, which keep .gitignore)."""
    done = subprocess.run(["git", "-C", ROOT, "ls-files", "-co", "--exclude-standard", "-z"], capture_output=True,
                          check=True)
    return sorted(p for p in done.stdout.decode().split("\0") if p and os.path.isfile(os.path.join(ROOT, p)))


def rewritable(path: str) -> bool:
    if path.startswith(NEVER_REWRITTEN):
        return False
    return os.path.splitext(path)[1] in TEXT_SUFFIXES or os.path.basename(path) in ("Makefile", "x", ".gitignore")


def delete(dry_run: bool) -> list[str]:
    gone = [p for p in DELETED if os.path.lexists(os.path.join(ROOT, p))]
    if not dry_run:
        for p in gone:
            full = os.path.join(ROOT, p)
            shutil.rmtree(full) if os.path.isdir(full) and not os.path.islink(full) else os.remove(full)
    return gone


def after_cutover(path: str) -> str:
    """The path a file has once the tree and the modules have moved."""
    return dict(MOVED).get(path) or (NEW_TREE + path[len(OLD_TREE):] if path.startswith(OLD_TREE + "/") else path)


def move(dry_run: bool) -> None:
    if dry_run:
        return
    os.rename(os.path.join(ROOT, OLD_TREE), os.path.join(ROOT, NEW_TREE))
    for old, new in MOVED:
        if os.path.exists(os.path.join(ROOT, old)):  # a base older than the module has nothing to move
            os.rename(os.path.join(ROOT, old), os.path.join(ROOT, new))


def is_deleted(path: str) -> bool:
    return any(path == d or path.startswith(d + "/") for d in DELETED)


def rewrite(paths: list[str], dry_run: bool) -> list[str]:
    """Applies the rules to `paths`, listed before the move (a dry run reads them where they are)."""
    changed = []
    for listed in paths:
        path = after_cutover(listed)
        if is_deleted(listed) or not rewritable(path):
            continue
        full = os.path.join(ROOT, listed if dry_run else path)
        try:
            with open(full, encoding="utf-8") as f:
                text = f.read()
        except UnicodeDecodeError:
            continue  # a binary file
        new = text
        for rule in RULES:
            if rule.applies_to(path):
                new = rule.apply(new)
        if new != text:
            changed.append(path)
            if not dry_run:
                with open(full, "w", encoding="utf-8") as f:
                    f.write(new)
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    old, new = os.path.join(ROOT, OLD_TREE), os.path.join(ROOT, NEW_TREE)
    if not os.path.isdir(old) or os.path.exists(new):
        sys.exit(f"cutover: needs {OLD_TREE}/ and no {NEW_TREE}/ (already cut over?)")
    paths = listed_files()
    gone = delete(args.dry_run)
    move(args.dry_run)
    changed = rewrite(paths, args.dry_run)
    verb = "would move" if args.dry_run else "moved"
    print(f"{verb} {OLD_TREE}/ -> {NEW_TREE}/ and {len(MOVED)} files; deleted {len(gone)} paths; "
          f"rewrote {len(changed)} files")
    for rule in RULES:
        print(f"  {rule.count:6d}  {rule.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
