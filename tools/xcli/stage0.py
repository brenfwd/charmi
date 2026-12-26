"""Stage 0 of the new compiler (`charmi`, compiler/): the compiler that builds it, and the cached binaries of the
bootstrap chain (docs/bootstrap.md "The frozen bootstrap").

Day to day, stage 0 is a pinned prebuilt `charmi`: third_party/deps.toml `[stage0-HOST]`, one gzip'd binary
(`unpack = false`) fetched and sha256-checked like the wasm seed, unpacked once into the chain cache.  From nothing,
it is the bootstrap commit's own `charmi` (`[bootstrap]`, a `fetch = "git"` pin: the last commit with the old
compiler, so its tree is `charmc/` and `charmc2/`): the wasm seed builds that commit's old compiler
(bootstrap/wasm_bootstrap.sh `--head-src` over its charmc/ and std/, taken with `git archive` into the cache; the
checkout is never touched), which builds that commit's charmc2/.  Then come the steps (`[bootstrap-step-1]`, `-2`, ...):
commits whose compiler/ the compiler before them builds, so the tree may use what the bootstrap commit's refuses.

`find()` is what `./x build` and `./x selfhost` build with: the pinned stage 0, else the chain's `charmi` (built
when missing)."""

from __future__ import annotations

import gzip
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass

from xcli.common import ROOT

# A stage 0 is one of two compilers, which take different build commands (`build_argv`).
CHARMI = "charmi"  # the new compiler: `build src/main.charmi --backend native`, LLVM linked by ld.lld words
OLD = "old"  # the bootstrap commit's old compiler: `build --bin charmc`, LLVM linked by clang-driver words

BOOTSTRAP_ENTRY = "bootstrap"  # deps.toml: the commit whose charmc/ the seed builds and whose charmc2/ that builds
STEP_ENTRY = "bootstrap-step-"  # deps.toml: the commits built after it, numbered from 1
# The bootstrap commit predates the cutover: its new compiler is the package charmc2/, whose binary is `charmc`.
PINNED_PACKAGE = "charmc2"
PINNED_BIN = "charmc"
KEYVER = "1"  # names the recipe of the cached chain binaries: bump it when a step's command changes
CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"),
                     "charmi-chain", "bootstrap")
WASM_BOOTSTRAP = os.path.join(ROOT, "bootstrap", "wasm_bootstrap.sh")
SOURCE_PATHS = ("charmc", PINNED_PACKAGE, "std", "tools/lint-plugin")  # what the chain compiles from the pinned commit
STEP_PATHS = ("compiler", "std")  # what a step's compiler is built from
OLD_LEVEL = "O2"  # the old compiler builds charmc2 once per chain: -O2 builds it faster than an -O0 old compiler


@dataclass(frozen=True)
class Stage0:
    path: str
    kind: str  # CHARMI or OLD
    origin: str  # where it came from, for the one line the commands print


def host() -> str:
    """`x86_64-linux`, `aarch64-darwin`: the pin's name suffix (a stage 0 runs on one host only)."""
    machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    return f"{machine}-{sys.platform}"


def pin_entry() -> str:
    """The deps.toml table of this host's pinned stage 0."""
    return f"stage0-{host()}"


def say(text: str) -> None:
    print(f"x bootstrap: {text}", file=sys.stderr, flush=True)


def std_stamp(root: str) -> str:
    """The hash of `root`'s `std/` tree : charmi embeds a copy of it, which its build
    step makes again when this value (`CHARMI_STD_STAMP`, named in compiler/charmi.toml) changes."""
    digest = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(os.path.join(root, "std")):
        dirnames.sort()
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            digest.update(os.path.relpath(path, root).encode() + b"\0")
            with open(path, "rb") as f:
                digest.update(hashlib.sha256(f.read()).digest())
    return digest.hexdigest()


def embed_std(package: str, std: str) -> None:
    """Makes `package`/target/embedded-std a copy of `std` (compiler/charmi.toml's `[[build.step]]`, which the old
    compiler runs and `charmi build` does not yet), unless its stamp says it already is."""
    # TODO(charmi build steps): drop this once `charmi build` runs `[[build.step]]` itself.
    target = os.path.join(package, "target", "embedded-std")
    stamp_file, stamp = target + ".stamp", std_stamp(os.path.dirname(std))
    if os.path.isdir(target) and os.path.isfile(stamp_file):
        with open(stamp_file, encoding="utf-8") as f:
            if f.read().strip() == stamp:
                return
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(std, target)
    with open(stamp_file, "w", encoding="utf-8") as f:
        f.write(stamp + "\n")


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def key(*parts: str) -> str:
    return hashlib.sha256("\n".join((KEYVER, *parts)).encode()).hexdigest()[:16]


def ours(path: str) -> bool:
    """This user's and not writable by every user: a cache entry anyone could plant is never run."""
    st = os.stat(path)
    return (not hasattr(os, "getuid") or st.st_uid == os.getuid()) and not st.st_mode & 0o002


def cached_binary(entry: str, name: str) -> str | None:
    """`entry/name` when it is ours and its bytes still have the sha256 recorded beside it (`name.sha256`)."""
    binary, recorded = os.path.join(entry, name), os.path.join(entry, name + ".sha256")
    if not (os.path.isfile(binary) and os.path.isfile(recorded)):
        return None
    if not all(ours(p) for p in (entry, binary, recorded)):
        say(f"{entry} is not this user's or is writable by everyone: not using it")
        return None
    with open(recorded, encoding="utf-8") as f:
        if f.read().strip() != sha256_file(binary):
            say(f"{binary} does not match its recorded sha256: rebuilding it")
            return None
    return binary


def store_binary(built: str, entry: str, name: str) -> str:
    """Copies `built` into the cache as `entry/name` (its sha256 first, then the binary, each renamed into place, so
    a reader in between sees a mismatch, never a half-written binary).  Returns the cached path."""
    os.makedirs(entry, exist_ok=True)
    os.chmod(entry, 0o755)
    target, recorded = os.path.join(entry, name), os.path.join(entry, name + ".sha256")
    tmp = f".{os.getpid()}.tmp"
    with open(recorded + tmp, "w", encoding="utf-8") as f:
        f.write(sha256_file(built) + "\n")
    os.replace(recorded + tmp, recorded)
    shutil.copyfile(built, target + tmp)
    os.chmod(target + tmp, 0o755)
    os.replace(target + tmp, target)
    return target


def deps_module():  # type: ignore[no-untyped-def]
    """tools/deps.py (stdlib only), which reads and fetches third_party/deps.toml."""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import deps

    return deps


def manifest() -> dict[str, dict[str, str]]:
    return deps_module().manifest()


def bootstrap_commit() -> str:
    return manifest()[BOOTSTRAP_ENTRY]["commit"]


def git(*args: str, **kw) -> subprocess.CompletedProcess:  # type: ignore[no-untyped-def]
    return subprocess.run(["git", "-C", ROOT, *args], check=False, **kw)


def step_commits() -> list[str]:
    """The commits of `[bootstrap-step-1]`, `[bootstrap-step-2]`, ..., in order."""
    pins = manifest()
    names = sorted((n for n in pins if n.startswith(STEP_ENTRY)), key=lambda n: int(n.removeprefix(STEP_ENTRY)))
    return [pins[name]["commit"] for name in names]


def pinned_sources(commit: str, paths: tuple[str, ...] = SOURCE_PATHS) -> str:
    """The `paths` of a pinned commit, extracted once into the cache (`git archive`; the commit is fetched from origin
    when this clone lacks it)."""
    tree = os.path.join(CACHE, f"src-{commit[:12]}")
    if os.path.isfile(os.path.join(tree, "COMPLETE")):
        return tree
    if git("cat-file", "-e", f"{commit}^{{commit}}", stderr=subprocess.DEVNULL).returncode != 0:
        say(f"fetching the bootstrap commit {commit[:12]} from origin")
        if git("fetch", "-q", "origin", commit).returncode != 0:
            sys.exit(f"x bootstrap: cannot fetch the commit {commit} (deps.toml [{BOOTSTRAP_ENTRY}*])")
    os.makedirs(CACHE, exist_ok=True)
    staged = tempfile.mkdtemp(prefix="src-", dir=CACHE)
    archive = subprocess.Popen(["git", "-C", ROOT, "archive", commit, *paths], stdout=subprocess.PIPE)
    unpacked = subprocess.run(["tar", "-x", "-C", staged], stdin=archive.stdout, check=False).returncode
    if archive.wait() != 0 or unpacked != 0:
        shutil.rmtree(staged, ignore_errors=True)
        sys.exit(f"x bootstrap: cannot extract {', '.join(paths)} of {commit}")
    with open(os.path.join(staged, "COMPLETE"), "w", encoding="utf-8") as f:
        f.write(commit + "\n")
    shutil.rmtree(tree, ignore_errors=True)  # a leftover without COMPLETE
    os.replace(staged, tree)
    return tree


def stage1_path() -> str:
    """The seed's cached stage 1 that bootstrap/wasm_bootstrap.sh maps this host to: it names the seed, the host's C
    facts and LLVM, so it keys the old compiler built from it."""
    done = subprocess.run(["sh", WASM_BOOTSTRAP, "--print-stage1"], cwd=ROOT, capture_output=True, text=True,
                          check=False)
    if done.returncode != 0 or not done.stdout.strip():
        sys.exit(f"x bootstrap: bootstrap/wasm_bootstrap.sh --print-stage1 failed:\n{done.stderr}")
    return done.stdout.strip()


def chain_entry(commit: str) -> str:
    """The cache directory of the chain's binaries built from `commit`: `charmc` (old) and `charmi` (boot)."""
    return os.path.join(CACHE, key(commit, stage1_path(), OLD_LEVEL))


def old_compiler() -> str:
    """The old compiler at the pinned bootstrap commit, built from the wasm seed when the cache lacks it."""
    commit = bootstrap_commit()
    entry = chain_entry(commit)
    cached = cached_binary(entry, "charmc")
    if cached:
        return cached
    source = pinned_sources(commit)
    os.makedirs(CACHE, exist_ok=True)
    work = tempfile.mkdtemp(prefix="old-", dir=CACHE)
    say(f"the wasm seed builds the old compiler of {commit[:12]} (several minutes; log {work}/log)")
    # the old compiler links lld through its own shim, which this tree no longer has (tools/llvm_config.py)
    env = {**os.environ, "CHARMI_LLD_SHIM": os.path.join(source, "charmc", "native", "lld_shim.cpp")}
    with open(os.path.join(work, "log"), "w", encoding="utf-8") as log:
        status = subprocess.run(["sh", WASM_BOOTSTRAP, "--stop-after", "head", "--level", OLD_LEVEL,
                                 "--head-src", source, "--out", work], cwd=ROOT, env=env, stdout=log,
                                stderr=subprocess.STDOUT, check=False).returncode
    built = os.path.join(work, "head", "charmc")
    if status != 0 or not os.path.isfile(built):
        sys.exit(f"x bootstrap: the old compiler did not build (exit {status}); log {work}/log")
    path = store_binary(built, entry, "charmc")
    shutil.rmtree(work, ignore_errors=True)
    return path


def unpacked_pin(gz: str, sha: str) -> str:
    """The pinned stage 0's binary, decompressed once into the cache beside its sha256."""
    entry = os.path.join(CACHE, f"stage0-{sha[:12]}")
    cached = cached_binary(entry, "charmi")
    if cached:
        return cached
    os.makedirs(CACHE, exist_ok=True)
    fd, plain = tempfile.mkstemp(prefix="stage0-", dir=CACHE)
    with os.fdopen(fd, "wb") as out, gzip.open(gz, "rb") as f:
        shutil.copyfileobj(f, out)
    path = store_binary(plain, entry, "charmi")
    os.unlink(plain)
    return path


def pinned_stage0() -> str | None:
    """This host's pinned `charmi` (deps.toml `[stage0-HOST]`), fetched into the deps cache when needed; None when
    there is no pin for this host or it cannot be fetched (said on stderr)."""
    name, deps = pin_entry(), deps_module()
    pins = deps.manifest()
    if name not in pins:
        return None
    try:
        gz = deps.fetch(name, pins)
    except SystemExit:  # deps.fetch said why on stderr
        say(f"the pinned stage 0 [{name}] cannot be fetched; using the bootstrap chain's charmi")
        return None
    return unpacked_pin(gz, pins[name]["sha256"])


def boot_compiler(old: str) -> str:
    """The bootstrap commit's charmc2, built by `old` (that commit's old compiler) with that commit's std; cached
    beside `old` (its log in the cache entry)."""
    entry = os.path.dirname(old)
    cached = cached_binary(entry, "charmi")
    if cached:
        return cached
    source = pinned_sources(bootstrap_commit())
    work = tempfile.mkdtemp(prefix="boot-", dir=CACHE)
    out, log = os.path.join(work, "charmi"), os.path.join(work, "log")
    say(f"the old compiler builds the bootstrap commit's {PINNED_PACKAGE} (log {log})")
    env = {**os.environ, "CHARMI_STDLIB": os.path.join(source, "std"), "CHARMC2_STD_STAMP": std_stamp(source)}
    with open(log, "w", encoding="utf-8") as f:
        status = subprocess.run(build_argv(Stage0(old, OLD, ""), out), cwd=os.path.join(source, PINNED_PACKAGE),
                                env=env, stdout=f, stderr=subprocess.STDOUT, check=False).returncode
    if status != 0 or not os.path.isfile(out):
        sys.exit(f"x bootstrap: the bootstrap commit's {PINNED_PACKAGE} did not build (exit {status}); log {log}")
    path = store_binary(out, entry, "charmi")
    shutil.rmtree(work, ignore_errors=True)
    return path


def step_compiler(commit: str, builder: str) -> str:
    """The `charmi` of a step's commit, built by the chain's compiler before it with that commit's std; cached by both."""
    entry = os.path.join(CACHE, key(commit, sha256_file(builder)))
    cached = cached_binary(entry, "charmi")
    if cached:
        return cached
    source = pinned_sources(commit, STEP_PATHS)
    package, std = os.path.join(source, "compiler"), os.path.join(source, "std")
    embed_std(package, std)
    os.makedirs(CACHE, exist_ok=True)
    work = tempfile.mkdtemp(prefix="step-", dir=CACHE)
    out, log = os.path.join(work, "charmi"), os.path.join(work, "log")
    say(f"building the charmi of {commit[:12]} (about ten minutes; log {log})")
    env = {**os.environ, "CHARMI_STDLIB": std, "CHARMI_STD_STAMP": std_stamp(source), "CHARMI_NO_CACHE": "1"}
    with open(log, "w", encoding="utf-8") as f:
        status = subprocess.run(build_argv(Stage0(builder, CHARMI, ""), out), cwd=package, env=env, stdout=f,
                                stderr=subprocess.STDOUT, check=False).returncode
    if status != 0 or not os.path.isfile(out):
        sys.exit(f"x bootstrap: the charmi of {commit[:12]} did not build (exit {status}); log {log}")
    path = store_binary(out, entry, "charmi")
    shutil.rmtree(work, ignore_errors=True)
    return path


def chain_compiler(boot: str) -> str:
    """The last compiler of the chain: `boot`, or the last step's, each step built by the one before."""
    compiler = boot
    for commit in step_commits():
        compiler = step_compiler(commit, compiler)
    return compiler


def find() -> Stage0:
    """The compiler `./x build` and `./x selfhost` build this tree's compiler with (the module doc gives the order)."""
    pinned = pinned_stage0()
    if pinned:
        return Stage0(pinned, CHARMI, f"pinned [{pin_entry()}]")
    return Stage0(chain_compiler(boot_compiler(old_compiler())), CHARMI, "the bootstrap chain's charmi")


def build_argv(stage0: Stage0, out: str, backend: str = "native") -> list[str]:
    """The command, run in the compiler's package directory, by which `stage0` builds that package's compiler to `out`
    (an OLD stage 0 builds only the bootstrap commit's package, whose binary is PINNED_BIN)."""
    from xcli.build import llvm_link_words, llvm_lld_words  # each runs tools/llvm_config.py: only when building

    if stage0.kind == OLD:
        return [stage0.path, "build", "--bin", PINNED_BIN, "-o", out, *llvm_link_words()]
    return [stage0.path, "build", "src/main.charmi", "-o", out, "--backend", backend, *llvm_lld_words(),
            "--link-arg=--threads=1"]
