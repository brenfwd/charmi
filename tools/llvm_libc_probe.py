#!/usr/bin/env python3
"""What static builds need from the C library, and whether a given LLVM-libc
has it (phase 7d, decisions D-447, D-450; docs/checklists/phase7d-static-llvm-libc.md).

Run with ``python -I tools/llvm_libc_probe.py ...`` (standard library only;
the ELF and archive readers are tools/staticlink.py, which imports nothing
else).

    --list                 print the symbol list (one name per line)
    --archive libc.a       count present / missing of the list in an archive
                           (also a directory: its lib/libc.a and lib/libm.a)
    --entrypoints FILE     the same against an upstream
                           libc/config/linux/<arch>/entrypoints.txt, without
                           building anything
    --program OBJ|EXE      the undefined symbols of a built program (an
                           object file) against --archive / --entrypoints
    --json                 machine-readable output
    --std DIR              the standard library directory (default: ../std)
    --pic DIR              the members of an LLVM-libc directory's libc.a,
                           libm.a, builtins and crt files (and of the OpenSSL
                           entry built against it, if any) with a relocation
                           a position-independent executable cannot hold
                           (phase 7f, D-501); exit 1 when there is one

The symbol list is built from the standard library: every ``extern "c"``
block and one-line ``extern "c" fn`` of std/**/*.charmi, the OpenSSL file
(packages/crypto/src/openssl.charmi) and std.llvm's LLVM-C API (std/llvm.charmi, std/llvm/, linked from LLVM's
own libraries, D-473) listed apart, the names only std/sys/macos.charmi
declares dropped, plus the C functions the generated start-up calls
(``staticlink.STARTUP_C_FUNCTIONS``) and the ones the compiler emits calls to
(``staticlink.COMPILER_EMITTED``).  For ``--archive DIR`` (an LLVM-libc
entry) the list also has the functions the entry's headers name for std's
intrinsics (tools/cheaders.py): the one ``errno`` expands to
(``sys.errno_location``, D-457) and the ``addchdir`` file action
(``sys.spawn_addchdir``, D-458); it needs clang.
"""

from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import cheaders  # noqa: E402  (tools/cheaders.py, stdlib only)
import staticlink  # noqa: E402  (tools/staticlink.py, stdlib only)

# The libcrypto bindings are in the package `crypto`, beside std (D-3043, crypto-pkg).
OPENSSL_PACKAGE_SRC = os.path.join("packages", "crypto", "src")
OPENSSL_FILE = "openssl.charmi"
MACOS_FILE = os.path.join("sys", "macos.charmi")
LLVM_DIR = "llvm" + os.sep
LLVM_FILE = "llvm.charmi"
# Bindings of vendored C libraries (tools/awslc_build.py, tools/sqlite_build.py): their archives define them.
VENDORED_FILES = ("awslc.charmi", "sqlite3.charmi")

# The header each function belongs to, for grouping the missing ones.
HEADERS = {
    "string.h": "memcpy memmove memset memcmp bcmp strlen",
    "math.h": ("acos acosf asin asinf atan atan2 atan2f atanf cbrt cbrtf ceil ceilf cos cosf cosh coshf exp exp2 "
               "exp2f expf expm1 expm1f floor floorf fma fmaf fmod fmodf hypot hypotf log log10 log10f log1p "
               "log1pf log2 log2f logf nearbyint nearbyintf pow powf rint rintf round roundeven roundevenf "
               "roundf sin sinf sinh sinhf tan tanf tanh tanhf trunc truncf"),
    "pthread.h": ("pthread_attr_destroy pthread_attr_init pthread_attr_setstack "
                  "pthread_create pthread_join pthread_mutex_init pthread_mutex_lock "
                  "pthread_mutex_unlock pthread_condattr_init pthread_condattr_setclock pthread_condattr_destroy "
                  "pthread_cond_init pthread_cond_wait pthread_cond_timedwait pthread_cond_broadcast"),
    "spawn.h": ("posix_spawn posix_spawn_file_actions_addchdir posix_spawn_file_actions_addchdir_np "
                "posix_spawn_file_actions_adddup2 "
                "posix_spawn_file_actions_addopen posix_spawn_file_actions_destroy posix_spawn_file_actions_init "
                "posix_spawnattr_destroy posix_spawnattr_init posix_spawnattr_setflags "
                "posix_spawnattr_setsigdefault posix_spawnp"),
    "sys/socket.h": ("accept accept4 bind connect getpeername getsockname getsockopt listen recv recvfrom send "
                     "sendto setsockopt shutdown socket"),
    "netdb.h": "freeaddrinfo getaddrinfo",
    "sys/epoll.h": "epoll_create1 epoll_ctl epoll_wait",
    "sys/eventfd.h": "eventfd",
    "sys/mman.h": "mmap mprotect munmap",
    "sys/stat.h": "fstat mkdir stat",
    "sys/auxv.h": "getauxval",
    "sys/random.h": "getrandom",
    "signal.h": "kill signal sigaddset sigemptyset",
    "dirent.h": "closedir opendir readdir",
    "poll.h": "poll",
    "sched.h": "sched_yield",
    "time.h": "clock_gettime clock_nanosleep",
    "stdlib.h": "abort",
    "errno.h": "__errno_location __llvm_libc_errno",
    "sys/wait.h": "waitpid",
    "fcntl.h": "fcntl open",
}


def header_of(name: str) -> str:
    for h in HEADERS:
        if name in HEADERS[h].split():
            return h
    return "unistd.h"


def strip_comments(text: str) -> str:
    out: list[str] = []
    for line in text.split("\n"):
        k = line.find("//")
        out.append(line if k < 0 else line[:k])
    return "\n".join(out)


FN_RE = re.compile(r"\bfn\s+([A-Za-z_][A-Za-z0-9_]*)")


def extern_names(text: str) -> list[str]:
    """The functions declared in ``extern "c"`` blocks and one-line
    ``extern "c" fn`` items of one source file (comments dropped)."""
    text = strip_comments(text)
    names: list[str] = []
    pos = 0
    while True:
        k = text.find('extern "c"', pos)
        if k < 0:
            break
        j = k + len('extern "c"')
        while j < len(text) and text[j] in " \t\n":
            j += 1
        if j < len(text) and text[j] == "{":
            depth = 0
            e = j
            while e < len(text):
                if text[e] == "{":
                    depth += 1
                elif text[e] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                e += 1
            block = text[j + 1:e]
            # only the declarations at depth 0 of the block: a `fn` inside a
            # parameter list (`start: extern "c" fn(..)`) has no name
            for m in FN_RE.finditer(block):
                names.append(m.group(1))
            pos = e + 1
        else:
            # An item-level `extern "c" fn name(..) T {` with a body is a
            # definition (the thread entry), not a reference to the C library.
            m = re.match(r"fn\s+([A-Za-z_][A-Za-z0-9_]*)[^\n{]*(\{?)", text[j:])
            if m and m.group(2) == "":
                names.append(m.group(1))
            pos = j
    return names


def std_files(std: str) -> list[str]:
    out: list[str] = []
    for d, dirs, files in os.walk(std):
        dirs.sort()
        for f in sorted(files):
            if f.endswith(".charmi"):
                out.append(os.path.join(d, f))
    return out


def symbol_list(std: str) -> dict[str, list[str]]:
    """The probe's input: ``libc`` (what a Linux static build can reach),
    ``openssl`` (libcrypto, kept apart), ``llvm`` (std.llvm's LLVM-C API, kept
    apart: LLVM's libraries define it, D-473) and ``macos`` (dropped)."""
    libc: set[str] = set()
    openssl: set[str] = set()
    llvm: set[str] = set()
    macos_only: set[str] = set()
    macos_all: set[str] = set()
    other: set[str] = set()
    package_src = os.path.join(os.path.dirname(os.path.abspath(std)), OPENSSL_PACKAGE_SRC)
    files = [(p, os.path.relpath(p, std)) for p in std_files(std)]
    files += [(p, "crypto." + os.path.basename(p)) for p in std_files(package_src)]
    for path, rel in files:
        with open(path, encoding="utf-8") as f:
            names = extern_names(f.read())
        if rel == "crypto." + OPENSSL_FILE:
            openssl |= set(names)
        elif rel.startswith(LLVM_DIR) or rel == LLVM_FILE:
            llvm |= set(names)
        elif rel in VENDORED_FILES:
            continue
        elif rel == MACOS_FILE:
            macos_all |= set(names)
        else:
            other |= set(names)
    macos_only = macos_all - other
    libc |= other
    for n in staticlink.STARTUP_C_FUNCTIONS:
        libc.add(n)
    for n in staticlink.COMPILER_EMITTED:
        libc.add(n)
    return {"libc": sorted(libc), "openssl": sorted(openssl), "llvm": sorted(llvm - libc),
            "macos": sorted(macos_only)}


def entrypoint_names(text: str) -> set[str]:
    out: set[str] = set()
    for line in text.split("\n"):
        k = line.find("#")
        if k >= 0:
            line = line[:k]
        line = line.strip()
        if line.startswith("libc.src."):
            out.add(line.split(".")[-1])
    # The `errno` entrypoint is the accessor LLVM-libc's errno macro calls.
    if "errno" in out:
        out.add("__llvm_libc_errno")
    return out


def is_compiler_rt(name: str) -> bool:
    """A compiler-rt builtin (128-bit division and multiplication, soft
    float conversions, atomics libcalls): the link takes them from
    ``libclang_rt.builtins-<arch>.a``, not from the libc."""
    if not name.startswith("__"):
        return False
    if name.startswith("__atomic_") or name.startswith("__sync_"):
        return True
    for suffix in ("ti3", "ti2", "di3", "di2", "si3", "sf2", "df2", "tf2", "hf2", "sfdi", "dfdi", "sfti", "dfti",
                   "tisf", "tidf", "disf", "didf"):
        if name.endswith(suffix):
            return True
    return False


def header_names(entry: str) -> tuple[list[str], str]:
    """The functions std's intrinsics call in the LLVM-libc entry ``entry``
    (what its headers name: the function ``errno`` calls,
    ``cheaders.errno_function``, and the ``addchdir`` file action,
    ``cheaders.spawn_chdir_function``; D-457, D-458), or [] and why."""
    arch = "aarch64" if "aarch64" in os.path.basename(os.path.normpath(entry)) else "x86_64"
    for name in ("x86_64", "aarch64"):
        if os.path.isfile(os.path.join(entry, "lib", staticlink.builtins_name(name))):
            arch = name
    triple = arch + "-unknown-linux-llvm"
    errno, why = cheaders.errno_function(triple, ["clang"], entry)
    if errno == "":
        return [], "errno: " + why
    chdir, why = cheaders.spawn_chdir_function(triple, ["clang"], entry)
    if chdir == "":
        return [], "addchdir: " + why
    return [errno, chdir], ""


def archive_names(path: str) -> set[str]:
    if os.path.isdir(path):
        out: set[str] = set()
        lib = os.path.join(path, "lib")
        names = ["libc.a", "libm.a"]
        if os.path.isdir(lib):
            for f in sorted(os.listdir(lib)):
                if f.startswith("libclang_rt.builtins"):
                    names.append(f)
        for name in names:
            p = os.path.join(lib, name)
            if os.path.isfile(p):
                out |= staticlink.file_symbols(p)[0]
        return out
    return staticlink.file_symbols(path)[0]


def compare(symbols: list[str], have: set[str], builtins_apart: bool = False) -> dict:
    """``builtins_apart``: compiler-rt names not in ``have`` count as
    provided by the builtins archive (an entrypoint list names only libc
    functions); they are listed under ``compiler_rt``."""
    present = [n for n in symbols if n in have]
    rt = [n for n in symbols if n not in have and builtins_apart and is_compiler_rt(n)]
    missing = [n for n in symbols if n not in have and not (builtins_apart and is_compiler_rt(n))]
    present = present + rt
    grouped: dict[str, list[str]] = {}
    for n in missing:
        grouped.setdefault(header_of(n), []).append(n)
    return {"total": len(symbols), "present": len(present), "missing": len(missing),
            "missing_names": missing, "compiler_rt": rt, "by_header": {h: grouped[h] for h in sorted(grouped)}}


def program_undefined(path: str) -> list[str]:
    with open(path, "rb") as f:
        data = f.read()
    # a name the linker defines (`__ehdr_start`, which the static start-up's
    # RELRO protection reads, phase 7f) is no libc function
    return sorted(staticlink.elf_symbols(data)[1] - staticlink.LINKER_SYMBOLS)


def render(title: str, r: dict) -> str:
    lines = [f"{title}: {r['present']} of {r['total']} present, {r['missing']} missing"]
    if len(r["compiler_rt"]) > 0:
        lines.append("  compiler-rt builtins: " + " ".join(r["compiler_rt"]))
    for h in r["by_header"]:
        lines.append(f"  <{h}>: " + " ".join(r["by_header"][h]))
    return "\n".join(lines)


def pic_report(libc_dir: str) -> int:
    """``--pic DIR``: per file, the members that are not position-independent."""
    sys.path.insert(0, ROOT)
    lib = os.path.join(libc_dir, "lib")
    arch = ""
    for a in staticlink.ELF_MACHINE:
        if os.path.isfile(os.path.join(lib, staticlink.builtins_name(a))):
            arch = a
    if arch == "":
        sys.stderr.write("llvm_libc_probe: `" + libc_dir + "` has no compiler-rt builtins archive\n")
        return 2
    files = [os.path.join(lib, n) for n in ("libc.a", "libm.a", staticlink.builtins_name(arch), "crt1.o",
                                             "crti.o", "crtn.o")]
    ossl, _ = staticlink.find_openssl(arch, libc_dir, None)
    if ossl != "":
        files.append(os.path.join(ossl, "lib", "libcrypto.a"))
    total = 0
    for path in files:
        bad = staticlink.position_dependent_relocations(path, arch)
        members = sorted(set(m for m, _ in bad))
        total += len(members)
        sys.stdout.write(f"{path}: {len(members)} member(s) not position-independent\n")
        for m, kind in bad:
            sys.stdout.write(f"  {m}: {kind}\n")
    return 1 if total > 0 else 0


def main(argv: list[str]) -> int:
    std = os.path.join(ROOT, "std")
    as_json = False
    archives: list[str] = []
    entry_files: list[str] = []
    program = ""
    listing = False
    i = 0
    if len(argv) == 2 and argv[0] == "--pic":
        return pic_report(argv[1])
    while i < len(argv):
        a = argv[i]
        if a == "--json":
            as_json = True
        elif a == "--list":
            listing = True
        elif a in ("--archive", "--entrypoints", "--program", "--std") and i + 1 < len(argv):
            v = argv[i + 1]
            i += 1
            if a == "--archive":
                archives.append(v)
            elif a == "--entrypoints":
                entry_files.append(v)
            elif a == "--program":
                program = v
            else:
                std = v
        else:
            sys.stderr.write("usage: llvm_libc_probe.py [--list] [--archive libc.a|DIR] [--entrypoints FILE] "
                             "[--program OBJ] [--json] [--std DIR]\n")
            return 2
        i += 1
    lists = symbol_list(std)
    if listing:
        sys.stdout.write("\n".join(lists["libc"]) + "\n")
        return 0
    results: dict[str, dict] = {}
    for p in archives:
        wanted = list(lists["libc"])
        if os.path.isdir(p) and not program:
            names, why = header_names(p)
            if why != "":
                sys.stderr.write("llvm_libc_probe: the headers of " + p + ": " + why + "\n")
                return 1
            wanted = sorted(set(wanted) | set(names))
        results["archive " + p] = (compare(program_undefined(program), archive_names(p)) if program
                                   else compare(wanted, archive_names(p)))
    for p in entry_files:
        with open(p, encoding="utf-8") as f:
            have = entrypoint_names(f.read())
        results["entrypoints " + p] = (compare(program_undefined(program), have, True) if program
                                       else compare(lists["libc"], have))
    if as_json:
        sys.stdout.write(json.dumps({"symbols": lists, "results": results}, indent=1, sort_keys=True) + "\n")
    else:
        for title in results:
            sys.stdout.write(render(title, results[title]) + "\n")
        if len(results) == 0:
            sys.stdout.write(f"{len(lists['libc'])} libc symbols, {len(lists['openssl'])} OpenSSL, "
                             f"{len(lists['llvm'])} LLVM-C (std.llvm), {len(lists['macos'])} macOS-only (dropped)\n")
    bad = False
    for title in results:
        if results[title]["missing"] > 0 and program:
            bad = True
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
