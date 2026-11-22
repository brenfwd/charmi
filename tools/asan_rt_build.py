#!/usr/bin/env python3
"""Builds AddressSanitizer's runtime as a static archive against LLVM-libc: the runtime `charmc build --static
--sanitize=address` links (decision sanitizers).  No shared library, no dynamic loader, no `LD_PRELOAD`.

    uv run python tools/asan_rt_build.py [--arch x86_64|aarch64|all] [--jobs N] [--cache DIR] [--libc DIR]

The sources are compiler-rt's asan, interception, sanitizer_common and lsan of the pinned llvm-project commit of
tools/llvm_libc_build.py (``LLVM_COMMIT``; a sparse fetch of ``SRC_DIRS``), with third_party/patches/compiler-rt
applied (``SANITIZER_LLVM_LIBC``: interceptors are link-time wraps, no glibc internals).  Each source in
``SOURCES`` is compiled by the system clang against clang's own headers and the LLVM-libc entry's (no host C
header), as compiler-rt's own cmake would (``CXXFLAGS``), and archived.  The cache entry (in the LLVM-libc
cache, as aws-lc's) is::

    asan-rt-<commit12>-<arch>-<recipe hash>/
        lib/libclang_rt.asan.a  lib/asan.wrap  LICENSE  VERSION  COMPLETE

``lib/asan.wrap`` names every intercepted function, one per line: the link passes ``--wrap=NAME`` for each, so
the program's (and the C library's) calls of ``NAME`` reach the interceptor ``__wrap_NAME`` and the interceptor's
``__real_NAME`` is the C library's own.  Run it in CLAUDE.md's memory-capped scope (``./x deps build asan-rt``).
"""

from __future__ import annotations

import concurrent.futures
import functools
import hashlib
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import _common  # noqa: E402
import cache_entry  # noqa: E402  (atomic entries: stage, lock, rename)
import cbuild as ob  # noqa: E402  (the shared helpers: clang, libc recipe, jobs)
import llvm_libc_build  # noqa: E402  (the pinned llvm-project commit and its sparse fetch)
import staticlink  # noqa: E402

ENTRY = "asan-rt"   # its third_party/deps.toml entry
PREFIX = "asan-rt-"  # charmc's staticlink.ASAN_RT
ARCHIVE = "libclang_rt.asan.a"
WRAP_LIST = "asan.wrap"
WRAP_PREFIX = "__wrap_"
SRC_DIRS = ("compiler-rt/lib/asan", "compiler-rt/lib/interception", "compiler-rt/lib/sanitizer_common",
            "compiler-rt/lib/lsan", "compiler-rt/lib/ubsan", "compiler-rt/include")
SRC_FILES = ("LICENSE.TXT",)
# compiler-rt/lib/<dir>/<name>.cpp: the Linux sources of asan/CMakeLists.txt (RTAsan, RTAsan_cxx, the preinit
# object), interception, sanitizer_common's (RTSanitizerCommon, ...LibcDep, ...Coverage, ...Symbolizer) and
# lsan's common part with stop-the-world (LeakSanitizer), the patches' ELF symbolizer, without
# sanitizer_platform_limits_posix.cpp (glibc's types; the patch's
# sanitizer_platform_limits_llvm_libc.cpp has what the runtime needs) and the assembly (the vfork interceptor and
# the optimized check callbacks, which the instrumentation does not call).
SOURCES = {
    "asan": ("asan_allocator asan_activation asan_debugging asan_descriptions asan_errors asan_fake_stack "
             "asan_flags asan_globals asan_interceptors asan_interceptors_memintrinsics asan_linux "
             "asan_malloc_linux asan_memory_profile asan_poisoning asan_posix asan_premap_shadow asan_report "
             "asan_rtl asan_shadow_setup asan_stack asan_stats asan_suppressions asan_thread asan_new_delete "
             "asan_preinit asan_rtl_static"),
    "interception": "interception_linux interception_type_test",
    "sanitizer_common": (
        "sanitizer_allocator sanitizer_common sanitizer_deadlock_detector1 sanitizer_deadlock_detector2 "
        "sanitizer_errno sanitizer_file sanitizer_flags sanitizer_flag_parser sanitizer_libc sanitizer_libignore "
        "sanitizer_linux sanitizer_mutex sanitizer_platform_limits_linux sanitizer_platform_limits_llvm_libc "
        "sanitizer_posix sanitizer_printf sanitizer_procmaps_common sanitizer_procmaps_linux sanitizer_range "
        "sanitizer_suppressions sanitizer_tls_get_addr sanitizer_thread_arg_retval sanitizer_thread_registry "
        "sanitizer_type_traits sanitizer_termination sanitizer_common_libcdep sanitizer_allocator_checks "
        "sanitizer_dl sanitizer_linux_libcdep sanitizer_posix_libcdep "
        "sancov_flags sanitizer_coverage_libcdep_new sanitizer_allocator_report sanitizer_chained_origin_depot "
        "sanitizer_stack_store sanitizer_stackdepot sanitizer_stacktrace sanitizer_stacktrace_libcdep "
        "sanitizer_stacktrace_printer sanitizer_symbolizer sanitizer_symbolizer_libbacktrace "
        "sanitizer_symbolizer_elf sanitizer_symbolizer_libcdep sanitizer_symbolizer_markup sanitizer_symbolizer_posix_libcdep "
        "sanitizer_stoptheworld_linux_libcdep sanitizer_symbolizer_report sanitizer_thread_history sanitizer_unwind_linux_libcdep"),
    "lsan": "lsan_common lsan_common_linux",
}
# compiler-rt's runtime flags (its cmake's SANITIZER_COMMON_CFLAGS): no exceptions, RTTI, builtins or
# instrumentation of the runtime itself; the static runtime (ASAN_DYNAMIC=0) over LLVM-libc; thread-locals in
# the initial-exec model (no `__tls_get_addr` in a static executable).
CXXFLAGS = ("-std=c++17", "-O2", "-g0", "-fPIC", "-fno-exceptions", "-fno-rtti", "-fno-builtin",
            "-fno-stack-protector", "-fno-sanitize=all", "-fvisibility=hidden", "-fno-lto", "-fno-omit-frame-pointer",
            "-funwind-tables", "-ftls-model=initial-exec", "-nostdinc++", "-DASAN_DYNAMIC=0",
            "-DSANITIZER_LLVM_LIBC=1", "-Wno-unused-command-line-argument")


die = functools.partial(_common.die, "asan_rt_build")


def sources() -> list[tuple[str, str]]:
    return [(d, name) for d, names in SOURCES.items() for name in names.split()]


def recipe_text(arch: str, libc_recipe: str, clang_version: str) -> str:
    text = llvm_libc_build.LLVM_COMMIT + "\n" + arch + " " + ob.TRIPLE[arch] + "\n" + " ".join(CXXFLAGS) + "\n"
    text += " ".join(d + "/" + n for d, n in sources()) + "\n" + clang_version + "\nlibc " + libc_recipe + "\n"
    return text + llvm_libc_build.recipe_patches(ENTRY)


def recipe_of(arch: str, libc_dir: str) -> tuple[str, str, str]:
    """(the clang, the libc recipe, the recipe hash) of ``arch``'s entry."""
    clang = ob.find_clang()
    lrecipe = ob.libc_recipe(libc_dir)
    text = recipe_text(arch, lrecipe, ob.clang_version_line(clang))
    return clang, lrecipe, hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def entry_name(arch: str, rhash: str) -> str:
    return PREFIX + llvm_libc_build.LLVM_COMMIT[:12] + "-" + arch + "-" + rhash


def check_entry(path: str) -> str:
    """Why ``path`` is no complete runtime entry ("" when it is)."""
    for name in (ARCHIVE, WRAP_LIST):
        if not os.path.isfile(os.path.join(path, "lib", name)):
            return "no lib/" + name + " in " + path
    return ""


def pristine_source() -> str:
    """The unpatched compiler-rt tree (the deps.toml hook API: `./x deps patch asan-rt`)."""
    out = os.path.join(staticlink.cache_root(), "src", "compiler-rt-" + llvm_libc_build.LLVM_COMMIT[:12])
    return llvm_libc_build.fetch_tree(out, SRC_DIRS, SRC_FILES)


def fetch_source() -> str:
    """The tree with deps.toml ``[asan-rt]``'s ``patches`` applied."""
    return llvm_libc_build.patched_tree(ENTRY, pristine_source())


def compile_command(clang: str, arch: str, src: str, libc_dir: str, source: str, obj: str) -> list[str]:
    lib = os.path.join(src, "compiler-rt", "lib")
    return [clang, "--target=" + ob.TRIPLE[arch],
            *CXXFLAGS, *ob.SECTION_FLAGS, "-nostdinc", "-isystem", os.path.join(ob.clang_resource_dir(clang), "include"),
            "-isystem", os.path.join(libc_dir, "include"), "-I", lib, "-I", os.path.join(src, "compiler-rt", "include"),
            "-c", source, "-o", obj]


def wrapped_functions(archive: str) -> list[str]:
    """The functions the archive intercepts: its defined ``__wrap_NAME`` symbols' ``NAME``s, sorted."""
    defined, _ = staticlink.file_symbols(archive)
    return sorted(s[len(WRAP_PREFIX):] for s in defined if s.startswith(WRAP_PREFIX))


def build(arch: str, cache: str, jobs: int, keep: bool, libc_dir: str) -> str:
    why = staticlink.check_dir(libc_dir, arch)
    if why != "":
        die("no usable LLVM-libc for " + arch + ": " + why)
    clang, lrecipe, rhash = recipe_of(arch, libc_dir)
    entry = os.path.join(cache, entry_name(arch, rhash))
    os.makedirs(cache, exist_ok=True)
    if cache_entry.is_complete(entry):
        return entry
    with cache_entry.exclusive(entry):
        if cache_entry.is_complete(entry):
            return entry
        return build_locked(arch, jobs, keep, libc_dir, clang, lrecipe, rhash, entry)


def build_locked(arch: str, jobs: int, keep: bool, libc_dir: str, clang: str, lrecipe: str, rhash: str,
                 entry: str) -> str:
    src = fetch_source()
    build_dir = entry + ".build"
    shutil.rmtree(build_dir, ignore_errors=True)
    os.makedirs(build_dir)
    final, entry = entry, cache_entry.stage_dir(entry)
    env = dict(os.environ, SOURCE_DATE_EPOCH=ob.SOURCE_DATE_EPOCH, LC_ALL="C")

    def compile_one(item: tuple[str, str]) -> tuple[str, str]:
        d, name = item
        obj = os.path.join(build_dir, name + ".o")
        source = os.path.join(src, "compiler-rt", "lib", d, name + ".cpp")
        r = subprocess.run(compile_command(clang, arch, src, libc_dir, source, obj), env=env,
                           capture_output=True, text=True)
        return obj, (r.stderr if r.returncode != 0 else "")

    with concurrent.futures.ThreadPoolExecutor(max(1, jobs)) as pool:
        results = list(pool.map(compile_one, sources()))
    failed = [err for _, err in results if err != ""]
    if failed:
        die("compiling the runtime failed:\n" + "\n".join(failed)[:8000])
    lib = os.path.join(entry, "lib")
    os.makedirs(lib)
    archive = os.path.join(lib, ARCHIVE)
    cmd, extra = ob.deterministic_ar(ob.find_tools().ar, archive, sorted(obj for obj, _ in results))
    ob.run(cmd, build_dir, dict(env, **extra))
    wraps = wrapped_functions(archive)
    if "malloc" not in wraps or "free" not in wraps:
        die("the archive intercepts no malloc/free: " + ", ".join(wraps))
    with open(os.path.join(lib, WRAP_LIST), "w", encoding="utf-8") as f:
        f.write("".join(w + "\n" for w in wraps))
    shutil.copy2(os.path.join(src, "LICENSE.TXT"), os.path.join(entry, "LICENSE"))
    with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
        f.write("AddressSanitizer runtime " + llvm_libc_build.LLVM_COMMIT[:12] + " (" + arch
                + ", static, built against LLVM-libc " + lrecipe + ", recipe " + rhash + ")\n")
    why = check_entry(entry)
    if why != "":
        die("the install is incomplete: " + why)
    with open(os.path.join(entry, "COMPLETE"), "w", encoding="utf-8") as f:
        f.write("ok\n")
    cache_entry.publish(entry, final)
    if not keep:
        shutil.rmtree(build_dir, ignore_errors=True)
    return final


def main(argv: list[str]) -> int:
    arches = ["x86_64", "aarch64"]
    jobs = ob.parse_jobs(os.environ.get("CHARMI_CI_JOBS", "")) or 4
    keep, cache, libc = False, "", ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--arch", "--jobs", "--cache", "--libc") and i + 1 < len(argv):
            v = argv[i + 1]
            i += 1
            if a == "--arch":
                arches = arches if v == "all" else [v]
            elif a == "--jobs":
                jobs = ob.parse_jobs(v)
                if jobs == 0:
                    sys.stderr.write("asan_rt_build: --jobs needs a positive integer\n")
                    return 2
            elif a == "--cache":
                cache = v
            else:
                libc = v
        elif a == "--keep-build":
            keep = True
        else:
            sys.stderr.write(__doc__ or "")
            return 2
        i += 1
    for arch in arches:
        if arch not in ob.TRIPLE:
            sys.stderr.write("asan_rt_build: unknown architecture " + arch + "\n")
            return 2
    if libc != "" and len(arches) != 1:
        sys.stderr.write("asan_rt_build: --libc names one architecture's entry; add --arch\n")
        return 2
    for arch in arches:
        libc_dir = libc
        if libc_dir == "":
            libc_dir, why = staticlink.find_libc(arch, None)
            if libc_dir == "":
                die("no LLVM-libc for " + arch + " (" + why + "); build it with "
                    "`uv run python tools/llvm_libc_build.py --arch " + arch + "`")
        sys.stdout.write(build(arch, cache or staticlink.cache_root(), jobs, keep, libc_dir) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
