#!/usr/bin/env python3
"""Builds the full LLVM-libc + compiler-rt builtins + WASI shim sysroot for `wasm32-wasi`.

    uv run --group libcbuild python tools/llvm_libc_wasm_build.py [--jobs N] [--cache DIR] [--keep-build]

Full-build mode (`LLVM_LIBC_FULL_BUILD=ON`, `-nostdlibinc`) compiles LLVM-libc's standard C and
correctly-rounded math libraries (`libc.a`, `libm.a`, `include/`), compiler-rt builtins
(`libclang_rt.builtins-wasm32.a`), and Charmi's WASI preview-1 startup/syscall/allocator shim
(`tools/wasi_shim/`, Apache-2.0 WITH LLVM-exception) directly for `wasm32-unknown-wasip1` using only
the host `clang` and `llvm-ar` — no external WASI SDK.

Cache entry: `<cache>/llvm-libc-wasm-<commit12>-wasm32-<recipe>/`
containing `lib/libc.a`, `lib/libm.a`, `lib/crt1.o`, `lib/libclang_rt.builtins-wasm32.a`,
`include/`, `LICENSE`, `VERSION`, `COMPLETE`.
Hook of `third_party/deps.toml` `[llvm-libc-wasm]`.
"""

from __future__ import annotations

import functools
import hashlib
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import _common  # noqa: E402
import cache_entry  # noqa: E402
import cbuild as ob  # noqa: E402
import llvm_libc_build  # noqa: E402
import staticlink  # noqa: E402

ENTRY = "llvm-libc-wasm"
PREFIX = "llvm-libc-wasm-"
ARCH = "wasm32"
TRIPLE = "wasm32-unknown-wasip1"
BUILTINS_ARCHIVE = "libclang_rt.builtins-wasm32.a"
REQUIRED_FILES = ("lib/libc.a", "lib/libm.a", "lib/crt1.o", "lib/" + BUILTINS_ARCHIVE)
SHIM_DIR = os.path.join(HERE, "wasi_shim")
SHIM_LIBC_SRCS = ("wasi_alloc.c", "wasi_fs.c", "wasi_stdio.c", "wasi_main_args.c")
SHIM_CRT_SRC = "crt1.c"

SRC_DIRS = ("libc", "compiler-rt", "runtimes", "cmake", "third-party", "llvm/cmake", "llvm/utils", "llvm/include")
SRC_FILES = ("llvm/CMakeLists.txt", "LICENSE.TXT")

WASM_OPTIONS = (
    ("CMAKE_BUILD_TYPE", "Release"),
    ("CMAKE_SYSTEM_NAME", "Generic"),
    ("LLVM_ENABLE_RUNTIMES", "libc"),
    ("LLVM_LIBC_FULL_BUILD", "ON"),
    ("LIBC_COPT_PROVIDE_GNU_ALIASES", "ON"),
    ("LLVM_INCLUDE_TESTS", "OFF"),
    ("LLVM_INCLUDE_BENCHMARKS", "OFF"),
    ("LIBC_INCLUDE_BENCHMARKS", "OFF"),
    ("CMAKE_CXX_SCAN_FOR_MODULES", "OFF"),
    ("CMAKE_TRY_COMPILE_TARGET_TYPE", "STATIC_LIBRARY"),
)

BUILTINS_OPTIONS = (
    ("CMAKE_BUILD_TYPE", "Release"),
    ("CMAKE_SYSTEM_NAME", "Generic"),
    ("LLVM_ENABLE_RUNTIMES", "compiler-rt"),
    ("COMPILER_RT_BUILD_BUILTINS", "ON"),
    ("COMPILER_RT_BAREMETAL_BUILD", "ON"),
    ("COMPILER_RT_BUILD_CRT", "OFF"),
    ("COMPILER_RT_BUILD_SANITIZERS", "OFF"),
    ("COMPILER_RT_BUILD_XRAY", "OFF"),
    ("COMPILER_RT_BUILD_LIBFUZZER", "OFF"),
    ("COMPILER_RT_BUILD_PROFILE", "OFF"),
    ("COMPILER_RT_BUILD_MEMPROF", "OFF"),
    ("COMPILER_RT_BUILD_ORC", "OFF"),
    ("COMPILER_RT_BUILD_CTX_PROFILE", "OFF"),
    ("COMPILER_RT_BUILD_GWP_ASAN", "OFF"),
    ("COMPILER_RT_DEFAULT_TARGET_ONLY", "ON"),
    ("LLVM_INCLUDE_TESTS", "OFF"),
    ("LLVM_INCLUDE_BENCHMARKS", "OFF"),
    ("CMAKE_TRY_COMPILE_TARGET_TYPE", "STATIC_LIBRARY"),
)


def log(text: str) -> None:
    sys.stderr.write("llvm_libc_wasm_build: " + text + "\n")


die = functools.partial(_common.die, "llvm_libc_wasm_build")


def cache_root(override: str = "") -> str:
    return override if override else staticlink.cache_root()


def compile_flags() -> list[str]:
    return ["-nostdlibinc", "-mbulk-memory"] + list(ob.SECTION_FLAGS)


def find_archiver(name: str) -> str:
    found = shutil.which(name) or shutil.which(name, path="/opt/homebrew/opt/llvm/bin:/usr/local/opt/llvm/bin")
    if found is None:
        die(f"{name} not found (building wasm32 archives needs LLVM's archiver)")
    return found


def shim_digest() -> str:
    h = hashlib.sha256()
    for root, dirs, files in os.walk(SHIM_DIR):
        dirs.sort()
        for name in sorted(files):
            p = os.path.join(root, name)
            rel = os.path.relpath(p, SHIM_DIR)
            h.update(rel.encode("utf-8") + b"\0")
            with open(p, "rb") as f:
                h.update(f.read())
            h.update(b"\0")
    return h.hexdigest()[:12]


def recipe_text(clang_version: str) -> str:
    text = llvm_libc_build.LLVM_COMMIT + "\n" + TRIPLE + "\n"
    text += "\n".join(k + "=" + v for k, v in WASM_OPTIONS) + "\n"
    text += "\n".join(k + "=" + v for k, v in BUILTINS_OPTIONS) + "\n"
    text += "flags " + " ".join(compile_flags()) + "\n"
    text += "shim " + shim_digest() + "\n"
    text += clang_version + "\n"
    return text + llvm_libc_build.recipe_patches(ENTRY)


def recipe_hash(clang_version: str) -> str:
    return hashlib.sha256(recipe_text(clang_version).encode("utf-8")).hexdigest()[:12]


def entry_name(rhash: str) -> str:
    return PREFIX + llvm_libc_build.LLVM_COMMIT[:12] + "-" + ARCH + "-" + rhash


def check_entry(path: str) -> str:
    for rel in REQUIRED_FILES:
        if not os.path.isfile(os.path.join(path, rel)):
            return f"no {rel} in {path}"
    if not os.path.isdir(os.path.join(path, "include")):
        return f"no include/ in {path}"
    return ""


def entry_path(cache: str = "") -> str:
    clang = ob.find_clang()
    rhash = recipe_hash(ob.clang_version_line(clang))
    return os.path.join(cache_root(cache), entry_name(rhash))


def find_wasm_libc(cache: str = "") -> str:
    """Return the newest complete wasm32 LLVM-libc entry for the pinned commit in ``cache``, or ""."""
    root = cache_root(cache)
    if not os.path.isdir(root):
        return ""
    tag = PREFIX + llvm_libc_build.LLVM_COMMIT[:12] + "-" + ARCH + "-"
    candidates = []
    for name in os.listdir(root):
        if not name.startswith(tag):
            continue
        p = os.path.join(root, name)
        if cache_entry.is_complete(p) and check_entry(p) == "":
            candidates.append((os.path.getmtime(os.path.join(p, "COMPLETE")), p))
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    return candidates[0][1]


def pristine_source() -> str:
    out = os.path.join(staticlink.cache_root(), "src", "llvm-libc-wasm-" + llvm_libc_build.LLVM_COMMIT[:12])
    return llvm_libc_build.fetch_tree(out, SRC_DIRS, SRC_FILES)


def fetch_source() -> str:
    return llvm_libc_build.patched_tree(ENTRY, pristine_source())


def _base_cmake(src: str, inst: str, clang: str, cxx: str, ninja: str, ar: str, ranlib: str,
                flags: str) -> list[str]:
    return [
        "-G", "Ninja",
        "-S", os.path.join(src, "runtimes"),
        "-DCMAKE_MAKE_PROGRAM=" + ninja,
        "-DCMAKE_INSTALL_PREFIX=" + inst,
        "-DCMAKE_C_COMPILER=" + clang,
        "-DCMAKE_CXX_COMPILER=" + cxx,
        "-DCMAKE_AR=" + ar,
        "-DCMAKE_RANLIB=" + ranlib,
        "-DCMAKE_C_COMPILER_TARGET=" + TRIPLE,
        "-DCMAKE_CXX_COMPILER_TARGET=" + TRIPLE,
        "-DCMAKE_ASM_COMPILER_TARGET=" + TRIPLE,
        "-DLLVM_DEFAULT_TARGET_TRIPLE=" + TRIPLE,
        "-DCMAKE_C_FLAGS=" + flags,
        "-DCMAKE_CXX_FLAGS=" + flags,
    ]


def cmake_args(src: str, inst: str, clang: str, ninja: str, ar: str, ranlib: str) -> list[str]:
    cxx = os.path.join(os.path.dirname(clang), "clang++")
    if not os.path.isfile(cxx):
        cxx = shutil.which("clang++") or clang + "++"
    flags = " ".join(compile_flags())
    args = _base_cmake(src, inst, clang, cxx, ninja, ar, ranlib, flags)
    args.append("-DLIBC_TARGET_TRIPLE=" + TRIPLE)
    for k, v in WASM_OPTIONS:
        args.append(f"-D{k}={v}")
    return args


def builtins_cmake_args(src: str, inst: str, include_dir: str, clang: str, ninja: str, ar: str,
                        ranlib: str) -> list[str]:
    cxx = os.path.join(os.path.dirname(clang), "clang++")
    if not os.path.isfile(cxx):
        cxx = shutil.which("clang++") or clang + "++"
    flags = " ".join(compile_flags()) + " -isystem " + include_dir
    args = _base_cmake(src, inst, clang, cxx, ninja, ar, ranlib, flags)
    args.append("-DCMAKE_ASM_FLAGS=" + flags)
    for k, v in BUILTINS_OPTIONS:
        args.append(f"-D{k}={v}")
    return args


def _patch_std_headers(inc_dir: str) -> None:
    """Append declarations of WASI-shim functions (malloc/FILE*/clock_gettime) to LLVM-libc's headers."""
    for name in ("stdlib.h", "stdio.h", "time.h"):
        path = os.path.join(inc_dir, name)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        idx = text.rfind("#endif")
        inc = f"\n#include <wasi_ext/{name}>\n\n"
        if idx >= 0:
            text = text[:idx] + inc + text[idx:]
        else:
            text += inc
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)


def _compile_shim(clang: str, ar: str, ranlib: str, include_dir: str, build_dir: str, lib_dir: str,
                  env: dict[str, str]) -> None:
    shim_build = os.path.join(build_dir, "wasi-shim")
    os.makedirs(shim_build, exist_ok=True)
    res_inc = os.path.join(ob.clang_resource_dir(clang), "include")
    base_cmd = [
        clang, "--target=" + TRIPLE, "-O2", "-mbulk-memory",
        "-ffunction-sections", "-fdata-sections",
        "-nostdinc", "-isystem", res_inc, "-isystem", include_dir,
        "-I", SHIM_DIR, "-Wall", "-Wextra", "-Werror", "-c",
    ]
    # crt1.o
    ob.run(base_cmd + [os.path.join(SHIM_DIR, SHIM_CRT_SRC), "-o", os.path.join(lib_dir, "crt1.o")],
           shim_build, env)
    # WASI shim objects archived directly into libc.a
    objs: list[str] = []
    for src_name in SHIM_LIBC_SRCS:
        obj = os.path.join(shim_build, src_name[:-2] + ".o")
        ob.run(base_cmd + [os.path.join(SHIM_DIR, src_name), "-o", obj], shim_build, env)
        objs.append(obj)
    libc_a = os.path.join(lib_dir, "libc.a")
    ob.run([ar, "rcs", libc_a] + objs, shim_build, env)
    ob.run([ranlib, libc_a], shim_build, env)


def build(cache: str, jobs: int, keep: bool) -> str:
    clang = ob.find_clang()
    cver = ob.clang_version_line(clang)
    rhash = recipe_hash(cver)
    final = os.path.join(cache_root(cache), entry_name(rhash))
    os.makedirs(cache_root(cache), exist_ok=True)
    if cache_entry.is_complete(final) and check_entry(final) == "":
        return final
    with cache_entry.exclusive(final):
        if cache_entry.is_complete(final) and check_entry(final) == "":
            return final
        src = fetch_source()
        build_dir = final + ".build"
        shutil.rmtree(build_dir, ignore_errors=True)
        os.makedirs(build_dir)
        entry = cache_entry.stage_dir(final)
        cmake, ninja = ob.venv_tool("cmake"), ob.venv_tool("ninja")
        ar, ranlib = find_archiver("llvm-ar"), find_archiver("llvm-ranlib")
        env = dict(os.environ, SOURCE_DATE_EPOCH=ob.SOURCE_DATE_EPOCH, LC_ALL="C")
        env["PATH"] = os.path.dirname(ninja) + os.pathsep + env.get("PATH", "")

        # 1. LLVM-libc (libc.a, libm.a, headers)
        libc_build = os.path.join(build_dir, "libc")
        libc_inst = os.path.join(build_dir, "install")
        os.makedirs(libc_build)
        ob.run([cmake] + cmake_args(src, libc_inst, clang, ninja, ar, ranlib), libc_build, env)
        ob.run([ninja, "-j", str(jobs), "install-libc"], libc_build, env)

        inc_dir = os.path.join(entry, "include")
        inc_src = os.path.join(libc_inst, "include")
        if os.path.isdir(os.path.join(inc_src, TRIPLE)):
            shutil.copytree(os.path.join(inc_src, TRIPLE), inc_dir, dirs_exist_ok=True)
        shutil.copytree(inc_src, inc_dir, dirs_exist_ok=True)
        # Copy WASI POSIX shim headers into include/ (never clobbering LLVM-libc C headers).
        shutil.copytree(os.path.join(SHIM_DIR, "include"), inc_dir, dirs_exist_ok=True)
        _patch_std_headers(inc_dir)

        # 2. compiler-rt builtins against the installed headers
        rt_build = os.path.join(build_dir, "builtins")
        rt_inst = os.path.join(build_dir, "rt")
        os.makedirs(rt_build)
        ob.run([cmake] + builtins_cmake_args(src, rt_inst, inc_dir, clang, ninja, ar, ranlib), rt_build, env)
        ob.run([ninja, "-j", str(jobs), "install-builtins"], rt_build, env)

        lib_dir = os.path.join(entry, "lib")
        os.makedirs(lib_dir)
        shutil.copy2(llvm_libc_build.find_one(libc_inst, "libc.a"), os.path.join(lib_dir, "libc.a"))
        shutil.copy2(llvm_libc_build.find_one(libc_inst, "libm.a"), os.path.join(lib_dir, "libm.a"))
        try:
            rt_a = llvm_libc_build.find_one(rt_inst, BUILTINS_ARCHIVE)
        except SystemExit:
            rt_a = llvm_libc_build.find_one(rt_inst, "libclang_rt.builtins.a")
        shutil.copy2(rt_a, os.path.join(lib_dir, BUILTINS_ARCHIVE))

        # 3. WASI preview-1 startup (crt1.o) and syscall/allocator/stdio shim -> libc.a
        _compile_shim(clang, ar, ranlib, inc_dir, build_dir, lib_dir, env)

        shutil.copy2(os.path.join(src, "LICENSE.TXT"), os.path.join(entry, "LICENSE"))
        with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
            f.write(f"LLVM-libc {llvm_libc_build.LLVM_LABEL} ({ARCH}-wasi, full build, recipe {rhash})\n")
        why = check_entry(entry)
        if why:
            die("the install is incomplete: " + why)
        with open(os.path.join(entry, "COMPLETE"), "w", encoding="utf-8") as f:
            f.write("ok\n")
        cache_entry.publish(entry, final, replace=True)
        if not keep:
            shutil.rmtree(build_dir, ignore_errors=True)
        return final


def main(argv: list[str]) -> int:
    jobs = ob.parse_jobs(os.environ.get("CHARMI_CI_JOBS", "")) or (os.cpu_count() or 4)
    cache = ""
    keep = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--jobs" and i + 1 < len(argv):
            jobs = ob.parse_jobs(argv[i + 1]) or jobs
            i += 2
        elif a == "--cache" and i + 1 < len(argv):
            cache = argv[i + 1]
            i += 2
        elif a == "--keep-build":
            keep = True
            i += 1
        elif a == "--arch" and i + 1 < len(argv):
            i += 2  # wasm32-only
        else:
            die("unknown argument: " + a)
    print(build(cache, jobs, keep))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
