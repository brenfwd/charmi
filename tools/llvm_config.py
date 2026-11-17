#!/usr/bin/env python3
"""Find the LLVM that std.llvm links against (phase 8a, decisions D-470).

    tools/llvm_config.py                 version, include dir and link words
    tools/llvm_config.py --check         fails unless the LLVM found is the pinned major.minor
    tools/llvm_config.py --link static   the `--link-arg=` words for charmc (default); on Linux a static link
                                         against LLVM-libc (libstdc++.a, libgcc_eh.a, tools/cdep_build.py)
    tools/llvm_config.py --link glibc    static LLVM libraries, the system's C and C++ libraries (a host
                                         compiler's link: wasm_bootstrap.sh stage 1)
    tools/llvm_config.py --link dynamic  the same against the shared libLLVM
    tools/llvm_config.py --include       the include directory (for bindgen)
    tools/llvm_config.py --version       the version
    tools/llvm_config.py --config        the llvm-config path

Where LLVM comes from, in order: `CHARMI_LLVM_CONFIG=PATH` (an llvm-config;
a path that does not exist means "no LLVM"), `llvm-config-22` on PATH
(Ubuntu's `llvm-22-dev`), then `~/.local/opt/llvm-22/bin/llvm-config`.  With
`CHARMI_LLVM_FALLBACK=21` the host's LLVM 21 (`llvm-config-21`,
/usr/lib/llvm-21) is used instead; it is a build-only fallback
(D-470).  `CHARMI_LLVM_LINK=dynamic` makes `--link dynamic` the default.

When no LLVM is found, `--check` prints `llvm: skipped (no LLVM 22.1; set
CHARMI_LLVM_CONFIG)` and exits 0, unless `CHARMI_REQUIRE_LLVM=1`, when it
exits 1; the other modes exit 1 with a message on stderr.
"""

import os
import shutil
import subprocess
import sys

PIN = (22, 1)
LINK_MODES = ("static", "glibc", "dynamic")
FALLBACK = (21, 1)

# The LLVM components std.llvm needs (checklist item 4): IR, the IR
# reader, target machines, the new pass manager, the verifier, bitcode
# writing, support, and the x86-64 and aarch64 back ends with their
# assembly parsers (inline asm), descriptions and target infos, and the
# WebAssembly back end (wasm32-wasi, D-1940; no inline asm there).
COMPONENTS = [
    "core", "irreader", "target", "passes", "analysis", "bitwriter", "support",
    "x86codegen", "x86asmparser", "x86desc", "x86info",
    "aarch64codegen", "aarch64asmparser", "aarch64desc", "aarch64info",
    "webassemblycodegen", "webassemblydesc", "webassemblyinfo",
]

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
    available (D-2481); `CHARMI_USE_LLD=0` opts out and falls back to the system default linker."""
    if not sys.platform.startswith("linux") or os.environ.get("CHARMI_USE_LLD", "1") == "0":
        return []
    bindir = os.path.dirname(os.path.abspath(config))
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
    """The linker arguments, in order (checklist item 4)."""
    words: list[str] = []
    if sys.platform == "darwin":
        return darwin_link_words(config, mode)
    words += lld_flags(config)
    if mode == "dynamic":
        words += run_config(config, ["--link-shared", "--ldflags"]).split()
        words += run_config(config, ["--link-shared", "--libs"] + COMPONENTS).split()
        # An unpacked LLVM (not in the system's directories): the loader
        # must find libLLVM, and libLLVM's own dependencies that sit beside
        # it (libz3.so.N): libLLVM has its own RUNPATH, so the program's
        # rpath does not serve them; they are linked in directly, found as
        # `--link static` finds them (D-480).
        libdir = run_config(config, ["--libdir"])
        if libdir not in DEFAULT_LIB_DIRS:
            words.append("-Wl,-rpath," + libdir)
        for w in run_config(config, ["--link-static", "--system-libs"]).split():
            found = system_lib_words(w, libdir)
            if len(found) > 0 and found[0].startswith("-L"):
                words += ["-Wl,--push-state,--no-as-needed"] + found + ["-Wl,--pop-state"]
        words += run_config(config, ["--link-shared", "--system-libs"]).split()
        return words
    words += run_config(config, ["--ldflags"]).split()
    words += run_config(config, ["--link-static", "--libs"] + COMPONENTS).split()
    if mode == "static":
        return words + llvm_libc_runtime_words()
    words.append("-Wl,--as-needed")
    libdir = run_config(config, ["--libdir"])
    for w in run_config(config, ["--link-static", "--system-libs"]).split():
        words += system_lib_words(w, libdir)
    words.append("-lstdc++")
    return words


def gcc_archive(name: str) -> str:
    """The path of GCC's static archive ``name`` (libstdc++.a, libgcc_eh.a): upstream LLVM's libraries are built
    against libstdc++."""
    for cc in ("gcc", "cc", "clang"):
        if shutil.which(cc) is None:
            continue
        r = subprocess.run([cc, "-print-file-name=" + name], capture_output=True, text=True, timeout=30)
        path = r.stdout.strip()
        if r.returncode == 0 and os.path.isabs(path) and os.path.isfile(path):
            return path
    raise RuntimeError(f"no {name} (install the GCC C++ runtime, e.g. `libstdc++-dev`)")


def llvm_libc_runtime_words() -> list[str]:
    """What LLVM's static libraries need beyond LLVM-libc in charmc's static Linux link (dlopen plan, slice 2):
    libstdc++ and its unwinder as archives, and zlib and zstd built against LLVM-libc (tools/cdep_build.py).
    libc's own libraries (rt, dl, m) are LLVM-libc's; libxml2 is not used by the components linked."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import cdep_build
    import staticlink
    arch = os.uname().machine.replace("arm64", "aarch64")
    libc_dir, why = staticlink.find_libc(arch, None)
    if libc_dir == "":
        raise RuntimeError(f"no LLVM-libc for {arch} ({why}): run `make vendored`")
    words = [gcc_archive("libstdc++.a"), gcc_archive("libgcc_eh.a")]
    for name, archive in (("zlib", "libz.a"), ("zstd", "libzstd.a")):
        entry = cdep_build.entry_path(name, arch, cdep_build.cache_root(), libc_dir)
        if not os.path.isfile(os.path.join(entry, "COMPLETE")):
            raise RuntimeError(f"no {name} entry {entry}: run `make vendored`")
        words.append(os.path.join(entry, "lib", archive))
    return words


def darwin_link_words(config: str, mode: str) -> list[str]:
    """The linker arguments on macOS (ld64): `--system-libs` are taken as
    they are (libm, libz and libxml2 are in the SDK as .tbd stubs, which
    `system_lib_words` cannot see; libzstd comes from Homebrew's lib
    directory), no GNU `--as-needed`, and libc++ instead of libstdc++."""
    words: list[str] = []
    shared = ["--link-shared"] if mode == "dynamic" else ["--link-static"]
    words += run_config(config, ["--ldflags"]).split()
    words += run_config(config, shared + ["--libs"] + COMPONENTS).split()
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


# The directories the linker and loader search by default.
DEFAULT_LIB_DIRS = ("/usr/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu",
                    "/lib/aarch64-linux-gnu", "/usr/lib", "/lib")


def lib_dirs(libdir: str) -> list[str]:
    """Where a system library of `--system-libs` is looked for."""
    dirs = [libdir]
    for multi in ("x86_64-linux-gnu", "aarch64-linux-gnu"):
        dirs.append(os.path.normpath(os.path.join(libdir, "..", "..", multi)))
        dirs.append("/usr/lib/" + multi)
        dirs.append("/lib/" + multi)
    dirs += ["/usr/lib", "/usr/local/lib", "/lib"]
    return dirs


def system_lib_words(word: str, libdir: str) -> list[str]:
    """`word` of `llvm-config --system-libs`, made linkable without the
    `-dev` packages (D-470): a `-lNAME` whose `libNAME.so` / `libNAME.a` is
    missing but whose `libNAME.so.N` exists becomes `-l:libNAME.so.N`; an
    absolute `/dir/libNAME.so` or `/dir/libNAME.a` that is missing is looked for the same way
    (with `-L` for a directory outside the default ones), and dropped,
    with a note on stderr, when it is nowhere (the link then fails only if
    a symbol of it is used)."""
    name = ""
    if word.startswith("-l") and not word.startswith("-l:"):
        name = word[2:]
    elif word.startswith("/") and not os.path.exists(word):
        base = os.path.basename(word)
        if base.startswith("lib") and ".so" in base:
            name = base[3:base.index(".so")]
        elif base.startswith("lib") and base.endswith(".a"):
            # upstream release builds name the static archive of the host
            # they were built on (`/usr/lib/x86_64-linux-gnu/libzstd.a`)
            name = base[3:-2]
    if name == "":
        return [word]
    dirs = lib_dirs(libdir)
    if word.startswith("-l"):
        for d in dirs:
            if os.path.exists(os.path.join(d, "lib" + name + ".so")) or \
                    os.path.exists(os.path.join(d, "lib" + name + ".a")):
                return [word]
    for d in dirs:
        if not os.path.isdir(d):
            continue
        found = sorted(f for f in os.listdir(d) if f.startswith("lib" + name + ".so."))
        if len(found) > 0:
            out = []
            if d not in DEFAULT_LIB_DIRS:
                out.append("-L" + d)
                out.append("-Wl,-rpath," + d)
            out.append("-l:" + found[0])
            return out
    print(f"llvm_config.py: note: `{word}` of --system-libs is not installed; left out", file=sys.stderr)
    return []


def main(argv: list[str]) -> int:
    mode = ""
    link = os.environ.get("CHARMI_LLVM_LINK", "static") or "static"
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--check", "--include", "--version", "--config"):
            mode = a
        elif a == "--link":
            if i + 1 >= len(argv) or argv[i + 1] not in LINK_MODES:
                print("llvm_config.py: --link takes `static`, `glibc` or `dynamic`", file=sys.stderr)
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
        print("llvm_config.py: CHARMI_LLVM_LINK must be `static`, `glibc` or `dynamic`", file=sys.stderr)
        return 2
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
            want = FALLBACK if fallback_wanted() else PIN
            if (ver[0], ver[1]) != want:
                print(f"llvm: {config} is LLVM {ver[0]}.{ver[1]}.{ver[2]}, not {want[0]}.{want[1]}", file=sys.stderr)
                return 1
            note = " (fallback, D-470)" if fallback_wanted() else ""
            print(f"llvm: LLVM {ver[0]}.{ver[1]}.{ver[2]} ({config}){note}")
            return 0
        words = link_words(config, link)
        if mode == "--link":
            print(" ".join("--link-arg=" + w for w in words))
            return 0
        print(f"version {ver[0]}.{ver[1]}.{ver[2]}")
        print(f"config {config}")
        print(f"include {run_config(config, ['--includedir'])}")
        print("link " + " ".join("--link-arg=" + w for w in words))
        return 0
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"llvm_config.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
