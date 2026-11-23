"""The build target: architecture, OS, CPU and CPU features (spec 3.6,
8.3; phase 5.3, decisions D-324).

The driver resolves one ``TargetInfo`` from ``--target``, ``--cpu`` and
``--target-features`` before resolve / sema run (``resolve_target``) and
passes the same object to sema (``std.target``, ``@target_features``,
``std.arch.cpu_has``), the comptime interpreter (through sema) and codegen
(the target machine's CPU and features, each function's
``"target-features"`` attribute), so all three agree.

Feature names are LLVM's (``avx2``, ``sse4.2``, ``crc``); each architecture
has its table (``FEATURES``) with the features each one implies
(``IMPLIES``; ``closure`` follows them transitively, with a visited set).
A CPU name selects a feature set (``CPUS``); ``generic`` is the baseline of
the architecture (the default: a binary runs on every machine of it), and
``native`` asks LLVM for the build host's CPU (``native_cpu``, the only
function here that loads LLVM).  The tables are checked against clang's
predefined macros by tests/unit/test_simd.py.
"""

from __future__ import annotations

import platform
import sys

ARCHES: tuple[str, ...] = ("x86_64", "aarch64", "wasm32")
OSES: tuple[str, ...] = ("linux", "macos", "windows", "wasi")

# The `TargetArch` / `TargetOs` variants, in order (spec 3.6; Phase 6h's
# `@target_arch()` / `@target_os()` return the same values).
ARCH_VARIANTS: tuple[str, ...] = ("X86_64", "Aarch64", "Wasm32")
OS_VARIANTS: tuple[str, ...] = ("Linux", "Macos", "Windows", "Wasi")

FEATURES: dict[str, tuple[str, ...]] = {
    "x86_64": ("sse", "sse2", "sse3", "ssse3", "sse4.1", "sse4.2", "popcnt", "crc32", "cx16", "sahf", "avx",
               "avx2", "fma", "f16c", "bmi", "bmi2", "lzcnt", "movbe", "xsave", "aes", "pclmul", "sha",
               "avx512f", "avx512bw", "avx512cd", "avx512dq", "avx512vl"),
    "aarch64": ("neon", "fp-armv8", "crc", "aes", "sha2", "sha3", "lse", "dotprod", "fullfp16", "rdm"),
    "wasm32": (),
}

IMPLIES: dict[str, dict[str, tuple[str, ...]]] = {
    "x86_64": {
        "sse2": ("sse",), "sse3": ("sse2",), "ssse3": ("sse3",), "sse4.1": ("ssse3",),
        "sse4.2": ("sse4.1", "crc32"), "avx": ("sse4.2",), "avx2": ("avx",), "fma": ("avx",),
        "f16c": ("avx",), "aes": ("sse2",), "pclmul": ("sse2",), "sha": ("sse2",),
        "avx512f": ("avx2", "fma", "f16c"), "avx512bw": ("avx512f",), "avx512cd": ("avx512f",),
        "avx512dq": ("avx512f",), "avx512vl": ("avx512f",),
    },
    "aarch64": {
        "neon": ("fp-armv8",), "aes": ("neon",), "sha2": ("neon",), "sha3": ("sha2",), "dotprod": ("neon",),
        "fullfp16": ("fp-armv8",), "rdm": ("neon",),
    },
    "wasm32": {},
}

_X86_BASE: tuple[str, ...] = ("sse", "sse2")
_X86_V2: tuple[str, ...] = _X86_BASE + ("sse3", "ssse3", "sse4.1", "sse4.2", "popcnt", "crc32", "cx16", "sahf")
_X86_V3: tuple[str, ...] = _X86_V2 + ("avx", "avx2", "fma", "f16c", "bmi", "bmi2", "lzcnt", "movbe", "xsave")
_X86_V4: tuple[str, ...] = _X86_V3 + ("avx512f", "avx512bw", "avx512cd", "avx512dq", "avx512vl")
_ARM_BASE: tuple[str, ...] = ("neon", "fp-armv8")

# The features the architecture's C calling convention needs (floats and
# vectors are passed in their registers): `--target-features -sse2` is a
# usage error, not an LLVM failure (decisions D-329).
ABI_BASELINE: dict[str, tuple[str, ...]] = {"x86_64": _X86_BASE, "aarch64": _ARM_BASE, "wasm32": ()}

# CPU name -> its features (LLVM's CPU names; `generic` is the baseline).
CPUS: dict[str, dict[str, tuple[str, ...]]] = {
    "x86_64": {
        "generic": _X86_BASE, "x86-64": _X86_BASE, "x86-64-v2": _X86_V2, "x86-64-v3": _X86_V3,
        "x86-64-v4": _X86_V4, "haswell": _X86_V3 + ("aes", "pclmul"),
        "skylake": _X86_V3 + ("aes", "pclmul"), "skylake-avx512": _X86_V4 + ("aes", "pclmul"),
        "znver2": _X86_V3 + ("aes", "pclmul", "sha"), "znver3": _X86_V3 + ("aes", "pclmul", "sha"),
    },
    "aarch64": {
        "generic": _ARM_BASE, "cortex-a53": _ARM_BASE + ("crc", "aes", "sha2"),
        "cortex-a72": _ARM_BASE + ("crc", "aes", "sha2"),
        "neoverse-n1": _ARM_BASE + ("crc", "aes", "sha2", "lse", "dotprod", "fullfp16", "rdm"),
        "apple-m1": _ARM_BASE + ("crc", "aes", "sha2", "sha3", "lse", "dotprod", "fullfp16", "rdm"),
    },
    "wasm32": {"generic": ()},
}


class TargetError(Exception):
    """A bad ``--cpu`` / ``--target-features`` / triple (a usage error)."""


class TargetInfo:
    """The resolved build target.  ``arch`` / ``os``: one of ``ARCHES`` /
    ``OSES``; ``cpu``: the CPU name as given (``native`` resolved to the
    host's); ``features``: every feature the build may use (the CPU's, the
    ``+`` ones, their implications, minus the ``-`` ones); ``llvm_cpu`` /
    ``llvm_features``: what the target machine gets ("" for the generic
    CPU; ``+a,-b``); ``static``: a static executable linked against
    LLVM-libc (``--static``, phase 7d, decisions D-447; the triple's
    environment is ``llvm``, ``std.target.is_static()``)."""

    def __init__(self, triple: str, arch: str, os: str, cpu: str, features: set[str], llvm_cpu: str,
                 llvm_features: str, static: bool = False):
        self.static = static
        self.triple = triple
        self.arch = arch
        self.os = os
        self.cpu = cpu
        self.features = features
        self.llvm_cpu = llvm_cpu
        self.llvm_features = llvm_features

    def has(self, name: str) -> bool:
        return name in self.features


# The supported targets (phase 6h, decisions D-383): (arch, OS) pairs and
# the triple each is usually spelled with.  Windows and x86-64 macOS are not
# supported in v1.  Static executables link LLVM-libc, the only static libc
# (phase 7d, decisions D-447): the `-llvm` environment names them; `-musl`
# is not a target (F0204: "use `--static`").
SUPPORTED: tuple[tuple[str, str], ...] = (("x86_64", "linux"), ("aarch64", "linux"), ("aarch64", "macos"),
                                          ("wasm32", "wasi"))
SUPPORTED_TRIPLES: tuple[str, ...] = ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu", "aarch64-apple-darwin",
                                      "x86_64-unknown-linux-llvm", "aarch64-unknown-linux-llvm", "wasm32-wasi")
# The environments a supported triple may carry: none (`x86_64-linux`),
# `gnu` (dynamic glibc) and, on Linux only, `llvm` (static, LLVM-libc).
STATIC_ENV = "llvm"

# The minimum macOS version of every darwin build (D-383): LLVM's triple
# `arm64-apple-macosx11.0.0`, the linker's `-mmacosx-version-min=11.0`.
MACOS_MIN = "11.0"
MACOS_MIN_MAJOR = 11


class Triple:
    """A target triple split into its parts (``parse_triple``): ``arch`` is
    ``x86_64`` / ``aarch64`` or "" (unknown); ``os`` is ``linux`` /
    ``macos`` / ``windows`` or "" (unknown); ``vendor`` / ``env`` as
    written ("" when absent)."""

    def __init__(self, text: str, arch: str, vendor: str, os: str, env: str):
        self.text = text
        self.arch = arch
        self.vendor = vendor
        self.os = os
        self.env = env


def arch_name(part: str) -> str:
    if part == "x86_64" or part == "amd64" or part == "x86-64":
        return "x86_64"
    if part == "aarch64" or part == "arm64":
        return "aarch64"
    if part == "wasm32":
        return "wasm32"
    return ""


def os_name_of(part: str) -> str:
    """The OS a triple component names ("" for none): ``linux``,
    ``darwin*`` / ``macos*`` / ``macosx*``, ``windows`` / ``win32`` /
    ``mingw*``."""
    if part == "linux":
        return "linux"
    if part.startswith("darwin") or part.startswith("macos"):
        return "macos"
    if part == "windows" or part == "win32" or part.startswith("mingw") or part.startswith("cygwin"):
        return "windows"
    if part == "wasi" or part == "wasip1":
        return "wasi"
    return ""


def parse_triple(text: str) -> Triple:
    """Splits ``arch-vendor-os[-env]`` (also ``arch-os[-env]``); never
    raises: unknown parts are "" (D-383)."""
    parts = text.strip().split("-")
    arch = ""
    if len(parts) > 0:
        arch = arch_name(parts[0])
    vendor = ""
    os_name = ""
    env = ""
    k = 1
    while k < len(parts):
        o = os_name_of(parts[k])
        if o != "" and os_name == "":
            os_name = o
            if k == 1:
                vendor = ""
            if k + 1 < len(parts):
                env = "-".join(parts[k + 1:])
            break
        if k == 1:
            vendor = parts[k]
        k += 1
    if os_name == "" and vendor == "apple" and len(parts) == 2:
        # `arch-apple` alone means macOS; an explicit OS component it does
        # not know (`ios`, `tvos`, `watchos`) is an unknown OS, so F0204.
        os_name = "macos"
    return Triple(text, arch, vendor, os_name, env)


def arch_of_triple(triple: str) -> str:
    return parse_triple(triple).arch


def os_of_triple(triple: str) -> str:
    return parse_triple(triple).os


def target_supported(triple: str) -> bool:
    """True when ``triple`` is one of the supported (arch, OS) pairs, which
    std's OS layer (std.sys) supports (D-383; replaces D-222's Linux-only
    rule)."""
    t = parse_triple(triple)
    if t.env != "" and t.env != "gnu" and not (t.env == STATIC_ENV and t.os == "linux"):
        return False
    if t.os == "wasi" and t.env != "":
        return False  # `-musl`, `-android`, ...: no (static builds use `--static`, D-447)
    for a, o in SUPPORTED:
        if t.arch == a and t.os == o:
            return True
    return False


def is_static_triple(triple: str) -> bool:
    """True when ``triple`` names the static environment (``-llvm``)."""
    return parse_triple(triple).env == STATIC_ENV


def static_triple(triple: str) -> str:
    """The triple of the static build for ``triple``'s architecture
    (``x86_64-unknown-linux-llvm``; "" when its OS or architecture has no
    static executables: macOS, Windows, unknown)."""
    t = parse_triple(triple)
    if t.arch == "" or t.os != "linux":
        return ""
    return t.arch + "-unknown-linux-llvm"


def make_static(t: "TargetInfo") -> "TargetInfo | None":
    """``t`` as a static build (the triple's environment ``llvm``,
    ``static`` set); None when the target has no static executables."""
    triple = static_triple(t.triple)
    if triple == "":
        return None
    return TargetInfo(triple, t.arch, t.os, t.cpu, set(t.features), t.llvm_cpu, t.llvm_features, True)


def llvm_triple(triple: str) -> str:
    """The triple LLVM gets: a macOS one becomes
    ``arm64-apple-macosx11.0.0`` (``x86_64-apple-macosx11.0.0``), whatever
    version it named, so a build depends only on its flags (spec 8.6,
    D-383); every other triple is passed as written."""
    t = parse_triple(triple)
    if t.os == "macos" and t.arch != "":
        a = "arm64" if t.arch == "aarch64" else t.arch
        return a + "-apple-macosx" + MACOS_MIN + ".0"
    if t.os == "wasi" and t.arch == "wasm32":
        return "wasm32-unknown-wasip1"  # D-1940
    return triple


def host_triple_guess() -> str:
    """The host triple without loading LLVM (the language server and
    ``check`` on Linux, D-285)."""
    m = platform.machine().lower()
    arch = "x86_64"
    if m == "aarch64" or m == "arm64":
        arch = "aarch64"
    if sys.platform.startswith("darwin"):
        return arch + "-apple-darwin"
    if sys.platform.startswith("win"):
        return arch + "-pc-windows-msvc"
    return arch + "-unknown-linux-gnu"


def known_anywhere(name: str) -> bool:
    """A feature name some supported architecture knows."""
    for a in ARCHES:
        if name in FEATURES[a]:
            return True
    return False


def arch_knows(arch: str, name: str) -> bool:
    return name in FEATURES.get(arch, ())


def arch_variant(arch: str) -> int:
    """The `TargetArch` variant of ``arch`` (-1: unsupported)."""
    k = 0
    while k < len(ARCHES):
        if ARCHES[k] == arch:
            return k
        k += 1
    return -1


def closure(arch: str, names: list[str]) -> set[str]:
    """``names`` and every feature they imply on ``arch`` (transitively)."""
    out: set[str] = set()
    stack: list[str] = list(names)
    imp = IMPLIES.get(arch, {})
    while len(stack) > 0:
        n = stack.pop()
        if n in out:
            continue
        out.add(n)
        for m in imp.get(n, ()):
            if m not in out:
                stack.append(m)
    return out


def minimal(arch: str, names: list[str]) -> list[str]:
    """The names of ``names`` no other one implies, sorted (``avx2`` for
    ``avx, avx2, sse4.2``): how an instance's symbol spells its features."""
    out: list[str] = []
    for n in names:
        implied = False
        for m in names:
            if m != n and n in closure(arch, [m]) and not (m in closure(arch, [n])):
                implied = True
        if not implied and n not in out:
            out.append(n)
    out.sort()
    return out


def implied_by(arch: str, removed: str) -> set[str]:
    """The features that imply ``removed`` (so `-avx` also drops `avx2`)."""
    out: set[str] = set()
    for f in FEATURES.get(arch, ()):
        if removed in closure(arch, [f]):
            out.add(f)
    return out


def parse_feature_list(text: str) -> list[tuple[bool, str]]:
    """``+a,-b`` -> [(True, "a"), (False, "b")]; TargetError on a malformed
    item."""
    out: list[tuple[bool, str]] = []
    if text.strip() == "":
        return out
    for part in text.split(","):
        p = part.strip()
        if len(p) < 2 or (p[0] != "+" and p[0] != "-"):
            raise TargetError(f"`--target-features` items are `+name` or `-name`, found `{p}`")
        out.append((p[0] == "+", p[1:]))
    return out


def native_cpu() -> tuple[str, list[str]]:
    """The build host's CPU name and enabled features, from LLVM."""
    from llvmlite import binding as llvm
    llvm.initialize_native_target()
    name = llvm.get_host_cpu_name()
    fm = llvm.get_host_cpu_features()
    on: list[str] = []
    for k in fm.keys():
        if fm[k]:
            on.append(k)
    return (name, on)


def resolve_target(triple: str | None, cpu: str | None, feature_text: str | None) -> TargetInfo:
    """The ``TargetInfo`` of a build (TargetError on a bad name)."""
    t = triple if triple else host_triple_guess()
    arch = arch_of_triple(t)
    os_name = os_of_triple(t)
    if arch == "":
        # Not a supported architecture: codegen reports it (F0201) when it
        # creates the target machine; no CPU or feature applies.
        if cpu or feature_text:
            raise TargetError(f"charmc supports the architectures x86_64 and aarch64, not the target `{t}`")
        return TargetInfo(t, "", os_name, "generic", set(), "", "", is_static_triple(t))
    cpu_name = cpu if cpu else "generic"
    base: list[str] = []
    llvm_cpu = ""
    llvm_extra: list[str] = []
    if cpu_name == "native":
        host = host_triple_guess()
        if arch_of_triple(host) != arch:
            raise TargetError(f"`--cpu native` names the build host's CPU, which is not a `{arch}` CPU")
        name, on = native_cpu()
        cpu_name = name
        llvm_cpu = name
        for f in on:
            if arch_knows(arch, f):
                base.append(f)
    else:
        table = CPUS[arch]
        if cpu_name not in table:
            known = ", ".join("`" + c + "`" for c in table)
            raise TargetError(f"unknown CPU `{cpu_name}` for {arch}: charmc knows {known} and `native`")
        base = list(table[cpu_name])
        if cpu_name != "generic":
            llvm_cpu = cpu_name
    features = closure(arch, base)
    if feature_text:
        for add, name in parse_feature_list(feature_text):
            if not known_anywhere(name):
                raise TargetError(f"unknown target feature `{name}` (known for {arch}: "
                                  + ", ".join(FEATURES[arch]) + ")")
            if not arch_knows(arch, name):
                raise TargetError(f"the target feature `{name}` belongs to another architecture than `{arch}`")
            if add:
                for f in closure(arch, [name]):
                    features.add(f)
                llvm_extra.append("+" + name)
            else:
                if name in ABI_BASELINE[arch]:
                    raise TargetError(f"the target feature `{name}` cannot be removed: the {arch} calling "
                                      "convention passes floats and vectors in its registers (decisions D-329)")
                for f in implied_by(arch, name):
                    features.discard(f)
                llvm_extra.append("-" + name)
    # LLVM gets the CPU and the explicit changes; for `generic` with no
    # changes nothing (the default machine).
    return TargetInfo(t, arch, os_name, cpu_name, features, llvm_cpu, ",".join(llvm_extra), is_static_triple(t))


def default_target() -> TargetInfo:
    """The build default: the host triple, the generic CPU (the language
    server and tests that pass no target)."""
    return resolve_target(None, None, None)


def fn_features_attr(target: TargetInfo, extra: list[str]) -> str:
    """The ``"target-features"`` attribute of a function compiled with the
    features ``extra`` on top of the build's: every enabled feature, as
    LLVM spells them (``+avx2,+avx,...``)."""
    names = closure(target.arch, sorted(target.features) + list(extra))
    out: list[str] = []
    for n in sorted(names):
        out.append("+" + n)
    return ",".join(out)


def feature_index(arch: str, name: str) -> int:
    """The bit of ``name`` in the run-time CPU feature set of ``arch``
    (``cpu_has``): its position in the architecture's table; -1 if it
    knows no such feature."""
    table = FEATURES.get(arch, ())
    k = 0
    while k < len(table):
        if table[k] == name:
            return k
        k += 1
    return -1
