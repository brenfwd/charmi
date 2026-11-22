#!/usr/bin/env python3
"""Builds LLVM-libc in overlay mode (`libllvmlibc.a`) for aarch64-macos.

    uv run --group libcbuild python tools/llvm_libc_overlay_build.py [--jobs N] [--cache DIR] [--lto] [--keep-build]

Overlay mode (`LLVM_LIBC_FULL_BUILD=OFF`) compiles LLVM-libc's standard C functions (math, string, ctype,
strtod/stdlib, fenv, etc.) into `libllvmlibc.a` without replacing Apple's system headers or syscalls.
Linking `libllvmlibc.a` ahead of `-lSystem` gives macOS programs the same libc behaviour as Linux's
full-build LLVM-libc while delegating syscalls and Darwin-only APIs to `/usr/lib/libSystem.B.dylib`.

Cache entry: `<cache>/llvm-libc-overlay-<commit12>-aarch64-macos[-lto]-<recipe>/`
containing `lib/libllvmlibc.a`, `LICENSE`, `VERSION`, `COMPLETE`.
Hook of `third_party/deps.toml` `[llvm-libc-macos]`.
"""

from __future__ import annotations

import functools
import hashlib
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import _common  # noqa: E402
import cache_entry  # noqa: E402
import cbuild as ob  # noqa: E402
import llvm_config  # noqa: E402
import llvm_libc_build  # noqa: E402
import staticlink  # noqa: E402
import targets  # noqa: E402

ENTRY = "llvm-libc-macos"
PREFIX = "llvm-libc-overlay-"
ARCH = "aarch64"
OS_NAME = "macos"
ARCHIVE = "libllvmlibc.a"
SRC_DIRS = ("libc", "runtimes", "cmake", "third-party", "llvm/cmake", "llvm/utils")
SRC_FILES = ("llvm/CMakeLists.txt", "LICENSE.TXT")

OVERLAY_OPTIONS = (
    ("CMAKE_BUILD_TYPE", "Release"),
    ("LLVM_ENABLE_RUNTIMES", "libc"),
    ("LLVM_LIBC_FULL_BUILD", "OFF"),
    ("LLVM_INCLUDE_TESTS", "OFF"),
    ("LLVM_INCLUDE_BENCHMARKS", "OFF"),
    ("LIBC_INCLUDE_BENCHMARKS", "OFF"),
    ("CMAKE_CXX_SCAN_FOR_MODULES", "OFF"),   # as tools/llvm_libc_build.py: clang-scan-deps 21 misreads hardening.h
    ("CMAKE_TRY_COMPILE_TARGET_TYPE", "STATIC_LIBRARY"),
)


def log(text: str) -> None:
    sys.stderr.write("llvm_libc_overlay_build: " + text + "\n")


die = functools.partial(_common.die, "llvm_libc_overlay_build")


def cache_root(override: str = "") -> str:
    return override if override else staticlink.cache_root()


def find_sdk() -> str:
    sdk = os.environ.get("SDKROOT", "").strip()
    if sdk and os.path.isdir(sdk):
        return sdk
    out = subprocess.run(["xcrun", "--sdk", "macosx", "--show-sdk-path"],
                         capture_output=True, text=True, check=True).stdout.strip()
    if not out or not os.path.isdir(out):
        die("could not find macOS SDK (set SDKROOT or install Xcode/CommandLineTools)")
    return out


def find_clang(lto: bool) -> str:
    """For fat-LTO overlay builds, prefer the patched llvm-static clang; otherwise system clang."""
    if lto:
        entry = llvm_config.static_entry()
        if entry:
            cc = os.path.join(entry, "bin", "clang")
            if os.path.isfile(cc):
                return cc
    return ob.find_clang()


def compile_flags(lto: bool) -> list[str]:
    flags = list(ob.SECTION_FLAGS)
    if lto:
        flags += list(ob.FAT_LTO_FLAGS)
    return flags


def recipe_text(clang_version: str, lto: bool) -> str:
    text = llvm_libc_build.LLVM_COMMIT + "\n" + ARCH + "-" + OS_NAME + " " + targets.MACOS_MIN + "\n"
    text += "\n".join(k + "=" + v for k, v in OVERLAY_OPTIONS) + "\n"
    text += "flags " + " ".join(compile_flags(lto)) + "\n"
    text += clang_version + "\n"
    return text + llvm_libc_build.recipe_patches(ENTRY)


def recipe_hash(clang_version: str, lto: bool) -> str:
    return hashlib.sha256(recipe_text(clang_version, lto).encode("utf-8")).hexdigest()[:12]


def entry_name(rhash: str, lto: bool = False) -> str:
    return (PREFIX + llvm_libc_build.LLVM_COMMIT[:12] + "-" + ARCH + "-" + OS_NAME
            + ("-lto-" if lto else "-") + rhash)


def check_entry(path: str) -> str:
    lib = os.path.join(path, "lib", ARCHIVE)
    if not os.path.isfile(lib):
        return f"no lib/{ARCHIVE} in {path}"
    return ""


def entry_path(cache: str = "", lto: bool = False) -> str:
    clang = find_clang(lto)
    rhash = recipe_hash(ob.clang_version_line(clang), lto)
    return os.path.join(cache_root(cache), entry_name(rhash, lto))


def find_overlay(cache: str = "") -> str:
    """Return the newest complete overlay entry in ``cache`` (preferring fat-LTO if present), or ""."""
    root = cache_root(cache)
    if not os.path.isdir(root):
        return ""
    tag = PREFIX + llvm_libc_build.LLVM_COMMIT[:12] + "-" + ARCH + "-" + OS_NAME + "-"
    candidates = []
    for name in os.listdir(root):
        if not name.startswith(tag):
            continue
        p = os.path.join(root, name)
        if cache_entry.is_complete(p) and check_entry(p) == "":
            is_lto = "-lto-" in name
            candidates.append((is_lto, os.path.getmtime(os.path.join(p, "COMPLETE")), p))
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    return candidates[0][2]


def pristine_source() -> str:
    out = os.path.join(staticlink.cache_root(), "src", "llvm-libc-overlay-" + llvm_libc_build.LLVM_COMMIT[:12])
    return llvm_libc_build.fetch_tree(out, SRC_DIRS, SRC_FILES)


def fetch_source() -> str:
    return llvm_libc_build.patched_tree(ENTRY, pristine_source())


def cmake_args(src: str, inst: str, clang: str, ninja: str, sdk: str, lto: bool) -> list[str]:
    cxx = os.path.join(os.path.dirname(clang), "clang++")
    if not os.path.isfile(cxx):
        cxx = shutil.which("clang++") or clang + "++"
    flags = " ".join(compile_flags(lto))
    args = [
        "-G", "Ninja",
        "-S", os.path.join(src, "runtimes"),
        "-DCMAKE_MAKE_PROGRAM=" + ninja,
        "-DCMAKE_INSTALL_PREFIX=" + inst,
        "-DCMAKE_C_COMPILER=" + clang,
        "-DCMAKE_CXX_COMPILER=" + cxx,
        "-DCMAKE_OSX_ARCHITECTURES=arm64",
        "-DCMAKE_OSX_DEPLOYMENT_TARGET=" + targets.MACOS_MIN,
        "-DCMAKE_OSX_SYSROOT=" + sdk,
        "-DCMAKE_C_FLAGS=" + flags,
        "-DCMAKE_CXX_FLAGS=" + flags,
    ]
    for k, v in OVERLAY_OPTIONS:
        args.append(f"-D{k}={v}")
    return args


def build(cache: str, jobs: int, keep: bool, lto: bool) -> str:
    if sys.platform != "darwin":
        die("llvm-libc overlay is macOS-only")
    clang = find_clang(lto)
    cver = ob.clang_version_line(clang)
    rhash = recipe_hash(cver, lto)
    final = os.path.join(cache_root(cache), entry_name(rhash, lto))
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
        sdk = find_sdk()
        env = dict(os.environ, SOURCE_DATE_EPOCH=ob.SOURCE_DATE_EPOCH, LC_ALL="C", SDKROOT=sdk)
        env["PATH"] = os.path.dirname(ninja) + os.pathsep + env.get("PATH", "")
        inst = os.path.join(build_dir, "install")
        ob.run([cmake] + cmake_args(src, inst, clang, ninja, sdk, lto), build_dir, env)
        ob.run([ninja, "-j", str(jobs), "install-libc"], build_dir, env)
        lib_dir = os.path.join(entry, "lib")
        os.makedirs(lib_dir)
        built = llvm_libc_build.find_one(inst, ARCHIVE)
        shutil.copy2(built, os.path.join(lib_dir, ARCHIVE))
        shutil.copy2(os.path.join(src, "LICENSE.TXT"), os.path.join(entry, "LICENSE"))
        with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
            f.write(f"LLVM-libc overlay {llvm_libc_build.LLVM_LABEL} ({ARCH}-{OS_NAME}"
                    + (", fat LTO" if lto else "") + f", recipe {rhash})\n")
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
    lto = False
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
        elif a == "--lto":
            lto = True
            i += 1
        elif a == "--arch" and i + 1 < len(argv):
            i += 2  # aarch64-only
        else:
            die("unknown argument: " + a)
    print(build(cache, jobs, keep, lto))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
