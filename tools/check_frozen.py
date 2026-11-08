"""charmi0 is frozen at the tag `charmi0-seed-1` (phase 8za item 4; docs/bootstrap.md).

    python3 -I tools/check_frozen.py [--table]

Walks `git log charmi0-seed-1..HEAD -- charmi0/` and fails a commit that
changes charmi0/ without the right trailer:

* a change outside charmi0/lsp/ and charmi0/fmt/ needs `Seed-fix: REASON`
  (a wrong-code or crash fix the seed build hits, or keeping it building);
* a change only inside lsp/ or fmt/ takes `Tooling-fix: REASON` or
  `Seed-fix: REASON`;
* a commit that touches both charmi0/ and charmc/ needs `Seed-fix`;
* a merge commit is checked by its first-parent diff; a rename into or out of
  charmi0/ counts as a charmi0/ change.

Uncommitted charmi0/ changes (`__pycache__/` ignored) are a WARN.  Without a
`.git` directory (a tarball) it WARNs and passes; without the tag (a shallow
or `--no-tags` clone) it fails with a hint, except under
CHARMI_SEED_TAG_PENDING=1, where it prints `seed: SKIP (no tag)`.

`--table` prints docs/bootstrap.md's Seed-fix table (one row per Seed-fix or
Tooling-fix commit: trailer, reason, subject); the check fails when the table
committed between the markers in docs/bootstrap.md differs from it.
Standard library only."""

from __future__ import annotations

import os
import subprocess
import sys

TAG = "charmi0-seed-1"
# CHARMI_FROZEN_ROOT: another checkout (the unit test's temporary repository).
ROOT = os.environ.get("CHARMI_FROZEN_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOC = os.path.join(ROOT, "docs", "bootstrap.md")
BEGIN = "<!-- seed-fix table (tools/check_frozen.py --table) -->"
END = "<!-- end seed-fix table -->"


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def is_tooling(path: str) -> bool:
    return path.startswith("charmi0/lsp/") or path.startswith("charmi0/fmt/")


def ignored(path: str) -> bool:
    return "__pycache__/" in path or path.endswith(".pyc")


def commit_paths(sha: str) -> list[str]:
    """Every path the commit changes against its first parent (both sides of
    a rename)."""
    p = git("diff", "--name-status", "-M", f"{sha}^1", sha)
    if p.returncode != 0:  # a root commit
        p = git("show", "--name-status", "-M", "--format=", sha)
    paths: list[str] = []
    for line in p.stdout.split("\n"):
        parts = line.split("\t")
        if len(parts) >= 2:
            paths += parts[1:]
    return paths


def trailers(sha: str) -> dict[str, str]:
    body = git("log", "-1", "--format=%B", sha).stdout
    out: dict[str, str] = {}
    for line in body.split("\n"):
        for key in ("Seed-fix", "Tooling-fix"):
            if line.startswith(key + ":"):
                out[key] = line[len(key) + 1:].strip()
    return out


def check_commit(sha: str) -> str:
    """"" when the commit is fine, else the reason it is not."""
    paths = [x for x in commit_paths(sha) if not ignored(x)]
    c0 = [x for x in paths if x.startswith("charmi0/")]
    if not c0:
        return ""
    t = trailers(sha)
    touches_charmc = any(x.startswith("charmc/") for x in paths)
    if touches_charmc:
        return "" if "Seed-fix" in t else "changes charmi0/ and charmc/ without a `Seed-fix:` trailer"
    if all(is_tooling(x) for x in c0):
        return "" if ("Seed-fix" in t or "Tooling-fix" in t) else \
            "changes charmi0/lsp/ or charmi0/fmt/ without a `Tooling-fix:` trailer"
    return "" if "Seed-fix" in t else "changes the frozen charmi0/ without a `Seed-fix:` trailer"


def table_rows() -> list[str]:
    p = git("log", "--reverse", "--format=%H", f"{TAG}..HEAD", "--", "charmi0/")
    rows: list[str] = []
    for sha in p.stdout.split():
        t = trailers(sha)
        subject = git("log", "-1", "--format=%s", sha).stdout.strip()
        for key in ("Seed-fix", "Tooling-fix"):
            if key in t:
                rows.append(f"| {key} | {t[key]} | {subject} |")
    return rows


def table_text() -> str:
    rows = table_rows()
    head = "| trailer | reason | commit |\n|---|---|---|\n"
    if not rows:
        return head + "| (none yet) | | |\n"
    return head + "\n".join(rows) + "\n"


def committed_table() -> str | None:
    if not os.path.exists(DOC):
        return None
    with open(DOC, encoding="utf-8") as f:
        text = f.read()
    if BEGIN not in text or END not in text:
        return None
    return text[text.index(BEGIN) + len(BEGIN):text.index(END)].strip("\n") + "\n"


def main(argv: list[str]) -> int:
    if not os.path.isdir(os.path.join(ROOT, ".git")) and not os.path.isfile(os.path.join(ROOT, ".git")):
        print("check_frozen: WARN: no .git (a tarball?); skipped")
        return 0
    if git("rev-parse", "-q", "--verify", f"refs/tags/{TAG}").returncode != 0:
        if os.environ.get("CHARMI_SEED_TAG_PENDING") == "1":
            print("seed: SKIP (no tag)")
            return 0
        print(f"check_frozen: FAIL: no tag {TAG} (a shallow or --no-tags clone?); run `git fetch --tags`")
        return 1
    if "--table" in argv:
        sys.stdout.write(table_text())
        return 0
    bad = 0
    shas = git("log", "--first-parent", "--format=%H", f"{TAG}..HEAD").stdout.split()
    for sha in shas:
        why = check_commit(sha)
        if why:
            subject = git("log", "-1", "--format=%s", sha).stdout.strip()
            print(f"check_frozen: FAIL: {sha[:10]} {subject}: {why}")
            bad += 1
    status = git("status", "--porcelain", "--", "charmi0/").stdout
    dirty = [x[3:] for x in status.split("\n") if x.strip() and not ignored(x[3:])]
    if dirty:
        kind = "Tooling-fix" if all(is_tooling(x) for x in dirty) else "Seed-fix"
        print(f"check_frozen: WARN: uncommitted charmi0/ changes need a `{kind}:` trailer: {', '.join(dirty)}")
    want = table_text()
    have = committed_table()
    if have is not None and have != want:
        print("check_frozen: FAIL: the Seed-fix table in docs/bootstrap.md is stale; regenerate it with"
              " `python3 -I tools/check_frozen.py --table`")
        bad += 1
    if bad:
        return 1
    print(f"check_frozen: ok ({len(shas)} commits since {TAG})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
