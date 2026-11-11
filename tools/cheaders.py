"""What the target's C headers say (decisions D-457, D-458; spec 8.3): the
function behind ``errno``, which ``posix_spawn_file_actions_addchdir`` the C
library declares, and the layout of ``struct stat``.

std reads and sets ``errno`` through the ``sys.errno_location`` intrinsic,
which codegen lowers to a call of the C library's errno-address function.
Its name is not written down anywhere in the compiler or std: it is what
``#include <errno.h>`` makes of ``errno``, found by running the target's C
preprocessor over::

    #include <errno.h>
    charmi_errno_expansion errno

and parsing the tokens after the marker (``errno_function_of_text``).  The
expected shape is a dereferenced call of a function without arguments,
``(*NAME())`` -- glibc and musl ``(*__errno_location ())``, LLVM-libc
``(*__llvm_libc_errno())``, macOS ``(*__error())``, Bionic ``(*__errno())``
-- with any number of enclosing parentheses, attributes and pointer casts.

Which headers (``preprocessor_commands``):

* a static build: the LLVM-libc entry's ``include/`` with clang's resource
  directory, ``-nostdinc`` (no host header can leak in);
* any other build: the C compiler of the link (``$CC``, else clang, else cc)
  with ``--target=``, which finds the host's headers or a sysroot the
  compiler is configured with; when it has no headers for the target (a
  cross build: AArch64 glibc or macOS on a Linux host) ``zig cc -target``
  with zig's bundled C library headers (glibc, musl, macOS), the fallback of
  D-457.

Two more facts come from the same headers and the same commands:

* ``spawn_chdir_function``: ``posix_spawn_file_actions_addchdir`` (POSIX.1-
  2024) when the preprocessed ``<spawn.h>`` declares it, else
  ``posix_spawn_file_actions_addchdir_np`` (glibc, musl, macOS), else none;
* ``c_layout``: ``struct stat``'s size and the offsets and sizes of
  ``st_mode``, ``st_size`` and ``st_mtim`` (macOS: ``st_mtimespec``), and
  the sizes of ``pthread_mutex_t`` / ``pthread_cond_t``: the probe
  ``LAYOUT_PROBE`` is compiled (``-S``, never linked or run, so a cross
  target works) and the array it defines is read back from the assembly.

The answer is cached per (kind, target, command) in ``<cache root>/cheaders/``
with the size and modification time of every header file the preprocessor
read (its line markers) and of the compiler executable; a changed file makes
it run again.  This module imports only the standard library, so
``tools/llvm_libc_probe.py`` (run with ``python -I``) uses it too.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile

MARKER = "charmi_errno_expansion"
PROBE = "#include <errno.h>\n" + MARKER + " errno\n"
SPAWN_PROBE = "#define _GNU_SOURCE 1\n#include <spawn.h>\n"
SPAWN_CHDIR = "posix_spawn_file_actions_addchdir"  # POSIX.1-2024
SPAWN_CHDIR_NP = "posix_spawn_file_actions_addchdir_np"  # glibc 2.29, musl 1.1.24, macOS 10.15
# The layout probe: compiled to assembly, its array read back.  Each value is
# a size or an offset, so none is 0 except an offset of 0 (the fields asked
# for are never first).
LAYOUT_NAME = "charmi_c_layout"
LAYOUT_FIELDS = ("stat_size", "mode_at", "mode_size", "size_at", "size_size", "mtime_at", "mtime_size",
                 "mtime_nsec_at", "mtime_nsec_size", "mutex_size", "cond_size")
LAYOUT_PROBE = """#define _GNU_SOURCE 1
#include <stddef.h>
#include <sys/stat.h>
#include <pthread.h>
#if defined(__APPLE__)
#define CHARMI_MTIM st_mtimespec
#else
#define CHARMI_MTIM st_mtim
#endif
#define CHARMI_SIZE(f) sizeof(((struct stat *)0)->f)
__attribute__((used)) const unsigned long long charmi_c_layout[] = {
    sizeof(struct stat),
    offsetof(struct stat, st_mode), CHARMI_SIZE(st_mode),
    offsetof(struct stat, st_size), CHARMI_SIZE(st_size),
    offsetof(struct stat, CHARMI_MTIM.tv_sec), CHARMI_SIZE(CHARMI_MTIM.tv_sec),
    offsetof(struct stat, CHARMI_MTIM.tv_nsec), CHARMI_SIZE(CHARMI_MTIM.tv_nsec),
    sizeof(pthread_mutex_t), sizeof(pthread_cond_t),
};
"""
# The malloc probe (phase 7h, decisions D-519): <stdlib.h>'s declarations
# (`free_sized`, C23) and `_Alignof(max_align_t)`, compiled like the layout
# probe.
MALLOC_NAME = "charmi_c_malloc"
MALLOC_PROBE = """#define _GNU_SOURCE 1
#include <stddef.h>
#include <stdlib.h>
#if defined(__GLIBC__) && (__GLIBC__ < 2 || (__GLIBC__ == 2 && __GLIBC_MINOR__ < 43))
#define CHARMI_FREE_SIZED_LIB 0
#else
#define CHARMI_FREE_SIZED_LIB 1
#endif
__attribute__((used)) const unsigned long long charmi_c_malloc[] = { _Alignof(max_align_t), CHARMI_FREE_SIZED_LIB };
"""
FREE_SIZED = "free_sized"  # C23; glibc 2.43
CACHE_VERSION = "5"  # 3: glibc targets take the _np name only (D-517); 4: the malloc fact (D-519);
# 5: free_sized only from glibc 2.43 (zig declares it for older glibc targets)
TIMEOUT = 60  # seconds for one preprocessor run

# zig's target names for the triples charmc builds (the fallback).
ZIG_TARGETS = {
    ("x86_64", "linux", "gnu"): "x86_64-linux-gnu",
    ("aarch64", "linux", "gnu"): "aarch64-linux-gnu",
    ("x86_64", "linux", ""): "x86_64-linux-gnu",
    ("aarch64", "linux", ""): "aarch64-linux-gnu",
    ("aarch64", "macos", ""): "aarch64-macos",
    ("x86_64", "macos", ""): "x86_64-macos",
}

_MEMO: dict[str, tuple[object, str]] = {}

_TOKEN = re.compile(r"\s*(?:([A-Za-z_][A-Za-z_0-9]*)|(\d[\w.]*)|(\"(?:[^\"\\]|\\.)*\")|(.))")


def tokens_of(text: str) -> list[str]:
    out: list[str] = []
    for m in _TOKEN.finditer(text):
        tok = m.group(1) or m.group(2) or m.group(3) or m.group(4)
        if tok is not None and tok.strip() != "":
            out.append(tok)
    return out


def matching(toks: list[str], i: int) -> int:
    """The index of the ``)`` closing the ``(`` at ``i`` (-1: none)."""
    depth = 0
    k = i
    while k < len(toks):
        if toks[k] == "(":
            depth += 1
        elif toks[k] == ")":
            depth -= 1
            if depth == 0:
                return k
        k += 1
    return -1


ATTRIBUTE_WORDS = ("__attribute__", "__attribute", "__declspec", "__extension__")
TYPE_WORDS = ("int", "signed", "unsigned", "const", "volatile", "__restrict", "restrict", "__restrict__")


def strip_parens(toks: list[str]) -> list[str]:
    while len(toks) >= 2 and toks[0] == "(" and matching(toks, 0) == len(toks) - 1:
        toks = toks[1:-1]
    return toks


def errno_function_of_tokens(toks: list[str]) -> tuple[str, str]:
    """(NAME, "") for ``(*NAME())`` (any enclosing parentheses, attributes,
    ``__extension__`` and pointer casts such as ``(int *)``), else ("", why)."""
    shown = " ".join(toks)
    toks = strip_parens(toks)
    if len(toks) == 0 or toks[0] != "*":
        return "", f"`errno` expands to `{shown}`, not to a dereferenced call"
    toks = strip_parens(toks[1:])
    progress = True
    while progress and len(toks) > 0:
        progress = False
        if toks[0] in ATTRIBUTE_WORDS:
            if toks[0] == "__extension__":
                toks = strip_parens(toks[1:])
            elif len(toks) > 1 and toks[1] == "(":
                end = matching(toks, 1)
                if end < 0:
                    break
                toks = strip_parens(toks[end + 1:])
            progress = True
        elif toks[0] == "(":
            # a cast: `( int * )` -- type words and `*` only, then more
            end = matching(toks, 0)
            inner = toks[1:end] if end > 0 else []
            if end > 0 and end + 1 < len(toks) and len(inner) > 0 and inner[-1] == "*" and all(
                    t == "*" or t in TYPE_WORDS for t in inner):
                toks = strip_parens(toks[end + 1:])
                progress = True
    ident = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*$")
    if len(toks) >= 5 and toks[0] == "(" and ident.match(toks[1]) and toks[2] == ")":
        toks = toks[1:2] + toks[3:]  # `(NAME)()`: a parenthesised function designator
    if len(toks) >= 3 and ident.match(toks[0]) and toks[1] == "(" and matching(toks, 1) == len(toks) - 1:
        args = toks[2:-1]
        if len(args) == 0 or args == ["void"]:
            return toks[0], ""
    return "", f"`errno` expands to `{shown}`, which is not a call of a function without arguments"


def errno_function_of_text(text: str) -> tuple[str, str]:
    """The function name from the preprocessed ``PROBE`` (the marker line;
    the line markers ``# N "file"`` are skipped), or ("", why)."""
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    joined = "\n".join(lines)
    at = joined.rfind(MARKER)
    if at < 0:
        return "", "the preprocessor's output has no `" + MARKER + "` line"
    rest = joined[at + len(MARKER):]
    toks = tokens_of(rest)
    if toks == ["errno"]:
        return "", "`errno` is not a macro in the target's <errno.h> (an object, not a function call)"
    return errno_function_of_tokens(toks)


def declared_functions(text: str) -> set[str]:
    """The identifiers followed by ``(`` in preprocessed text (line markers
    skipped): a superset of the functions it declares."""
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    toks = tokens_of("\n".join(lines))
    out: set[str] = set()
    for i in range(len(toks) - 1):
        if toks[i + 1] == "(" and re.match(r"^[A-Za-z_][A-Za-z_0-9]*$", toks[i]):
            out.add(toks[i])
    return out


def malloc_of(text: str, asm: str) -> tuple[dict[str, object], str]:
    """The malloc fact from the preprocessed and compiled ``MALLOC_PROBE``:
    {"free": "free_sized" when <stdlib.h> declares it, else "free";
    "max_align": `_Alignof(max_align_t)`}, or ({}, why)."""
    if "malloc" not in declared_functions(text):
        return {}, "the target's <stdlib.h> does not declare `malloc`"
    vals, why = layout_of_asm(asm, MALLOC_NAME, ("max_align", "lib_has_free_sized"))
    if why != "":
        return {}, why
    a = vals["max_align"]
    if a < 8 or a & (a - 1) != 0:
        return {}, f"`_Alignof(max_align_t)` is {a}, not a power of two of at least 8"
    sized = vals["lib_has_free_sized"] != 0 and FREE_SIZED in declared_functions(text)
    return {"free": FREE_SIZED if sized else "free", "max_align": a}, ""


def foreign_headers(text: str, triple: str) -> str:
    """Why the preprocessed ``text`` cannot be the headers of ``triple``'s C
    library ("" when it can): a Linux target whose headers come from a
    macOS SDK, or a macOS target whose headers are glibc's (decisions D-517)."""
    _, osname, _ = parse_target(triple)
    files = headers_read(text)
    if osname == "linux":
        for f in files:
            if ".sdk/" in f or f.startswith("/Library/Developer/") or "/Xcode" in f:
                return f"the preprocessor read the macOS header `{f}` for the Linux target `{triple}`"
    return ""


def spawn_chdir_of_text(text: str, triple: str = "") -> tuple[str, str]:
    """The ``addchdir`` file action the preprocessed ``SPAWN_PROBE`` declares:
    the standard name first, then the ``_np`` one; else ("", why).  For a
    glibc target the ``_np`` name only: glibc has never defined the
    POSIX.1-2024 one, so headers declaring only that are not glibc's
    (decisions D-517)."""
    names = declared_functions(text)
    if "posix_spawn" not in names:
        return "", "the target's <spawn.h> does not declare `posix_spawn`"
    _, osname, env = parse_target(triple) if triple != "" else ("", "", "")
    if osname == "linux" and env in ("gnu", ""):
        if SPAWN_CHDIR_NP in names:
            return SPAWN_CHDIR_NP, ""
        return "", (f"the <spawn.h> read for the glibc target `{triple}` does not declare `{SPAWN_CHDIR_NP}` "
                    "(glibc 2.29 or later has it, and never the standard name): not glibc's headers")
    for name in (SPAWN_CHDIR, SPAWN_CHDIR_NP):
        if name in names:
            return name, ""
    return "", f"the target's <spawn.h> declares neither `{SPAWN_CHDIR}` nor `{SPAWN_CHDIR_NP}`"


_DATA = re.compile(r"^\s*\.(?:quad|xword|8byte|dword)\s+(\d+)\s*(?:[#;@/].*)?$")


def layout_of_asm(text: str, name: str = LAYOUT_NAME,
                  fields: tuple[str, ...] = LAYOUT_FIELDS) -> tuple[dict[str, int], str]:
    """The values of ``LAYOUT_PROBE``'s array from the compiler's assembly
    (the label ``charmi_c_layout:`` or ``_charmi_c_layout:``, then one
    ``.quad`` / ``.xword`` / ``.8byte`` per value), or ({}, why).  ``name``
    and ``fields``: another probe's array (``MALLOC_PROBE``)."""
    lines = text.splitlines()
    at = -1
    for k, ln in enumerate(lines):
        if re.match(r"^_?" + name + r":", ln.strip()):
            at = k
            break
    if at < 0:
        return {}, "the compiler's assembly has no `" + name + "` array"
    vals: list[int] = []
    for ln in lines[at + 1:]:
        if len(vals) == len(fields):
            break
        st = ln.strip()
        if st == "" or st.startswith(("#", "//", ";", "@")) or (st.startswith(".") and _DATA.match(ln) is None
                                                                  and st.split()[0] in (".p2align", ".align")):
            continue
        m = _DATA.match(ln)
        if m is None:
            break
        vals.append(int(m.group(1)))
    if len(vals) != len(fields):
        return {}, f"read {len(vals)} of the {len(fields)} values of `{name}` from the assembly"
    return dict(zip(fields, vals)), ""


# What std assumes of the layout (std/sys.charmi's `stat_raw` buffer, its
# parking lot's bucket halves; decisions D-458).
STAT_BUF_SIZE = 256
PARK_HALF = 64


def layout_problem(d: dict[str, int]) -> str:
    """Why std cannot use the layout ``d`` ("" when it can)."""
    if any(k not in d for k in LAYOUT_FIELDS):
        return "the layout is incomplete"
    if d["stat_size"] > STAT_BUF_SIZE:
        return f"`struct stat` is {d['stat_size']} bytes, more than std's {STAT_BUF_SIZE}-byte buffer"
    for at, size, ok in (("mode_at", "mode_size", (2, 4)), ("size_at", "size_size", (8,)),
                         ("mtime_at", "mtime_size", (8,)), ("mtime_nsec_at", "mtime_nsec_size", (4, 8))):
        if d[size] not in ok:
            return f"`struct stat`'s {at[:-3]} field is {d[size]} bytes (std reads {' or '.join(map(str, ok))})"
        if d[at] + d[size] > d["stat_size"]:
            return f"`struct stat`'s {at[:-3]} field is outside the structure"
    for k in ("mutex_size", "cond_size"):
        if d[k] > PARK_HALF:
            return f"`pthread_{k[:-5]}_t` is {d[k]} bytes, more than std's {PARK_HALF}"
    return ""


def headers_read(text: str) -> list[str]:
    """The files the preprocessor's line markers name (no `<stdin>`, no
    built-ins)."""
    seen: list[str] = []
    for ln in text.splitlines():
        m = re.match(r'^#\s*(?:line\s+)?\d+\s+"((?:[^"\\]|\\.)*)"', ln)
        if m is None:
            continue
        f = m.group(1).replace("\\\\", "\\")
        if f.startswith("<") or f in seen or not os.path.isabs(f):
            continue
        seen.append(f)
    return seen


def file_stamp(path: str) -> list[object]:
    try:
        st = os.stat(path)
    except OSError:
        return [path, -1, -1]
    return [path, st.st_size, st.st_mtime_ns]


def is_clang_like(cc: list[str]) -> bool:
    if len(cc) == 0:
        return False
    base = os.path.basename(cc[0])
    return "clang" in base or (base == "zig" and len(cc) > 1 and cc[1] == "cc")


def is_zig_cc(cc: list[str]) -> bool:
    return len(cc) > 1 and os.path.basename(cc[0]) == "zig" and cc[1] == "cc"


def resource_dir(cc: list[str]) -> str:
    """clang's resource directory (`-print-resource-dir`; "" when unknown)."""
    try:
        r = subprocess.run(cc + ["-print-resource-dir"], capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return ""
    d = r.stdout.strip()
    return d if r.returncode == 0 and os.path.isdir(d) else ""


def parse_target(triple: str) -> tuple[str, str, str]:
    """(arch, os, env) of a triple, without importing tools.targets."""
    parts = triple.split("-")
    arch = parts[0] if parts else ""
    if arch == "arm64":
        arch = "aarch64"
    low = triple.lower()
    osname = "macos" if ("apple" in low or "darwin" in low or "macos" in low) else (
        "linux" if "linux" in low else "")
    env = ""
    if osname == "linux" and len(parts) >= 4:
        env = parts[3]
    elif osname == "linux" and len(parts) == 3 and parts[1] == "linux":
        env = parts[2]
    return arch, osname, env


def preprocessor_commands(triple: str, cc: list[str], libc_dir: str = "") -> list[list[str]]:
    """The commands to try in order (each reads the probe on standard input)."""
    arch, osname, env = parse_target(triple)
    cmds: list[list[str]] = []
    if libc_dir != "":
        # LLVM-libc's own headers only: `-nostdinc` keeps the host's out;
        # clang's resource directory has the compiler's <stddef.h> and kin.
        base = list(cc) if is_clang_like(cc) else ["clang"]
        cmd = list(base)
        if not is_zig_cc(base):  # `zig cc -target ...` names its target itself
            cmd.append("--target=" + arch + "-unknown-linux-gnu")
        cmd.append("-nostdinc")
        rd = resource_dir(base)
        if rd != "":
            cmd += ["-isystem", os.path.join(rd, "include")]
        cmd += ["-isystem", os.path.join(libc_dir, "include"), "-E", "-x", "c", "-"]
        return [cmd]
    if len(cc) > 0:
        target_flag = ["--target=" + triple]
        if is_zig_cc(cc):
            target_flag = []  # `$CC` names zig's target itself
        cmds.append(list(cc) + target_flag + ["-E", "-x", "c", "-"])
    zig = shutil.which("zig")
    zt = ZIG_TARGETS.get((arch, osname, env))
    if zig is not None and zt is not None:
        cmds.append([zig, "cc", "-target", zt, "-E", "-x", "c", "-"])
    return cmds


def run_probe(cmd: list[str], probe: str = PROBE) -> tuple[str, str]:
    """(the compiler's output for ``probe`` on standard input, "") or ("", why)."""
    try:
        r = subprocess.run(cmd, input=probe, capture_output=True, text=True, timeout=TIMEOUT)
    except FileNotFoundError:
        return "", f"`{cmd[0]}` was not found"
    except (OSError, subprocess.SubprocessError) as exc:
        return "", f"`{shlex.join(cmd)}` failed: {exc}"
    if r.returncode != 0:
        err = r.stderr.strip().splitlines()
        first = err[0] if err else f"exit status {r.returncode}"
        return "", f"`{shlex.join(cmd)}`: {first}"
    return r.stdout, ""


def cache_path(cache_dir: str, triple: str, cmd: list[str], kind: str = "errno") -> str:
    h = hashlib.sha256((CACHE_VERSION + "\n" + kind + "\n" + triple + "\n" + "\0".join(cmd)).encode("utf-8")
                       ).hexdigest()
    return os.path.join(cache_dir, "cheaders", h[:32] + ".json")


def exe_stamp(cmd: list[str]) -> list[object]:
    exe = shutil.which(cmd[0]) or cmd[0]
    return file_stamp(os.path.realpath(exe))


def load_cached(path: str, cmd: list[str]) -> object:
    """The cached answer for ``cmd`` (None: no valid entry)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("cmd") != cmd or data.get("exe") != exe_stamp(cmd):
        return None
    files = data.get("files")
    if not isinstance(files, list) or len(files) == 0:
        return None
    for entry in files:
        if not isinstance(entry, list) or len(entry) != 3 or file_stamp(str(entry[0])) != entry:
            return None
    value = data.get("value")
    return value if isinstance(value, (str, dict)) and value != "" else None


def store_cached(path: str, cmd: list[str], value: object, files: list[str]) -> None:
    data = {"cmd": cmd, "exe": exe_stamp(cmd), "value": value, "files": [file_stamp(f) for f in files]}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + "." + str(os.getpid()) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError:
        pass


def compile_command(cmd: list[str], out: str) -> list[str]:
    """A preprocessor command (``... -E -x c -``) made to compile to the
    assembly file ``out`` instead (``-S -o OUT -w``; zig cc cannot write
    assembly to standard output)."""
    k = len(cmd) - 4
    assert cmd[k:] == ["-E", "-x", "c", "-"], cmd
    return cmd[:k] + ["-S", "-o", out, "-w", "-x", "c", "-"]


def compiled_asm(cmd: list[str], probe: str) -> tuple[str, str]:
    """The assembly ``cmd`` (a preprocessor command) makes of ``probe``, or
    ("", why)."""
    fd, out = tempfile.mkstemp(prefix="charmi-cheaders-", suffix=".s")
    os.close(fd)
    try:
        _, why = run_probe(compile_command(cmd, out), probe)
        if why != "":
            return "", why
        with open(out, encoding="utf-8", errors="replace") as f:
            return f.read(), ""
    except OSError as exc:
        return "", f"cannot read the assembly of `{shlex.join(cmd)}`: {exc}"
    finally:
        try:
            os.unlink(out)
        except OSError:
            pass


def answer(kind: str, triple: str, cc: list[str], libc_dir: str, cache_dir: str) -> tuple[object, str]:
    """The fact ``kind`` ("errno", "spawn_chdir", "layout") for ``triple``:
    (value, "") or (None, why).  Each command of ``preprocessor_commands`` is
    tried in order until one runs; its answer is final."""
    memo_key = "\0".join([kind, triple, libc_dir, cache_dir] + cc)
    if memo_key in _MEMO:
        return _MEMO[memo_key]
    whys: list[str] = []
    result: tuple[object, str] = (None, "")
    cmds = preprocessor_commands(triple, cc, libc_dir)
    probe = {"errno": PROBE, "spawn_chdir": SPAWN_PROBE, "layout": LAYOUT_PROBE, "malloc": MALLOC_PROBE}[kind]
    for cmd in cmds:
        path = cache_path(cache_dir, triple, cmd, kind) if cache_dir != "" else ""
        if path != "":
            hit = load_cached(path, cmd)
            if hit is not None:
                result = (hit, "")
                break
        text, why = run_probe(cmd, probe)
        if why == "" and libc_dir == "":
            why = foreign_headers(text, triple)  # another target's headers: try the next command
        if why != "":
            whys.append(why)
            continue
        value: object = None
        if kind == "errno":
            value, why = errno_function_of_text(text)
        elif kind == "spawn_chdir":
            value, why = spawn_chdir_of_text(text, triple if libc_dir == "" else "")
        elif kind == "malloc":
            asm, why = compiled_asm(cmd, probe)
            if why == "":
                value, why = malloc_of(text, asm)
        else:
            asm, why = compiled_asm(cmd, probe)
            if why == "":
                value, why = layout_of_asm(asm)
        if not value:
            whys.append(why)
            break  # the headers were found and say something else: final
        if path != "":
            store_cached(path, cmd, value, headers_read(text))
        result = (value, "")
        break
    if not result[0]:
        if len(cmds) == 0:
            whys.append("no C preprocessor is available (no `$CC`, clang, cc or zig)")
        result = (None, "; ".join(whys))
    _MEMO[memo_key] = result
    return result


def errno_function(triple: str, cc: list[str], libc_dir: str = "", cache_dir: str = "") -> tuple[str, str]:
    """The name of the function ``errno`` calls for ``triple`` and "", or ""
    and why it cannot be determined.  ``libc_dir``: the LLVM-libc entry of a
    static build; ``cache_dir``: where the answer is cached ("" = this
    process only)."""
    value, why = answer("errno", triple, cc, libc_dir, cache_dir)
    return (value, "") if isinstance(value, str) else ("", why)


def spawn_chdir_function(triple: str, cc: list[str], libc_dir: str = "", cache_dir: str = "") -> tuple[str, str]:
    """The ``posix_spawn_file_actions_addchdir`` the target's <spawn.h>
    declares (the POSIX.1-2024 name, else the ``_np`` one) and "", or "" and
    why."""
    value, why = answer("spawn_chdir", triple, cc, libc_dir, cache_dir)
    return (value, "") if isinstance(value, str) else ("", why)


def c_layout(triple: str, cc: list[str], libc_dir: str = "", cache_dir: str = "") -> tuple[dict[str, int], str]:
    """``LAYOUT_FIELDS`` of the target's ``struct stat`` and pthread types
    and "", or {} and why."""
    value, why = answer("layout", triple, cc, libc_dir, cache_dir)
    if isinstance(value, dict):
        d = {k: int(v) for k, v in value.items()}
        problem = layout_problem(d)
        return (d, "") if problem == "" else ({}, problem)
    return {}, why


def malloc_facts(triple: str, cc: list[str], libc_dir: str = "", cache_dir: str = "") -> tuple[dict[str, object], str]:
    """The target's C allocator facts (``malloc_of``) and "", or {} and why
    (phase 7h, decisions D-519)."""
    value, why = answer("malloc", triple, cc, libc_dir, cache_dir)
    if isinstance(value, dict) and value.get("free") in ("free", FREE_SIZED) and isinstance(
            value.get("max_align"), int):
        return value, ""
    return {}, why or "the malloc fact is malformed"


def clear_memo() -> None:
    _MEMO.clear()
