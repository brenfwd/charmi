#!/usr/bin/env python3
"""Find the LLVM that std.llvm links against.

    tools/llvm_config.py                 version, include dir and link words
    tools/llvm_config.py --check         fails unless the LLVM found is the pinned major.minor
    tools/llvm_config.py --link static   the `--link-arg=` words for charmc (default); on Linux `--static` and the
                                         LLVM, clang and lld archives of tools/llvm_static_build.py's entry and
                                         libc++ over LLVM-libc (tools/libcxx_build.py --profile llvm): a fully
                                         static charmc
    tools/llvm_config.py --link cc       the same, plus the LLVM-libc start files and archives, for a clang
                                         driver link of a static program (wasm_bootstrap.sh stage 1)
    tools/llvm_config.py --link dynamic  the same against the shared libLLVM (macOS only)
    tools/llvm_config.py --probe-cflags  Linux: clang's words before the sources of a fully static C program over
                                         LLVM-libc (target, headers, start files): wasm_bootstrap.sh's C probes
    tools/llvm_config.py --probe-libs    Linux: its words after the sources (libc++, LLVM-libc, builtins, crtn.o)
    tools/llvm_config.py --libc-dir      Linux: the LLVM-libc directory charmc picks (wasm_bootstrap.sh's stage 0)
    tools/llvm_config.py --vendored-libs the aws-lc archives charmc's own code links (stage 1's link)
    tools/llvm_config.py --vendored-dirs `-L` words for the other vendored entries (BLAKE2, SQLite), so a
                                         charmc that predates one (the seed's stage 1) finds its `@link` archive
    tools/llvm_config.py --include       the include directory (for bindgen)
    tools/llvm_config.py --version       the version
    tools/llvm_config.py --config        the llvm-config path

Where LLVM comes from, in order: `CHARMI_LLVM_CONFIG=PATH` (an llvm-config;
a path that does not exist means "no LLVM"), on Linux and macOS the static entry of
tools/llvm_static_build.py (`CHARMI_LLVM_STATIC=DIR` names one; LLVM main,
the pin of tools/llvm_libc_build.py), `llvm-config-22` on PATH
(Ubuntu's `llvm-22-dev`), then `~/.local/opt/llvm-22/bin/llvm-config`.  With
`CHARMI_LLVM_FALLBACK=21` the host's LLVM 21 (`llvm-config-21`,
/usr/lib/llvm-21) is used instead; it is a build-only fallback
`CHARMI_LLVM_LINK=dynamic` makes `--link dynamic` the default (macOS).
`CHARMI_LLVM_LTO=1` takes the full-LTO entries (the release link, through lld).

When no LLVM is found, `--check` prints `llvm: skipped (no LLVM 22.1; set
CHARMI_LLVM_CONFIG)` and exits 0, unless `CHARMI_REQUIRE_LLVM=1`, when it
exits 1; the other modes exit 1 with a message on stderr.
"""

import glob
import os
import shutil
import subprocess
import sys

PIN = (22, 1)
LINK_MODES = ("static", "cc", "dynamic")
FALLBACK = (21, 1)

# The LLVM components std.llvm needs (checklist): IR, the IR
# reader, target machines, the new pass manager, the verifier, bitcode
# writing, support, and the x86-64 and aarch64 back ends with their
# assembly parsers (inline asm), descriptions and target infos, and the
# WebAssembly back end (wasm32-wasi,; no inline asm there).
COMPONENTS = [
    "core", "irreader", "target", "passes", "analysis", "bitwriter", "support",
    "x86codegen", "x86asmparser", "x86desc", "x86info",
    "aarch64codegen", "aarch64asmparser", "aarch64desc", "aarch64info",
    "webassemblycodegen", "webassemblydesc", "webassemblyinfo",
]

# libclang (`charmc bindgen`, charmc/src/tools/bindgen/clang.charmi) is linked statically: a static executable has no
# `dlopen`.  Its archives are the entry's `libclang*.a`, grouped (they reference each other), over every
# LLVM component (clang's front end reaches far beyond std.llvm's).  The linker takes only the members referenced.
CLANG_ARCHIVES = "libclang*.a"
CLANG_COMPONENTS = ["all"]

# lld in process (charmc/src/backend/lld.charmi): the entry's lld archives behind a C shim (charmc/native/lld_shim.cpp),
# compiled here against the entry's headers and libc++ over LLVM-libc, as the entry's own C++ is.
LLD_ARCHIVES = ("liblldELF.a", "liblldMachO.a", "liblldWasm.a", "liblldCommon.a")
LLD_SHIM = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "charmc", "native",
                        "lld_shim.cpp")
# std.llvm.lld's own shim (std/llvm/lld.cpp, the C function `charmi_std_lld_link`), compiled the same way.
STD_LLD_SHIM = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "std", "llvm", "lld.cpp")
LLD_SHIM_FLAGS = ["-x", "c++", "-std=c++17", "-O2", "-fno-exceptions", "-fno-rtti", "-ffunction-sections",
                  "-fdata-sections", "-fPIE", "-c"]

SKIP_MESSAGE = "llvm: skipped (no LLVM 22.1; set CHARMI_LLVM_CONFIG)"


def fallback_wanted() -> bool:
    return os.environ.get("CHARMI_LLVM_FALLBACK", "") == "21"


def find_config() -> str | None:
    """The llvm-config to use, or None."""
    if fallback_wanted():
        for cand in ("llvm-config-21",):
            p = shutil.which(cand)
            if p is not None:
                return p
        if os.path.isfile("/usr/lib/llvm-21/bin/llvm-config"):
            return "/usr/lib/llvm-21/bin/llvm-config"
        return None
    env = os.environ.get("CHARMI_LLVM_CONFIG", "")
    if env != "":
        if os.path.isfile(env) and os.access(env, os.X_OK):
            return env
        return None
    entry = static_entry()
    if entry != "":
        return os.path.join(entry, "bin", "llvm-config")
    return release_config()


def release_config() -> str | None:
    """The release pin's llvm-config, or None: an LLVM with its tools (`ld.lld`, `opt`), which the static entry
    does not build."""
    p = shutil.which("llvm-config-22")
    if p is not None:
        return p
    home = os.path.expanduser("~/.local/opt/llvm-22/bin/llvm-config")
    if os.path.isfile(home) and os.access(home, os.X_OK):
        return home
    # macOS: Homebrew's keg-only llvm@22 (Apple silicon, then Intel prefix)
    if sys.platform == "darwin":
        for brew in ("/opt/homebrew/opt/llvm@22/bin/llvm-config", "/usr/local/opt/llvm@22/bin/llvm-config"):
            if os.path.isfile(brew) and os.access(brew, os.X_OK):
                return brew
    return None


def tools_import(name: str):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    return __import__(name)


def host_arch() -> str:
    return os.uname().machine.replace("arm64", "aarch64")


def static_entry() -> str:
    """The complete tools/llvm_static_build.py entry for the host on Linux or macOS ("" when there is none)."""
    if not (sys.platform.startswith("linux") or sys.platform == "darwin"):
        return ""
    build = tools_import("llvm_static_build")
    named = os.environ.get("CHARMI_LLVM_STATIC", "")
    if named != "":
        return named if build.check_entry(named) == "" else ""
    libc_dir = ""  # macOS: libSystem
    if sys.platform != "darwin":
        libc_dir, _ = tools_import("staticlink").find_libc(host_arch(), None)
        if libc_dir == "":
            return ""
    entry = build.entry_path(host_arch(), build.cache_root(), libc_dir)
    return entry if build.check_entry(entry) == "" else ""


def is_static_entry(config: str) -> bool:
    return os.path.isfile(os.path.join(os.path.dirname(os.path.dirname(config)), "COMPLETE")) and \
        os.path.basename(os.path.dirname(os.path.dirname(config))).startswith("llvm-static-")


def pinned_version(config: str) -> tuple[int, int]:
    """The major.minor `--check` wants: the static entry's LLVM main, else the release pin (or the fallback)."""
    if fallback_wanted():
        return FALLBACK
    if is_static_entry(config):
        major, minor = tools_import("llvm_libc_build").LLVM_VERSION.split(".")[:2]
        return (int(major), int(minor))
    return PIN


def run_config(config: str, args: list[str]) -> str:
    out = subprocess.run([config] + args, capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"`{config} {' '.join(args)}` failed: {out.stderr.strip()}")
    return out.stdout.strip()


def version_of(config: str) -> tuple[int, int, int]:
    text = run_config(config, ["--version"])
    parts = text.split("git")[0].split("-")[0].split(".")
    nums = [0, 0, 0]
    i = 0
    while i < 3 and i < len(parts):
        digits = ""
        for ch in parts[i]:
            if ch.isdigit():
                digits += ch
            else:
                break
        nums[i] = int(digits) if digits != "" else 0
        i += 1
    return (nums[0], nums[1], nums[2])


def lld_flags(config: str) -> list[str]:
    """Fast ELF linker flags (`-B<bindir> -fuse-ld=lld` or `-fuse-ld=lld`) on Linux when a working `ld.lld` is
    available; `CHARMI_USE_LLD=0` opts out and falls back to the system default linker."""
    if not sys.platform.startswith("linux") or os.environ.get("CHARMI_USE_LLD", "1") == "0":
        return []
    # beside the LLVM, else beside the release pin's (the static entry builds no ld.lld)
    for cand_config in (config, release_config()):
        if cand_config is None:
            continue
        bindir = os.path.dirname(os.path.abspath(cand_config))
        cand_beside = os.path.join(bindir, "ld.lld")
        if os.path.isfile(cand_beside) and os.access(cand_beside, os.X_OK):
            try:
                r = subprocess.run([cand_beside, "--version"], capture_output=True, timeout=10)
                if r.returncode == 0:
                    return ["-B" + bindir, "-fuse-ld=lld"]
            except (OSError, subprocess.TimeoutExpired):
                pass
    sys_lld = shutil.which("ld.lld")
    if sys_lld is not None:
        try:
            r = subprocess.run([sys_lld, "--version"], capture_output=True, timeout=10)
            if r.returncode == 0:
                return ["-fuse-ld=lld"]
        except (OSError, subprocess.TimeoutExpired):
            pass
    return []


def link_words(config: str, mode: str) -> list[str]:
    """The linker arguments, in order (checklist)."""
    words: list[str] = []
    if sys.platform == "darwin":
        return darwin_link_words(config, mode)
    words += lld_flags(config)
    if mode == "dynamic":
        raise RuntimeError("`--link dynamic` is macOS only: Linux links are static (CLAUDE.md, Fully static)")
    if not is_static_entry(config):
        raise RuntimeError(f"{config} is not tools/llvm_static_build.py's entry: Linux links are static against "
                           "LLVM-libc (" + tools_import("staticlink").vendored_hint() + ")")
    words += run_config(config, ["--link-static", "--ldflags"]).split()  # -L<libdir>: the entry is not on any path
    words += [lld_shim_object(config), lld_shim_object(config, STD_LLD_SHIM, "std-lld-shim-")]
    words += clang_words(config)
    words += run_config(config, ["--link-static", "--libs"] + COMPONENTS + CLANG_COMPONENTS).split()
    return words + llvm_libc_runtime_words(mode == "cc")


def clang_words(config: str) -> list[str]:
    """The static entry's clang archives, as one archive group: libclang's C API and the clang libraries it needs."""
    libdir = run_config(config, ["--libdir"])
    archives = sorted(glob.glob(os.path.join(libdir, CLANG_ARCHIVES)))
    if not archives:
        raise RuntimeError(f"{libdir} has no {CLANG_ARCHIVES}: rebuild the entry (tools/llvm_static_build.py)")
    return ["-Wl,--start-group"] + archives + lld_archives(libdir) + ["-Wl,--end-group"]


def lld_archives(libdir: str) -> list[str]:
    """The entry's lld archives (lld in process)."""
    archives = [os.path.join(libdir, n) for n in LLD_ARCHIVES]
    missing = [a for a in archives if not os.path.isfile(a)]
    if missing:
        raise RuntimeError(f"{libdir} has no {os.path.basename(missing[0])}: rebuild the entry "
                           "(tools/llvm_static_build.py)")
    return archives


def lld_shim_object(config: str, source: str = LLD_SHIM, prefix: str = "lld-shim-") -> str:
    """An lld shim (charmc/native/lld_shim.cpp, or ``source``) compiled for the entry of ``config``, cached by its
    inputs as ``<cache>/<prefix><arch>-<key>.o``: on Linux against libc++ over LLVM-libc, on macOS against the
    entry's own libc++ headers (its archives' C++ runtime)."""
    build = tools_import("llvm_static_build")
    include = run_config(config, ["--includedir"])
    if sys.platform == "darwin":
        clang = build.ob.find_clang()
        flags = (["-mmacosx-version-min=" + tools_import("targets").MACOS_MIN, "-nostdinc++",
                  "-isystem", os.path.join(include, "c++", "v1")])
    else:
        staticlink = tools_import("staticlink")
        libc_dir, why = staticlink.find_libc(host_arch(), None)
        if libc_dir == "":
            raise RuntimeError(f"no LLVM-libc for {host_arch()} ({why}): {tools_import('staticlink').vendored_hint()}")
        libcxx = host_libcxx(build, libc_dir)
        clang = build.ob.find_clang()
        flags = build.compile_flags(host_arch(), libc_dir, libcxx, build.ob.clang_resource_dir(clang), False).split()
    return compile_cached(clang, flags + ["-I" + include] + LLD_SHIM_FLAGS, source, config,
                          os.path.join(build.cache_root(), prefix + host_arch()))


def compile_cached(clang: str, flags: list[str], source_path: str, salt: str, out_prefix: str) -> str:
    """``source_path`` compiled by ``clang`` with ``flags`` to ``<out_prefix>-<key>.o``, the key a hash of the
    source, the compiler, ``salt`` and the flags; an object already there is reused."""
    import hashlib
    with open(source_path, "rb") as f:
        source = f.read()
    key = hashlib.sha256(source + "\0".join([clang, salt] + flags).encode()).hexdigest()[:12]
    out = f"{out_prefix}-{key}.o"
    if os.path.isfile(out):
        return out
    tmp = f"{out}.{os.getpid()}.tmp"
    r = subprocess.run([clang] + flags + [source_path, "-o", tmp], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"cannot compile {source_path}: {r.stderr.strip()}")
    os.replace(tmp, out)
    return out


def llvm_libc_runtime_words(driver_link: bool) -> list[str]:
    """What the entry's archives need beyond themselves: libc++, libc++abi and libunwind over LLVM-libc
    (tools/libcxx_build.py --profile llvm).  For a clang driver link (``driver_link``), also LLVM-libc's start
    files, archives and builtins (charmc adds them to its own links)."""
    staticlink = tools_import("staticlink")
    build = tools_import("llvm_static_build")
    arch = host_arch()
    libc_dir, why = staticlink.find_libc(arch, None)
    if libc_dir == "":
        raise RuntimeError(f"no LLVM-libc for {arch} ({why}): {tools_import('staticlink').vendored_hint()}")
    libcxx = build.libcxx_entry_path(arch, build.cache_root(), libc_dir, build.lto_wanted())
    if not os.path.isfile(os.path.join(libcxx, "COMPLETE")):
        raise RuntimeError(f"no libc++ entry {libcxx}: {tools_import('staticlink').vendored_hint()}")
    archives = [os.path.join(libcxx, "lib", n) for n in tools_import("libcxx_build").LIBRARIES]
    if build.lto_wanted():  # bitcode archives: lld does the full-LTO link
        archives = ["-fuse-ld=lld", "-Wl,--lto-O3"] + archives
    if not driver_link:
        return archives
    return build.link_flags(libc_dir, build.find_lld()).split() + build.runtime_libs(arch, libc_dir, libcxx).split()


def vendored_libc() -> str:
    """The LLVM-libc directory the vendored entries were built against: on macOS "" (libSystem: the `host`
    entries)."""
    if sys.platform == "darwin":
        return ""
    libc_dir, why = tools_import("staticlink").find_libc(host_arch(), None)
    if libc_dir == "":
        raise RuntimeError(f"no LLVM-libc for {host_arch()} ({why}): {tools_import('staticlink').vendored_hint()}")
    return libc_dir


def vendored_entry(v, libc_dir: str) -> str:
    """The entry of the vendored dependency ``v`` (staticlink.VENDORED) charmc links: on Linux the one built
    against ``libc_dir``, on macOS the `host` one tools/vendored.py builds; "" when it is not built."""
    staticlink = tools_import("staticlink")
    if sys.platform != "darwin":
        return staticlink.find_vendored(v, host_arch(), libc_dir)
    awslc = tools_import("awslc_build")
    if v.prefix == staticlink.VENDORED[0].prefix:
        entry = awslc.entry_path(awslc.HOST, awslc.cache_root(), "")
    else:  # a `c-sources` entry of third_party/deps.toml, named as its cache prefix
        cdep = tools_import("cdep_build")
        entry = cdep.entry_path(v.prefix.rstrip("-"), awslc.HOST, cdep.cache_root(), "")
    return entry if staticlink.check_vendored_dir(entry, v) == "" else ""


def vendored_archives() -> list[str]:
    """The archives charmc's own code links, built against the LLVM-libc charmc picks (macOS: libSystem): aws-lc
    (std.crypto, std.awslc) and BLAKE2 (std.crypto.hash, which `charmi package` signing uses): what charmc's driver adds
    to its links, for wasm_bootstrap.sh's clang link of stage 1."""
    staticlink = tools_import("staticlink")
    libc_dir = vendored_libc()
    awslc = vendored_entry(staticlink.VENDORED[0], libc_dir)
    if awslc == "":
        raise RuntimeError(f"no aws-lc entry for {host_arch()} in {staticlink.cache_root()}: {tools_import('staticlink').vendored_hint()}")
    out = [os.path.join(awslc, "lib", "libssl.a"), os.path.join(awslc, "lib", "libcrypto.a")]
    for v in staticlink.VENDORED[1:]:
        if v.lib in CHARMC_OWN_LIBS:
            entry = vendored_entry(v, libc_dir)
            if entry == "":
                raise RuntimeError(f"no {v.lib} entry for {host_arch()} in {staticlink.cache_root()}: {tools_import('staticlink').vendored_hint()}")
            out.append(os.path.join(entry, "lib", f"lib{v.lib}.a"))
    return out


# The vendored libraries beyond aws-lc that charmc's own code links (stage 1's link names their archives).
CHARMC_OWN_LIBS = ("blake2",)


def vendored_dirs() -> list[str]:
    """`-L` words for each vendored entry but aws-lc built against the LLVM-libc charmc picks (macOS: libSystem):
    a charmc whose ``staticlink.VENDORED`` predates an entry (the seed's stage 1) passes its `@link` as a bare `-l`,
    which these resolve.  An entry not built is left out (a program that links it fails at `-l`)."""
    libc_dir = vendored_libc()
    entries = [vendored_entry(v, libc_dir) for v in tools_import("staticlink").VENDORED[1:]]
    return ["-L" + os.path.join(e, "lib") for e in entries if e != ""]


def host_libcxx(build, libc_dir: str) -> str:
    """The host's libc++ entry that `make vendored` built (the LTO one under CHARMI_LLVM_LTO=1, which is the only one
    it builds then): its headers serve a native compile and lld links its bitcode archives into a native program."""
    return build.libcxx_entry_path(host_arch(), build.cache_root(), libc_dir, build.lto_wanted())


def probe_words(head: bool) -> list[str]:
    """A clang driver compile and link of a fully static C program over LLVM-libc, as the static entry's own
    programs are built: before the sources (``head``: target, LLVM-libc's headers only, ``-static`` start files) or
    after them (the libraries, ``crtn.o``)."""
    if not sys.platform.startswith("linux"):
        raise RuntimeError("the LLVM-libc probe words are Linux only")
    staticlink = tools_import("staticlink")
    build = tools_import("llvm_static_build")
    arch = host_arch()
    libc_dir, why = staticlink.find_libc(arch, None)
    if libc_dir == "":
        raise RuntimeError(f"no LLVM-libc for {arch} ({why}): {tools_import('staticlink').vendored_hint()}")
    libcxx = host_libcxx(build, libc_dir)
    if not head:
        return build.runtime_libs(arch, libc_dir, libcxx).split()
    resource = build.ob.clang_resource_dir(build.ob.find_clang())
    return (build.compile_flags(arch, libc_dir, libcxx, resource, False) + " "
            + build.link_flags(libc_dir, build.find_lld())).split()


def charmc_words(words: list[str], mode: str) -> list[str]:
    """charmc's flags for the linker arguments `words`: on Linux a `static` link is charmc's own `--static` link over
    LLVM-libc (the entry's archives need LLVM-libc, not the host libc), named with `--llvm-libc`: the pinned entry
    the static LLVM was built against, which the linking charmc (an older one, with its own choice) may not pick."""
    flags: list[str] = []
    if mode == "static" and sys.platform.startswith("linux"):
        flags = ["--static"]
        libc_dir, _ = tools_import("staticlink").find_libc(host_arch(), None)
        if libc_dir != "":
            flags += ["--llvm-libc", libc_dir]
    return flags + ["--link-arg=" + w for w in words]


def darwin_static_runtime_words(libdir: str) -> list[str]:
    """The macOS static entry's C++ runtime, by path: `-lc++` would take the SDK's libc++.1.dylib, and charmc may
    link only libSystem (tools/check_static.py)."""
    names = tools_import("llvm_static_build").DARWIN_RUNTIME_LIBS
    return ["-nostdlib++"] + [os.path.join(libdir, n) for n in names]


def darwin_clang_words(config: str) -> list[str]:
    """macOS: the `libclang*.a` archives charmc's bindgen links (Homebrew's LLVM ships none, and ld64 has no
    archive groups, so they are plain words)."""
    libdir = run_config(config, ["--libdir"])
    archives = sorted(glob.glob(os.path.join(libdir, CLANG_ARCHIVES)))
    if not archives:
        raise RuntimeError(
            f"{libdir} has no {CLANG_ARCHIVES}: charmc's bindgen links libclang statically and Homebrew's LLVM has "
            "none.  Build it from the pinned LLVM sources: `cmake -S llvm -B build -DLLVM_ENABLE_PROJECTS=clang "
            "-DLIBCLANG_BUILD_STATIC=ON -DCMAKE_INSTALL_PREFIX=<prefix> && ninja -C build install-libclang`, then "
            "point CHARMI_LLVM_CONFIG at <prefix>/bin/llvm-config, or " + tools_import("staticlink").vendored_hint() + " "
            "(tools/llvm_static_build.py's entry)")
    return archives


def darwin_link_words(config: str, mode: str) -> list[str]:
    """The linker arguments on macOS (ld64): `--system-libs` are taken as
    they are (libm, libz and libxml2 are in the SDK as .tbd stubs, which
    `system_lib_words` cannot see; libzstd comes from Homebrew's lib
    directory), no GNU `--as-needed`, and LLVM's libc++."""
    words: list[str] = []
    shared = ["--link-shared"] if mode == "dynamic" else ["--link-static"]
    words += run_config(config, ["--ldflags"]).split()
    words += [lld_shim_object(config), lld_shim_object(config, STD_LLD_SHIM, "std-lld-shim-")]
    words += darwin_clang_words(config) + lld_archives(run_config(config, ["--libdir"]))
    words += run_config(config, shared + ["--libs"] + COMPONENTS + CLANG_COMPONENTS).split()
    if is_static_entry(config):  # tools/llvm_static_build.py's: no zlib, zstd or libxml2; its own static libc++
        return words + darwin_static_runtime_words(run_config(config, ["--libdir"]))
    if mode == "dynamic":
        words.append("-Wl,-rpath," + run_config(config, ["--libdir"]))
    # Homebrew's lib directory (libzstd): Apple silicon, then Intel
    for brew in ("/opt/homebrew/lib", "/usr/local/lib"):
        if os.path.isdir(brew):
            words.append("-L" + brew)
            break
    words += run_config(config, shared + ["--system-libs"]).split()
    words.append("-lc++")
    return words


def main(argv: list[str]) -> int:
    mode = ""
    link = os.environ.get("CHARMI_LLVM_LINK", "static") or "static"
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--check", "--include", "--version", "--config", "--probe-cflags", "--probe-libs", "--libc-dir",
                 "--vendored-libs", "--vendored-dirs"):
            mode = a
        elif a == "--link":
            if i + 1 >= len(argv) or argv[i + 1] not in LINK_MODES:
                print("llvm_config.py: --link takes `static`, `cc` or `dynamic`", file=sys.stderr)
                return 2
            mode = "--link"
            link = argv[i + 1]
            i += 1
        elif a in ("-h", "--help"):
            print(__doc__)
            return 0
        else:
            print(f"llvm_config.py: unknown argument `{a}`", file=sys.stderr)
            return 2
        i += 1
    if link not in LINK_MODES:
        print("llvm_config.py: CHARMI_LLVM_LINK must be `static`, `cc` or `dynamic`", file=sys.stderr)
        return 2
    if mode in ("--vendored-libs", "--vendored-dirs"):
        try:
            print(" ".join(vendored_archives() if mode == "--vendored-libs" else vendored_dirs()))
            return 0
        except RuntimeError as exc:
            print(f"llvm_config.py: {exc}", file=sys.stderr)
            return 1
    if mode == "--libc-dir":
        libc_dir, why = tools_import("staticlink").find_libc(host_arch(), None)
        if libc_dir == "":
            print(f"llvm_config.py: no LLVM-libc for {host_arch()} ({why}): {tools_import('staticlink').vendored_hint()}", file=sys.stderr)
            return 1
        print(libc_dir)
        return 0
    if mode in ("--probe-cflags", "--probe-libs"):
        try:
            print(" ".join(probe_words(mode == "--probe-cflags")))
            return 0
        except RuntimeError as exc:
            print(f"llvm_config.py: {exc}", file=sys.stderr)
            return 1
    config = find_config()
    if config is None:
        if mode == "--check":
            print(SKIP_MESSAGE)
            if os.environ.get("CHARMI_REQUIRE_LLVM", "") == "1":
                print("llvm: CHARMI_REQUIRE_LLVM=1: failing", file=sys.stderr)
                return 1
            return 0
        print(SKIP_MESSAGE, file=sys.stderr)
        return 1
    try:
        ver = version_of(config)
        if mode == "--version":
            print(f"{ver[0]}.{ver[1]}.{ver[2]}")
            return 0
        if mode == "--config":
            print(config)
            return 0
        if mode == "--include":
            print(run_config(config, ["--includedir"]))
            return 0
        if mode == "--check":
            want = pinned_version(config)
            if (ver[0], ver[1]) != want:
                print(f"llvm: {config} is LLVM {ver[0]}.{ver[1]}.{ver[2]}, not {want[0]}.{want[1]}", file=sys.stderr)
                return 1
            note = " (fallback)" if fallback_wanted() else ""
            print(f"llvm: LLVM {ver[0]}.{ver[1]}.{ver[2]} ({config}){note}")
            return 0
        words = charmc_words(link_words(config, link), link)
        if mode == "--link":
            print(" ".join(words))
            return 0
        print(f"version {ver[0]}.{ver[1]}.{ver[2]}")
        print(f"config {config}")
        print(f"include {run_config(config, ['--includedir'])}")
        print("link " + " ".join(words))
        return 0
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"llvm_config.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
