#!/usr/bin/env python3
"""One VCS helper for every Charmi script: the same calls work in a git checkout and in a jj (Jujutsu) checkout.

Detection: jj when the checkout root (the nearest directory with `.jj/` or `.git`) has `.jj/` and `jj` is on PATH,
else git.  `CHARMI_VCS=git|jj` overrides it.  A jj repository must be colocated (`jj git init --colocate`): the
`.git` directory stays, so read-only git plumbing (`merge-base`, `cherry`, `cat-file`, `merge-tree`, `rev-list`,
`for-each-ref`, `log`, `diff A B`) keeps working through `git()`, which in a jj workspace (no `.git` of its own)
runs against the main checkout's git directory with no work tree.  git underneath is for READ-ONLY plumbing:
every mutation in jj mode (commit, bookmark move, workspace, fetch, push, merge, rebase, fast-forward) is a jj
command, used the jj way: a lane's workspace is described first (`worktree_add(intent=...)`), no operation needs a
clean tree or a stash, merges are `jj new A B -m` (one two-parent merge per lane), and a conflict never aborts:
the conflicted change is kept and `conflicts()` lists it for a resolve task.  `undo()` / `op_log()` recover.

Scratch checkouts a tool owns outright and only reads master in (master-ci's, seed_step's) are git worktrees in
both modes (`git_worktree_add`).  The queue runner's are colocated jj clones of their own (`runner_clone`): it
builds batches with jj there and keeps git for resets and pushes (docs/tooling.md "Git or jj").

jj facts relied on: a colocated git HEAD is detached; bookmarks never advance by themselves (`commit` moves the
workspace's bookmark); jj runs no git hooks, so `commit` and `merge` check the message themselves (no
`Claude-Session:` trailer, tools/session_trailer.py).  Read-only jj queries use --ignore-working-copy (no snapshot).

Python: `import vcs` (tools/ on sys.path).  Shell: `. tools/coord/vcs.sh` for the `vcs` function, or
`python3 tools/vcs.py OP [ARGS] [-C DIR]` (`vcs.py help` lists the operations).  Standard library only.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time


KINDS = ("git", "jj")
BRANCH_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")  # one plain branch: no refspec, glob, option or `--all`
HEAD_REF = re.compile(r"^HEAD(?=$|[\^~:@])")  # `HEAD`, `HEAD^`, `HEAD~2`, `HEAD:path`
HEAD_IN_ARG = re.compile(r"(?:(?<=^)|(?<=\.\.)|(?<=\.\.\.))HEAD(?=$|[\^~:@.])")  # also `A..HEAD`, `HEAD...B`


class VcsError(RuntimeError):
    """A VCS operation failed; the message carries the tool's stderr."""


STOP_GRACE_SECONDS = 15


def stop_group(proc: subprocess.Popen, grace: float = STOP_GRACE_SECONDS) -> None:
    """Stop `proc` (which leads its own session) and its group: SIGTERM, then SIGKILL after `grace` seconds.  git
    and jj remove their lock files on SIGTERM; a SIGKILL mid-write leaves packed-refs.lock behind (2026-12-07)."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.communicate(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.communicate()


def _run(argv: list[str], cwd: str | None = None, check: bool = True, input: str | None = None,
         timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True)
    try:
        out, err = proc.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired:
        stop_group(proc)
        raise
    done = subprocess.CompletedProcess(argv, proc.returncode, out, err)
    if check and done.returncode != 0:
        raise VcsError(f"{' '.join(argv[:4])}...: {done.stderr.strip() or done.stdout.strip()}")
    return done


def _jj(cwd: str, *argv: str, check: bool = True, read_only: bool = False) -> subprocess.CompletedProcess[str]:
    flags = ["--ignore-working-copy"] if read_only else []
    return _run(["jj", "-R", root(cwd), "--no-pager", "--color=never", *flags, *argv], cwd=cwd, check=check)


def _find_root(cwd: str) -> str:
    d = os.path.realpath(cwd)
    while True:
        if os.path.exists(os.path.join(d, ".jj")) or os.path.exists(os.path.join(d, ".git")):
            return d
        if d == os.path.dirname(d):
            raise VcsError(f"not inside a repository: {cwd}")
        d = os.path.dirname(d)


def _jj_root(cwd: str) -> str | None:
    d = os.path.realpath(cwd)
    while True:
        if os.path.isdir(os.path.join(d, ".jj")):
            return d
        if d == os.path.dirname(d):
            return None
        d = os.path.dirname(d)


def kind(cwd: str = ".") -> str:
    """`git` or `jj` for the checkout holding `cwd`."""
    forced = os.environ.get("CHARMI_VCS", "")
    if forced:
        if forced not in KINDS:
            raise VcsError(f"CHARMI_VCS must be git or jj, not {forced!r}")
        return forced
    try:
        top = _find_root(cwd)
    except VcsError:
        return "git"  # outside any repository git reports the error itself
    return "jj" if os.path.isdir(os.path.join(top, ".jj")) and shutil.which("jj") else "git"


def root(cwd: str = ".") -> str:
    """The top of the checkout (worktree or workspace) holding `cwd`."""
    if kind(cwd) == "jj":
        top = _jj_root(cwd)
        if top is None:
            raise VcsError(f"CHARMI_VCS=jj but no .jj/ above {cwd}")
        return top
    return _run(["git", "-C", cwd, "rev-parse", "--show-toplevel"]).stdout.strip()


def main_checkout(cwd: str = ".") -> str:
    """The main checkout (the one holding the repository) of the worktree or workspace at `cwd`."""
    if kind(cwd) == "jj":
        top = root(cwd)
        repo = os.path.join(top, ".jj", "repo")
        if os.path.isdir(repo):
            return top
        with open(repo, encoding="utf-8") as f:  # a secondary workspace: .jj/repo is a file naming the repo dir
            target = f.read().strip()
        target = target if os.path.isabs(target) else os.path.join(top, ".jj", target)
        return os.path.realpath(os.path.join(target, "..", ".."))
    return os.path.dirname(git_dir(cwd))


def git_dir(cwd: str = ".") -> str:
    """The shared git directory (a colocated jj repo's `.git`)."""
    if kind(cwd) == "jj":
        d = os.path.join(main_checkout(cwd), ".git")
        if not os.path.isdir(d):
            raise VcsError(f"{main_checkout(cwd)} is a jj repo without a colocated .git (jj git init --colocate)")
        return d
    return _run(["git", "-C", cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"]).stdout.strip()


def _plain_git(cwd: str) -> bool:
    """Whether `git` runs as usual in `cwd`: git mode, or a directory with its own .git (a colocated main checkout
    or a tool's git worktree) inside a jj repo."""
    return kind(cwd) == "git" or os.path.exists(os.path.join(_find_root(cwd), ".git"))


def git(cwd: str, *argv: str, check: bool = False, input: str | None = None,
        timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    """`git ARGV` in `cwd`: exactly that in git mode.  In a jj workspace (no .git of its own) it runs against the
    shared git directory with no work tree: read-only plumbing only, with `HEAD` in an argument (`HEAD`, `HEAD^`,
    `A..HEAD`, `HEAD:path`) replaced by the workspace's head commit."""
    if _plain_git(cwd):
        return _run(["git", *argv], cwd=cwd, check=check, input=input, timeout=timeout)
    if any(HEAD_IN_ARG.search(a) for a in argv):  # HEAD of the shared .git is not this workspace's: substitute it
        sha = head(cwd)
        argv = tuple(HEAD_IN_ARG.sub(sha, a) for a in argv)
    return _run(["git", f"--git-dir={git_dir(cwd)}", *argv], cwd=cwd, check=check, input=input, timeout=timeout)


def head(cwd: str = ".") -> str:
    """The checkout's last commit (git HEAD).  jj: `@` when it has a description, else its parent (the working
    copy's own changes are not committed yet, as in git)."""
    if kind(cwd) == "git":
        return _run(["git", "rev-parse", "HEAD"], cwd=cwd).stdout.strip()
    template = 'if(description, commit_id, parents.map(|c| c.commit_id()).join("\\n")) ++ "\\n"'
    # not read-only: in a colocated checkout a plain git command (the runner's `git reset --hard`) may have moved HEAD,
    # and jj sees that only when it imports, which --ignore-working-copy skips (2026-12-07: a stale head refused a gate)
    return _jj(cwd, "log", "--no-graph", "-r", "@", "-T", template).stdout.split()[0]


def resolve(ref: str, cwd: str = ".") -> str:
    """`ref` with a leading `HEAD` replaced by the checkout's head commit (only needed in a jj workspace)."""
    if kind(cwd) == "jj" and HEAD_REF.match(ref):
        return head(cwd) + ref[4:]
    return ref


def rev(ref: str, cwd: str = ".") -> str:
    """The full commit id of `ref` (a sha, branch, `origin/<branch>`, tag, `HEAD`), or "" when it is unknown."""
    return git(cwd, "rev-parse", "-q", "--verify", f"{resolve(ref, cwd)}^{{commit}}").stdout.strip()


def short(ref: str, cwd: str = ".", width: int = 7) -> str:
    return rev(ref, cwd)[:width]


def is_ancestor(a: str, b: str, cwd: str = ".") -> bool:
    """Whether commit `a` is an ancestor of (or is) `b`."""
    return git(cwd, "merge-base", "--is-ancestor", resolve(a, cwd), resolve(b, cwd)).returncode == 0


def merge_base(a: str, b: str, cwd: str = ".") -> str:
    return git(cwd, "merge-base", resolve(a, cwd), resolve(b, cwd)).stdout.strip()


def changed(base: str, tip: str = "HEAD", cwd: str = ".", since_fork: bool = True) -> list[str]:
    """Paths `tip` changes: since its fork point from `base` (`base...tip`), or against `base` itself."""
    spec = f"{resolve(base, cwd)}{'...' if since_fork else '..'}{resolve(tip, cwd)}"
    done = git(cwd, "diff", "--name-only", spec)
    if done.returncode != 0:
        raise VcsError(f"diff {spec}: {done.stderr.strip()}")
    return done.stdout.split()


def show(ref: str, path: str, cwd: str = ".") -> str | None:
    """The text of `path` at `ref`, or None when it does not exist there."""
    done = git(cwd, "show", f"{resolve(ref, cwd)}:{path}")
    return done.stdout if done.returncode == 0 else None


def branch(cwd: str = ".") -> str:
    """The checkout's branch, "" when detached.  jj: the bookmark on the nearest bookmarked ancestor of `@`;
    when several share that commit, the trunk in the main checkout, another one elsewhere."""
    if kind(cwd) == "git":
        return git(cwd, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
    names = _jj(cwd, "log", "--no-graph", "-r", "heads(::@ & bookmarks())", "-T",
                'local_bookmarks.map(|b| b.name()).join("\\n") ++ "\\n"', read_only=True).stdout.split()
    trunks = [n for n in names if n in _trunk_names()]
    if trunks and root(cwd) == main_checkout(cwd):  # the main checkout sits on the trunk
        return trunks[0]
    others = [n for n in names if n not in trunks]
    return (others or names or [""])[0]


def _trunk_names() -> tuple[str, ...]:
    try:
        from trunk import TRUNK
        return (TRUNK,)
    except (ImportError, OSError):
        return ()


def has_branch(name: str, cwd: str = ".") -> bool:
    return git(cwd, "rev-parse", "-q", "--verify", f"refs/heads/{name}").returncode == 0


def status(cwd: str = ".", untracked: bool = True) -> list[str]:
    """Dirty paths of the checkout; [] when clean.  jj tracks new files itself, so `untracked=False` still counts
    them there (only ignored files are left out)."""
    if kind(cwd) == "jj":
        return _jj(cwd, "diff", "--name-only").stdout.split()
    argv = ["status", "--porcelain", *([] if untracked else ["--untracked-files=no"])]
    return [line[3:] for line in git(cwd, *argv, check=True).stdout.splitlines() if line]


def check_message(message: str) -> None:
    """The commit-msg rules jj cannot run as a hook: no `Claude-Session:` trailer (user rule, 2026-11-23)."""
    if not message.strip():
        raise VcsError("empty commit message")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from session_trailer import TRAILER_RE  # lazy: `./x` startup imports this module for its git reads
    if TRAILER_RE.search(message):
        raise VcsError("commit message carries a Claude-Session trailer; Charmi commits never do")


def commit(message: str, paths: list[str] | None = None, cwd: str = ".", tracked_only: bool = False) -> str:
    """Commit every change (or only `paths`; `tracked_only`: modified tracked files, `git commit -a`) and return
    the new commit id.  jj: `jj commit` and the workspace's bookmark moves onto the commit."""
    check_message(message)
    if kind(cwd) == "git":
        if tracked_only:
            git(cwd, "commit", "-q", "-a", "-m", message, check=True)
        else:
            git(cwd, "add", "-A", "--", *(paths or ["."]), check=True)
            git(cwd, "commit", "-q", "-m", message, *(["--", *paths] if paths else []), check=True)
        return head(cwd)
    on = branch(cwd)
    filesets = [f'cwd:"{p}"' for p in paths or []]
    if not _jj(cwd, "diff", "--name-only", *filesets).stdout.strip():
        raise VcsError("nothing to commit")
    _jj(cwd, "commit", "--quiet", "-m", message, *filesets)
    if on:
        _jj(cwd, "bookmark", "set", "--quiet", on, "-r", "@-", read_only=True)
    return _jj(cwd, "log", "--no-graph", "-r", "@-", "-T", "commit_id", read_only=True).stdout.strip()


def fetch(cwd: str = ".", remote: str = "origin", *refs: str, prune: bool = False) -> bool:
    """`git fetch -q REMOTE REFS`.  jj: `jj git fetch` (branch names only; a refspec or tag ref fetches everything,
    tags included; jj always prunes deleted remote branches)."""
    if kind(cwd) == "jj":
        names = [f"--branch={r}" for r in refs if BRANCH_NAME.match(r) and not r.startswith("refs/")]
        if len(names) != len(refs):
            names = []
        return _jj(cwd, "git", "fetch", "--quiet", "--remote", remote, *names, check=False).returncode == 0
    return git(cwd, "fetch", "-q", *(["--prune"] if prune else []), remote, *refs).returncode == 0


def push(branch_name: str, src: str | None = None, cwd: str = ".", remote: str = "origin", force: bool = False,
         upstream: bool = False) -> subprocess.CompletedProcess[str]:
    """Push ONE branch: `src` (default the branch itself; `HEAD` or a commit is fine) to REMOTE's `branch_name`.
    Never `--all` or a glob.  jj: the bookmark is set to `src` (backwards only with `force`), then
    `jj git push --bookmark` (which moves a rewritten bookmark with lease, as `force` asks in git)."""
    if not BRANCH_NAME.match(branch_name) or branch_name.startswith("refs/"):
        raise VcsError(f"push takes one plain branch name, not {branch_name!r}")
    if kind(cwd) == "git":
        flags = ["-q", *(["-f"] if force else []), *(["-u"] if upstream else [])]
        return git(cwd, "push", *flags, remote, f"{src}:refs/heads/{branch_name}" if src else branch_name)
    snapshot(cwd)  # the pushed change must hold every edit
    if src is not None:
        commit_id = rev(src, cwd)
        if not commit_id:
            raise VcsError(f"push: unknown revision {src}")
        moved = _jj(cwd, "bookmark", "set", "--quiet", *(["--allow-backwards"] if force else []), branch_name,
                    "-r", commit_id, check=False, read_only=True)
        if moved.returncode != 0:
            return moved
    _track(branch_name, remote, cwd)
    return _jj(cwd, "git", "push", "--quiet", "--remote", remote, "--bookmark", branch_name, check=False,
               read_only=True)


def _track(name: str, remote: str, cwd: str) -> None:
    """Track `name@remote` when the remote has it, so a push may move it (a new bookmark is pushed as new)."""
    _jj(cwd, "bookmark", "track", "--quiet", f"{name}@{remote}", check=False, read_only=True)


def push_delete(names: list[str], cwd: str = ".", remote: str = "origin") -> subprocess.CompletedProcess[str]:
    """Delete the named remote branches (named one by one, never a pattern)."""
    bad = [n for n in names if not BRANCH_NAME.match(n)]
    if bad or not names:
        raise VcsError(f"push_delete takes plain branch names, not {bad or names!r}")
    if kind(cwd) == "git":
        return git(cwd, "push", remote, "--delete", *names)
    for name in names:
        _track(name, remote, cwd)
        _jj(cwd, "bookmark", "delete", "--quiet", f"exact:{name}", check=False, read_only=True)
    flags = [arg for name in names for arg in ("--bookmark", name)]
    return _jj(cwd, "git", "push", "--quiet", "--remote", remote, *flags, check=False, read_only=True)


def branch_delete(name: str, cwd: str = ".", force: bool = False) -> bool:
    """Delete a local branch (`force`: even when unmerged).  jj: the bookmark."""
    if kind(cwd) == "jj":
        merged = any(is_ancestor(name, f"origin/{t}", cwd) for t in _trunk_names())
        if not force and not merged:  # git's -d: merged into the trunk
            return False
        return _jj(cwd, "bookmark", "delete", "--quiet", f"exact:{name}", check=False, read_only=True).returncode == 0
    return git(cwd, "branch", "-q", "-D" if force else "-d", name).returncode == 0


def workspace_path(name: str, cwd: str = ".") -> str:
    """Where a lane's checkout goes: `<repo>-ws-<name>` beside the main checkout in jj, `<repo>-<name>` in git."""
    main = main_checkout(cwd)
    return f"{main}-ws-{name}" if kind(cwd) == "jj" else f"{main}-{name}"


def _base_commit(base: str, main: str) -> str:
    """The commit of a new jj workspace's `base`: a git ref (`origin/<trunk>`) or a jj revset (`<trunk>@origin`).
    VcsError when neither names one (an empty `-r` once failed as "a value is required for --revision")."""
    found = rev(base, main) if base else ""
    if not found and base:
        done = _jj(main, "log", "--no-graph", "-r", base, "-T", 'commit_id ++ "\\n"', check=False, read_only=True)
        lines = done.stdout.split() if done.returncode == 0 else []
        found = lines[0] if len(lines) == 1 else ""
    if not found:
        raise VcsError(f"base {base!r} names no commit")
    return found


def worktree_add(path: str, branch_name: str, base: str = "", cwd: str = ".", detach: bool = False,
                 intent: str = "") -> None:
    """A new checkout at `path` on `branch_name`, created off `base` when missing (`detach`: on `base` with no
    branch).  jj: a workspace named after the directory whose working-copy change is described first with
    `intent` (`jj describe`): the lane's change exists and has a message from the start."""
    main = main_checkout(cwd)
    if kind(cwd) == "git":
        if detach:
            git(main, "worktree", "add", "-q", "--detach", path, base, check=True)
        elif has_branch(branch_name, main):
            git(main, "worktree", "add", "-q", path, branch_name, check=True)
        else:
            git(main, "worktree", "add", "-q", "-b", branch_name, path, base, check=True)
        return
    target = _base_commit(base, main) if detach else branch_name
    if not detach and not has_branch(branch_name, main):
        _jj(main, "bookmark", "create", "--quiet", branch_name, "-r", _base_commit(base, main), read_only=True)
    _jj(main, "workspace", "add", "--quiet", "--name", os.path.basename(os.path.normpath(path)), "-r", target, path)
    if intent:
        check_message(intent)
        _jj(path, "describe", "--quiet", "-m", intent)


OWNERS_FILE = "charmi-workspace-owners.json"  # in the shared git dir: {checkout realpath: owner}


def default_owner() -> str:
    """Who is adding a workspace when `--owner` names no agent id: the caller's pid."""
    return str(os.getppid())


def _owner_live(owner: str) -> bool:
    """A pid owner is live while the process exists; an agent id until workspace-remove clears it."""
    if not owner.isdigit():
        return True
    try:
        os.kill(int(owner), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


@contextlib.contextmanager
def _owners(cwd: str):
    """The owner registry (a dict, saved on exit) under an exclusive lock."""
    path = os.path.join(git_dir(cwd), OWNERS_FILE)
    with open(path + ".lock", "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8") as f:
                table = json.load(f)
        except (FileNotFoundError, ValueError):
            table = {}
        yield table
        with open(path, "w", encoding="utf-8") as f:
            json.dump(table, f, indent=1, sort_keys=True)


def _clear_owner(path: str, cwd: str) -> None:
    with _owners(cwd) as table:
        table.pop(os.path.realpath(path), None)


def workspace_owner(path: str, cwd: str = ".") -> str:
    """The live owner recorded for the checkout at `path`, "" when none or its process is gone."""
    with _owners(cwd) as table:
        owner = table.get(os.path.realpath(path), "")
    return owner if owner and _owner_live(owner) else ""


def workspace_add(path: str, branch_name: str, base: str = "", owner: str = "", cwd: str = ".",
                  intent: str = "") -> str:
    """`worktree_add` that records `owner` (default_owner()) for the checkout; refused while another LIVE owner holds
    it (two agents in one workspace overwrite each other's work).  Returns the owner."""
    clear_stale_locks(cwd)
    owner = owner or default_owner()
    key = os.path.realpath(path)
    with _owners(cwd) as table:
        held = table.get(key, "")
        if held and held != owner and _owner_live(held):
            raise VcsError(f"workspace {path} is owned by {held}; pick another name or wait for `workspace-remove`")
        table[key] = owner
    try:
        if not os.path.isdir(path):
            worktree_add(path, branch_name, base, cwd, intent=intent)
    except VcsError:
        with _owners(cwd) as table:
            table.pop(key, None)
        raise
    return owner


def worktree_remove(path: str, cwd: str = ".", force: bool = False) -> None:
    """Remove the checkout at `path`; refused with uncommitted changes unless `force`."""
    main = main_checkout(cwd)
    if kind(cwd) == "git":
        git(main, "worktree", "remove", *(["--force"] if force else []), path, check=True)
        return
    real = os.path.realpath(path)
    listing = _jj(main, "workspace", "list", "-T", 'name ++ "\\t" ++ self.root() ++ "\\n"', read_only=True).stdout
    names = [n for n, _, r in (line.partition("\t") for line in listing.splitlines()) if os.path.realpath(r) == real]
    if not names or names[0] == "default":
        raise VcsError(f"no removable jj workspace at {path}")
    if not force and os.path.isdir(path) and status(path):
        raise VcsError(f"workspace {path} has uncommitted changes")
    _jj(main, "workspace", "forget", names[0], read_only=True)
    shutil.rmtree(path, ignore_errors=True)


def _workspace_dir(name: str, cwd: str) -> str:
    """The directory of workspace/worktree `name` (jj: its name; git: the worktree whose directory is or ends in NAME)."""
    main = main_checkout(cwd)
    if kind(cwd) == "git":
        listing = git(main, "worktree", "list", "--porcelain").stdout
        dirs = [line[len("worktree "):] for line in listing.splitlines() if line.startswith("worktree ")]
        for d in dirs[1:]:  # the first is the main checkout
            if os.path.basename(d) == name or os.path.basename(d).endswith(f"-{name}"):
                return d
        raise VcsError(f"no git worktree named {name}")
    listing = _jj(main, "workspace", "list", "-T", 'name ++ "\\t" ++ self.root() ++ "\\n"', read_only=True).stdout
    for line in listing.splitlines():
        n, _, r = line.partition("\t")
        if n == name:
            return r
    raise VcsError(f"no jj workspace named {name}")


STALE_LOCK_SECONDS = 60
LIVE_GIT_LOCK_SECONDS = 600  # a packed-refs.lock this old is stale even while some git/jj runs (it holds one for ms)
STALE_LOCK_LOG = os.path.join(os.path.expanduser("~"), ".local", "share", "charmi-coord", "stale-locks.log")
SNAPSHOT_TRIES = 5


def _index_locks(cwd: str) -> list[str]:
    """The git index.lock files a jj snapshot of `cwd` may trip on: the repo's own and its workspaces'."""
    gd = git_dir(cwd)
    found = [os.path.join(gd, "index.lock")]
    wt = os.path.join(gd, "worktrees")
    if os.path.isdir(wt):
        found += [os.path.join(wt, d, "index.lock") for d in os.listdir(wt)]
    return [p for p in found if os.path.exists(p)]


def _git_or_jj_running() -> bool:
    """Whether a git or jj process of this user is alive (its lock files may be in use)."""
    for pid in filter(str.isdigit, os.listdir("/proc") if os.path.isdir("/proc") else []):
        with contextlib.suppress(OSError):
            with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
                if f.read().strip() in ("git", "jj") and os.stat(f"/proc/{pid}").st_uid == os.getuid():
                    return True
    return False


def _remove_stale(path: str, mtime: float) -> None:
    """Delete a stale lock and log it (UTC time, path, mtime, pid) to $CHARMI_STALE_LOCK_LOG or STALE_LOCK_LOG, to
    correlate with whatever left it behind."""
    try:
        os.remove(path)
    except OSError:
        return
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731
    log = os.environ.get("CHARMI_STALE_LOCK_LOG") or STALE_LOCK_LOG
    with contextlib.suppress(OSError):
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"{stamp(time.time())} removed {path} mtime {stamp(mtime)} by pid {os.getpid()}\n")


def clear_stale_locks(cwd: str) -> None:
    """Remove the lock files a killed git or jj left behind (each one breaks every later jj op): the index.locks
    older than STALE_LOCK_SECONDS; packed-refs.lock (2026-12-07: an empty one kept reappearing in the main
    checkout) when also no git or jj process is alive, or when older than LIVE_GIT_LOCK_SECONDS (on a busy host
    some git always runs); the owner registry's lock when no one flocks it.  Every removal is logged."""
    try:
        gd = git_dir(cwd)
    except VcsError:  # no repository here: no locks
        return
    now = time.time()
    def age(path: str) -> float:
        with contextlib.suppress(OSError):
            return now - os.path.getmtime(path)
        return 0.0
    for lock in _index_locks(cwd):
        if age(lock) > STALE_LOCK_SECONDS:
            _remove_stale(lock, now - age(lock))
    packed = os.path.join(gd, "packed-refs.lock")
    packed_age = age(packed)
    if packed_age > STALE_LOCK_SECONDS and (packed_age > LIVE_GIT_LOCK_SECONDS or not _git_or_jj_running()):
        _remove_stale(packed, now - packed_age)
    owners = os.path.join(gd, OWNERS_FILE + ".lock")
    if age(owners) > STALE_LOCK_SECONDS:
        with contextlib.suppress(OSError), open(owners, "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # OSError while an _owners() holds it
            _remove_stale(owners, now - age(owners))


def snapshot(cwd: str = ".") -> None:
    """Snapshot the jj working copy at `cwd` for sure.  A watchman background snapshot (watchman 4.9, jj 0.47
    colocated) can leave a stale git index.lock; `jj st` then prints "Error: Failed to reset Git HEAD state" and
    silently misses files.  A lock older than STALE_LOCK_SECONDS is removed and `jj st` runs again until it prints
    no `Error`; VcsError after SNAPSHOT_TRIES.  git: nothing to do."""
    if kind(cwd) != "jj":
        return
    out = ""
    for attempt in range(SNAPSHOT_TRIES):
        clear_stale_locks(cwd)
        done = _jj(cwd, "status", check=False)
        out = done.stdout + done.stderr
        if done.returncode == 0 and "Error" not in out:
            return
        if "working copy is stale" in out:  # another workspace rewrote @: update-stale snapshots it first
            _jj(cwd, "workspace", "update-stale", check=False)
            continue
        time.sleep(min(2 ** attempt, 10))
    raise VcsError(f"jj snapshot of {cwd} keeps failing: {out.strip()[-500:]}")


def workspace_remove(name: str, cwd: str = ".", force: bool = False) -> str:
    """Remove workspace (git: worktree) `name` without losing work; returns the removed directory.  jj snapshots
    the workspace first (`jj st` there: edits no jj command ever saw would otherwise vanish with no op-log trace),
    then REFUSES while it holds non-empty changes not reachable from a remote bookmark (printing the diff stats
    against the parent and the trunk, and how to push).  git: refused when dirty or with unpushed commits.
    `force` skips the checks."""
    clear_stale_locks(cwd)
    main = main_checkout(cwd)
    path = _workspace_dir(name, cwd)
    if name == "default" or os.path.realpath(path) == os.path.realpath(main):
        raise VcsError("refusing to remove the main checkout")
    if kind(cwd) == "git":
        problems = [f"uncommitted changes: {line}" for line in status(path)[:5]]
        if _run(["git", "-C", path, "rev-list", "-n1", "HEAD", "--not", "--remotes"]).stdout.strip():
            problems.append("commits not on any remote branch")
        if problems and not force:
            raise VcsError(f"worktree {name} has unsaved work ({'; '.join(problems)}); commit and "
                           f"`git push -u origin <branch>`, or pass --force")
        git(main, "worktree", "remove", "--force", path, check=True)
        _clear_owner(path, cwd)
        return path
    snapshot(path)
    lost = _jj(path, "log", "--no-graph", "-r", f"(::{name}@ ~ ::remote_bookmarks()) ~ empty()", "-T",
               'change_id.short() ++ " " ++ description.first_line() ++ "\\n"', read_only=True).stdout.strip()
    if lost and not force:
        trunk = f"{_trunk_names()[0]}@origin"
        stats = "\n".join(_jj(path, "diff", "--stat", *args, read_only=True).stdout.strip() for args in (
            ["-r", f"{name}@"], ["--from", trunk, "--to", f"{name}@"]))
        raise VcsError(f"workspace {name} has changes on no remote bookmark:\n{lost}\n{stats}\n"
                       f"push them: `jj bookmark set <name> -r {name}@- && jj git push --bookmark <name>` "
                       f"(describe the change first), or pass --force")
    _jj(main, "workspace", "forget", name, read_only=True)
    shutil.rmtree(path, ignore_errors=True)
    _clear_owner(path, cwd)
    return path


def git_worktree_add(path: str, ref: str, cwd: str = ".", branch_name: str = "", force: bool = False) -> bool:
    """A git worktree a tool owns (detached at `ref`, or on `branch_name` reset to `ref`): plain git in both modes,
    since a colocated jj repo keeps .git.  Its working copy is the tool's alone; jj never snapshots it."""
    main = main_checkout(cwd)
    where = ["-f", "-B", branch_name] if branch_name else ["--detach"]
    if force and not branch_name:
        where = ["-f", *where]
    return git(main, "worktree", "add", "-q", *where, path, resolve(ref, cwd)).returncode == 0


def git_worktree_remove(path: str, cwd: str = ".") -> None:
    main = main_checkout(cwd)
    git(main, "worktree", "remove", "--force", path)
    git(main, "worktree", "prune")


def merge(base: str, other: str, message: str, cwd: str = ".", set_branch: str = "") -> str:
    """A real two-parent merge commit of `other` into `base` (first parent `base`), made without touching any
    checkout's working copy; `set_branch` then points at it.  Returns its id.  git: VcsError on conflicts.  jj: a
    conflicted merge is kept (conflicts are first-class; `conflicts()` lists it) so a caller can hand it on as a
    resolve task instead of aborting."""
    check_message(message)
    a, b = rev(base, cwd), rev(other, cwd)
    if not a or not b:
        raise VcsError(f"merge: unknown revision {base if not a else other}")
    if kind(cwd) == "jj":
        main = main_checkout(cwd)
        out = _jj(main, "new", "--no-edit", a, b, "-m", message).stderr
        made = re.search(r"Created new commit (\w+)", out)
        change = made.group(1) if made else ""
        info = _jj(main, "log", "--no-graph", "-r", change, "-T", 'commit_id ++ " " ++ conflict', read_only=True)
        sha, _, conflicted = info.stdout.strip().partition(" ")
        del conflicted  # kept: conflicts() reports it
        if set_branch:
            _jj(main, "bookmark", "set", "--quiet", "--allow-backwards", set_branch, "-r", sha, read_only=True)
        return sha
    import tempfile
    scratch = tempfile.mkdtemp(prefix="vcs-merge-")
    os.rmdir(scratch)
    if not git_worktree_add(scratch, a, cwd):
        raise VcsError("merge: cannot make a scratch worktree")
    try:
        done = git(scratch, "merge", "-q", "--no-ff", "--no-edit", "-m", message, b)
        if done.returncode != 0:
            git(scratch, "merge", "--abort")
            raise VcsError(f"merge of {other} into {base} conflicts")
        sha = rev("HEAD", scratch)
    finally:
        git_worktree_remove(scratch, cwd)
    if set_branch:
        git(cwd, "update-ref", f"refs/heads/{set_branch}", sha, check=True)
    return sha


def runner_clone(path: str, ref: str, source: str) -> bool:
    """A checkout of the queue runner's own: a colocated jj repo cloned from `source` (objects hard-linked, origin
    the same remote), detached at `ref`.  Untracked files are never snapshotted (build output); no watchman."""
    url = git(source, "remote", "get-url", "origin").stdout.strip()
    steps = [["git", "clone", "-q", "--no-checkout", git_dir(source), path],
             ["git", "-C", path, "remote", "set-url", "origin", url],
             ["git", "-C", path, "fetch", "-q", "--prune", "origin"],
             ["git", "-C", path, "checkout", "-q", "--detach", ref],
             ["jj", "git", "init", "--colocate", "--quiet", path],
             ["jj", "-R", path, "config", "set", "--repo", "snapshot.auto-track", "none()"]]
    # no watchman: the runner is machine-driven and snapshots when it runs jj; a background snapshot could race its git
    # commands or leave a stale index.lock
    steps.append(["jj", "-R", path, "config", "set", "--repo", "fsmonitor.backend", "none"])
    steps.append(["jj", "-R", path, "status", "--quiet"])
    for argv in steps:
        if _run(argv, cwd=source, check=False).returncode != 0:
            return False
    return True


def resolve_task(base: str, other: str, message: str, cwd: str = ".", fetch: tuple[str, ...] = ()) -> str:
    """The merge of `other` into `base` (jj revisions such as `master@origin`) as a new change of the jj repo at
    `cwd`, conflicts and all, for a fixer to resolve on (`jj new CHANGE`); its change id.  `fetch`: the bookmarks
    fetched first.  "" in a git checkout or when it cannot be made."""
    if kind(cwd) != "jj":
        return ""
    if fetch:
        _jj(cwd, "git", "fetch", "--quiet", *[a for b in fetch for a in ("-b", b)], check=False, read_only=True)
    done = _jj(cwd, "new", "--no-edit", base, other, "-m", message, check=False, read_only=True)
    made = re.search(r"Created new commit (\w+)", done.stderr)
    return made.group(1) if done.returncode == 0 and made else ""


def fast_forward(to: str, cwd: str = ".", branch_name: str = "") -> bool:
    """Move the checkout (and its branch) forward to `to`; False when that is not a fast-forward or the checkout
    has uncommitted tracked changes.  jj: the bookmark moves; an empty `@` starts afresh on `to`, a working-copy
    change with content is rebased onto `to` (no clean tree needed, no stash).  `branch_name`: the branch to move
    and check out when the checkout is detached (git) or sits on no bookmark (jj); `to` must descend from HEAD."""
    if kind(cwd) == "git":
        if branch_name and not branch(cwd):
            ahead = git(cwd, "merge-base", "--is-ancestor", "HEAD", to).returncode == 0
            return ahead and git(cwd, "checkout", "-q", "-B", branch_name, to).returncode == 0
        return git(cwd, "merge", "-q", "--ff-only", to).returncode == 0
    _jj(cwd, "git", "import", "--quiet", check=False)  # a plain `git fetch` moved refs jj has not seen yet
    target = rev(to, cwd)
    if target and is_ancestor(target, "HEAD", cwd):
        return True  # already there, as `git merge --ff-only`
    if not target or not is_ancestor("HEAD", target, cwd):
        return False
    on = branch(cwd) or branch_name
    if on:
        _jj(cwd, "bookmark", "set", "--quiet", on, "-r", target, read_only=True)
    if status(cwd):
        _jj(cwd, "rebase", "--quiet", "-r", "@", "-o", target)
    else:
        _jj(cwd, "new", "--quiet", target)
    return True


def checkout_trunk(trunk: str, cwd: str = ".") -> bool:
    """Move a checkout with no local changes onto `trunk` fast-forwarded to `origin/<trunk>` (an agent's operation left
    it on a lane branch).  False when it has changes, or `trunk` has commits `origin/<trunk>` lacks."""
    if status(cwd):
        return False
    target = f"origin/{trunk}"
    if kind(cwd) == "git":
        return git(cwd, "checkout", "-q", trunk).returncode == 0 and git(cwd, "merge", "-q", "--ff-only", target).returncode == 0
    _jj(cwd, "git", "import", "--quiet", check=False)
    if has_branch(trunk, cwd) and not is_ancestor(trunk, target, cwd):
        return False
    _jj(cwd, "bookmark", "set", "--quiet", trunk, "-r", rev(target, cwd), read_only=True)
    moved = _jj(cwd, "new", "--quiet", trunk, check=False).returncode == 0
    if moved:  # colocated: leave git's HEAD on the trunk branch, not detached
        git(cwd, "checkout", "-q", trunk)
    return moved


def blocking_changes(cwd: str = ".") -> list[str]:
    """The uncommitted tracked changes that stop a checkout update: git's dirty paths; [] in jj, where the
    working copy is a commit that simply moves along."""
    return status(cwd, untracked=False) if kind(cwd) == "git" else []


def rebase(source: str, onto: str, cwd: str = ".") -> bool:
    """Move `source` and its descendants onto `onto` (`HEAD`: the checkout's whole branch).  git: the checkout's branch (which holds `source`) is
    rebased, aborted on a conflict (False).  jj: `jj rebase -s SOURCE -o ONTO` always succeeds; conflicted
    commits are recorded (`conflicts()`)."""
    whole = source == "HEAD"  # the checkout's whole branch: every commit not on `onto`
    if kind(cwd) == "jj":
        what = ["-b", "@"] if whole else ["-s", resolve(source, cwd)]
        return _jj(cwd, "rebase", "--quiet", *what, "-o", rev(onto, cwd), check=False).returncode == 0
    if git(cwd, "rebase", "-q", *([onto] if whole else ["--onto", onto, f"{source}^"])).returncode == 0:
        return True
    git(cwd, "rebase", "--abort")
    return False


def conflicts(revset: str = "", cwd: str = ".") -> list[str]:
    """Commit ids of the conflicted changes (jj `conflicts()`, narrowed by `revset`); git: [] (a git merge or
    rebase with a conflict never leaves a commit, it aborts)."""
    if kind(cwd) == "git":
        return []
    expr = f"conflicts() & ({revset})" if revset else "conflicts()"
    return _jj(cwd, "log", "--no-graph", "-r", expr, "-T", 'commit_id ++ "\n"', read_only=True).stdout.split()


def undo(cwd: str = ".") -> None:
    """Undo the last jj operation (`jj undo`; `op_log` lists them, `jj op restore ID` goes further back).  git has
    no operation log to undo: VcsError (the reflog in `op_log` names the commits to reset to by hand)."""
    if kind(cwd) == "git":
        raise VcsError("git has no undo; see `vcs.py op-log` (the reflog)")
    _jj(cwd, "undo", "--quiet")


def op_log(cwd: str = ".", limit: int = 10) -> str:
    """The recovery log: `jj op log` in jj, the reflog in git."""
    if kind(cwd) == "git":
        return git(cwd, "reflog", "-n", str(limit), check=True).stdout
    return _jj(cwd, "op", "log", "--no-graph", "-n", str(limit), read_only=True).stdout


OPS = {  # CLI: op -> (function, number of positional args it takes at least, prints)
    "kind": kind, "root": root, "main": main_checkout, "git-dir": git_dir, "head": head, "branch": branch,
    "rev": rev, "short": short, "is-ancestor": is_ancestor, "merge-base": merge_base, "changed": changed,
    "show": show, "status": status, "has-branch": has_branch, "commit": commit, "fetch": fetch, "push": push,
    "branch-delete": branch_delete, "worktree-add": worktree_add, "worktree-remove": worktree_remove,
    "git-worktree-add": git_worktree_add, "git-worktree-remove": git_worktree_remove, "merge": merge,
    "fast-forward": fast_forward, "resolve": resolve, "conflicts": conflicts, "undo": undo, "op-log": op_log,
    "rebase": rebase, "workspace-remove": workspace_remove, "workspace-owner": workspace_owner, "workspace-path": workspace_path, "blocking-changes": blocking_changes,
    "checkout-trunk": checkout_trunk,
    "snapshot": snapshot,
}
USAGE = """usage: vcs.py [-C DIR] OP [ARGS]
  kind | root | main | git-dir | head | branch        detected VCS, checkout top, main checkout, shared .git, ...
  rev REF | short REF | resolve REF                   commit id ("" + exit 1 when unknown)
  is-ancestor A B | has-branch NAME                   exit status only
  merge-base A B | changed BASE [TIP] | show REF PATH | status
  commit MSG [PATH...] | fetch [REMOTE [REF...]] | push BRANCH [SRC] [--force] | branch-delete NAME [--force]
  worktree-add PATH BRANCH [BASE] | worktree-remove PATH [--force]
  git-worktree-add PATH REF | git-worktree-remove PATH
  workspace-add PATH BRANCH [BASE] [--owner ID]       worktree-add that records an owner; a second live owner is refused
  workspace-owner PATH                                the live owner of a checkout
  workspace-remove NAME [--force]                     snapshot, refuse unpushed work, forget and delete
  merge BASE OTHER MSG [BRANCH] | fast-forward TO | rebase SOURCE ONTO
  snapshot                                            jj: snapshot the working copy, clearing stale locks first
  conflicts [REVSET] | undo | op-log | workspace-path NAME   recovery and jj conflict reports
  git ARGS...                                         git plumbing (see the module doc)"""


def cli(argv: list[str]) -> int:
    cwd = "."
    if argv[:1] == ["-C"] and len(argv) > 1:
        cwd, argv = argv[1], argv[2:]
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(USAGE)
        return 0 if argv else 2
    op, args = argv[0], argv[1:]
    clear_stale_locks(cwd)  # every entry point: a stale lock would fail the op below
    try:
        if op == "git":
            done = git(cwd, *args)
            sys.stdout.write(done.stdout)
            sys.stderr.write(done.stderr)
            return done.returncode
        force = "--force" in args
        args = [a for a in args if a != "--force"]
        if op == "commit":
            result: object = commit(args[0], args[1:] or None, cwd)
        elif op == "fetch":
            result = fetch(cwd, *(args or ["origin"]))
        elif op == "push":
            done = push(args[0], args[1] if len(args) > 1 else None, cwd, force=force)
            sys.stderr.write(done.stderr)
            return done.returncode
        elif op == "branch-delete":
            result = branch_delete(args[0], cwd, force)
        elif op == "worktree-remove":
            worktree_remove(args[0], cwd, force)
            result = True
        elif op == "workspace-remove":
            print(f"removed {workspace_remove(args[0], cwd, force)}")
            return 0
        elif op == "workspace-add":
            owner = args[args.index("--owner") + 1] if "--owner" in args else ""
            pos = [a for i, a in enumerate(args) if a != "--owner" and (i == 0 or args[i - 1] != "--owner")]
            print(f"owner {workspace_add(pos[0], pos[1], pos[2] if len(pos) > 2 else '', owner, cwd)}")
            return 0
        elif op == "worktree-add":
            worktree_add(args[0], args[1], args[2] if len(args) > 2 else "", cwd)
            result = True
        elif op == "merge":
            result = merge(args[0], args[1], args[2], cwd, args[3] if len(args) > 3 else "")
        elif op == "changed":
            result = changed(args[0], args[1] if len(args) > 1 else "HEAD", cwd)
        elif op in ("undo",):
            undo(cwd)
            result = True
        elif op in ("conflicts", "op-log") and not args:
            result = OPS[op](cwd=cwd)
        elif op in ("git-worktree-add",):
            result = git_worktree_add(args[0], args[1], cwd)
        elif op in OPS:
            result = OPS[op](*args, cwd) if args or op not in ("status",) else OPS[op](cwd)
        else:
            print(USAGE, file=sys.stderr)
            return 2
    except VcsError as e:
        print(f"vcs: {e}", file=sys.stderr)
        return 1
    if isinstance(result, bool):
        return 0 if result else 1
    if result is None:
        return 0 if op in ("git-worktree-remove", "snapshot") else 1
    if isinstance(result, list):
        result = "\n".join(result)
    if result != "":
        print(result)
    return 0 if result != "" or op in ("status", "changed", "branch", "show") else 1


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
