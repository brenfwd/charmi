"""Codemod for decisions coerce-container-slice: `f(xs.as_slice())` -> `f(&xs)`.

A `List(T)` or `String` passed where a `[]T` is expected no longer needs `.as_slice()`.  Text alone cannot tell
whether `xs` is a `List` (`&xs`) or already a `&List` (`xs`), or whether the parameter takes a slice at all, so each
call-argument site is tried in turn against the compiler: `&base`, then `base`, then left as it was.  A site moves
on when `charmc check` reports an error on its line that the file did not have before.  A package's files are
converted together (one check per round for the package); files that still have new errors after the last round
are restored whole.

Format-string calls are skipped (a `{}` argument takes any type, so `&xs` would print the list, not its slice), as
are `Some(..)` / `Ok(..)` / `Err(..)` payloads (no expected slice type).

    ./x run -- uv run python tools/codemods/coerce_container_slice.py --charmc build/dev/charmc tests/run examples
"""

import argparse
import concurrent.futures
import pathlib
import re
import subprocess

SITE = re.compile(r"(?<=[(,])(\s*)([A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)*)\.as_slice\(\)(?=\s*[,)])")
SKIP_LINE = re.compile(r'"[^"]*\{[^"]*\}|\b(?:Some|Ok|Err)\(\s*[\w.]+\.as_slice\(\)\s*\)')
ERROR_LINE = re.compile(r"^(?P<path>[^:\s]+\.charmi):(?P<line>\d+):\d+: error")

AMP, BARE, ORIGINAL = 0, 1, 2


class Site:
    def __init__(self, line: int, start: int, end: int, lead: str, base: str):
        self.line, self.start, self.end, self.lead, self.base = line, start, end, lead, base
        self.state = AMP

    def text(self) -> str:
        body = {AMP: "&" + self.base, BARE: self.base, ORIGINAL: self.base + ".as_slice()"}[self.state]
        return self.lead + body


def find_sites(lines: list[str]) -> list[Site]:
    sites = []
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith("//") or SKIP_LINE.search(ln):
            continue
        for m in SITE.finditer(ln):
            sites.append(Site(i, m.start(), m.end(), m.group(1), m.group(2)))
    return sites


def render(lines: list[str], sites: list[Site]) -> str:
    out = list(lines)
    by_line: dict[int, list[Site]] = {}
    for s in sites:
        by_line.setdefault(s.line, []).append(s)
    for i, ss in by_line.items():
        ln = lines[i]
        for s in sorted(ss, key=lambda s: s.start, reverse=True):
            ln = ln[: s.start] + s.text() + ln[s.end :]
        out[i] = ln
    return "".join(out)


def unit_of(path: pathlib.Path) -> tuple[pathlib.Path, list[str]]:
    """The directory and arguments `charmc check` runs with: a package's root, or the single file."""
    for parent in path.parents:
        if (parent / "charmi.toml").exists():
            return parent, []
        if parent.name in ("run", "test", "by-example"):
            break
    return path.parent, [path.name]


# `check` skips `test` blocks (a `wire.Out` has an `as_slice()` too, and a test of it then fails); `--test` checks
# them with `charmc test --list`, which compiles the tests and runs none.
CHECK = ["check"]

UNLOCATED = -1  # the check failed with no error on a line of the file


def error_lines(charmc: str, files: list[pathlib.Path]) -> dict[pathlib.Path, set[int]] | None:
    """The 0-based lines with errors, per file of `files` (one check unit: a package or one file)."""
    cwd, args = unit_of(files[0])
    try:
        p = subprocess.run(
            [charmc, *CHECK, *args, "--error-format=short"],
            cwd=cwd, capture_output=True, text=True, timeout=900,
        )
    except subprocess.TimeoutExpired:
        return None
    out: dict[pathlib.Path, set[int]] = {f.resolve(): set() for f in files}
    located = False
    for ln in (p.stdout + p.stderr).splitlines():
        m = ERROR_LINE.match(ln)
        if m:
            located = True
            key = (cwd / m.group("path")).resolve()
            if key in out:
                out[key].add(int(m.group("line")) - 1)
    if p.returncode != 0 and not located:
        for lines in out.values():
            lines.add(UNLOCATED)
    return out


def convert_group(charmc: str, files: list[pathlib.Path]) -> list[tuple[pathlib.Path, int]]:
    """Converts one check unit's files together; per file, the sites converted, or -1 when restored."""
    originals = {f.resolve(): f.read_text() for f in files}
    lines = {k: t.splitlines(keepends=True) for k, t in originals.items()}
    sites = {k: find_sites(ls) for k, ls in lines.items()}
    sites = {k: ss for k, ss in sites.items() if ss}
    if not sites:
        return []
    before = error_lines(charmc, files)
    if before is None:
        return []
    new: dict[pathlib.Path, set[int]] = {}
    for _round in range(3):
        for k, ss in sites.items():
            k.write_text(render(lines[k], ss))
        errs = error_lines(charmc, files)
        if errs is None:
            break
        new = {k: errs[k] - before[k] for k in sites if errs[k] - before[k]}
        moved = False
        for k, lns in new.items():
            for s in sites[k]:
                if s.line in lns and s.state != ORIGINAL:
                    s.state += 1
                    moved = True
        if not new or not moved:
            break
    result = []
    for k, ss in sites.items():
        if errs is None or k in new or (new and not moved and any(UNLOCATED in v for v in new.values())):
            k.write_text(originals[k])
            result.append((k, -1))
        else:
            result.append((k, sum(1 for s in ss if s.state != ORIGINAL)))
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--charmc", required=True)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--test", action="store_true", help="also check `test` blocks (charmc test --list)")
    ap.add_argument("roots", nargs="+")
    a = ap.parse_args()
    if a.test:
        CHECK[:] = ["test", "--list"]
    charmc = str(pathlib.Path(a.charmc).resolve())
    files = [f for r in a.roots for f in sorted(pathlib.Path(r).rglob("*.charmi")) if ".as_slice()" in f.read_text()]
    # Files of one package are checked together.
    groups: dict[pathlib.Path, list[pathlib.Path]] = {}
    for f in files:
        cwd, args = unit_of(f)
        groups.setdefault(cwd if not args else f, []).append(f)

    total, restored = 0, []
    with concurrent.futures.ThreadPoolExecutor(a.jobs) as ex:
        for res in ex.map(lambda fs: convert_group(charmc, fs), groups.values()):
            for f, n in res:
                if n < 0:
                    restored.append(f)
                else:
                    total += n
    print(f"converted {total} sites in {len(files)} files; restored {len(restored)} files")
    for f in restored:
        print(f"  restored {f}")


if __name__ == "__main__":
    main()
