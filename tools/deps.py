#!/usr/bin/env python3
"""Fetches the vendored dependencies of third_party/deps.toml.

    python3 tools/deps.py fetch [NAME...] [--link DIR] [--cache DIR]
    python3 tools/deps.py list
    python3 tools/deps.py add NAME URL [--license SPDX] [--version V]
    python3 tools/deps.py bind NAME [OUT.charmi]
    python3 tools/deps.py build NAME [--arch A] ...
    python3 tools/deps.py patch NAME [--save]

``add`` downloads URL once, hashes it, caches it as NAME's tree and appends ``[NAME]`` (a ``build = "c-sources"``
entry, ``version`` from the url unless given) to third_party/deps.toml; ``bind`` writes NAME's raw std bindings
(tools/cdep_build.py; docs/internals/14-standard-library.md "Adding a static library: 3 steps").

``fetch`` downloads each archive (once), checks its sha256 (a mismatch or an unreachable host
is fatal: it fails closed and unpacks nothing), unpacks it into
``<cache>/<name>-<sha256[:12]>/`` (``$CHARMI_DEPS_CACHE``, else ``~/.cache/charmi/deps``) and
prints the tree's root: the archive's single top-level directory, else the entry itself.  An entry with
``unpack = false`` (the wasm seed, ``seed``) is one file, kept as downloaded: ``fetch`` prints the file.  An
optional ``git = "REV:PATH"`` is where the same bytes are when the url cannot be reached (a blob in this
repository's history; checked against the same sha256).  With one
NAME, ``--link DIR`` also makes DIR a symbolic link to that root, which is how a package's
`[build] c_sources` / `c_include` (relative to its charmi.toml) reach a fetched tree.
An entry with ``source = "OTHER"`` (LLVM-libc, libc++, charmc's static LLVM: ``source = "llvm"``) is built from
OTHER's tree by its ``hook`` (``build = "cmake-runtimes"``): the hook script builds it (``build NAME`` runs it with
the remaining arguments) and its ``pristine_source()`` gives the unpatched tree.

``patches`` (any entry; tools/dep_patches.py) lists patch directories applied in order to the fetched tree before
the build; ``patch NAME`` opens a git checkout of the patched tree (build/deps-patch/NAME) to edit, one commit per
patch, and ``patch NAME --save`` writes the commits back as the patch files (docs/internals/14-standard-library.md "Patching a vendored
library").
Stdlib only; ``./x deps`` runs it.
"""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.error
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # `./x deps` runs it with -I
import _common  # noqa: E402
import cache_entry  # noqa: E402
import dep_patches  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(ROOT, "third_party", "deps.toml")
CACHE_ENV = "CHARMI_DEPS_CACHE"
KEYS = ("version", "url", "sha256")
GIT_KEYS = ("version", "commit", "date", "repo")  # a `fetch = "git"` table: the builders fetch it themselves
DERIVED_KEYS = ("source", "build", "hook")  # a table built from another entry's tree by a hook script


def is_git(d: dict[str, str]) -> bool:
    return d.get("fetch") == "git"


def is_derived(d: dict[str, str]) -> bool:
    """Whether the entry is built from another entry's tree (``source``), with no tree or license of its own."""
    return "source" in d


def primary(deps: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """The entries with a tree and a license of their own (not ``source = ...``)."""
    return {n: d for n, d in deps.items() if not is_derived(d)}


die = functools.partial(_common.die, "deps")


def manifest(path: str = "") -> dict[str, dict[str, str]]:
    path = path or MANIFEST   # read at the call: tests point MANIFEST at a scratch file
    with open(path, "rb") as f:
        deps = tomllib.load(f)
    for name, d in deps.items():
        for k in DERIVED_KEYS if is_derived(d) else GIT_KEYS if is_git(d) else KEYS:
            if not isinstance(d.get(k), str) or d[k] == "":
                die(f"{path}: [{name}] needs `{k}`")
        if is_derived(d):
            if d["source"] not in deps or is_derived(deps[d["source"]]):
                die(f"{path}: [{name}] source `{d['source']}` is not an entry with a tree of its own")
            d["version"] = deps[d["source"]]["version"]
        elif is_git(d):
            if len(d["commit"]) != 40:
                die(f"{path}: [{name}] commit is not 40 hex digits")
        elif len(d["sha256"]) != 64:
            die(f"{path}: [{name}] sha256 is not 64 hex digits")
    return deps


def cache_root(override: str = "") -> str:
    return override or os.environ.get(CACHE_ENV, "") or os.path.join(os.path.expanduser("~"), ".cache", "charmi", "deps")


def untrusted_cache(root: str) -> str:
    """Why the cache directory ``root`` cannot be trusted, or "" when it can (or does not exist yet).  A complete
    entry is used without hashing its tree again, so a directory another user owns or may write into could hand
    this one a planted tree: it must be ours and not writable by every user (Go's module cache and Cargo's
    registry cache make the same assumption of their own directories)."""
    try:
        st = os.stat(root)
    except FileNotFoundError:
        return ""
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return f"{root} belongs to uid {st.st_uid}, not to this user"
    # Group-writable is left alone: with per-user groups (umask 002) it is the default.
    if st.st_mode & 0o002:
        return f"{root} is writable by every user (mode {st.st_mode & 0o777:o})"
    return ""


sha256_of = _common.sha256_file


def entry_dir(name: str, d: dict[str, str], cache: str = "") -> str:
    """The cache entry of dependency ``name`` (complete once it holds a COMPLETE marker)."""
    return os.path.join(cache_root(cache), f"{name}-{d['sha256'][:12]}")


def is_file(d: dict[str, str]) -> bool:
    """Whether the dependency is one file kept as downloaded (``unpack = false``), not an archive."""
    return d.get("unpack", True) is False


RELEASE_URL = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/releases/download/([^/]+)/([^/]+)$")


class _DropAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """An asset download redirects to object storage, which rejects a GitHub token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.headers.pop("Authorization", None)
        return new


def open_url(req: urllib.request.Request):  # type: ignore[no-untyped-def]
    """The response for ``req`` (tests replace this)."""
    return urllib.request.build_opener(_DropAuthOnRedirect).open(req)


def github_token() -> str:
    """$GITHUB_TOKEN, else $GH_TOKEN, else `gh auth token`; empty when there is none."""
    for var in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(var):
            return os.environ[var]
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def save(url: str, part: str, headers: dict[str, str]) -> None:
    with open_url(urllib.request.Request(url, headers=headers)) as resp, open(part, "wb") as f:
        shutil.copyfileobj(resp, f)


def download_github_asset(m: re.Match[str], token: str, part: str) -> None:
    """A release asset of a private repository: the API lists the release's assets, then serves the asset."""
    owner, repo, tag, asset = m.groups()
    auth = {"Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28"}
    api = f"https://api.github.com/repos/{owner}/{repo}/releases"
    listing = urllib.request.Request(f"{api}/tags/{tag}", headers={**auth, "Accept": "application/vnd.github+json"})
    with open_url(listing) as r:
        ids = [a["id"] for a in json.load(r)["assets"] if a["name"] == asset]
    if not ids:
        raise OSError(f"release {tag} of {owner}/{repo} has no asset {asset}")
    save(f"{api}/assets/{ids[0]}", part, {**auth, "Accept": "application/octet-stream"})


def download_url(url: str, part: str) -> None:
    """The url's bytes into ``part``.  A github.com release asset is fetched through the API when GITHUB_TOKEN or
    GH_TOKEN is set, or after a plain 401/403/404 (a private repository answers 404) with `gh auth token`."""
    m = RELEASE_URL.match(url)
    token = ""
    if m and (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")):
        token = github_token()
    else:
        try:
            return save(url, part, {})
        except urllib.error.HTTPError as exc:
            if not m or exc.code not in (401, 403, 404):
                raise
            token = github_token()
            if not token:
                raise OSError(f"{exc} (private repository? set GITHUB_TOKEN or run `gh auth login`)") from exc
    assert m
    download_github_asset(m, token, part)


def download(name: str, d: dict[str, str], part: str) -> None:
    """The url's bytes into ``part``, else the ``git`` fallback's; fatal when neither is reachable."""
    sys.stderr.write(f"deps: downloading {d['url']}\n")
    try:
        download_url(d["url"], part)
        return
    except (OSError, ValueError, KeyError) as exc:
        if os.path.exists(part):
            os.unlink(part)
        if not d.get("git"):
            die(f"cannot reach {d['url']}: {exc} (the host must be reachable once)")
        sys.stderr.write(f"deps: cannot reach {d['url']} ({exc}); using git {d['git']}\n")
    with open(part, "wb") as f:
        if subprocess.run(["git", "-C", ROOT, "show", d["git"]], stdout=f).returncode != 0:
            f.close()
            os.unlink(part)
            die(f"{name}: cannot reach {d['url']} and git has no {d['git']}")


def unpack(archive: str, out: str) -> None:
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(out)
    else:
        with tarfile.open(archive) as t:
            t.extractall(out, filter="data")


def install(name: str, d: dict[str, str], entry: str) -> None:
    """Downloads (checked) and unpacks dependency ``name`` into ``entry``; the tree is staged and renamed into
    place, then the COMPLETE marker is written."""
    tree, marker = os.path.join(entry, "tree"), os.path.join(entry, "COMPLETE")
    os.makedirs(entry, exist_ok=True)
    archive = os.path.join(entry, os.path.basename(d["url"]))
    if not os.path.isfile(archive) or sha256_of(archive) != d["sha256"]:
        part = archive + ".part"
        download(name, d, part)
        if sha256_of(part) != d["sha256"]:
            got = sha256_of(part)
            os.unlink(part)
            die(f"{name}: sha256 of {d['url']} is {got}, not {d['sha256']}; refusing to unpack")
        os.replace(part, archive)
    staged = cache_entry.stage_dir(tree)
    if is_file(d):
        shutil.copyfile(archive, os.path.join(staged, os.path.basename(archive)))
    else:
        unpack(archive, staged)
    cache_entry.publish(staged, tree, replace=True)  # the marker is absent: any tree here is a leftover
    with open(marker + ".part", "w", encoding="utf-8") as f:
        f.write("ok\n")
    os.replace(marker + ".part", marker)


def fetch(name: str, deps: dict[str, dict[str, str]], cache: str = "") -> str:
    """The root of dependency ``name``'s unpacked tree, or its file (``unpack = false``), downloading and checking
    when needed."""
    if name not in deps:
        die(f"no dependency `{name}` in {MANIFEST} (have: {', '.join(deps)})")
    d = deps[name]
    if is_git(d):
        die(f"`{name}` is a git pin ({d['commit'][:12]}): its builders fetch it")
    if is_derived(d):
        die(f"`{name}` is built from [{d['source']}]'s tree by {d['hook']}: `./x deps build {name}`")
    if why := untrusted_cache(cache_root(cache)):
        die(f"refusing the dependency cache: {why}; point {CACHE_ENV} at a directory only you can write")
    entry = entry_dir(name, d, cache)
    tree, marker = os.path.join(entry, "tree"), os.path.join(entry, "COMPLETE")
    if not os.path.isfile(marker):
        with cache_entry.exclusive(entry):
            if not os.path.isfile(marker):
                install(name, d, entry)
    if is_file(d):
        return os.path.join(tree, os.path.basename(d["url"]))
    tops = os.listdir(tree)
    return os.path.join(tree, tops[0]) if len(tops) == 1 and os.path.isdir(os.path.join(tree, tops[0])) else tree


def load_hook(d: dict[str, str]):  # type: ignore[no-untyped-def]
    """The module of a derived entry's ``hook`` script."""
    import importlib.util
    path = os.path.join(ROOT, d["hook"])
    spec = importlib.util.spec_from_file_location(os.path.splitext(os.path.basename(path))[0], path)
    if spec is None or spec.loader is None:
        die(f"cannot load the hook {d['hook']}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def upstream(name: str, deps: dict[str, dict[str, str]]) -> str:
    """What ``name``'s patches apply to, for messages: the tree's entry, version and commit."""
    d = deps[name]
    src = d.get("source", name)
    pin = deps[src]
    return f"{src} {pin['version']}" + (f" ({pin['commit'][:12]})" if is_git(pin) else "")


def pristine(name: str, deps: dict[str, dict[str, str]], cache: str = "") -> str:
    """The unpatched tree ``name`` is built from: its fetched archive, or its hook's ``pristine_source()``."""
    if name not in deps:
        die(f"no dependency `{name}` in {MANIFEST} (have: {', '.join(deps)})")
    d = deps[name]
    if not is_derived(d):
        return fetch(name, deps, cache)
    hook = load_hook(d)
    if not hasattr(hook, "pristine_source"):
        die(f"[{name}]'s hook {d['hook']} has no pristine_source()")
    return str(hook.pristine_source())


def patched(name: str, deps: dict[str, dict[str, str]], cache: str = "") -> str:
    """The tree of an archive entry with its ``patches`` applied (the fetched tree when it has none): a copy at
    ``<cache>/<name>-<sha256[:12]>-patched-<patches digest>/``."""
    tree = fetch(name, deps, cache)
    patches = dep_patches.files(deps[name])
    if not patches:
        return tree
    out = entry_dir(name, deps[name], cache) + "-patched-" + dep_patches.digest(patches)
    return dep_patches.patched_tree(tree, out, patches, upstream(name, deps))


def main_patch(argv: list[str]) -> int:
    if len(argv) not in (1, 2) or (len(argv) == 2 and argv[1] != "--save"):
        sys.stderr.write(__doc__ or "")
        return 2
    deps, name = manifest(), argv[0]
    if name not in deps:
        die(f"no dependency `{name}` in {MANIFEST} (have: {', '.join(deps)})")
    if len(argv) == 2:
        out, written = dep_patches.save_work(name, deps[name])
        rel = os.path.relpath(out, ROOT) + "/"
        if dep_patches.KEY not in deps[name]:
            with open(MANIFEST, encoding="utf-8") as f:
                text = f.read()
            with open(MANIFEST, "w", encoding="utf-8") as f:
                f.write(set_entry(text, name, {dep_patches.KEY: rel}))
        sys.stdout.write(f"deps: wrote {len(written)} patches of [{name}] to {rel}; its next build applies them\n")
        return 0
    work = dep_patches.open_work(name, pristine(name, deps), dep_patches.files(deps[name]), upstream(name, deps))
    sys.stdout.write(work + "\n")
    sys.stderr.write(f"deps: edit and commit there (one commit per patch), then `./x deps patch {name} --save`\n")
    return 0


def adopt(name: str, d: dict[str, str], path: str, cache: str = "") -> str:
    """Installs the local file ``path`` as dependency ``name``'s (``unpack = false``) cache entry, as if downloaded
    (``./x seed-step``: the seed just built, before its release asset is reachable); its sha256 must be
    ``d``'s.  Returns the cached file."""
    if sha256_of(path) != d["sha256"]:
        die(f"{name}: sha256 of {path} is not {d['sha256']}")
    entry = entry_dir(name, d, cache)
    with cache_entry.exclusive(entry):
        if not os.path.isfile(os.path.join(entry, "COMPLETE")):
            os.makedirs(entry, exist_ok=True)
            archive = os.path.join(entry, os.path.basename(d["url"]))
            shutil.copyfile(path, archive + ".part")
            os.replace(archive + ".part", archive)
            install(name, d, entry)
    return fetch(name, {name: d}, cache)


def set_entry(text: str, name: str, fields: dict[str, str | None]) -> str:
    """deps.toml ``text`` with ``[name]``'s string fields set (None removes the line); other lines unchanged."""
    m = re.search(r"(?ms)^\[" + re.escape(name) + r"\][^\n]*\n(.*?)(?=^\[|\Z)", text)
    if m is None:
        die(f"no [{name}] table")
    body = m.group(1)
    for key, value in fields.items():
        line = re.compile(r"(?m)^" + re.escape(key) + r" = .*\n")
        new = "" if value is None else f'{key} = "{value}"\n'
        if line.search(body):
            body = line.sub(lambda _m: new, body, count=1)
        else:
            body = new + body
    return text[:m.start(1)] + body + text[m.end(1):]


def version_of(url: str) -> str:
    """The release in an archive's url: ``v1.2.3``, ``zlib-1.3.1.tar.gz`` and ``20190724.tar.gz`` give the digits."""
    base = re.sub(r"\.(tar\.[a-z0-9]+|tgz|zip)$", "", os.path.basename(url))
    m = re.search(r"(\d+(?:\.\d+)*)$", base)
    return m.group(1) if m else ""


def new_entry(name: str, url: str, sha: str, version: str, license_id: str) -> str:
    """The deps.toml table of a new `c-sources` dependency, with the keys a person fills in commented out."""
    return (f'[{name}]\nversion = "{version}"\nurl = "{url}"\nsha256 = "{sha}"\nlicense = "{license_id}"\n'
            f'build = "c-sources"   # tools/cdep_build.py\n'
            f'sources = []   # C files (globs) in the unpacked tree\n'
            f'# include = ["."]   headers = []   defines = []   targets = ["linux", "macos", "wasm32"]\n'
            f'# std = "{name}_raw"   confine = ["std/{name}/"]\n')


def add(name: str, url: str, version: str, license_id: str, path: str = MANIFEST) -> str:
    """Pins ``url`` as dependency ``name``: downloads it once, appends its table (before ``[seed]``, which stays
    last) and caches its tree.  Returns the tree's root."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if re.search(r"(?m)^\[" + re.escape(name) + r"\]", text):
        die(f"[{name}] is already in {path}")
    version = version or version_of(url)
    if version == "" or "-" in version:
        die(f"no version in {url} (one without `-`, which separates an entry's fields): pass --version")
    os.makedirs(cache_root(), exist_ok=True)
    part = os.path.join(cache_root(), f".{name}-add-{os.getpid()}")
    download(name, {"url": url}, part)
    try:
        sha = sha256_of(part)
        table = new_entry(name, url, sha, version, license_id)
        at = text.find("\n[seed]")
        text = text + "\n" + table if at < 0 else text[:at + 1] + table + "\n" + text[at + 1:]
        d = {"version": version, "url": url, "sha256": sha}
        root = adopt(name, d, part)
    finally:
        os.unlink(part)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return root


def link(root: str, dest: str) -> None:
    if os.path.islink(dest):
        os.unlink(dest)
    elif os.path.exists(dest):
        die(f"{dest} exists and is not a symbolic link")
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    os.symlink(root, dest)


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("fetch", "list", "add", "bind", "build", "patch"):
        sys.stderr.write(__doc__ or "")
        return 2
    if argv[0] in ("bind", "build"):
        import cdep_build  # it imports this module
        return cdep_build.main(argv if argv[0] == "bind" else argv[1:])
    if argv[0] == "patch":
        return main_patch(argv[1:])
    if argv[0] == "add":
        return main_add(argv[1:])
    deps = manifest()
    if argv[0] == "list":
        for name, d in deps.items():
            pin = "from:" + d["source"] if is_derived(d) else d["commit"][:12] if is_git(d) else d["sha256"][:12]
            sys.stdout.write(f"{name} {d['version']} {pin} {d.get('build', 'git' if is_git(d) else '')}\n")
        return 0
    names, dest, cache, i = [], "", "", 1
    while i < len(argv):
        if argv[i] in ("--link", "--cache") and i + 1 < len(argv):
            if argv[i] == "--link":
                dest = argv[i + 1]
            else:
                cache = argv[i + 1]
            i += 1
        elif argv[i].startswith("-"):
            sys.stderr.write(__doc__ or "")
            return 2
        else:
            names.append(argv[i])
        i += 1
    if dest and len(names) != 1:
        die("--link needs exactly one NAME")
    for name in names or [n for n, d in primary(deps).items() if not is_git(d)]:
        root = fetch(name, deps, cache)
        if dest:
            link(root, dest)
        sys.stdout.write(root + "\n")
    return 0


def main_add(argv: list[str]) -> int:
    opts = {"--license": "", "--version": ""}
    words: list[str] = []
    i = 0
    while i < len(argv):
        if argv[i] in opts and i + 1 < len(argv):
            opts[argv[i]] = argv[i + 1]
            i += 2
        elif argv[i].startswith("-"):
            sys.stderr.write(__doc__ or "")
            return 2
        else:
            words.append(argv[i])
            i += 1
    if len(words) != 2:
        sys.stderr.write(__doc__ or "")
        return 2
    name, url = words
    if not opts["--license"]:
        die("add needs --license SPDX (the dependency's license, e.g. MIT, CC0-1.0)")
    root = add(name, url, opts["--version"], opts["--license"])
    sys.stdout.write(f"deps: [{name}] added to {MANIFEST}; its tree is {root}\n"
                     f"deps: next: fill in `sources`, then `./x run -- uv run python tools/cdep_build.py {name} --arch all`\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
