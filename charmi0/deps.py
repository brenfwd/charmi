"""Packages: path and git dependencies, ``charmi.lock`` and the package
cache (phase 7a; spec 7.3, 7.6; decisions D-424..; docs/internals.md
"Packages and dependencies").

``[dependencies]`` of ``charmi.toml`` (read by ``project.read_manifest``)
name packages by path (``util = { path = "../util" }``) or by git URL with
a ``rev`` / ``tag`` / ``branch``.  ``resolve_graph`` walks them breadth
first from the root: every package has one source, a direct entry of the
root overrides transitive ones, any other conflict and every cycle is
``D008``.  A git package is locked to a commit and a content hash in
``charmi.lock`` (beside the root manifest) and extracted into the package
cache (``--package-cache DIR``, default ``$XDG_CACHE_HOME/charmi0/pkg``):

* ``git/db/<sha256(url)[:16]>.git``: a bare mirror of the URL's branches
  and tags, updated under ``flock``;
* ``git/src/<name>-<commit[:12]>/``: the commit's tree (``git ls-tree`` +
  ``git cat-file``, so no ``.gitattributes`` filter), written read-only
  with a ``.charmi-pkg`` marker.

Only ``charmi0 fetch`` and ``charmi0 update`` use the network or write the
lock.  Every other command (and the language server) reads the lock and
the cache (``load_for_build``): a git dependency that is stale or not
cached is ``D009``; path dependencies are read live.  Git runs with a
clean environment (no system or user configuration, no prompts, no
helper transports).

The result of resolving is a ``Graph`` of ``project.PackageInfo``;
``Graph.install`` adds the packages' roots to a ``project.SearchPath``.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import tomllib

from . import inputs
from . import project as P
from .diagnostics import Diagnostics, SourceFile, Span

LOCK_NAME = "charmi.lock"
LOCK_VERSION = 1
MARKER_NAME = ".charmi-pkg"
GIT_TIMEOUT = 900


# ---------------------------------------------------------------------------
# Cache location and git


def package_cache_dir(explicit: str | None) -> str:
    """``--package-cache DIR``, else ``$XDG_CACHE_HOME/charmi0/pkg``
    (``~/.cache/charmi0/pkg``).  Not the compiler cache of ``astcache``:
    never evicted and not disabled by ``CHARMI0_NO_CACHE`` (D-424)."""
    if explicit is not None and explicit != "":
        return os.path.abspath(explicit)
    base = os.environ.get("XDG_CACHE_HOME", "")
    if base == "" or not os.path.isabs(base):
        base = os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "charmi0", "pkg")


class GitError(Exception):
    """A git command failed (or git is missing); the message says how."""


class TreeRefused(GitError):
    """The commit's tree has an entry the package format refuses (a
    symbolic link, a submodule, an unsafe or reserved file name)."""


class CacheError(GitError):
    """The package cache cannot be created or written (``OSError``)."""


def git_env() -> dict[str, str]:
    """The environment git runs in: the caller's, minus every ``GIT_*``
    variable, with no system or global configuration (so no ``insteadOf``,
    ``autocrlf`` or signing), no prompts and no helper transports."""
    env: dict[str, str] = {}
    for k in os.environ:
        if not k.startswith("GIT_"):
            env[k] = os.environ[k]
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ALLOW_PROTOCOL"] = "file:git:http:https:ssh"
    env["LC_ALL"] = "C"
    return env


def run_git(args: list[str], cwd: str | None = None, timeout: int = GIT_TIMEOUT) -> bytes:
    """Run ``git ARGS`` and return its standard output; GitError with the
    command's error text on failure."""
    inputs.taint()  # a compile that runs git cannot be replayed (phase 7c)
    cmd = ["git", "-c", "gc.auto=0", "-c", "core.autocrlf=false"] + args
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=git_env(), stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout)
    except FileNotFoundError:
        raise GitError("`git` was not found on PATH")
    except subprocess.TimeoutExpired:
        raise GitError(f"`git {args[0]}` timed out after {timeout} seconds")
    except OSError as exc:
        raise GitError(f"cannot run `git`: {exc}")
    if proc.returncode != 0:
        text = proc.stderr.decode("utf-8", "replace").strip()
        lines = text.split("\n")
        if len(lines) > 6:
            lines = lines[len(lines) - 6:]
        raise GitError(f"`git {args[0]}` failed: " + " / ".join(x.strip() for x in lines if x.strip() != ""))
    return proc.stdout


def url_id(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def mirror_path(cache: str, url: str) -> str:
    return os.path.join(cache, "git", "db", url_id(url) + ".git")


def src_path(cache: str, name: str, commit: str) -> str:
    return os.path.join(cache, "git", "src", name + "-" + commit[:12])


class MirrorLock:
    """``flock`` on ``<mirror>.lock`` for the duration of a ``with``."""

    def __init__(self, mirror: str):
        self.path = mirror + ".lock"
        self.fd = -1

    def __enter__(self) -> "MirrorLock":
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: object) -> None:
        if self.fd >= 0:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = -1


def update_mirror(cache: str, url: str) -> str:
    """Create (if needed) and fetch the bare mirror of ``url``: its
    branches and tags, forced and pruned; returns its directory."""
    mirror = mirror_path(cache, url)
    try:
        lock = MirrorLock(mirror)
        lock.__enter__()
    except OSError as exc:
        raise CacheError(f"cannot create the package cache `{cache}`: {exc.strerror or exc}")
    try:
        created = False
        if not os.path.isfile(os.path.join(mirror, "HEAD")):
            created = True
            run_git(["init", "--bare", "--quiet", mirror])
        try:
            run_git(["fetch", "--quiet", "--force", "--prune", "--no-tags", "--", url,
                     "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"], cwd=mirror)
        except GitError:
            if created:
                remove_tree(mirror)  # no empty mirror for a later `--offline` to find (D-429)
            raise
    finally:
        lock.__exit__()
    return mirror


def existing_mirror(cache: str, url: str) -> str:
    mirror = mirror_path(cache, url)
    if not os.path.isfile(os.path.join(mirror, "HEAD")):
        raise GitError(f"`{url}` has no mirror in the package cache `{cache}`")
    return mirror


def has_commit(mirror: str, commit: str) -> bool:
    try:
        run_git(["cat-file", "-e", commit + "^{commit}"], cwd=mirror)
        return True
    except GitError:
        return False


def commit_with_prefix(mirror: str, rev: str) -> str:
    """The one commit whose hash starts with the hex digits ``rev``, looked
    up among the objects only: a branch or tag spelled like ``rev`` is not
    consulted (git's own lookup prefers refs to abbreviated names; D-429).
    GitError when no commit or more than one has that prefix."""
    prefix = rev.lower()
    try:
        out = run_git(["rev-parse", "--disambiguate=" + prefix], cwd=mirror)
    except GitError:
        out = b""
    found: list[str] = []
    for line in out.decode("ascii", "replace").split("\n"):
        cand = line.strip()
        if len(cand) != 40 or not cand.startswith(prefix):
            continue
        try:
            kind = run_git(["cat-file", "-t", cand], cwd=mirror).decode("ascii", "replace").strip()
        except GitError:
            continue
        if kind == "commit":
            found.append(cand)
    if len(found) == 0:
        raise GitError(f"the rev `{rev}` does not name a commit in the repository")
    if len(found) > 1:
        raise GitError(f"the rev `{rev}` is ambiguous: {len(found)} commits start with it (write more digits)")
    return found[0]


def resolve_ref(mirror: str, kind: str, value: str) -> str:
    """The full commit hash of ``rev`` / ``tag`` / ``branch`` ``value`` in
    ``mirror``; a ``rev`` must be reachable from a fetched branch or tag."""
    if kind == "rev":
        commit = commit_with_prefix(mirror, value)
    else:
        what = ("refs/tags/" if kind == "tag" else "refs/heads/") + value
        try:
            out = run_git(["rev-parse", "--verify", "--quiet", what + "^{commit}"], cwd=mirror)
        except GitError:
            raise GitError(f"the {kind} `{value}` does not name a commit in the repository")
        commit = out.decode("ascii", "replace").strip()
    if len(commit) != 40:
        raise GitError(f"the {kind} `{value}` does not name a commit in the repository")
    if kind == "rev":
        out = run_git(["for-each-ref", "--count=1", "--format=%(refname)", "--contains", commit,
                       "refs/heads", "refs/tags"], cwd=mirror)
        if out.strip() == b"":
            raise GitError(f"the commit `{value}` is not reachable from any branch or tag of the repository")
    return commit


# ---------------------------------------------------------------------------
# Hashing and extraction


def hash_entries(entries: list[tuple[str, str, bytes]]) -> str:
    """``sha256:`` over the sorted ``(path, mode, bytes)`` entries: each is
    the length-prefixed path, the mode (``644`` or ``755``) and the
    length-prefixed bytes."""
    entries.sort(key=lambda e: e[0].encode("utf-8"))
    h = hashlib.sha256()
    for path, mode, data in entries:
        add_entry(h, path, mode, data)
    return "sha256:" + h.hexdigest()


def add_entry(h: "hashlib._Hash", path: str, mode: str, data: bytes) -> None:
    pb = path.encode("utf-8")
    h.update(len(pb).to_bytes(8, "big"))
    h.update(pb)
    h.update(mode.encode("ascii"))
    h.update(len(data).to_bytes(8, "big"))
    h.update(data)


def hash_directory(d: str) -> str:
    """The hash of the files below ``d`` (not the marker); GitError for a
    symbolic link or another special file."""
    entries: list[tuple[str, str, bytes]] = []
    walk_files(d, "", entries)
    return hash_entries(entries)


def walk_files(d: str, rel: str, out: list[tuple[str, str, bytes]]) -> None:
    for name in sorted(os.listdir(d)):
        if rel == "" and name == MARKER_NAME:
            continue
        full = os.path.join(d, name)
        r = name if rel == "" else rel + "/" + name
        st = os.lstat(full)
        if stat.S_ISDIR(st.st_mode):
            walk_files(full, r, out)
        elif stat.S_ISREG(st.st_mode):
            with open(full, "rb") as f:
                data = f.read()
            mode = "755" if (st.st_mode & 0o111) != 0 else "644"
            out.append((r, mode, data))
        else:
            raise GitError(f"`{full}` is not a regular file or directory")


MAX_NAME_BYTES = 255
MAX_PATH_BYTES = 1024


def unsafe_tree_path(path: str) -> str:
    """Why a tree entry path must not be written ("" if it may): empty,
    absolute, with a ``.``, ``..`` or ``.git`` component, a backslash/NUL,
    a component over 255 bytes or a path over 1024, or the reserved
    marker name at the top (D-429)."""
    if path == "" or path[0] == "/" or "\\" in path or "\x00" in path:
        return "is not a safe file name"
    if len(path.encode("utf-8")) > MAX_PATH_BYTES:
        return f"is not a safe file name (longer than {MAX_PATH_BYTES} bytes)"
    parts = path.split("/")
    for part in parts:
        if part == "" or part == "." or part == ".." or part.lower() == ".git":
            return "is not a safe file name"
        if len(part.encode("utf-8")) > MAX_NAME_BYTES:
            return f"is not a safe file name (a name longer than {MAX_NAME_BYTES} bytes)"
    if parts[0].lower() == MARKER_NAME:
        return f"uses the name `{MARKER_NAME}`, which the package cache reserves for its marker"
    return ""


def make_tree(mirror: str, commit: str, dest: str) -> tuple[str, str]:
    """Write the tree of ``commit`` below the new directory ``dest``;
    returns ``(hash, "")``, or ``("", problem)`` for an entry the package
    format refuses (a symbolic link, a submodule, an unsafe path)."""
    raw = run_git(["ls-tree", "-r", "-z", "--full-tree", commit], cwd=mirror)
    items: list[tuple[str, str, str]] = []  # (path, mode, sha)
    for rec in raw.split(b"\x00"):
        if rec == b"":
            continue
        tab = rec.find(b"\t")
        if tab < 0:
            return "", "unreadable tree listing"
        head = rec[:tab].decode("ascii", "replace").split(" ")
        try:
            path = rec[tab + 1:].decode("utf-8")
        except UnicodeDecodeError:
            return "", "a file name that is not UTF-8"
        if len(head) != 3:
            return "", "unreadable tree listing"
        mode = head[0]
        if mode == "120000":
            return "", f"`{path}` is a symbolic link"
        if mode == "160000":
            return "", f"`{path}` is a submodule (gitlink)"
        if mode != "100644" and mode != "100755":
            return "", f"`{path}` has the unsupported mode {mode}"
        why = unsafe_tree_path(path)
        if why != "":
            shown = path if len(path) <= 80 else path[:60] + "…"
            return "", f"`{shown}` " + why
        items.append((path, "755" if mode == "100755" else "644", head[2]))
    items.sort(key=lambda e: e[0].encode("utf-8"))
    h = hashlib.sha256()
    proc = subprocess.Popen(["git", "cat-file", "--batch"], cwd=mirror, env=git_env(), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert proc.stdin is not None and proc.stdout is not None
    try:
        for path, mode, sha in items:
            proc.stdin.write(sha.encode("ascii") + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline().decode("ascii", "replace").split()
            if len(header) != 3 or header[1] != "blob":
                raise GitError(f"cannot read the object `{sha}` of `{path}`")
            size = int(header[2])
            data = proc.stdout.read(size)
            proc.stdout.read(1)  # the newline after the content
            if len(data) != size:
                raise GitError(f"short read of the object `{sha}` of `{path}`")
            add_entry(h, path, mode, data)
            full = os.path.join(dest, *path.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
            os.chmod(full, 0o755 if mode == "755" else 0o644)
    finally:
        proc.stdin.close()
        proc.stdout.close()
        proc.wait()
    return "sha256:" + h.hexdigest(), ""


def make_read_only(d: str) -> None:
    for name in os.listdir(d):
        full = os.path.join(d, name)
        if os.path.isdir(full) and not os.path.islink(full):
            make_read_only(full)
        else:
            os.chmod(full, os.stat(full).st_mode & 0o555)
    os.chmod(d, 0o555)


def remove_tree(d: str) -> None:
    """Delete ``d`` even when its directories are read-only."""
    if not os.path.lexists(d):
        return
    for root, dirs, _files in os.walk(d):
        os.chmod(root, 0o755)
        for sub in dirs:
            full = os.path.join(root, sub)
            if not os.path.islink(full):
                os.chmod(full, 0o755)
    shutil.rmtree(d, ignore_errors=True)


# Real path -> (stat signature, hash) of the cached packages hashed by this
# process: a build checks a package's content once per change, not once per
# analysis of the language server.
hashed_dirs: dict[str, tuple[str, str]] = {}


def stat_signature(d: str) -> str:
    """Path, size, mode, inode and mtime of every entry below ``d``: a
    change of any file changes it (the content is rehashed only then)."""
    parts: list[str] = []
    work: list[tuple[str, str]] = [(d, "")]
    while len(work) > 0:
        cur, rel = work.pop()
        for name in sorted(os.listdir(cur)):
            full = os.path.join(cur, name)
            r = name if rel == "" else rel + "/" + name
            st = os.lstat(full)
            parts.append(f"{r}\x00{st.st_size}\x00{st.st_mode}\x00{st.st_ino}\x00{st.st_mtime_ns}\x00{st.st_ctime_ns}")
            if stat.S_ISDIR(st.st_mode):
                work.append((full, r))
    return "\n".join(parts)


def content_matches(d: str, expected: str) -> bool:
    """The files below the cached package ``d`` hash to ``expected``
    (spec 7.6: the cache's content is hash-checked; D-429).  Memoized by
    the directory's stat signature."""
    real = os.path.realpath(d)
    ok = content_matches_now(real, expected)
    if inputs.LOG is not None:
        # The build cache's input log (phase 7c): the checkout still hashes to its lock hash.
        inputs.LOG.note("tree", real + "\0" + expected, inputs.bool_answer(ok))
    return ok


def content_matches_now(real: str, expected: str) -> bool:
    try:
        sig = stat_signature(real)
        got = hashed_dirs.get(real)
        if got is not None and got[0] == sig:
            return got[1] == expected
        actual = hash_directory(real)
    except (OSError, GitError):
        return False
    hashed_dirs[real] = (sig, actual)
    return actual == expected


def marker_text(url: str, commit: str, hash: str) -> str:
    return f"charmi-pkg 1\nurl {url}\ncommit {commit}\nhash {hash}\n"


def read_marker(d: str) -> dict[str, str] | None:
    """The fields of ``d/.charmi-pkg`` (``url``, ``commit``, ``hash``), or
    None when the marker is missing or unreadable."""
    try:
        text = inputs.read_text(os.path.join(d, MARKER_NAME))
    except (OSError, UnicodeDecodeError):
        return None
    lines = text.split("\n")
    if len(lines) == 0 or lines[0] != "charmi-pkg 1":
        return None
    out: dict[str, str] = {}
    for line in lines[1:]:
        sp = line.find(" ")
        if sp > 0:
            out[line[:sp]] = line[sp + 1:]
    if "commit" not in out or "hash" not in out or "url" not in out:
        return None
    return out


def extract(cache: str, mirror: str, name: str, url: str, commit: str) -> tuple[str, str]:
    """Extract ``commit`` to ``git/src/<name>-<commit[:12]>`` unless it is
    there already (a directory whose marker names this commit is a
    success, however it got there); returns ``(directory, hash)``.
    GitError for a refused entry (a symbolic link or submodule)."""
    final = src_path(cache, name, commit)
    marker = read_marker(final)
    if marker is not None and marker["commit"] == commit and marker["url"] == url:
        if content_matches(final, marker["hash"]):
            return final, marker["hash"]
        remove_tree(final)  # corrupted or edited: extracted again (D-429)
    if os.path.lexists(final):
        raise GitError(f"`{final}` exists in the package cache but is not this package's checkout "
                       "(remove it and run `charmi0 fetch` again)")
    parent = os.path.dirname(final)
    try:
        os.makedirs(parent, exist_ok=True)
        tmp = tempfile.mkdtemp(prefix=".tmp-" + name + "-", dir=parent)
    except OSError as exc:
        raise CacheError(f"cannot create the package cache `{cache}`: {exc.strerror or exc}")
    try:
        try:
            hash, problem = make_tree(mirror, commit, tmp)
        except OSError as exc:
            raise CacheError(f"cannot write the package into `{parent}`: {exc.strerror or exc}")
        if problem != "":
            raise TreeRefused(f"the package `{name}` at {commit[:12]} cannot be used: {problem}")
        with open(os.path.join(tmp, MARKER_NAME), "w", encoding="utf-8") as f:
            f.write(marker_text(url, commit, hash))
        make_read_only(tmp)
        try:
            os.replace(tmp, final)
        except OSError:
            marker = read_marker(final)
            if marker is not None and marker["commit"] == commit and marker["url"] == url:
                remove_tree(tmp)
                return final, marker["hash"]
            raise GitError(f"cannot move the package into `{final}`")
        return final, hash
    except BaseException:
        remove_tree(tmp)
        raise


# ---------------------------------------------------------------------------
# charmi.lock


def toml_string(s: str) -> str:
    """``s`` as a TOML basic string."""
    out = ['"']
    for ch in s:
        c = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif c < 0x20 or c == 0x7F:
            out.append("\\u" + format(c, "04x"))
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


class LockedPackage:
    """One ``[[package]]`` of ``charmi.lock``."""

    def __init__(self, name: str):
        self.name = name
        self.version = ""
        self.source = ""
        self.dependencies: list[str] = []
        self.rev = ""
        self.tag = ""
        self.branch = ""
        self.commit = ""
        self.hash = ""
        self.subdir = ""

    def ref(self) -> tuple[str, str]:
        if self.rev != "":
            return ("rev", self.rev)
        if self.tag != "":
            return ("tag", self.tag)
        if self.branch != "":
            return ("branch", self.branch)
        return ("", "")


class Lock:
    def __init__(self) -> None:
        self.packages: list[LockedPackage] = []

    def get(self, name: str) -> LockedPackage | None:
        for p in self.packages:
            if p.name == name:
                return p
        return None


def serialize_lock(lock: Lock) -> str:
    """The text of ``charmi.lock``: ``version = 1`` then one ``[[package]]``
    per package sorted by name, keys in a fixed order."""
    lines = ["# This file is generated by `charmi0 fetch` and `charmi0 update`; do not edit it.",
             f"version = {LOCK_VERSION}"]
    pkgs = sorted(lock.packages, key=lambda p: p.name)
    for p in pkgs:
        lines.append("")
        lines.append("[[package]]")
        lines.append("name = " + toml_string(p.name))
        lines.append("version = " + toml_string(p.version))
        lines.append("source = " + toml_string(p.source))
        deps = sorted(p.dependencies)
        lines.append("dependencies = [" + ", ".join(toml_string(d) for d in deps) + "]")
        if p.rev != "":
            lines.append("rev = " + toml_string(p.rev))
        if p.tag != "":
            lines.append("tag = " + toml_string(p.tag))
        if p.branch != "":
            lines.append("branch = " + toml_string(p.branch))
        if p.commit != "":
            lines.append("commit = " + toml_string(p.commit))
        if p.hash != "":
            lines.append("hash = " + toml_string(p.hash))
        if p.subdir != "":
            lines.append("subdir = " + toml_string(p.subdir))
    return "\n".join(lines) + "\n"


def lock_error(diags: Diagnostics, path: str, text: str, message: str, line: int = 1) -> None:
    src = SourceFile(path, text)
    diags.error("D009", message, P.line_span(src, line), label="here",
                help="fix or delete the lockfile and run `charmi0 fetch` (decisions D-424)")


def parse_lock(path: str, text: str, diags: Diagnostics) -> Lock | None:
    """Read ``charmi.lock``; D009 and None when it is malformed."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        msg = str(exc)
        lock_error(diags, path, text, f"`{path}` is not valid TOML: {msg}", P.toml_error_line(msg))
        return None
    if data.get("version") != LOCK_VERSION:
        lock_error(diags, path, text, f"`{path}` has an unsupported lock version (expected `version = "
                   f"{LOCK_VERSION}`)")
        return None
    lock = Lock()
    pkgs = data.get("package", [])
    if not isinstance(pkgs, list):
        lock_error(diags, path, text, f"`package` in `{path}` must be an array of tables")
        return None
    seen: set[str] = set()
    for entry in pkgs:
        if not isinstance(entry, dict):
            lock_error(diags, path, text, f"a `[[package]]` of `{path}` is not a table")
            return None
        name = entry.get("name")
        if not isinstance(name, str) or name == "":
            lock_error(diags, path, text, f"a `[[package]]` of `{path}` has no `name`")
            return None
        if name in seen:
            lock_error(diags, path, text, f"`{path}` lists the package `{name}` twice")
            return None
        seen.add(name)
        p = LockedPackage(name)
        for key in entry:
            v = entry[key]
            if key == "dependencies":
                ok = isinstance(v, list)
                if ok:
                    for x in v:
                        if not isinstance(x, str):
                            ok = False
                if not ok:
                    lock_error(diags, path, text, f"`dependencies` of `{name}` in `{path}` must be a list of strings")
                    return None
                p.dependencies = list(v)
            elif key in ("version", "source", "rev", "tag", "branch", "commit", "hash", "subdir", "name"):
                if not isinstance(v, str):
                    lock_error(diags, path, text, f"`{key}` of `{name}` in `{path}` must be a string")
                    return None
                if key == "version":
                    p.version = v
                elif key == "source":
                    p.source = v
                elif key == "rev":
                    p.rev = v
                elif key == "tag":
                    p.tag = v
                elif key == "branch":
                    p.branch = v
                elif key == "commit":
                    p.commit = v
                elif key == "hash":
                    p.hash = v
                elif key == "subdir":
                    p.subdir = v
            else:
                lock_error(diags, path, text, f"unknown key `{key}` for `{name}` in `{path}`")
                return None
        if p.source == "":
            lock_error(diags, path, text, f"`{name}` in `{path}` has no `source`")
            return None
        if p.source.startswith("git+") and (len(p.commit) != 40 or not P.is_hex(p.commit) or p.hash == ""):
            lock_error(diags, path, text, f"the git package `{name}` in `{path}` needs a 40-digit `commit` and a "
                       "`hash`")
            return None
        lock.packages.append(p)
    return lock


def read_lock(path: str, diags: Diagnostics) -> Lock | None:
    """The lock at ``path``: None if the file does not exist (no error), or
    after D009 if it is unreadable or malformed (``lock_failed`` tells
    which)."""
    try:
        text = inputs.read_text(path)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        diags.error("D009", f"cannot read `{path}`: {exc}", None,
                    help="fix or delete the lockfile and run `charmi0 fetch` (decisions D-424)")
        return None
    return parse_lock(path, text, diags)


def write_lock(path: str, lock: Lock) -> None:
    """Write the lock atomically (a temporary file beside it, then
    ``os.replace``)."""
    text = serialize_lock(lock)
    d = os.path.dirname(path)
    if d == "":
        d = "."
    fd, tmp = tempfile.mkstemp(prefix=".charmi.lock-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# The dependency graph


class Graph:
    """What resolving produced: ``packages`` (the dependencies, in breadth
    first order, each a ``project.PackageInfo``), ``root_deps`` /
    ``root_dev_deps`` (the root's direct ones), ``ok`` (False after an
    error)."""

    def __init__(self, manifest: P.Manifest):
        self.manifest = manifest
        self.packages: list[P.PackageInfo] = []
        self.by_name: dict[str, P.PackageInfo] = {}
        self.root_deps: list[P.PackageInfo] = []
        self.root_dev_deps: list[P.PackageInfo] = []
        self.ok = True
        # Names whose entries failed (D004 in their manifest, D008, D009): an
        # import of their modules is not reported again as N009.
        self.failed: set[str] = set()

    def install(self, sp: P.SearchPath) -> None:
        """Add the packages and their source roots to ``sp`` (after the
        ``-I`` roots, before ``std``)."""
        sp.packages = list(self.packages)
        sp.failed_packages = set(self.failed)
        sp.root_pkg.deps = list(self.root_deps)
        sp.root_pkg.dev_deps = list(self.root_dev_deps)
        for pkg in self.packages:
            for d in pkg.roots:
                sp.roots.append(P.SourceRoot(d, [pkg.name], "dep", pkg))
        sp.views = {}


class Request:
    """A dependency entry to resolve: ``spec``, the package that wrote it
    (None: the root), the chain of names from the root to the requester."""

    def __init__(self, spec: P.DepSpec, requester: P.PackageInfo | None, chain: list[str]):
        self.spec = spec
        self.requester = requester
        self.chain = chain


def chain_text(chain: list[str], name: str) -> str:
    return " -> ".join(chain + [name])


def spec_source_text(spec: P.DepSpec) -> str:
    if spec.path is not None:
        return f"path `{spec.path}`"
    kind, value = spec.ref()
    return f"git `{spec.git}` ({kind} `{value}`)"


class Resolver:
    """One run of the resolution.  ``mode``: "build" (read the lock and
    the cache, no network, no writes) or "fetch" (also resolve refs and
    fill the cache); ``offline``: "fetch" uses mirrors only;
    ``update_all`` / ``update_names``: re-resolve those ``tag`` /
    ``branch`` entries (`charmi0 update`)."""

    def __init__(self, manifest: P.Manifest, mode: str, cache: str, diags: Diagnostics):
        self.manifest = manifest
        self.mode = mode
        self.cache = cache
        self.diags = diags
        self.offline = False
        self.update_all = False
        self.update_names: set[str] = set()
        self.lock: Lock | None = None
        self.lock_read = False
        self.lock_failed = False
        self.graph = Graph(manifest)
        self.fetched: set[str] = set()
        self.cache_failed = False
        self.root_real = inputs.realpath(manifest.dir if manifest.dir != "" else ".")

    # -- reporting ---------------------------------------------------------

    def fail(self, code: str, message: str, span: Span | None, label: str = "", notes: list[str] | None = None,
             help: str | None = None) -> None:
        self.graph.ok = False
        self.diags.error(code, message, span, label=label, notes=notes, help=help)

    def lock_path(self) -> str:
        return os.path.join(self.manifest.dir, LOCK_NAME)

    def get_lock(self) -> Lock | None:
        if not self.lock_read:
            self.lock_read = True
            before = self.diags.error_count()
            self.lock = read_lock(self.lock_path(), self.diags)
            if self.diags.error_count() > before:
                self.graph.ok = False
                self.lock_failed = True
        return self.lock

    # -- the walk ----------------------------------------------------------

    def run(self) -> Graph:
        m = self.manifest
        root_name = m.name if m.name is not None else "(root)"
        queue: list[Request] = []
        names: set[str] = set()
        for spec in m.dependencies:
            names.add(spec.name)
            queue.append(Request(spec, None, [root_name]))
        for spec in m.dev_dependencies:
            if spec.name in names:
                # One entry per name (D-429): a `[dependencies]` entry is
                # already visible to the `tests/` root.
                self.fail("D008", f"the package `{spec.name}` is in both `[dependencies]` and `[dev-dependencies]`",
                          spec.span, label="second entry",
                          help="a `[dependencies]` entry is visible to `tests/` too: remove this one "
                               "(decisions D-429)")
                self.graph.failed.add(spec.name)
                continue
            queue.append(Request(spec, None, [root_name]))
        i = 0
        while i < len(queue):
            req = queue[i]
            i += 1
            errors = self.diags.error_count()
            pkg = self.resolve_request(req)
            if self.diags.error_count() > errors:
                self.graph.failed.add(req.spec.name)
            if pkg is None:
                continue
            if pkg.manifest is not None:
                for sub in pkg.manifest.dependencies:
                    if sub.name == pkg.name:
                        self.fail("D008", f"the package `{pkg.name}` depends on itself", sub.span,
                                  label="a cycle", notes=[f"`{pkg.name}` is required by "
                                                         f"{chain_text(pkg.chain[:-1], pkg.name)}"],
                                  help="remove the entry (decisions D-424, D-429)")
                        continue
                    queue.append(Request(sub, pkg, pkg.chain))
        self.find_cycles()
        self.mark_dev_only()
        return self.graph

    def add_edge(self, req: Request, pkg: P.PackageInfo) -> None:
        if req.requester is None:
            if req.spec.table == "dev-dependencies":
                if pkg not in self.graph.root_dev_deps:
                    self.graph.root_dev_deps.append(pkg)
            elif pkg not in self.graph.root_deps:
                self.graph.root_deps.append(pkg)
        elif pkg not in req.requester.deps:
            req.requester.deps.append(pkg)

    def resolve_request(self, req: Request) -> P.PackageInfo | None:
        spec = req.spec
        existing = self.graph.by_name.get(spec.name)
        if existing is not None:
            return self.merge_with_existing(req, existing)
        pkg = self.load_package(req)
        if pkg is None:
            return None
        self.graph.by_name[spec.name] = pkg
        self.graph.packages.append(pkg)
        self.add_edge(req, pkg)
        return pkg

    def merge_with_existing(self, req: Request, existing: P.PackageInfo) -> P.PackageInfo | None:
        """A second entry for a package already in the graph: the same
        source is fine (a diamond); a direct entry of the root overrides
        a transitive one; any other difference is D008."""
        spec = req.spec
        same = self.same_source(req, existing)
        if same is None:
            return None
        direct = existing.spec is not None and len(existing.chain) == 2
        if not same and not direct:
            self.fail("D008", f"the package `{spec.name}` is required from two different sources", spec.span,
                      label="second source",
                      notes=[f"first: {chain_text(existing.chain[:-1], existing.name)} "
                             f"({source_text(existing)})",
                             f"second: {chain_text(req.chain, spec.name)} ({spec_source_text(spec)})"],
                      help="a package has one source in a build: make both entries name the same one, or "
                           "name it in the root `[dependencies]` to override (decisions D-424)")
            return None
        if spec.version is not None and existing.version != "":
            self.check_version(spec, existing)
        self.add_edge(req, existing)
        return None  # its own dependencies were queued when it was loaded

    def same_source(self, req: Request, existing: P.PackageInfo) -> bool | None:
        """True if ``req`` names the source ``existing`` came from; None
        after reporting a problem."""
        spec = req.spec
        if spec.path is not None:
            d = self.path_dir(req)
            if d is None:
                return None
            return inputs.realpath(d) == existing.real
        assert spec.git is not None
        if existing.url != spec.git or existing.subdir != "":
            return False
        ekind, evalue = existing.spec.ref() if existing.spec is not None else ("", "")
        kind, value = spec.ref()
        if kind == ekind and value == evalue:
            return True
        # Another ref of the same repository: the same package if both name
        # the same commit (looked up in the mirror; D009 if it is not there).
        try:
            mirror = existing_mirror(self.cache, spec.git)
            commit = resolve_ref(mirror, kind, value)
        except GitError as exc:
            self.fail("D009", f"cannot compare the {kind} `{value}` of `{spec.name}` with the locked commit: {exc}",
                      spec.span, label="here", help="run `charmi0 fetch` (decisions D-424)")
            return None
        return commit == existing.commit

    def check_version(self, spec: P.DepSpec, pkg: P.PackageInfo) -> bool:
        assert spec.version is not None
        req = P.parse_requirement(spec.version)
        have = P.parse_version(pkg.version)
        if req is None or have is None:
            return True
        if not P.version_matches(req, have):
            self.fail("D008", f"the package `{spec.name}` is version {pkg.version}, but `{spec.manifest}` requires "
                      f"`{spec.version}`", spec.span, label="version mismatch",
                      notes=[f"required by {chain_text(self.chain_of(spec), spec.name)}"],
                      help="change the `version` requirement, or the dependency (decisions D-424)")
            return False
        return True

    def chain_of(self, spec: P.DepSpec) -> list[str]:
        for p in self.graph.packages:
            if p.manifest is not None and p.manifest.path == spec.manifest:
                return p.chain
        return [self.manifest.name if self.manifest.name is not None else "(root)"]

    # -- loading one package ------------------------------------------------

    def path_dir(self, req: Request) -> str | None:
        """The directory a ``path`` entry names (relative to the manifest
        holding it); inside the checkout for a package of a git
        repository (D008)."""
        spec = req.spec
        assert spec.path is not None
        base = os.path.dirname(spec.manifest)
        if req.requester is not None:
            base = req.requester.dir
        # Relative to the manifest's real directory, however it was reached
        # (spec 2.1's real paths; D-429).
        d = os.path.normpath(os.path.join(inputs.realpath(base if base != "" else "."), spec.path))
        if req.requester is not None and req.requester.checkout != "":
            real = inputs.realpath(d)
            co = req.requester.checkout
            if real != co and not real.startswith(co + os.sep):
                self.fail("D008", f"the path dependency `{spec.name}` of the git package "
                          f"`{req.requester.name}` leaves its checkout", spec.span, label="outside the checkout",
                          notes=[f"`{spec.path}` is `{d}`"],
                          help="a git package's path dependencies must stay inside its repository "
                               "(decisions D-424)")
                return None
        return d

    def load_package(self, req: Request) -> P.PackageInfo | None:
        spec = req.spec
        pkg_dir = ""
        url = ""
        commit = ""
        hash = ""
        checkout = ""
        subdir = ""
        lock_entry: LockedPackage | None = None
        if spec.path is not None:
            d = self.path_dir(req)
            if d is None:
                return None
            pkg_dir = d
            if req.requester is not None and req.requester.checkout != "":
                checkout = req.requester.checkout
                url = req.requester.url
                commit = req.requester.commit
                hash = req.requester.hash
                subdir = os.path.relpath(inputs.realpath(d), checkout).replace(os.sep, "/")
        else:
            got = self.git_package(spec)
            if got is None:
                return None
            pkg_dir, url, commit, hash, lock_entry = got
            checkout = inputs.realpath(pkg_dir)
        mpath = os.path.join(pkg_dir, P.MANIFEST_NAME)
        if not inputs.isfile(mpath):
            self.fail("D008", f"the dependency `{spec.name}` has no `{P.MANIFEST_NAME}` in `{pkg_dir}`", spec.span,
                      label="not a package", notes=[f"required by {chain_text(req.chain, spec.name)}"],
                      help="a dependency is a directory with a `charmi.toml` that names it (decisions D-424)")
            return None
        before = self.diags.error_count()
        m = P.read_manifest(mpath, self.diags, True)
        if m is None or self.diags.error_count() > before:
            self.graph.ok = False
            return None
        return self.make_package(req, m, pkg_dir, url, commit, hash, checkout, subdir, lock_entry)

    def make_package(self, req: Request, m: P.Manifest, pkg_dir: str, url: str, commit: str, hash: str,
                     checkout: str, subdir: str, lock_entry: LockedPackage | None) -> P.PackageInfo | None:
        spec = req.spec
        where = f"required by {chain_text(req.chain, spec.name)}"
        if m.name is None or m.version is None:
            missing = "name" if m.name is None else "version"
            self.fail("D008", f"the dependency `{spec.name}` in `{pkg_dir}` has no `[package] {missing}`",
                      spec.span, label="not a package", notes=[where],
                      help="a dependency needs `name` and `version` in `[package]` (decisions D-424)")
            return None
        norm = m.name.replace("-", "_")
        if norm != spec.name:
            self.fail("D008", f"the dependency `{spec.name}` is the package `{m.name}`", spec.span,
                      label="name mismatch", notes=[where],
                      help=f"write the key as `{norm}`: it is the package's name with `-` as `_` "
                           "(decisions D-424)")
            return None
        if P.parse_version(m.version) is None:
            self.fail("D008", f"the package `{m.name}` has the version `{m.version}`, which is not a version "
                      "number", spec.span, label="bad version", notes=[where],
                      help='write `version = "1.2.3"` in its `[package]` (decisions D-424)')
            return None
        pkg = P.PackageInfo(spec.name, pkg_dir, m, "dep")
        pkg.version = m.version
        pkg.spec = spec
        pkg.chain = req.chain + [spec.name]
        pkg.url = url
        pkg.commit = commit
        pkg.hash = hash
        pkg.checkout = checkout
        pkg.subdir = subdir
        if url != "":
            pkg.source = "git+" + url
        else:
            pkg.source = "path+" + relative_source(self.manifest.dir, pkg_dir)
        if spec.version is not None and not self.check_version(spec, pkg):
            return None
        if inputs.realpath(pkg_dir) == self.root_real:
            self.fail("D008", f"the dependency `{spec.name}` is the root package itself", spec.span,
                      label="a cycle", notes=[where], help="remove the entry (decisions D-424)")
            return None
        root_name = self.manifest.name.replace("-", "_") if self.manifest.name is not None else ""
        if spec.name == root_name:
            self.fail("D008", f"the dependency `{spec.name}` has the root package's name", spec.span,
                      label="same name as the root", notes=[where],
                      help="every package of a build has its own name: rename one of them (decisions D-429)")
            return None
        if not self.check_roots_inside(pkg, m, req):
            return None
        self.note_ignored(m)
        return pkg

    def check_roots_inside(self, pkg: P.PackageInfo, m: P.Manifest, req: Request) -> bool:
        """The package's source roots (``[source] roots``, and those
        ``[source] path`` entries that lie inside it) must be inside its
        directory; other ``path`` entries are ignored."""
        real = inputs.realpath(pkg.dir)
        ok = True
        for r in m.roots:
            d = os.path.normpath(os.path.join(m.dir, r))
            rr = inputs.realpath(d)
            if rr != real and not rr.startswith(real + os.sep):
                self.fail("D008", f"the source root `{r}` of the dependency `{pkg.name}` is outside the package",
                          req.spec.span, label="root outside the package", notes=[f"it is `{d}`"],
                          help="a dependency's `[source] roots` must be inside its directory (decisions D-424)")
                ok = False
            else:
                pkg.roots.append(d)
        for r in m.path_entries:
            d = os.path.normpath(os.path.join(m.dir, r))
            rr = inputs.realpath(d)
            if (rr == real or rr.startswith(real + os.sep)) and d not in pkg.roots:
                pkg.roots.append(d)
        return ok

    def note_ignored(self, m: P.Manifest) -> None:
        """A dependency's entry-point and out-of-package settings are
        ignored, with a note (D-424)."""
        real = inputs.realpath(m.dir)
        if m.main_span is not None:
            self.diags.note(f"`package.main` in `{m.path}` is ignored: a dependency has no entry point", m.main_span)
        if m.main_stack is not None:
            span = P.key_span(m.source, "package", "main-stack")
            self.diags.note(f"`package.main-stack` in `{m.path}` is ignored: only the root package sets the "
                            "stack", span)
        for r in m.path_entries:
            rr = inputs.realpath(os.path.normpath(os.path.join(m.dir, r)))
            if rr != real and not rr.startswith(real + os.sep):
                self.diags.note(f"`source.path` entry `{r}` in `{m.path}` leaves the package and is ignored",
                                P.key_span(m.source, "source", "path"))

    # -- git ---------------------------------------------------------------

    def git_package(self, spec: P.DepSpec) -> tuple[str, str, str, str, LockedPackage | None] | None:
        """(directory, url, commit, hash, lock entry) of the git
        dependency ``spec``, or None after an error."""
        assert spec.git is not None
        if self.mode == "build":
            return self.git_locked(spec)
        return self.git_fetch(spec)

    def lock_matches(self, entry: LockedPackage, spec: P.DepSpec) -> bool:
        kind, value = spec.ref()
        ekind, evalue = entry.ref()
        return entry.source == "git+" + str(spec.git) and kind == ekind and value == evalue and entry.subdir == ""

    def git_locked(self, spec: P.DepSpec) -> tuple[str, str, str, str, LockedPackage | None] | None:
        assert spec.git is not None
        lock = self.get_lock()
        if self.lock_failed:
            return None  # reported once, when the lock was read
        help = "run `charmi0 fetch` to lock and fetch the dependencies (decisions D-424)"
        if lock is None:
            self.fail("D009", f"the git dependency `{spec.name}` is not locked: there is no `{LOCK_NAME}`", spec.span,
                      label="not locked", help=help)
            return None
        entry = lock.get(spec.name)
        if entry is None or not self.lock_matches(entry, spec):
            self.fail("D009", f"`{LOCK_NAME}` is stale: it does not match the entry `{spec.name}` of "
                      f"`{spec.manifest}`", spec.span, label="stale lock", help=help)
            return None
        d = src_path(self.cache, spec.name, entry.commit)
        marker = read_marker(d)
        if marker is None or marker["commit"] != entry.commit or marker["url"] != spec.git:
            self.fail("D009", f"the git dependency `{spec.name}` ({entry.commit[:12]}) is not in the package cache "
                      f"`{self.cache}`", spec.span, label="not cached", help=help)
            return None
        if marker["hash"] != entry.hash:
            self.fail("D009", f"the package `{spec.name}` at {entry.commit[:12]} has a different content hash than "
                      f"`{LOCK_NAME}` says", spec.span, label="hash mismatch",
                      notes=[f"cached {marker['hash']}", f"locked {entry.hash}"],
                      help=f"the lock was edited or the repository rewritten: run `charmi0 update {spec.name}` "
                           "(decisions D-424, D-429)")
            return None
        if not content_matches(d, entry.hash):
            self.fail("D009", f"the cached package `{spec.name}` in `{d}` does not match its hash", spec.span,
                      label="cache corrupted", notes=[f"locked {entry.hash}"],
                      help="a file of the package cache was changed: run `charmi0 fetch`, which extracts it again "
                           "(decisions D-429)")
            return None
        return d, spec.git, entry.commit, entry.hash, entry

    def git_fetch(self, spec: P.DepSpec) -> tuple[str, str, str, str, LockedPackage | None] | None:
        assert spec.git is not None
        url = spec.git
        lock = self.get_lock()
        if self.lock_failed:
            return None
        entry: LockedPackage | None = None
        if lock is not None:
            entry = lock.get(spec.name)
        kind, value = spec.ref()
        keep = entry is not None and self.lock_matches(entry, spec)
        if keep and kind != "rev" and (self.update_all or spec.name in self.update_names):
            keep = False
        try:
            mirror = ""
            if keep:
                assert entry is not None
                commit = entry.commit
                d = src_path(self.cache, spec.name, commit)
                marker = read_marker(d)
                if marker is not None and marker["commit"] == commit and marker["url"] == url:
                    if marker["hash"] != entry.hash:
                        self.fail("D009", f"the package `{spec.name}` at {commit[:12]} has a different content hash "
                                  f"than `{LOCK_NAME}` says", spec.span, label="hash mismatch",
                                  notes=[f"cached {marker['hash']}", f"locked {entry.hash}"],
                                  help=f"the lock was edited or the repository rewritten: run `charmi0 update "
                                       f"{spec.name}` (decisions D-424, D-429)")
                        return None
                    if content_matches(d, entry.hash):
                        return d, url, commit, entry.hash, entry
                    # A corrupted entry: `extract` below replaces it (D-429).
                mirror = self.mirror_with(url, commit)
            else:
                mirror = self.mirror_for(url)
                commit = resolve_ref(mirror, kind, value)
            d, hash = extract(self.cache, mirror, spec.name, url, commit)
            if keep:
                assert entry is not None
                if hash != entry.hash:
                    self.fail("D009", f"the package `{spec.name}` at {commit[:12]} has a different content hash "
                              f"than `{LOCK_NAME}` says", spec.span, label="hash mismatch",
                              notes=[f"fetched {hash}", f"locked {entry.hash}"],
                              help=f"the repository was rewritten, or the lock edited: run `charmi0 update "
                                   f"{spec.name}` (decisions D-424)")
                    return None
            return d, url, commit, hash, entry
        except CacheError as exc:
            if not self.cache_failed:
                self.cache_failed = True
                self.fail("D009", str(exc), spec.span, label="package cache unusable",
                          help="choose a writable directory with `--package-cache DIR` (decisions D-426, D-429)")
            else:
                self.graph.ok = False
            return None
        except TreeRefused as exc:
            self.fail("D009", f"cannot use the git dependency `{spec.name}` from `{url}`: {exc}", spec.span,
                      label="refused",
                      help="a package's tree must hold only regular files with safe names; fix the repository or "
                           "pin another commit (decisions D-426, D-429)")
            return None
        except GitError as exc:
            self.fail("D009", f"cannot fetch the git dependency `{spec.name}` from `{url}`: {exc}", spec.span,
                      label="fetch failed",
                      help="check the URL and the ref; `--offline` uses only mirrors already in the package cache "
                           "(decisions D-424)")
            return None

    def mirror_for(self, url: str) -> str:
        """The mirror of ``url``, updated once per run (offline: as it
        is)."""
        if self.offline:
            return existing_mirror(self.cache, url)
        if url not in self.fetched:
            self.fetched.add(url)
            return update_mirror(self.cache, url)
        return mirror_path(self.cache, url)

    def mirror_with(self, url: str, commit: str) -> str:
        """A mirror of ``url`` that holds ``commit``: the existing one if it
        does, else (unless offline) a fresh fetch."""
        mirror = mirror_path(self.cache, url)
        if inputs.isfile(os.path.join(mirror, "HEAD")) and has_commit(mirror, commit):
            return mirror
        mirror = self.mirror_for(url)
        if not has_commit(mirror, commit):
            raise GitError(f"the locked commit {commit[:12]} is no longer in the repository (run `charmi0 "
                           "update NAME` to lock a new one)")
        return mirror

    # -- the finished graph -------------------------------------------------

    def find_cycles(self) -> None:
        """D008 for a dependency cycle among the packages (the root cannot
        be required: ``make_package`` refuses its directory).  Iterative,
        so a chain of thousands of packages does not recurse."""
        state: dict[str, int] = {}  # 1: on the current path, 2: done
        reported: set[str] = set()
        for start in self.graph.packages:
            if state.get(start.name, 0) != 0:
                continue
            state[start.name] = 1
            path: list[str] = [start.name]
            frames: list[tuple[P.PackageInfo, int]] = [(start, 0)]
            while len(frames) > 0:
                p, idx = frames.pop()
                if idx < len(p.deps):
                    frames.append((p, idx + 1))
                    q = p.deps[idx]
                    qs = state.get(q.name, 0)
                    if qs == 1:
                        cyc = path[path.index(q.name):] + [q.name]
                        key = " ".join(sorted(cyc))
                        if key not in reported:
                            reported.add(key)
                            span = edge_span(p, q)
                            self.fail("D008", "dependency cycle: " + " -> ".join(cyc), span, label="part of a cycle",
                                      notes=[f"`{q.name}` is first required by {chain_text(q.chain[:-1], q.name)}"],
                                      help="packages cannot depend on each other in a loop (decisions D-424)")
                    elif qs == 0:
                        state[q.name] = 1
                        path.append(q.name)
                        frames.append((q, 0))
                else:
                    state[p.name] = 2
                    path.pop()

    def mark_dev_only(self) -> None:
        """``dev_only`` for the packages only the root's
        ``[dev-dependencies]`` reach."""
        reach: set[int] = set()
        work: list[P.PackageInfo] = list(self.graph.root_deps)
        while len(work) > 0:
            p = work.pop()
            if id(p) in reach:
                continue
            reach.add(id(p))
            for q in p.deps:
                work.append(q)
        for p in self.graph.packages:
            p.dev_only = id(p) not in reach


def edge_span(p: P.PackageInfo, q: P.PackageInfo) -> Span | None:
    """The span of the entry of ``p``'s manifest that requires ``q`` (where
    a cycle closes; D-429), else ``q``'s first entry."""
    if p.manifest is not None:
        for spec in p.manifest.dependencies:
            if spec.name == q.name:
                return spec.span
    return q.spec.span if q.spec is not None else None


def source_text(pkg: P.PackageInfo) -> str:
    if pkg.url != "":
        return f"git `{pkg.url}` at {pkg.commit[:12]}"
    return f"path `{pkg.dir}`"


def relative_source(root_dir: str, pkg_dir: str) -> str:
    """``../util``: ``pkg_dir`` relative to the root manifest's directory,
    with ``/`` separators."""
    base = root_dir if root_dir != "" else "."
    rel = os.path.relpath(os.path.abspath(pkg_dir), inputs.realpath(base))
    return rel.replace(os.sep, "/")


# ---------------------------------------------------------------------------
# Entry points


def load_for_build(manifest: P.Manifest, diags: Diagnostics, package_cache: str | None) -> Graph:
    """The dependencies of ``manifest`` as ``build``, ``check``, ``test``
    and the language server see them: from ``charmi.lock`` and the package
    cache, never the network (D009 for a stale or uncached git dependency;
    D008 for a dependency that cannot be resolved)."""
    r = Resolver(manifest, "build", package_cache_dir(package_cache), diags)
    return r.run()


def lock_of(graph: Graph) -> Lock:
    """The lock for a resolved graph: every package, sorted by name."""
    lock = Lock()
    for pkg in graph.packages:
        e = LockedPackage(pkg.name)
        e.version = pkg.version
        e.source = pkg.source
        names: list[str] = []
        for d in pkg.deps:
            names.append(d.name)
        e.dependencies = sorted(names)
        if pkg.url != "":
            e.commit = pkg.commit
            e.hash = pkg.hash
            e.subdir = pkg.subdir
            if pkg.subdir == "" and pkg.spec is not None:
                kind, value = pkg.spec.ref()
                if kind == "rev":
                    e.rev = value
                elif kind == "tag":
                    e.tag = value
                elif kind == "branch":
                    e.branch = value
        lock.packages.append(e)
    return lock


def fetch_graph(manifest: P.Manifest, diags: Diagnostics, package_cache: str | None, offline: bool,
                verify: bool, update_all: bool, update_names: list[str]) -> Graph:
    """`charmi0 fetch` / `update`: resolve every dependency (keeping the
    locked commits of unchanged entries), fill the cache and write
    ``charmi.lock`` (not after an error; nothing at all when the graph has
    no dependency).  ``verify`` rehashes every cached git package."""
    r = Resolver(manifest, "fetch", package_cache_dir(package_cache), diags)
    r.offline = offline
    r.update_all = update_all
    r.update_names = set(update_names)
    g = r.run()
    for name in update_names:
        if name not in g.by_name and g.ok:
            diags.error("D008", f"`charmi0 update {name}`: the package `{name}` is not in the dependency graph",
                        None, help="name a package of `charmi.toml`'s dependencies (decisions D-424)")
            g.ok = False
    if g.ok and verify:
        for pkg in g.packages:
            if pkg.url != "" and pkg.subdir == "":
                try:
                    actual = hash_directory(pkg.dir)
                except (OSError, GitError) as exc:
                    diags.error("D009", f"cannot hash `{pkg.dir}`: {exc}", pkg.spec.span if pkg.spec else None)
                    g.ok = False
                    continue
                if actual != pkg.hash:
                    diags.error("D009", f"the cached package `{pkg.name}` in `{pkg.dir}` does not match its hash "
                                f"({actual} instead of {pkg.hash})", pkg.spec.span if pkg.spec else None,
                                label="cache corrupted", help="run `charmi0 fetch` again, which extracts it again "
                                "(decisions D-424, D-429)")
                    g.ok = False
    if g.ok and diags.error_count() == 0:
        path = os.path.join(manifest.dir, LOCK_NAME)
        lock = lock_of(g)
        if len(lock.packages) > 0 or inputs.exists(path):
            try:
                write_lock(path, lock)
            except OSError as exc:
                diags.error("D009", f"cannot write `{path}`: {exc}", None)
                g.ok = False
    return g


# ---------------------------------------------------------------------------
# Roots: collisions and overlaps


def top_level_names(root: P.SourceRoot) -> set[str]:
    """The module and package names directly below a root: the stems of
    its ``*.charmi`` files and its sub-directories that spell an
    identifier."""
    out: set[str] = set()
    try:
        names = inputs.listdir(root.dir)
    except OSError:
        return out
    for n in names:
        full = os.path.join(root.dir, n)
        if n.endswith(P.SOURCE_EXT):
            stem = n[:len(n) - len(P.SOURCE_EXT)]
            if P.is_identifier(stem) and inputs.isfile(full):
                out.add(stem)
        elif P.is_identifier(n) and inputs.isdir(full):
            out.add(n)
    return out


def overlaps(a: str, b: str) -> bool:
    """One real path is the other or below it."""
    if a == b:
        return True
    return a.startswith(b + os.sep) or b.startswith(a + os.sep)


def check_roots(sp: P.SearchPath, diags: Diagnostics) -> None:
    """D008 for (1) a package name that is a top-level module or directory
    of another source root (the root package's roots, ``[source] path``,
    ``-I``, another dependency's roots), and (2) a ``[source] path``,
    ``-I``, ``tests/`` or own root overlapping a dependency's root, or two
    dependencies' roots overlapping (D-109; D-424).  Real paths are taken
    once per root, so the pairs cost no system calls."""
    reported: set[str] = set()
    tops: dict[int, set[str]] = {}
    real_of: dict[str, str] = {}
    for pkg in sp.packages:
        span = pkg.spec.span if pkg.spec is not None else None
        mine: list[tuple[str, str]] = []
        for d in pkg.roots:
            if d not in real_of:
                real_of[d] = inputs.realpath(d)
            mine.append((d, real_of[d]))
        for r in sp.roots:
            if r.kind == "std" or r.package is pkg:
                continue
            if id(r) not in tops:
                tops[id(r)] = top_level_names(r)
            # Another dependency's top-level names are unprefixed only in its
            # own view, so they clash only with its direct dependencies
            # (D-429); the root package's roots clash with every name.
            seen_unprefixed = r.kind != "dep" or (r.package is not None and pkg in r.package.deps)
            if seen_unprefixed and pkg.name in tops[id(r)]:
                key = "name:" + pkg.name + ":" + r.real
                if key not in reported:
                    reported.add(key)
                    diags.error("D008", f"the package name `{pkg.name}` is also a module or directory of the source "
                                f"root `{r.dir}`", span, label="name collision",
                                notes=[f"`import {pkg.name}.…` would be ambiguous"],
                                help="rename the module or directory (or the package): a package name must not "
                                     "equal a top-level name of another root (decisions D-424)")
            for d, dr in mine:
                if overlaps(dr, r.real):
                    lo = min(dr, r.real)
                    hi = max(dr, r.real)
                    key = "overlap:" + lo + ":" + hi
                    if key in reported:
                        continue
                    reported.add(key)
                    diags.error("D008", f"the source root `{d}` of the dependency `{pkg.name}` overlaps the source "
                                f"root `{r.dir}`", span, label="overlapping roots",
                                help="a module would have two paths; keep a dependency's directory apart from the "
                                     "other roots (decisions D-109, D-424)")


# ---------------------------------------------------------------------------
# Command line: charmi0 fetch / update


FETCH_USAGE = """usage:
  charmi0 fetch [--offline] [--verify] [--package-cache DIR] [--error-format=human|short]
  charmi0 update [NAME...] [--offline] [--package-cache DIR] [--error-format=human|short]
"""


def main(command: str, argv: list[str]) -> int:
    """`charmi0 fetch` and `charmi0 update` (phase 7a, decisions D-424):
    resolve the dependencies of the package around the current directory,
    fill the package cache and write ``charmi.lock``.  ``fetch`` keeps the
    locked commits of unchanged entries; ``update [NAME...]`` re-resolves
    their ``tag`` / ``branch`` (every one without NAME) first.
    ``--offline`` uses mirrors already in the cache; ``--verify`` rehashes
    the cached packages.  Exit status 0, 1 for D004/D008/D009, 2 for usage
    errors."""
    import sys
    offline = False
    verify = False
    cache: str | None = None
    fmt = "human"
    names: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--offline":
            offline = True
        elif a == "--verify" and command == "fetch":
            verify = True
        elif a == "--package-cache" or a.startswith("--package-cache="):
            if a == "--package-cache":
                if i + 1 >= len(argv):
                    sys.stderr.write("error: `--package-cache` needs a directory\n\n" + FETCH_USAGE)
                    return 2
                cache = argv[i + 1]
                i += 1
            else:
                cache = a[len("--package-cache="):]
            if cache == "":
                sys.stderr.write("error: `--package-cache` needs a directory\n\n" + FETCH_USAGE)
                return 2
        elif a == "--error-format" or a.startswith("--error-format="):
            if a == "--error-format":
                if i + 1 >= len(argv):
                    sys.stderr.write("error: `--error-format` needs a value\n\n" + FETCH_USAGE)
                    return 2
                fmt = argv[i + 1]
                i += 1
            else:
                fmt = a[len("--error-format="):]
            if fmt != "human" and fmt != "short":
                sys.stderr.write(f"error: invalid --error-format `{fmt}` (expected human or short)\n\n" + FETCH_USAGE)
                return 2
        elif a == "-h" or a == "--help":
            sys.stdout.write(FETCH_USAGE)
            return 0
        elif a.startswith("-"):
            sys.stderr.write(f"error: unknown option `{a}`\n\n" + FETCH_USAGE)
            return 2
        elif command == "update":
            names.append(a)
        else:
            sys.stderr.write(f"error: unexpected argument `{a}`\n\n" + FETCH_USAGE)
            return 2
        i += 1
    found = P.find_manifest(".")
    if found is None:
        sys.stderr.write(f"error: `{command}` must run inside a package (a directory with `{P.MANIFEST_NAME}`, here "
                         f"or above)\n\n" + FETCH_USAGE)
        return 2
    diags = Diagnostics()
    manifest = P.read_manifest(found, diags)
    ok = False
    count = 0
    if manifest is not None and not diags.has_errors:
        g = fetch_graph(manifest, diags, cache, offline, verify, command == "update", names)
        ok = g.ok and not diags.has_errors
        count = len(g.packages)
    if len(diags.items) > 0:
        sys.stdout.flush()
        sys.stderr.write(diags.render(fmt))
        sys.stderr.flush()
    if not ok:
        return 1
    if count == 0:
        sys.stdout.write("no dependencies\n")
    else:
        sys.stdout.write(f"locked {count} package{'s' if count != 1 else ''} in "
                         f"{os.path.join(os.path.dirname(found), LOCK_NAME)}\n")
    return 0
