#!/usr/bin/env python3
"""Builds a vendored C library of third_party/deps.toml (``build = "c-sources"``) into a static archive, for every
target, with no per-library script (docs/internals/14-standard-library.md "Adding a static library: 3 steps").

    uv run python tools/cdep_build.py NAME [--arch x86_64|aarch64|wasm32|all | --host] [--libc DIR] [--cache DIR]
    uv run python tools/cdep_build.py bind NAME [OUT.charmi]
    uv run python tools/cdep_build.py list

An entry with ``build = "cmake-runtimes"`` (LLVM-libc, libc++, the static LLVM: ``source = "llvm"``) is built by
its ``hook`` script, which ``NAME [ARGS...]`` runs with ARGS (``--arch``, ``--jobs``, ...).

The compiler never runs this.  The entry's table says what to compile (paths relative to the fetched tree):

    lib       the archive, `lib<lib>.a` (default: NAME); a std module links it with `@link("<lib>")`
    sources   C files (globs); `local_sources`: files of this repository (a shim), compiled after them
    include   -I directories (default: the tree's root); `headers`: copied to the entry, and bindgen's input
    defines   -D words; `cflags`: other compile flags (`-O2 -fPIC` always come first)
    prelude   a file of this repository included before every source (`-include`; part of the recipe hash)
    targets   which of `linux`, `macos`, `wasm32` it builds for (default: all three)
    std       the raw bindings module `std.<std>` (`bind`); `confine`: the only paths that may import it
    patches   patch directories applied to the fetched tree first (tools/dep_patches.py; part of the recipe hash)
    stack_hint  `"FUNCTION BYTES"` entries (FUNCTION may use `*`; the first match wins): `@stack_hint(BYTES)` on the
              externs whose stack use is small and known (the default is 64 KiB, too much for a callback, P0202)
    noescape  `"FUNCTION PARAM..."` lines (FUNCTION may use `*`): pointer parameters the C never keeps past the
              call, marked `@noescape` in the bindings so a borrowed slice's `.ptr` may be passed (reviewed)

One entry per target and recipe where the LLVM-libc entries are (``staticlink.cache_root()``)::

    <NAME>-<version>-<target>-<recipe hash>/
        lib/lib<lib>.a  include/<headers>  VERSION  COMPLETE

* ``--arch A`` (x86_64, aarch64) builds against the LLVM-libc of A (``--libc DIR`` names another), for static
  links; ``--arch wasm32`` against LLVM-libc for wasm32; ``all`` is every target of ``targets`` this host builds.
* ``--host`` (the default) builds with the system compiler and C library, for dynamic links on the host.

``bind`` writes the raw bindings ``std/<std>.charmi`` with ``charmi bindgen`` over ``headers`` (the module doc
``tools/<std>_doc.txt`` first).  charmc finds an entry by its prefix ``<NAME>-`` (``VENDORED`` in
charmc/src/backend/staticlink.charmi) and adds its ``lib`` directory to a link of ``@link("<lib>")``.
"""

from __future__ import annotations

import copy
import glob
import functools
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import deps  # noqa: E402  (the pins live in third_party/deps.toml)
import _common  # noqa: E402
import cache_entry  # noqa: E402  (atomic entries: stage, lock, rename)
import cbuild as ob  # noqa: E402  (the shared helpers: clang, ar, libc recipe)
import llvm_libc_wasm_build  # noqa: E402
import staticlink  # noqa: E402
import awslc_noescape  # noqa: E402  (marks the `noescape` parameters)
import awslc_stack_hints  # noqa: E402  (adds the `stack_hint` entries)
import dep_patches  # noqa: E402  (`patches`)

BUILD_KIND = "c-sources"
HOOK_KIND = "cmake-runtimes"   # a derived entry's `hook` script builds it
HOST = "host"
WASM32 = "wasm32"
WASM32_TRIPLE = "wasm32-unknown-wasip1"
OS_TARGETS = ("linux", "macos", WASM32)
BASE_FLAGS = ("-O2", "-fPIC")


die = functools.partial(_common.die, "cdep_build")


def cache_root(override: str = "") -> str:
    """Where entries are built: ``override``, else ``staticlink.cache_root()``."""
    return override or staticlink.cache_root()


class Lib:
    """The `c-sources` entry ``name`` of third_party/deps.toml."""

    def __init__(self, name: str, pin: dict, arch: str = "") -> None:
        if pin.get("build") != BUILD_KIND:
            die(f"[{name}] is not `build = \"{BUILD_KIND}\"`")
        self.name = name
        self.pin = pin
        self.version: str = pin["version"]
        self.lib: str = pin.get("lib", name)
        self.arch = arch
        self.sources: list[str] = list(pin.get("sources", [])) + list(pin.get(arch + "_sources", []))
        self.local_sources: list[str] = list(pin.get("local_sources", []))
        self.include: list[str] = list(pin.get("include", ["."]))
        self.headers: list[str] = list(pin.get("headers", []))
        self.defines: list[str] = list(pin.get("defines", [])) + list(pin.get(arch + "_defines", []))
        self.cflags: list[str] = list(pin.get("cflags", []))
        self.prelude: str = pin.get("prelude", "")
        self.targets: list[str] = list(pin.get("targets", OS_TARGETS))
        self.std: str = pin.get("std", "")
        self.confine: list[str] = list(pin.get("confine", []))
        self.noescape: list[str] = list(pin.get("noescape", []))
        self.stack_hint: list[str] = list(pin.get("stack_hint", []))
        if not self.sources and not self.local_sources:
            die(f"[{name}] has no `sources`")
        for t in self.targets:
            if t not in OS_TARGETS:
                die(f"[{name}] unknown target `{t}` (one of {', '.join(OS_TARGETS)})")

    def at(self, target: str) -> "Lib":
        """This entry for ``target``: the `<arch>_sources` and `<arch>_defines` of its architecture added."""
        arch = target if target in ob.TRIPLE else ""
        if not arch or arch == self.arch:
            return self
        # a copy, not a fresh Lib from the pin: edits to this entry's lists stay in the recipe
        lib = copy.copy(self)
        lib.arch = arch
        lib.sources = self.sources + list(self.pin.get(arch + "_sources", []))
        lib.defines = self.defines + list(self.pin.get(arch + "_defines", []))
        return lib

    def flags(self, relative: bool = False) -> list[str]:
        """The compile options, in order (a recipe input); ``relative`` keeps the prelude's repo-relative path, so
        the text does not depend on where the checkout is."""
        prelude = ["-include", self.prelude if relative else os.path.join(ROOT, self.prelude)] if self.prelude else []
        return list(BASE_FLAGS) + ["-D" + d for d in self.defines] + prelude + self.cflags

    def builds_for(self, target: str) -> bool:
        """Whether ``target`` (an architecture, ``host`` or ``wasm32``) is one of the entry's ``targets``."""
        if target == WASM32:
            return WASM32 in self.targets
        if target == HOST:
            return True
        return "linux" in self.targets


def lib_of(name: str) -> Lib:
    pins = deps.manifest()
    if name not in pins:
        die(f"no dependency `{name}` in {deps.MANIFEST}")
    return Lib(name, pins[name])


def c_libs() -> list[Lib]:
    """Every `c-sources` entry of third_party/deps.toml, in manifest order."""
    return [Lib(n, p) for n, p in deps.manifest().items() if p.get("build") == BUILD_KIND]


def file_hash(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def size_words(target: str) -> tuple[str, ...]:
    """The size flags (tools/cbuild.py) of ``target``'s archive: fat LTO only for ELF objects."""
    return ob.size_flags(ob.host_is_elf() if target == HOST else target != WASM32)


def sources_text(lib: Lib) -> str:
    """The recipe inputs that name the sources: the lists and the local files' contents."""
    text = "\n".join(lib.sources + lib.include + lib.headers) + "\n"
    return text + "".join(p + " " + file_hash(os.path.join(ROOT, p)) + "\n" for p in lib.local_sources + ([lib.prelude] if lib.prelude else []))


def patches_text(lib: Lib) -> str:
    patches = dep_patches.files(lib.pin)
    # only with patches, so an entry without them keeps its key
    return "patches: " + dep_patches.digest(patches) + "\n" if patches else ""


def recipe_hash(lib: Lib, target: str, libc_recipe: str, clang_version: str) -> str:
    lib = lib.at(target)
    text = lib.version + "\n" + lib.pin["sha256"] + "\n" + target + "\n" + "\n".join(lib.flags()) + "\n"
    text += " ".join(size_words(target)) + "\n" + sources_text(lib)
    text += clang_version + "\nlibc " + libc_recipe + "\n" + patches_text(lib) + ob.PATH_MAP_RECIPE + "\n"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def source_name(lib: Lib) -> str:
    """The name the archive gives ``lib``'s source tree (``cbuild.path_map_flags``)."""
    return lib.name + "-" + lib.version


def inputs_digest(lib: Lib, target: str) -> str:
    """What deps.toml (and the files it names) decides of ``target``'s entry, without the compiler and the libc:
    the part charmc can check (``recipes.charmi``).  A host entry's size flags follow the builder's OS, so they
    are left out.  Nothing in it depends on the checkout's path."""
    lib = lib.at(target)
    text = lib.version + "\n" + lib.pin["sha256"] + "\n" + target + "\n" + "\n".join(lib.flags(relative=True)) + "\n"
    text += ("" if target == HOST else " ".join(size_words(target)) + "\n") + sources_text(lib) + patches_text(lib)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


INPUTS_FILE = "INPUTS"  # an entry's inputs_digest, beside its VERSION


def read_inputs(entry: str) -> str:
    try:
        with open(os.path.join(entry, INPUTS_FILE), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def recipe_targets(lib: Lib) -> list[str]:
    """The targets whose entries charmc checks: each architecture, wasm32 and host that ``lib`` builds for."""
    return [t for t in list(ob.TRIPLE) + [WASM32, HOST] if lib.builds_for(t)]


RECIPES_PATH = os.path.join(ROOT, "charmc", "src", "backend", "staticlink", "recipes.charmi")
RECIPES_HEAD = """// Generated by `uv run python tools/cdep_build.py recipes`: do not edit.
// The inputs digest (tools/cdep_build.py `inputs_digest`) of every `c-sources` entry of third_party/deps.toml,
// which an entry's `INPUTS` file must equal for charmc to link it (tests/unit/test_vendored_recipes.py).

pub const Recipe = struct {
    pub prefix: []u8,
    pub target: []u8,
    pub inputs: []u8,
}

pub const RECIPES: [_]Recipe = [
"""


RECIPES_TAIL = """
/// The inputs digest of the entries of `prefix` for `target`; None for a dependency this table does not cover.
pub fn inputs_for(prefix: []u8, target: []u8) ?[]u8 {
    for r in &RECIPES {
        if r.prefix == prefix and r.target == target { return Some(r.inputs) }
    }
    None
}
"""


def recipes_charmi() -> str:
    rows = "".join(
        f'    Recipe {{ prefix: "{lib.name}-", target: "{t}", inputs: "{inputs_digest(lib, t)}" }},\n'
        for lib in c_libs() for t in recipe_targets(lib))
    return RECIPES_HEAD + rows + "]\n" + RECIPES_TAIL


def entry_name(lib: Lib, target: str, rhash: str) -> str:
    return lib.name + "-" + lib.version + "-" + target + "-" + rhash


def wasm32_libc(explicit: str = "") -> str:
    """The installed LLVM-libc for wasm32 (tools/llvm_libc_wasm_build.py), or a stop naming the build command."""
    d = explicit or llvm_libc_wasm_build.find_wasm_libc()
    why = llvm_libc_wasm_build.check_entry(d) if d else "not built"
    if why != "":
        die("no LLVM-libc for wasm32 (" + why + "); build it with `uv run --group libcbuild python tools/deps.py build llvm-libc-wasm`")
    return d


def recipe_of(lib: Lib, target: str, libc_dir: str) -> tuple[str, str, str]:
    """(the clang, the libc recipe, the recipe hash) of ``target``'s entry."""
    clang = ob.find_clang()
    lrecipe = "system" if target == HOST else ob.libc_recipe(libc_dir)
    return clang, lrecipe, recipe_hash(lib, target, lrecipe, ob.clang_version_line(clang))


def entry_path(name: str, target: str, cache: str, libc_dir: str) -> str:
    """The entry ``build`` makes or reuses for ``target`` (tools/vendored.py checks it without building)."""
    lib = lib_of(name)
    return os.path.join(cache, entry_name(lib, target, recipe_of(lib, target, libc_dir)[2]))


def target_flags(target: str, clang: str, libc_dir: str) -> list[str]:
    if target == HOST:
        return []
    triple = WASM32_TRIPLE if target == WASM32 else ob.TRIPLE[target]
    extra = ["-mbulk-memory"] if target == WASM32 else []
    return ["--target=" + triple, "-nostdinc", "-isystem" + os.path.join(ob.clang_resource_dir(clang), "include"),
            "-isystem" + os.path.join(libc_dir, "include")] + extra


def source_files(lib: Lib, src: str) -> list[str]:
    """The C files: each ``sources`` glob (sorted, in order), then ``local_sources``."""
    out: list[str] = []
    for pattern in lib.sources:
        found = sorted(glob.glob(os.path.join(src, pattern)))
        if not found:
            die(f"[{lib.name}] source `{pattern}` matches nothing in {src}")
        out += [f for f in found if f not in out]
    return out + [os.path.join(ROOT, p) for p in lib.local_sources]


def archiver(target: str) -> str:
    return llvm_libc_wasm_build.find_archiver("llvm-ar") if target == WASM32 else ob.find_tools().ar


def build(name: str, target: str, cache: str, libc_dir: str) -> str:
    lib = lib_of(name)
    clang, lrecipe, rhash = recipe_of(lib, target, libc_dir)
    final = os.path.join(cache, entry_name(lib, target, rhash))
    os.makedirs(cache, exist_ok=True)
    if cache_entry.is_complete(final):
        return stamp_inputs(final, lib, target)
    with cache_entry.exclusive(final):
        if cache_entry.is_complete(final):
            return stamp_inputs(final, lib, target)
        return build_locked(lib, target, libc_dir, clang, lrecipe, rhash, final)


def build_locked(lib: Lib, target: str, libc_dir: str, clang: str, lrecipe: str, rhash: str, final: str) -> str:
    lib = lib.at(target)
    src = deps.patched(lib.name, deps.manifest())
    build_dir = final + ".build"
    shutil.rmtree(build_dir, ignore_errors=True)
    os.makedirs(build_dir)
    entry = cache_entry.stage_dir(final)
    env = dict(os.environ, SOURCE_DATE_EPOCH=ob.SOURCE_DATE_EPOCH, LC_ALL="C")
    flags = target_flags(target, clang, libc_dir) + ["-I" + os.path.join(src, d) for d in lib.include] + lib.flags() + list(size_words(target))
    flags += ob.path_map_flags(src, source_name(lib))
    objs = []
    for c in source_files(lib, src):
        obj = os.path.join(build_dir, str(len(objs)) + "-" + os.path.basename(c) + ".o")
        ob.run([clang, "-c", "-o", obj] + flags + [c], build_dir, env)
        objs.append(obj)
    libdir = os.path.join(entry, "lib")
    os.makedirs(libdir)
    archive = os.path.join(libdir, "lib" + lib.lib + ".a")
    ar_cmd, ar_env = ob.deterministic_ar(archiver(target), archive, objs)
    subprocess.run(ar_cmd, env=dict(env, **ar_env), check=True)
    if target not in (HOST, WASM32):
        _, missing = ob.archive_audit(archive, libc_dir, target)
        if missing:
            die(f"lib{lib.lib}.a for {target} needs what this LLVM-libc lacks: {', '.join(missing)}")
    include = os.path.join(entry, "include")
    os.makedirs(include)
    for h in lib.headers:
        shutil.copy2(os.path.join(src, h), os.path.join(include, os.path.basename(h)))
    with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
        f.write(f"{lib.name} {lib.version} ({target}, libc {lrecipe}, recipe {rhash})\n")
    with open(os.path.join(entry, INPUTS_FILE), "w", encoding="utf-8") as f:
        f.write(inputs_digest(lib, target) + "\n")
    with open(os.path.join(entry, cache_entry.COMPLETE), "w", encoding="utf-8") as f:
        f.write("ok\n")
    cache_entry.publish(entry, final)
    shutil.rmtree(build_dir, ignore_errors=True)
    return final


def host_lib_dir(name: str) -> str:
    """The `lib` directory of ``name``'s host entry, built first when it is missing (tests and tools that link
    dynamically against the host's libc call this)."""
    return os.path.join(build(name, HOST, cache_root(), ""), "lib")


def libc_of(arch: str, libc: str) -> str:
    """``libc`` or the newest LLVM-libc entry of ``arch``; stops with the command that builds a missing one."""
    libc_dir, why = (libc, "") if libc else staticlink.find_libc(arch, None)
    if libc_dir == "":
        die("no LLVM-libc for " + arch + " (" + why + "); build it with "
            "`uv run python tools/llvm_libc_build.py --arch " + arch + "`")
    bad = staticlink.check_dir(libc_dir, arch)
    if bad != "":
        die("no usable LLVM-libc for " + arch + ": " + bad)
    return libc_dir


def bindgen_command(lib: Lib, header: str, out: str) -> list[str]:
    charmc = os.environ.get("CHARMC") or subprocess.run(
        [sys.executable, os.path.join(ROOT, "tests", "compiler.py")], capture_output=True, text=True, check=True,
        cwd=ROOT).stdout.strip()
    allow = ".*/(" + "|".join(os.path.basename(h).replace(".", r"\.") for h in lib.headers) + ")"
    return [charmc, "bindgen", header, "-o", out, "--target", "x86_64-unknown-linux-gnu", "--allow", allow,
            "--link", lib.lib, "--pub"]


def bind(name: str, out: str = "") -> str:
    """Writes ``std/<std>.charmi``, the raw bindings of ``name``'s ``headers`` (the first one is bindgen's input;
    it includes the others), after the module doc ``tools/<std>_doc.txt``."""
    lib = lib_of(name)
    if not lib.std or not lib.headers:
        die(f"[{name}] needs `std` and `headers` to bind")
    out = out or os.path.join(ROOT, "std", lib.std.replace(".", "/") + ".charmi")
    src = deps.patched(name, deps.manifest())
    doc = os.path.join(HERE, lib.std.replace(".", "_") + "_doc.txt")
    with tempfile.TemporaryDirectory(prefix="charmi-bind-") as tmp:
        raw = os.path.join(tmp, "raw.charmi")
        subprocess.run(bindgen_command(lib, os.path.join(src, lib.headers[0]), raw), check=True, cwd=ROOT)
        if lib.noescape:
            allow = os.path.join(tmp, "noescape.txt")
            with open(allow, "w", encoding="utf-8") as f:
                f.write("".join(line + "\n" for line in lib.noescape))
            awslc_noescape.main(allow, raw)
        if lib.stack_hint:
            awslc_stack_hints.apply(awslc_stack_hints.parse(lib.stack_hint), raw)
        with open(doc, encoding="utf-8") as f:
            text = f.read()
        with open(raw, encoding="utf-8") as f:
            text += f.read()
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    return out


def run_hook(name: str, args: list[str]) -> int:
    """Builds a `cmake-runtimes` entry: its hook script with ``args``."""
    pin = deps.manifest()[name]
    return subprocess.run([sys.executable, os.path.join(ROOT, pin["hook"]), *args]).returncode


def targets_of(lib: Lib, spec: str) -> list[str]:
    if spec == "all":
        return [t for t in list(ob.TRIPLE) + [WASM32] if lib.builds_for(t)]
    if spec != HOST and spec != WASM32 and spec not in ob.TRIPLE:
        die("unknown architecture " + spec)
    return [spec]


def stamp_inputs(entry: str, lib: Lib, target: str) -> str:
    """``entry``, a complete entry of this recipe's name made before entries recorded ``INPUTS``, now records it."""
    if read_inputs(entry) == "":
        with open(os.path.join(entry, INPUTS_FILE), "w", encoding="utf-8") as f:
            f.write(inputs_digest(lib, target) + "\n")
    return entry


def stamp(cache: str) -> int:
    """Writes ``INPUTS`` into each complete entry of ``cache`` that lacks it and whose name is this tree's recipe
    (its hash recomputed from the recorded libc and the current compiler): no rebuild.  Prints each stamped entry."""
    versions: dict[str, str] = {}
    for name in sorted(os.listdir(cache)):
        path = os.path.join(cache, name)
        lib = next((l for l in sorted(c_libs(), key=lambda l: -len(l.name)) if name.startswith(l.name + "-" + l.version + "-")), None)
        if lib is None or not cache_entry.is_complete(path) or read_inputs(path) != "":
            continue
        target, rhash = name[len(lib.name) + len(lib.version) + 2:].rsplit("-", 1)
        if not lib.builds_for(target):
            continue
        try:
            if target not in versions:
                clang = ob.find_clang()
                versions[target] = ob.clang_version_line(clang)
            want = recipe_hash(lib, target, recorded_libc(path), versions[target])
        except (SystemExit, OSError):
            continue
        if want == rhash:
            stamp_inputs(path, lib, target)
            sys.stdout.write(name + "\n")
    return 0


def recorded_libc(entry: str) -> str:
    """The libc recipe word an entry's VERSION records (``... (TARGET, libc WORD, recipe HASH)``); "" if none."""
    try:
        with open(os.path.join(entry, "VERSION"), encoding="utf-8") as f:
            _, sep, rest = f.read().partition(", libc ")
    except OSError:
        return ""
    return rest.split(",", 1)[0].strip() if sep else ""


def main(argv: list[str]) -> int:
    if argv[:1] == ["list"]:
        for lib in c_libs():
            sys.stdout.write(f"{lib.name} {lib.version} lib{lib.lib}.a std.{lib.std or '-'} {' '.join(lib.targets)}\n")
        return 0
    if argv[:1] == ["recipes"]:
        with open(RECIPES_PATH, "w", encoding="utf-8") as f:
            f.write(recipes_charmi())
        return 0
    if argv[:1] == ["stamp"]:
        return stamp(argv[1] if len(argv) > 1 else cache_root(""))
    if argv[:1] == ["bind"] and len(argv) in (2, 3):
        sys.stdout.write(bind(argv[1], argv[2] if len(argv) == 3 else "") + "\n")
        return 0
    if not argv or argv[0].startswith("-"):
        sys.stderr.write(__doc__ or "")
        return 2
    pins = deps.manifest()
    if pins.get(argv[0], {}).get("build") == HOOK_KIND:
        return run_hook(argv[0], argv[1:])
    lib = lib_of(argv[0])
    opts = {"--arch": HOST, "--cache": "", "--libc": ""}
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in opts and i + 1 < len(argv):
            opts[a] = argv[i + 1]
            i += 2
        elif a == "--host":
            opts["--arch"] = HOST
            i += 1
        else:
            sys.stderr.write(__doc__ or "")
            return 2
    cache, libc = opts["--cache"], opts["--libc"]
    chosen = targets_of(lib, opts["--arch"])
    if libc != "" and len(chosen) != 1:
        die("--libc names one architecture's entry; add --arch")
    for t in chosen:
        if not lib.builds_for(t):
            die(f"[{lib.name}] does not build for {t} (its targets: {', '.join(lib.targets)})")
        if t == HOST:
            libc_dir = ""
        elif t == WASM32:
            libc_dir = wasm32_libc(libc)
        else:
            libc_dir = libc_of(t, libc)
        sys.stdout.write(build(lib.name, t, cache_root(cache), libc_dir) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
