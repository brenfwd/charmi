"""`./x land BOOKMARK... [--dry-run]`: land lane bookmarks onto `rewrite` in one merge and one gate run.

Run it from a landing workspace whose working copy is empty (`jj workspace add ../rw-land`), through a gate slot
(`~/w19/gate-slot ./x land ...`).  It fetches; merges every bookmark onto rewrite@origin in one commit
(`jj new rewrite@origin B...`), stopping with the conflicted files and the bookmarks that touch each; runs the
stages once (prepare, which builds the merged compiler; then its own uncached build and run of the package's tests
beside lint, fmt, preflight and tests/unit; then the self-build, the smoke run of the self-built binary, and the corpus,
in which no case that passed at the last landing may fail); and when a stage fails,
re-merges halves of the bookmarks to find the culprit(s) and lands the rest.  It writes
build/compiler/land-verdict.json (stages, test counts, a result per bookmark) after every run, dry or not.

On green, the merge is described with a `Gate:` line from the verdict, `rewrite` moves to it and is pushed.  It
refuses to move `rewrite` anywhere but forward from rewrite@origin as fetched again just before the push, and
refuses a conflicted commit.  `--dry-run` does everything but describe, move and push."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field

TRUNK = "rewrite"
REMOTE = "origin"
TRAILER = "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
VERDICT = os.path.join("build", "compiler", "land-verdict.json")
LOG_DIR = os.path.join("build", "compiler", "land")
USAGE = "usage: ./x land BOOKMARK... [--dry-run] [--workspace DIR]"

# Each stage: its name and command (run from the landing workspace's root, with its own `./x`).  The FIRST stages run
# in order: nothing else is worth running when the merge does not compile, and `prepare` makes build/bin/charmi (at -O2:
# every later stage runs it) and target/embedded-std before the side-by-side builds read them.  The rest run side by side.
FIRST = (("prepare", ["./x", "build", "--optimized"]),)
BESIDE = (
    # The whole package's tests, compiled and run by the merged compiler itself (build/bin/charmi), uncached.
    ("test", ["./x", "test"]),
    ("lint", ["./x", "lint"]),
    ("fmt", ["./x", "fmt"]),
    ("preflight", ["./x", "preflight"]),
    # Every module of tests/unit: the tools, the docs against the tree, and the end-to-end tests of the built binary.
    ("unit", ["uv", "run", "python", "tests/run_unit.py"]),
)
# Stage 1 of the self-host: the merged charmi builds charmi, uncached, with no diagnostic (compiler_gate).  Not beside
# `test`: the two together take more memory than the 8 GB the landing's scope has.
SELFBUILD = ("selfbuild", ["./x", "selfbuild"])
# After the self-build, whose binary it runs (compiler_smoke): the binary as a user runs it, from outside the repository.
SMOKE = ("smoke", ["./x", "smoke"])
# The corpus against its results at the last landing from this workspace (CORPUS_TIP, build output that `publish` writes;
# the first run has nothing to compare with).
CORPUS = "corpus"
CORPUS_LAST = os.path.join("build", "corpus", "last.log")  # compiler.LAST_LOG, from the workspace's root
CORPUS_TIP = os.path.join("build", "compiler", "corpus-tip.log")
AFTER = (SELFBUILD, SMOKE, (CORPUS, ["./x", "corpus", "--no-regressions", CORPUS_TIP]))
# The stages that run tests: exit 0 without a `test result:` line is a crash, never a pass.
TEST_STAGES = ("test", "selftest")
TEST_RESULT = re.compile(r"test result: \w+\. (?P<passed>\d+) passed; (?P<failed>\d+) failed;"
                         r"(?: (?P<skipped>\d+) skipped;)? (?P<filtered>\d+) filtered out")

LANDED, CULPRIT, CONFLICT, NOT_LANDED = "landed", "culprit", "conflict", "not landed"


class LandError(Exception):
    """A refusal: the run stops, says why, and moves nothing."""


@dataclass
class Stage:
    name: str
    status: int
    seconds: float
    log: str


@dataclass
class Attempt:
    """One merge of some bookmarks onto the base and its stage results."""
    bookmarks: list[str]
    change: str = ""  # the merge's jj change id (its commit id changes when the working copy is snapshot)
    conflicts: dict[str, list[str]] = field(default_factory=dict)  # file -> bookmarks that change it
    stages: list[Stage] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def green(self) -> bool:
        return not self.conflicts and bool(self.stages) and all(s.status == 0 for s in self.stages)


class Repo:
    """The jj commands the landing uses, run in one workspace."""

    def __init__(self, root: str):
        self.root = root

    def jj(self, *argv: str) -> str:
        done = subprocess.run(["jj", "--no-pager", *argv], cwd=self.root, capture_output=True, text=True,
                              check=False)
        if done.returncode:
            raise LandError(f"jj {' '.join(argv)} failed:\n{done.stderr.strip()}")
        return done.stdout

    def change_of(self, rev: str) -> str:
        return self.jj("log", "--no-graph", "-r", rev, "-T", 'change_id ++ "\\n"').strip()

    def own_changes(self, rev: str) -> list[str]:
        """Files a commit changes beyond the merge of its parents (none for a clean landing merge)."""
        return self.jj("diff", "--name-only", "-r", rev).split()

    def commit_of(self, rev: str) -> str:
        return self.jj("log", "--no-graph", "-r", rev, "-T", 'commit_id ++ "\\n"').strip()

    def resolve_bookmark(self, name: str) -> str:
        """The bookmark's pushed head (`NAME@origin`), else its local one; an error when the two differ."""
        pushed = self.commit_of(f'remote_bookmarks(exact:"{name}", remote=exact:"{REMOTE}")')
        local = self.commit_of(f'bookmarks(exact:"{name}")')
        if not (pushed or local):
            raise LandError(f"no bookmark {name!r} (neither {name}@{REMOTE} nor a local one)")
        if pushed and local and pushed != local:
            raise LandError(f"{name} is {local[:12]} here and {pushed[:12]} at {REMOTE}: push it, or take another name "
                            "if an old bookmark has this one")
        return pushed or local

    def is_ancestor(self, older: str, newer: str) -> bool:
        return bool(self.jj("log", "--no-graph", "-r", f"{older} & ::{newer}", "-T", "commit_id").strip())

    def has_conflict(self, rev: str) -> bool:
        return bool(self.jj("log", "--no-graph", "-r", f"({rev}) & conflicts()", "-T", "commit_id").strip())

    def conflicted_ancestors(self, base: str, head: str) -> list[str]:
        out = self.jj("log", "--no-graph", "-r", f"({base}..{head}) & conflicts()", "-T", 'commit_id.short() ++ "\\n"')
        return out.split()

    def changed_files(self, base: str, head: str) -> set[str]:
        out = self.jj("diff", "--name-only", "--from", f"fork_point({base} | {head})", "--to", head)
        return set(out.split())

    def conflicted_files(self) -> list[str]:
        done = subprocess.run(["jj", "--no-pager", "resolve", "--list"], cwd=self.root, capture_output=True, text=True,
                              check=False)
        return sorted(line.split()[0] for line in done.stdout.splitlines() if line.strip())

    def working_copy_empty(self) -> bool:
        return self.jj("log", "--no-graph", "-r", "@", "-T", 'if(empty, "empty")').strip() == "empty"


def run_stage(root: str, name: str, argv: list[str], log_dir: str) -> Stage:
    log = os.path.join(log_dir, name + ".log")
    started = time.monotonic()
    with open(log, "w", encoding="utf-8") as out:
        status = subprocess.run(argv, cwd=root, stdout=out, stderr=subprocess.STDOUT, check=False).returncode
    return Stage(name, status, round(time.monotonic() - started, 1), os.path.relpath(log, root))


def test_counts(log: str) -> dict[str, int]:
    """passed / failed / skipped / filtered summed over every `test result:` line of a test log, and `results`:
    how many such lines there were (none means the run ended without its summary: a crash)."""
    totals = {"passed": 0, "failed": 0, "skipped": 0, "filtered": 0, "results": 0}
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return totals
    for m in TEST_RESULT.finditer(text):
        for key, value in m.groupdict().items():
            totals[key] += int(value or 0)
        totals["results"] += 1
    return totals


class Lander:
    def __init__(self, repo: Repo, first: tuple | None = None, beside: tuple | None = None, after: tuple | None = None):
        """`first`: the stages run in order before the `beside` ones, which run side by side; `after` run in order
        when every `beside` stage passed."""
        self.repo, self.first, self.beside = repo, first or FIRST, beside or BESIDE
        self.after = after if after is not None else AFTER if first is None and beside is None else ()
        self.attempts: list[Attempt] = []
        self.base = ""
        self.heads: dict[str, str] = {}

    def try_merge(self, bookmarks: list[str], run_stages: bool = True) -> Attempt:
        attempt = Attempt(sorted(bookmarks))
        self.attempts.append(attempt)
        parents = " | ".join([self.base, *(self.heads[b] for b in attempt.bookmarks)])
        self.repo.jj("new", f"heads({parents})", "-m", "land: " + ", ".join(attempt.bookmarks))
        attempt.change = self.repo.change_of("@")
        if self.repo.has_conflict("@"):
            attempt.conflicts = self.owners(self.repo.conflicted_files(), attempt.bookmarks)
            return attempt
        if run_stages:
            self.stages(attempt)
        return attempt

    def owners(self, files: list[str], bookmarks: list[str]) -> dict[str, list[str]]:
        touched = {b: self.repo.changed_files(self.base, self.heads[b]) for b in bookmarks}
        return {f: [b for b in bookmarks if f in touched[b]] for f in files}

    def stages(self, attempt: Attempt) -> None:
        log_dir = os.path.join(self.repo.root, LOG_DIR, attempt.change[:12])
        os.makedirs(log_dir, exist_ok=True)
        for name, argv in self.first:
            attempt.stages.append(run_stage(self.repo.root, name, argv, log_dir))
            if attempt.stages[-1].status:
                break
        else:
            with ThreadPoolExecutor(len(self.beside)) as pool:
                attempt.stages += pool.map(lambda s: run_stage(self.repo.root, s[0], s[1], log_dir), self.beside)
            for name, argv in self.after:
                if any(s.status for s in attempt.stages):
                    break
                if name == CORPUS:
                    self.corpus_tip()
                attempt.stages.append(run_stage(self.repo.root, name, argv, log_dir))
                if name == CORPUS and attempt.stages[-1].status == 0:
                    shutil.copyfile(os.path.join(self.repo.root, CORPUS_LAST), self.corpus_results(attempt))
        stray = self.repo.own_changes("@")
        if stray:  # a stage wrote files git does not ignore: they would land inside the merge
            attempt.stages.append(Stage("clean-tree", 1, 0.0, "stages wrote unignored files: " + ", ".join(stray)))
        for test in [s for s in attempt.stages if s.name in TEST_STAGES]:
            counts = test_counts(os.path.join(self.repo.root, test.log))
            if test.name == "test":
                attempt.counts = counts
            if test.status == 0 and not counts["results"]:
                test.status = 1
                attempt.stages.append(Stage(f"{test.name}-summary", 1, 0.0, f"no `test result:` line in {test.log}"))

    def corpus_results(self, attempt: Attempt) -> str:
        """Where the attempt's verdict per corpus case is kept, until `publish` makes it the tip's."""
        return os.path.join(self.repo.root, LOG_DIR, attempt.change[:12], "corpus-results.log")

    def corpus_tip(self) -> None:
        """Makes CORPUS_TIP exist: empty (no case passed yet) before the first landing with a corpus stage."""
        path = os.path.join(self.repo.root, CORPUS_TIP)
        if not os.path.exists(path):
            print(f"x land: no corpus results of the tip ({CORPUS_TIP}): this run records them, it cannot compare")
            with open(path, "w", encoding="utf-8"):
                pass

    def record_corpus(self, attempt: Attempt) -> None:
        """The landed attempt's corpus results are the tip's from now on."""
        results = self.corpus_results(attempt)
        if os.path.exists(results):
            shutil.copyfile(results, os.path.join(self.repo.root, CORPUS_TIP))

    def give_back(self, attempt: Attempt) -> None:
        """Drops an attempt's merge (the workspace moves to a new empty commit on its parents)."""
        self.repo.jj("abandon", attempt.change)

    def landable(self, bookmarks: list[str], first: Attempt | None = None) -> Attempt | None:
        """The green attempt over the largest set of `bookmarks` found green together: the whole set, else halves
        searched recursively and recombined (halves green alone but red together keep the first half).  Red
        attempts are dropped at once; a green one is kept until a larger green set replaces it."""
        attempt = first or self.try_merge(bookmarks)
        if attempt.green:
            return attempt
        self.give_back(attempt)
        if len(bookmarks) == 1:
            return None
        half = len(bookmarks) // 2
        left, right = self.landable(bookmarks[:half]), self.landable(bookmarks[half:])
        if not (left and right):
            return left or right
        both = self.try_merge(left.bookmarks + right.bookmarks)
        if both.green:
            self.give_back(left)
            self.give_back(right)
            return both
        self.give_back(both)
        self.give_back(right)
        return left


def gate_line(attempt: Attempt) -> str:
    parts = [f"{s.name} {'ok' if s.status == 0 else 'FAILED'}" for s in attempt.stages]
    if attempt.counts:
        c = attempt.counts
        parts.append(f"tests {c['passed']} passed, {c['failed']} failed, {c['skipped']} skipped (uncached)")
    return "Gate: " + "; ".join(parts)


def results(lander: Lander, bookmarks: list[str], landed: list[str]) -> dict[str, str]:
    out = {}
    for b in bookmarks:
        if b in landed:
            out[b] = LANDED
        elif any(b in a.bookmarks and a.conflicts for a in lander.attempts):
            out[b] = CONFLICT
        elif any(a.bookmarks == [b] and not a.green for a in lander.attempts):
            out[b] = CULPRIT
        else:
            out[b] = NOT_LANDED
    return out


def write_verdict(root: str, verdict: dict) -> str:
    path = os.path.join(root, VERDICT)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(verdict, f, indent=2, sort_keys=True)
        f.write("\n")
    return path


def verdict_of(lander: Lander, bookmarks: list[str], landed: list[str], dry_run: bool, pushed: str) -> dict:
    final = next((a for a in reversed(lander.attempts) if a.green and a.bookmarks == sorted(landed)), None)
    return {
        "base": lander.base,
        "dry_run": dry_run,
        "pushed": pushed,
        "merge": final.change if final else "",
        "gate": gate_line(final) if final else "",
        "counts": final.counts if final else {},
        "bookmarks": {b: {"commit": lander.heads.get(b, ""), "result": r}
                      for b, r in results(lander, bookmarks, landed).items()},
        "attempts": [{**asdict(a), "green": a.green} for a in lander.attempts],
    }


def land(repo: Repo, bookmarks: list[str], dry_run: bool, lander: Lander | None = None) -> tuple[int, dict]:
    lander = lander or Lander(repo)
    if not repo.working_copy_empty():
        raise LandError("the working copy has changes: run from a landing workspace whose @ is empty "
                        "(`jj workspace add ../rw-land -r rewrite@origin`)")
    repo.jj("git", "fetch", "--remote", REMOTE)
    lander.base = repo.commit_of(f"{TRUNK}@{REMOTE}")
    for b in bookmarks:
        lander.heads[b] = repo.resolve_bookmark(b)
        if repo.is_ancestor(lander.heads[b], lander.base):
            raise LandError(f"{b} ({lander.heads[b][:12]}) is already in {TRUNK}: nothing to land")
        bad = repo.conflicted_ancestors(lander.base, lander.heads[b])
        if bad:
            raise LandError(f"{b} holds conflicted commits ({', '.join(bad)}): resolve them in the lane first")
    first = lander.try_merge(bookmarks)
    if first.conflicts:
        lander.give_back(first)
        verdict = verdict_of(lander, bookmarks, [], dry_run, "")
        print("x land: the merge conflicts; nothing landed")
        for path, owners in sorted(first.conflicts.items()):
            print(f"  {path}: {', '.join(owners) or '(no bookmark changes it alone)'}")
        print(f"x land: verdict {write_verdict(repo.root, verdict)}")
        return 1, verdict
    final = lander.landable(bookmarks, first)
    landed = final.bookmarks if final else []
    pushed = ""
    if final:
        refuse_rewritten(repo, lander, final)
        repo.jj("edit", final.change)
        if not dry_run:
            pushed = publish(repo, final, lander.base, landed)
            lander.record_corpus(final)
    verdict = verdict_of(lander, bookmarks, landed, dry_run, pushed)
    path = write_verdict(repo.root, verdict)
    for b, entry in verdict["bookmarks"].items():
        print(f"  {b}: {entry['result']}")
    print(verdict["gate"] or "x land: nothing is green; nothing landed")
    print(f"x land: {'pushed ' + pushed if pushed else 'dry run, nothing pushed' if dry_run else 'nothing pushed'}"
          f"; verdict {path}")
    return (0 if set(landed) == set(bookmarks) else 1), verdict


def refuse_rewritten(repo: Repo, lander: Lander, final: Attempt) -> None:
    """Raises when a landed bookmark's commit is no longer under the green merge: its lane amended a commit it had
    pushed, jj rebased the merge onto the new one, and the stages ran on the files of the old one."""
    rewritten = [b for b in final.bookmarks if not repo.is_ancestor(lander.heads[b], final.change)]
    if rewritten:
        raise LandError(f"{', '.join(rewritten)} changed during the run (a commit the stages ran on was amended): "
                        "nothing landed; push the lane again and run again")


def publish(repo: Repo, final: Attempt, base: str, landed: list[str]) -> str:
    """Describes the green merge (@) with its Gate line and moves `rewrite` forward to it, then pushes."""
    if repo.has_conflict("@"):
        raise LandError("refusing to land a conflicted commit")
    repo.jj("git", "fetch", "--remote", REMOTE)
    now = repo.commit_of(f"{TRUNK}@{REMOTE}")
    if now != base or not repo.is_ancestor(now, "@"):
        raise LandError(f"{TRUNK}@{REMOTE} moved during the run ({base[:12]} -> {now[:12]}): "
                        "not a fast-forward; run again")
    message = (f"Land {', '.join(landed)} onto {TRUNK}\n\n{gate_line(final)}\n\n{TRAILER}\n")
    repo.jj("describe", "-r", "@", "-m", message)
    commit = repo.commit_of("@")
    repo.jj("bookmark", "set", TRUNK, "-r", commit)  # refuses a backwards move without --allow-backwards
    repo.jj("git", "push", "--remote", REMOTE, "-b", TRUNK)
    repo.jj("new", commit)  # the workspace stays empty on top of the landing
    return commit


def main(argv: list[str], root: str) -> int:
    """`root` is this checkout; `--workspace DIR` lands from another (the landing workspace), so a newer copy of
    this tool can drive a workspace that does not have it yet."""
    rest = list(argv)
    if "--workspace" in rest:
        at = rest.index("--workspace")
        if at + 1 >= len(rest):
            print(USAGE, file=sys.stderr)
            return 2
        root = os.path.abspath(rest[at + 1])
        del rest[at:at + 2]
    dry_run = "--dry-run" in rest
    bookmarks = [a for a in rest if a != "--dry-run"]
    if not bookmarks or any(b.startswith("-") for b in bookmarks):
        print(USAGE, file=sys.stderr)
        return 2
    if len(set(bookmarks)) != len(bookmarks):
        print("x land: a bookmark is named twice", file=sys.stderr)
        return 2
    try:
        return land(Repo(root), bookmarks, dry_run)[0]
    except LandError as e:
        print(f"x land: {e}", file=sys.stderr)
        return 1
