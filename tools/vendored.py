#!/usr/bin/env python3
"""Fetches and builds the vendored libraries charmc links: LLVM-libc, aws-lc, libc++ and every `build = "c-sources"`
library of third_party/deps.toml (SQLite, BLAKE2, zlib, zstd: tools/cdep_build.py), and
fetches the wasm seed the bootstrap starts from (the deps.toml `seed` entry, for the build host).

    uv run --group libcbuild python tools/vendored.py [--targets host|all|T,T...] [--check]

`make vendored` runs it for the build host (`make install` depends on it), `make vendored-all` for every target this
host can build.  A target is one of charmc's supported (arch, OS) pairs (tools/targets.py ``SUPPORTED``), spelled
``x86_64-linux``, ``aarch64-linux``, ``aarch64-macos``, ``wasm32-wasi``:

* a Linux target: LLVM-libc (tools/llvm_libc_build.py), then aws-lc, the C++ runtime (libc++, libc++abi,
  libunwind: tools/libcxx_build.py) and the `c-sources` libraries of `targets` "linux" against it, for static links (every Linux build is static:
  there are no Linux ``host`` entries);
* ``aarch64-macos``: the ``host`` entries of aws-lc and the "macos" `c-sources` libraries, built on a Mac only (macOS has no static libc);
* ``wasm32-wasi``: the pinned wasi-sdk (tools/wasi_sdk.py) and aws-lc for wasm32 (libcrypto) and the "wasm32" `c-sources`
  libraries (SQLite has no wasm32 entry yet).

``all`` is every target this host can build: Linux builds both Linux targets (LLVM-libc cross-builds) and wasm32; a
Mac builds its own target and wasm32.  Every builder is cached and idempotent, so a built target costs a few
``clang --version`` calls.  ``--check`` builds nothing: it lists each entry as present or missing and exits 1 when
one is missing (``./x doctor`` reports the same list).  charmc itself never builds these: a missing one is its F0202
with this command.
"""

from __future__ import annotations

import functools
import os
import subprocess
import sys
from typing import Callable

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import awslc_build  # noqa: E402
import cdep_build  # noqa: E402
import deps  # noqa: E402
import libcxx_build  # noqa: E402
import llvm_static_build  # noqa: E402
import llvm_libc_build  # noqa: E402
import llvm_libc_overlay_build  # noqa: E402
import llvm_libc_wasm_build  # noqa: E402
import staticlink  # noqa: E402
import targets  # noqa: E402
import wasi_sdk  # noqa: E402

TARGETS: tuple[str, ...] = tuple(arch + "-" + os_name for arch, os_name in targets.SUPPORTED)
WASM_TARGET = "wasm32-wasi"
WASM_OS = WASM_ARCH = "wasm32"  # a `c-sources` library's `targets` word and its entries' target
HOST = "host"  # the builders' name for an entry built with the system compiler and C library


def host_target() -> str:
    t = targets.parse_triple(targets.host_triple_guess())
    return t.arch + "-" + t.os


def os_of(target: str) -> str:
    return target.split("-", 1)[1]


def arch_of(target: str) -> str:
    return target.split("-", 1)[0]


def buildable(target: str, host: str) -> bool:
    """Whether ``host`` can build ``target``'s libraries: wasm32 everywhere, the Linux targets on any Linux host
    (cross-built against LLVM-libc), any other target only on itself."""
    if target == WASM_TARGET or target == host:
        return True
    return os_of(target) == "linux" and os_of(host) == "linux"


class Step:
    """One cache entry: ``where()`` is its directory when it is complete, else "" and why not; ``tool`` and
    ``args`` build it."""

    def __init__(self, target: str, label: str, tool: str, args: list[str], where: Callable[[], tuple[str, str]]):
        self.target = target
        self.label = label
        self.tool = tool
        self.args = args
        self.where = where


def complete(entry: str) -> tuple[str, str]:
    if os.path.isfile(os.path.join(entry, "COMPLETE")):
        return entry, ""
    return "", "not built (" + entry + ")"


def libc_entry(arch: str) -> tuple[str, str]:
    entry = os.path.join(staticlink.cache_root(), llvm_libc_build.entry_name(arch))
    found, why = complete(entry)
    if found == "":
        return found, why
    bad = staticlink.check_dir(entry, arch)
    return ("", bad) if bad else (entry, "")


def built_against_libc(entry_path: Callable[[str, str, str], str], arch: str, cache: str) -> tuple[str, str]:
    """The entry of a library built against ``arch``'s pinned LLVM-libc (``libc_entry``, which ``run_tool`` hands
    the builders), or against the system's (``host``) or the wasi-sdk's (``wasm32``)."""
    libc_dir = ""
    if arch not in (HOST, awslc_build.WASM32):
        libc_dir, _ = libc_entry(arch)
        if libc_dir == "":
            return "", "needs LLVM-libc first"
    if arch == awslc_build.WASM32 and not wasi_sdk.installed(wasi_sdk.sdk_dir(wasi_sdk.cache_dir())):
        return "", "needs the wasi-sdk first"
    try:
        return complete(entry_path(arch, cache, libc_dir))
    except SystemExit as e:  # the builders stop with a message (no clang, ...)
        return "", str(e)


def runtimes_step(target: str, label: str, entry: str, args: list[str], where: Callable[[], tuple[str, str]]) -> Step:
    """A `build = "cmake-runtimes"` entry of third_party/deps.toml (LLVM-libc, libc++, llvm-static), built through
    `deps.py build ENTRY` (its hook script)."""
    return Step(target, label, "deps.py", ["build", entry] + args, where)


def awslc_step(target: str, arch: str) -> Step:
    root = awslc_build.cache_root()
    return Step(target, "aws-lc " + arch, "awslc_build.py", ["--host"] if arch == HOST else ["--arch", arch],
                lambda: built_against_libc(awslc_build.entry_path, arch, root))


def libcxx_step(target: str, arch: str) -> Step:
    root = libcxx_build.cache_root()
    return runtimes_step(target, "libc++ " + arch, "libcxx", ["--arch", arch],
                         lambda: built_against_libc(libcxx_build.entry_path, arch, root))


def charmc_llvm_steps(target: str, arch: str) -> list[Step]:
    """The host's static charmc toolchain: libc++ with localization, then LLVM, clang and lld over it
    (tools/llvm_static_build.py; an hour on 4 jobs when cold)."""
    root = llvm_static_build.cache_root()

    lto = llvm_static_build.lto_wanted()  # CHARMI_LLVM_LTO=1: the release's full-LTO entries

    def libcxx_entry(arch: str, cache: str, libc_dir: str) -> str:
        return llvm_static_build.libcxx_entry_path(arch, cache, libc_dir, lto)
    lto_args = ["--lto"] if lto else []
    return [runtimes_step(target, "libc++ (llvm) " + arch, "libcxx", ["--arch", arch, "--profile", "llvm"] + lto_args,
                          lambda: built_against_libc(libcxx_entry, arch, root)),
            runtimes_step(target, "llvm+clang+lld " + arch, llvm_static_build.ENTRY, ["--arch", arch] + lto_args,
                          lambda: built_against_libc(llvm_static_build.entry_path, arch, root))]


def darwin_llvm_step(target: str, arch: str) -> Step:
    """macOS: charmc's LLVM, clang and lld with their own static libc++ over libSystem (tools/llvm_static_build.py)."""
    root = llvm_static_build.cache_root()

    def entry(_arch: str, cache: str, _libc_dir: str) -> str:
        return llvm_static_build.entry_path(arch, cache, "")
    lto_args = ["--lto"] if llvm_static_build.lto_wanted() else []
    return runtimes_step(target, "llvm+clang+lld " + arch, llvm_static_build.ENTRY, ["--arch", arch] + lto_args,
                         lambda: built_against_libc(entry, HOST, root))


def darwin_libc_overlay_step(target: str) -> Step:
    """macOS: LLVM-libc overlay (libllvmlibc.a) linked ahead of libSystem (tools/llvm_libc_overlay_build.py)."""
    root = llvm_libc_overlay_build.cache_root()

    def where() -> tuple[str, str]:
        found = llvm_libc_overlay_build.find_overlay(root)
        if found:
            return found, ""
        return "", "not built (" + llvm_libc_overlay_build.entry_path(root, lto=True) + ")"
    return runtimes_step(target, "llvm-libc overlay aarch64-macos", llvm_libc_overlay_build.ENTRY, ["--lto"], where)


def c_lib_step(target: str, lib: cdep_build.Lib, arch: str) -> Step:
    """The entry of a `build = "c-sources"` library of third_party/deps.toml (tools/cdep_build.py)."""
    root = cdep_build.cache_root()
    return Step(target, lib.name + " " + arch, "cdep_build.py", [lib.name] + (["--host"] if arch == HOST else ["--arch", arch]),
                lambda: built_against_libc(functools.partial(cdep_build.entry_path, lib.name), arch, root))


def c_lib_steps(target: str, os_name: str, arch: str) -> list[Step]:
    """The `c-sources` libraries whose `targets` name ``os_name``, each built for ``arch``."""
    return [c_lib_step(target, lib, arch) for lib in cdep_build.c_libs() if os_name in lib.targets]


def wasi_sdk_step(target: str) -> Step:
    def where() -> tuple[str, str]:
        sdk = wasi_sdk.sdk_dir(wasi_sdk.cache_dir())
        return (sdk, "") if wasi_sdk.installed(sdk) else ("", "not installed (" + sdk + ")")
    return Step(target, "wasi-sdk " + wasi_sdk.VERSION, "wasi_sdk.py", [], where)


def wasm_libc_step(target: str) -> Step:
    """wasm32-wasi: LLVM-libc (libm.a) linked ahead of wasi-libc (tools/llvm_libc_wasm_build.py)."""
    root = llvm_libc_wasm_build.cache_root()

    def where() -> tuple[str, str]:
        found = llvm_libc_wasm_build.find_wasm_libc(root)
        if found:
            return found, ""
        return "", "not built (" + llvm_libc_wasm_build.entry_path(root) + ")"
    return runtimes_step(target, "llvm-libc wasm32", llvm_libc_wasm_build.ENTRY, [], where)


def seed_step(target: str) -> Step:
    def where() -> tuple[str, str]:
        name = "seed"
        return complete(deps.entry_dir(name, deps.manifest()[name]))
    return Step(target, "wasm seed", "deps.py", ["fetch", "seed"], where)


def steps_for(target: str, host: str) -> list[Step]:
    """The entries of ``target`` in build order (LLVM-libc before what links against it)."""
    if target == WASM_TARGET:
        return [wasi_sdk_step(target), wasm_libc_step(target), awslc_step(target, awslc_build.WASM32)] + c_lib_steps(
            target, WASM_OS, WASM_ARCH)
    out: list[Step] = []
    arch = arch_of(target)
    if os_of(target) == "linux":
        out.append(runtimes_step(target, "llvm-libc " + arch, "llvm-libc", ["--arch", arch], lambda: libc_entry(arch)))
        out += [awslc_step(target, arch), libcxx_step(target, arch)] + c_lib_steps(target, "linux", arch)
        if target == host:  # charmc's own LLVM: its tablegens run on the build host
            out += charmc_llvm_steps(target, arch)
    elif target == host:  # macOS: its programs link libSystem dynamically, the libraries statically
        out += ([darwin_llvm_step(target, arch), darwin_libc_overlay_step(target), awslc_step(target, HOST)]
                + c_lib_steps(target, "macos", HOST))
    if target == host:
        out.append(seed_step(target))
    return out


def resolve(spec: str, host: str) -> list[str]:
    """``host``, ``all`` or a comma-separated list of targets; a SystemExit names an unknown or unbuildable one."""
    if spec == "host":
        return [host]
    if spec == "all":
        return [t for t in TARGETS if buildable(t, host)]
    out: list[str] = []
    for name in spec.replace(",", " ").split():
        if name not in TARGETS:
            raise SystemExit("vendored: unknown target `" + name + "` (charmc supports " + ", ".join(TARGETS) + ")")
        if not buildable(name, host):
            raise SystemExit("vendored: " + name + " cannot be built on " + host + " (build it on that OS)")
        out.append(name)
    return out


def report(targets_: list[str], host: str) -> list[tuple[Step, str, str]]:
    """Each entry of ``targets_`` with its directory, or "" and why it is missing (``./x doctor``)."""
    out: list[tuple[Step, str, str]] = []
    for t in targets_:
        for step in steps_for(t, host):
            found, why = step.where()
            out.append((step, found, why))
    return out


def builder_env(step: Step) -> dict[str, str]:
    """The environment of ``step``'s builder: a Linux entry is built against the pinned LLVM-libc.  Without it the
    builders take the cache's most vendored one (staticlink.find_libc), which after a recipe change (a new patch) is
    the stale entry a restored CI cache still holds."""
    env = dict(os.environ)
    if os_of(step.target) == "linux" and "--arch" in step.args:
        entry, _ = libc_entry(step.args[step.args.index("--arch") + 1])
        if entry:
            env[staticlink.LIBC_ENV] = entry
    return env


def run_tool(step: Step) -> int:
    cmd = [sys.executable, os.path.join(HERE, step.tool)] + step.args
    print("vendored: " + step.target + ": building " + step.label + " (" + " ".join(cmd[1:]) + ")", flush=True)
    return subprocess.run(cmd, check=False, env=builder_env(step)).returncode


def fetch_sources() -> int:
    return subprocess.run([sys.executable, os.path.join(HERE, "deps.py"), "fetch"], check=False,
                          stdout=subprocess.DEVNULL).returncode


def main(argv: list[str]) -> int:
    spec, check = "host", False
    i = 0
    while i < len(argv):
        if argv[i] == "--targets" and i + 1 < len(argv):
            spec = argv[i + 1].strip() or "host"
            i += 1
        elif argv[i] == "--check":
            check = True
        else:
            sys.stderr.write(__doc__ or "")
            return 2
        i += 1
    host = host_target()
    chosen = resolve(spec, host)
    if check:
        missing = 0
        for step, found, why in report(chosen, host):
            print(f"vendored: {step.target:14} {step.label:18} " + ("present " + found if found else "MISSING: " + why))
            missing += 0 if found else 1
        return 1 if missing else 0
    if fetch_sources() != 0:
        return 1
    for t in chosen:
        for step in steps_for(t, host):
            found, _ = step.where()
            if found:
                print(f"vendored: {t}: {step.label} present", flush=True)
                continue
            rc = run_tool(step)
            if rc != 0:
                print("vendored: " + t + ": " + step.label + " failed (exit " + str(rc) + ")", file=sys.stderr)
                return rc
    print("vendored: " + ", ".join(chosen) + " ready")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
