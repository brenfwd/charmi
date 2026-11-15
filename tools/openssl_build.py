#!/usr/bin/env python3
"""Builds OpenSSL's libcrypto from source against LLVM-libc, for `std.crypto`
in `charmc build --static` (phase 7e, decisions D-459; docs/checklists/
phase7e-openssl-llvm-libc.md item 1).

    uv run python tools/openssl_build.py [--arch x86_64|aarch64|all] [--jobs N]
                                         [--cache DIR] [--libc DIR] [--keep-build]

The compiler never runs this, nor does any test without the cache: only
`./ci.sh`'s `static` stage and a developer do.  It needs the LLVM-libc entry
of the architecture (``tools/llvm_libc_build.py`` makes it; ``--libc DIR``
names another), the network once (the pinned OpenSSL tarball, checked against
``TARBALL_SHA256``), the system clang (it only compiles: no OpenSSL program is
linked), Perl 5 from the PATH (OpenSSL's ``Configure`` and the assembler
generators are Perl; core modules only) and GNU make, which comes from the
PyPI wheel ``gnumake`` of pyproject.toml's `libcbuild` group (so run it with
`uv run`).

The result is the cache entry ``<cache>/openssl-<version>-<arch>-<recipe hash>/``
next to the LLVM-libc entries::

    lib/libcrypto.a   include/openssl/   LICENSE.txt   VERSION   UNDEFINED   COMPLETE

(``tools/staticlink.py`` finds it with ``find_openssl``).  OpenSSL is
compiled with the entry's own headers (``-nostdinc``) and nothing else: what
LLVM-libc at the pinned main commit (D-500) provides what libcrypto calls
(``pthread_cond_*``, ``getegid``, ``usleep``, the POSIX TSS destructor
rounds; ``stat`` on x86-64 with patch 0002 of tools/llvm-libc-patches), and
the rest is turned off with
OpenSSL's own options (``OPTIONS``); no OpenSSL source is patched and no
object file is added to the archive.  The recipe hash includes
the LLVM-libc entry's recipe hash, so a new libc entry makes a new OpenSSL
entry.  With ``SOURCE_DATE_EPOCH`` set two builds are byte-identical, also in
another cache directory: the libc path in the flags OpenSSL embeds
are relative to the build directory (D-460).  A lock file (``<cache>/.<entry>.lock``)
makes a second build of the same entry wait for the first.

The undefined-symbol audit runs in the build (item 2): every symbol the
archive needs and does not define must be defined by the libc entry's
``libc.a`` / ``libm.a`` or the compiler-rt builtins, else the build fails.
``--jobs`` defaults to ``$CHARMI_CI_JOBS`` (else the CPU count); run it in
CLAUDE.md's memory-capped scope.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import staticlink  # noqa: E402  (tools/staticlink.py, stdlib only)

# OpenSSL 3.5 is the LTS line (supported to 2030-04-08); packages/crypto/src/openssl.charmi
# binds the OpenSSL 3 ABI, so 3.6 and 4.x are not tried (D-459).
OPENSSL_VERSION = "3.5.9"
TARBALL_NAME = "openssl-" + OPENSSL_VERSION + ".tar.gz"
TARBALL_URL = "https://github.com/openssl/openssl/releases/download/openssl-" + OPENSSL_VERSION + "/" + TARBALL_NAME
TARBALL_SHA256 = "603f5602e2eef00d77fbd429d34dcd5822bb301757a1bc9cdb24c670f1eb859a"
SRC_PREFIX = "openssl-" + OPENSSL_VERSION

# `Configure`'s target per architecture, and the triple the objects are
# compiled for (the `-llvm` environment of D-447).
CONFIGURE_TARGET = {"x86_64": "linux-x86_64", "aarch64": "linux-aarch64"}
TRIPLE = {"x86_64": "x86_64-unknown-linux-llvm", "aarch64": "aarch64-unknown-linux-llvm"}

# `SOURCE_DATE_EPOCH` makes `buildinf.h`'s date, and so the archive, the same
# on every build.
SOURCE_DATE_EPOCH = "1700000000"
ARFLAGS = "qcD"

# The Configure options in order (D-459); the architecture-dependent flags
# (`--target`, `-isystem`, `--prefix`) follow, see ``configure_args``.
OPTIONS = (
    ("no-shared", "static archives only: static executables link no shared object"),
    ("no-dso", "no dlopen (static executables have no dynamic loader)"),
    ("no-engine", "no engines: they load shared objects"),
    ("no-async", "no async jobs (they need ucontext/makecontext, which LLVM-libc lacks)"),
    ("no-tests", "no test programs (nothing is linked here)"),
    ("no-docs", "no manual pages"),
    ("no-ui-console", "no terminal prompts (termios)"),
    ("no-apps", "no `openssl` command"),
    ("no-sock", "no BIO sockets (std.net does the I/O; LLVM-libc lacks gethostbyname/getservbyname)"),
    ("no-afalgeng", "no AF_ALG kernel crypto engine"),
    ("no-comp", "no TLS compression"),
    ("no-zlib", "no zlib"),
    ("no-zstd", "no zstd"),
    ("no-quic", "no QUIC (it needs the thread pool and libssl)"),
    ("no-autoload-config", "no openssl.cnf read at start-up"),
    ("no-secure-memory", "no mmap/mlock secure heap"),
    ("no-ktls", "no kernel TLS"),
    ("no-fips", "no FIPS provider"),
    ("no-legacy", "no legacy provider"),
    ("no-stdio", "no FILE* based BIOs"),
    ("no-thread-pool", "no thread pool: only QUIC and Argon2 use it"),
    ("no-default-thread-pool", "as no-thread-pool"),
    ("--with-rand-seed=getrandom", "the only entropy source is the getrandom system call"),
    ("-fPIE", "position-independent code, for the static-PIE slice"),
    ("-DRIO_POLL_METHOD=3", "libssl's SSL_poll without select/poll (RIO_POLL_METHOD_NONE): only QUIC polls, and LLVM-libc's <sys/select.h> has no fd_set"),
    ("-DNO_SYSLOG", "LLVM-libc has no syslog.h; BIO_s_log becomes a stub"),
    ('-DDEVRANDOM=\\"/dev/urandom\\"', "rand.h's device list given (unused with getrandom-only seeding), so it "
                                       "defines no DEVRANDOM_WAIT and rand_unix.c includes no <sys/shm.h>"),
)
INSTALL_PREFIX = "/nonexistent"
# Two `make` runs in this order: with both targets on one command line `-j`
# compiles `crypto/asn1/*.c` before `build_generated` has written the generated
# headers (`openssl/conf.h`, ...) -- measured on the AArch64 build, D-459.
MAKE_RUNS = (("build_generated",), ("libcrypto.a", "libssl.a"))
# The archives an entry holds: libssl for std.tls (T35), on top of libcrypto.
ARCHIVES = ("libcrypto.a", "libssl.a")

def log(text: str) -> None:
    sys.stderr.write("openssl_build: " + text + "\n")


def die(text: str) -> None:
    sys.exit("openssl_build: " + text)


def parse_jobs(text: str) -> int:
    """The positive integer ``text`` spells, else 0."""
    if text == "" or not text.isdigit():
        return 0
    return int(text)


def lock_entry(entry: str) -> int:
    """Takes the exclusive lock ``<cache>/.<entry name>.lock`` (waiting for
    another build of the same entry to finish) and returns its descriptor;
    the lock ends with the process.  Two builds of one entry would share
    ``<entry>.build``."""
    path = os.path.join(os.path.dirname(entry), "." + os.path.basename(entry) + ".lock")
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("waiting for another build of " + os.path.basename(entry) + " (" + path + ")")
        fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


# -- the recipe ----------------------------------------------------------------

def libc_recipe(libc_dir: str) -> str:
    """The recipe hash of the LLVM-libc entry (from its ``VERSION``, else its
    directory name); "" for a directory that carries neither (a hand-made one)."""
    return staticlink.libc_recipe(libc_dir)


def configure_args(arch: str, libc_dir: str, resource_dir: str) -> list[str]:
    """The arguments of ``perl Configure`` (after the script): the target, the
    option table, then the compiler flags.  The flags are single words
    (``-isystemDIR``) because Configure treats a bare word as a target."""
    args = [CONFIGURE_TARGET[arch]]
    for opt, _ in OPTIONS:
        args.append(opt)
    args.append("--target=" + TRIPLE[arch])
    args.append("-nostdinc")
    args.append("-isystem" + os.path.join(resource_dir, "include"))
    args.append("-isystem" + os.path.join(libc_dir, "include"))
    args.append("--prefix=" + INSTALL_PREFIX)
    return args


def recipe_text(arch: str, libc_recipe_hash: str, clang_version: str) -> str:
    """Everything that decides the archive's bytes but the source tree's
    contents: not ``--jobs``, not the cache location, not the paths."""
    text = OPENSSL_VERSION + "\n" + TARBALL_SHA256 + "\n" + arch + "\n"
    text += "\n".join(opt for opt, _ in OPTIONS) + "\n"
    text += CONFIGURE_TARGET[arch] + " " + TRIPLE[arch] + " " + INSTALL_PREFIX + " " + ";".join(" ".join(r) for r in MAKE_RUNS) + "\n"
    text += "ARFLAGS=" + ARFLAGS + " SOURCE_DATE_EPOCH=" + SOURCE_DATE_EPOCH + "\n"
    text += clang_version + "\n" + "libc " + libc_recipe_hash + "\n"
    return text


def recipe_hash(arch: str, libc_recipe_hash: str, clang_version: str) -> str:
    return hashlib.sha256(recipe_text(arch, libc_recipe_hash, clang_version).encode("utf-8")).hexdigest()[:12]


def entry_name(arch: str, rhash: str) -> str:
    return "openssl-" + OPENSSL_VERSION + "-" + arch + "-" + rhash


def version_text(arch: str, libc_recipe_hash: str, rhash: str) -> str:
    return ("OpenSSL " + OPENSSL_VERSION + " (" + arch + ", built against LLVM-libc " + libc_recipe_hash
            + ", recipe " + rhash + ")\n")


# -- tools ---------------------------------------------------------------------

class Tools:
    """The programs the build runs (paths); tests substitute fakes."""

    def __init__(self, make: str, perl: str, cc: str, ar: str, ranlib: str) -> None:
        self.make = make
        self.perl = perl
        self.cc = cc
        self.ar = ar
        self.ranlib = ranlib


def venv_tool(name: str) -> str:
    """``make`` from the environment `uv run` made (the wheel), else the PATH."""
    here = os.path.join(os.path.dirname(sys.executable), name)
    if os.path.isfile(here):
        return here
    found = shutil.which(name)
    if found is None:
        die(name + " not found; run it as `uv run python tools/openssl_build.py` (GNU make is the `gnumake` "
            "wheel of the `libcbuild` dependency group)")
    assert found is not None
    return found


def find_clang() -> str:
    env_cc = os.environ.get("CC", "").strip()
    if env_cc != "" and "clang" in os.path.basename(env_cc.split()[0]):
        return env_cc.split()[0]
    found = shutil.which("clang")
    if found is None:
        die("clang not found (put it on the PATH, or set $CC to a clang)")
    assert found is not None
    return found


def find_tools() -> Tools:
    perl = shutil.which("perl")
    if perl is None:
        die("perl not found: OpenSSL's Configure and its assembler generators are Perl 5 scripts (core modules "
            "only); install it with the system package manager (e.g. `apt install perl`)")
    assert perl is not None
    cc = find_clang()
    ar = shutil.which("llvm-ar") or shutil.which("ar")
    ranlib = shutil.which("llvm-ranlib") or shutil.which("ranlib")
    if ar is None or ranlib is None:
        die("neither llvm-ar nor ar (with ranlib) found")
    assert ar is not None and ranlib is not None
    return Tools(venv_tool("make"), perl, cc, ar, ranlib)


def clang_version_line(clang: str) -> str:
    try:
        out = subprocess.run([clang, "--version"], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        die("cannot run `" + clang + " --version`")
        return ""
    lines = out.splitlines()
    return lines[0].strip() if len(lines) > 0 else ""


def clang_resource_dir(clang: str) -> str:
    try:
        out = subprocess.run([clang, "-print-resource-dir"], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        die("cannot run `" + clang + " -print-resource-dir`")
        return ""
    return out.strip()


# -- the source ------------------------------------------------------------------

def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def fetch_source(cache: str) -> str:
    """The directory holding the extracted OpenSSL source tree, downloading
    and checking the tarball when needed.  A partial download is never kept;
    a sha256 mismatch is fatal."""
    src = os.path.join(cache, "src")
    os.makedirs(src, exist_ok=True)
    tarball = os.path.join(src, TARBALL_NAME)
    out = os.path.join(src, "x-openssl-" + TARBALL_SHA256[:12])
    root = os.path.join(out, SRC_PREFIX)
    marker = os.path.join(out, ".extracted")
    if os.path.isfile(marker) and os.path.isdir(root):
        return root
    if not os.path.isfile(tarball) or sha256_of(tarball) != TARBALL_SHA256:
        log("downloading " + TARBALL_URL)
        part = tarball + ".part"
        try:
            urllib.request.urlretrieve(TARBALL_URL, part)
        except OSError as exc:
            if os.path.exists(part):
                os.unlink(part)
            die("cannot download " + TARBALL_URL + ": " + str(exc))
        if sha256_of(part) != TARBALL_SHA256:
            os.unlink(part)
            die("the tarball's sha256 is not " + TARBALL_SHA256 + "; refusing to build")
        os.replace(part, tarball)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    with tarfile.open(tarball, "r:gz") as tf:
        tf.extractall(out, filter="data")
    if not os.path.isdir(root):
        die("the tarball holds no `" + SRC_PREFIX + "/` directory")
    with open(marker, "w", encoding="utf-8") as f:
        f.write("ok\n")
    return root


# -- the build -------------------------------------------------------------------

def run(cmd: list[str], cwd: str, env: dict[str, str]) -> None:
    sys.stderr.write("+ " + " ".join(cmd) + "\n")
    proc = subprocess.run(cmd, cwd=cwd, env=env)
    if proc.returncode != 0:
        die("`" + os.path.basename(cmd[0]) + "` failed (exit status " + str(proc.returncode) + "): " + " ".join(cmd))


def archive_audit(archive: str, libc_dir: str, arch: str, beside: str = "") -> tuple[list[str], list[str]]:
    """(what the archive needs and does not define, sorted; the part of it
    the libc directory does not define either).  ``beside`` is an archive
    linked with it (libssl's libcrypto) whose definitions count too."""
    defined, undefined = staticlink.file_symbols(archive)
    if beside != "":
        defined = defined | staticlink.file_symbols(beside)[0]
    needs = sorted(undefined - defined)
    lib = os.path.join(libc_dir, "lib")
    avail = staticlink.archive_index(os.path.join(lib, "libc.a")) | staticlink.archive_index(os.path.join(lib, "libm.a"))
    avail |= staticlink.archive_index(os.path.join(lib, staticlink.builtins_name(arch)))
    missing = [n for n in needs if n not in avail and n not in staticlink.LINKER_SYMBOLS]
    return needs, missing

def archives_audit(lib_dir: str, libc_dir: str, arch: str) -> tuple[list[str], list[str]]:
    """``archive_audit`` of every archive of ``ARCHIVES`` in ``lib_dir`` (libssl's
    with libcrypto beside it), merged: what they need, and what of it the libc lacks."""
    crypto = os.path.join(lib_dir, ARCHIVES[0])
    needed: set[str] = set()
    missing: set[str] = set()
    for name in ARCHIVES:
        archive = os.path.join(lib_dir, name)
        needs, lacks = archive_audit(archive, libc_dir, arch, "" if archive == crypto else crypto)
        needed |= set(needs)
        missing |= set(lacks)
    return sorted(needed), sorted(missing)


def entrypoint_note(arch: str, name: str) -> str:
    path = os.path.join(ROOT, "tests", "data", "llvm_libc_entrypoints", arch + ".txt")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return "no entrypoint list"
    for line in text.splitlines():
        if line.startswith("libc.src.") and line.endswith("." + name):
            return "LLVM-libc has an entrypoint (" + line + ") but this libc build lacks it"
    return "LLVM-libc has no entrypoint for it"


def check_configuration(include_dir: str) -> str:
    """"" when ``include/openssl/configuration.h`` seeds the random number
    generator from ``getrandom`` and nothing else, else why not (item 5c)."""
    path = os.path.join(include_dir, "openssl", "configuration.h")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return "`" + path + "` is missing"
    return staticlink.rand_seed_problem(text, path)


def copy_headers(src: str, build_dir: str, dest: str) -> None:
    """The public headers: the source tree's ``include/openssl/*.h`` and the
    generated ones of the build directory over them (``.h.in`` templates are
    not headers)."""
    os.makedirs(dest, exist_ok=True)
    for base in (os.path.join(src, "include", "openssl"), os.path.join(build_dir, "include", "openssl")):
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            if name.endswith(".h"):
                shutil.copy2(os.path.join(base, name), os.path.join(dest, name))


def build(arch: str, cache: str, jobs: int, keep: bool, libc_dir: str, tools: Tools) -> str:
    why = staticlink.check_dir(libc_dir, arch)
    if why != "":
        die("no usable LLVM-libc for " + arch + ": " + why + "; build it with "
            "`uv run python tools/llvm_libc_build.py --arch " + arch + "` or name one with --libc DIR")
    lrecipe = libc_recipe(libc_dir)
    rhash = recipe_hash(arch, lrecipe, clang_version_line(tools.cc))
    entry = os.path.join(cache, entry_name(arch, rhash))
    if os.path.isfile(os.path.join(entry, "COMPLETE")) and staticlink.check_openssl_dir(entry) == "":
        log(entry + " is complete")
        return entry
    lock = lock_entry(entry)
    try:
        return build_locked(arch, cache, jobs, keep, libc_dir, tools, lrecipe, rhash, entry)
    finally:
        os.close(lock)


def build_locked(arch: str, cache: str, jobs: int, keep: bool, libc_dir: str, tools: Tools,
                 lrecipe: str, rhash: str, entry: str) -> str:
    if os.path.isfile(os.path.join(entry, "COMPLETE")) and staticlink.check_openssl_dir(entry) == "":
        log(entry + " is complete (built by another run)")
        return entry
    src = fetch_source(cache)
    build_dir = entry + ".build"
    shutil.rmtree(build_dir, ignore_errors=True)
    shutil.rmtree(entry, ignore_errors=True)
    obj_dir = os.path.join(build_dir, "obj")
    os.makedirs(obj_dir)
    env = dict(os.environ)
    env["CC"] = tools.cc
    env["AR"] = tools.ar
    env["RANLIB"] = tools.ranlib
    env["ARFLAGS"] = ARFLAGS
    env["SOURCE_DATE_EPOCH"] = SOURCE_DATE_EPOCH
    env["LC_ALL"] = "C"
    # Configure and make find `make` and the tools next to each other
    env["PATH"] = os.path.dirname(tools.make) + os.pathsep + env.get("PATH", "")
    # The libc's headers are named relative to the build
    # directory (where make runs every compile), like Configure names the
    # source files: OpenSSL embeds the flags (cversion.o) and `__FILE__`, so
    # absolute paths would make the archive's bytes depend on the cache
    # location (D-460).  Real paths, because `..` leaves a symbolic link's
    # real parent.
    real_obj = os.path.realpath(obj_dir)
    rel_libc = os.path.relpath(os.path.realpath(libc_dir), real_obj)
    args = configure_args(arch, rel_libc, clang_resource_dir(tools.cc))
    run([tools.perl, os.path.join(src, "Configure")] + args, obj_dir, env)
    for targets in MAKE_RUNS:
        run([tools.make, "-j", str(jobs)] + list(targets), obj_dir, env)
    for name in ARCHIVES:
        if not os.path.isfile(os.path.join(obj_dir, name)):
            die("the build produced no " + name)
    needed, missing = archives_audit(obj_dir, libc_dir, arch)
    if len(missing) > 0:
        lines = ["libcrypto.a / libssl.a need symbols that " + libc_dir + " does not define:"]
        for n in missing:
            lines.append("  " + n + " -- " + entrypoint_note(arch, n))
        if any(n in missing for n in ("malloc", "calloc", "realloc", "free")):
            lines.append("needs the Scudo allocator (tools/llvm_libc_build.py builds the libc with it)")
        lines.append("a libc built by tools/llvm_libc_build.py with the patch series tools/llvm-libc-patches "
                     "has them; a function LLVM-libc lacks belongs in a new patch there")
        die("\n".join(lines))
    why = check_configuration(os.path.join(obj_dir, "include"))
    if why != "":
        die(why)
    lib = os.path.join(entry, "lib")
    os.makedirs(lib)
    for name in ARCHIVES:
        shutil.copy2(os.path.join(obj_dir, name), os.path.join(lib, name))
    copy_headers(src, obj_dir, os.path.join(entry, "include", "openssl"))
    shutil.copy2(os.path.join(src, "LICENSE.txt"), os.path.join(entry, "LICENSE.txt"))
    with open(os.path.join(entry, "UNDEFINED"), "w", encoding="utf-8") as f:
        f.write("".join(n + "\n" for n in needed))
    with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
        f.write(version_text(arch, lrecipe, rhash))
    why = staticlink.check_openssl_dir(entry)
    if why != "":
        die("the install is incomplete: " + why)
    with open(os.path.join(entry, "COMPLETE"), "w", encoding="utf-8") as f:
        f.write("ok\n")
    if not keep:
        shutil.rmtree(build_dir, ignore_errors=True)
    return entry


def main(argv: list[str]) -> int:
    arches = ["x86_64", "aarch64"]
    jobs = os.cpu_count() or 4
    env_jobs = os.environ.get("CHARMI_CI_JOBS", "")
    if env_jobs != "":
        jobs = parse_jobs(env_jobs)
        if jobs == 0:
            sys.stderr.write("openssl_build: $CHARMI_CI_JOBS needs a positive integer, not `" + env_jobs + "`\n")
            return 2
    keep = False
    cache = ""
    libc = ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--arch" and i + 1 < len(argv):
            arches = arches if argv[i + 1] == "all" else [argv[i + 1]]
            i += 1
        elif a == "--jobs" and i + 1 < len(argv):
            jobs = parse_jobs(argv[i + 1])
            if jobs == 0:
                sys.stderr.write("openssl_build: --jobs needs a positive integer, not `" + argv[i + 1] + "`\n")
                return 2
            i += 1
        elif a == "--cache" and i + 1 < len(argv):
            cache = argv[i + 1]
            i += 1
        elif a == "--libc" and i + 1 < len(argv):
            libc = argv[i + 1]
            i += 1
        elif a == "--keep-build":
            keep = True
        else:
            sys.stderr.write(__doc__ or "")
            return 2
        i += 1
    for arch in arches:
        if arch not in TRIPLE:
            sys.stderr.write("openssl_build: unknown architecture " + arch + "\n")
            return 2
    if libc != "" and len(arches) != 1:
        sys.stderr.write("openssl_build: --libc names one architecture's entry; add --arch\n")
        return 2
    if cache != "":
        os.environ[staticlink.CACHE_ENV] = cache  # the libc entries are looked up there too
    cache = staticlink.cache_root()
    os.makedirs(cache, exist_ok=True)
    tools = find_tools()
    for arch in arches:
        libc_dir = libc
        if libc_dir == "":
            libc_dir, why = staticlink.find_libc(arch, None)
            if libc_dir == "":
                die("no LLVM-libc for " + arch + " (" + why + "); build it with "
                    "`uv run python tools/llvm_libc_build.py --arch " + arch + "`")
        entry = build(arch, cache, jobs, keep, libc_dir, tools)
        sys.stdout.write(entry + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
