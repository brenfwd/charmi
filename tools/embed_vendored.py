#!/usr/bin/env python3
"""Packs the vendored cache entries a release charmc carries (docs/internals/14-standard-library.md "Embedded vendored
libraries"), and stages them where charmc's `@embed_dir` reads them.

    uv run --group libcbuild python tools/embed_vendored.py pack OUT [--targets all|host|T,T...]
    uv run python tools/embed_vendored.py stage PACK [PACK...]     # into charmc/embedded-vendored/ (release builds)
    uv run python tools/embed_vendored.py clear                    # back to the empty directories of a dev build
    uv run python tools/embed_vendored.py unpack PACK CACHE        # what charmc does, for tests and inspection

A pack is a directory `<target>/` per target (``x86_64-linux``, ``aarch64-linux``, ``aarch64-macos``,
``wasm32-wasi``), holding each cache entry (``make vendored-all``: LLVM-libc with compiler-rt's builtins, aws-lc,
SQLite, libc++/libc++abi/libunwind, zlib/zstd) as ``<entry>.cvp.<NNN>``: one zlib stream cut into chunks under
`@embed_dir`'s 16 MiB file limit.  The stream is ``CVP1\\n``, then per file (sorted, ``COMPLETE`` last) a u32le
path length, the ``/``-separated path, a u64le size and the bytes.  Each target directory stays under `@embed_dir`'s
64 MiB.  ``pack`` on a Mac writes ``aarch64-macos``; the release workflow merges each host's pack into one by
``stage``-ing them together.  ``stage`` also packs ``std/`` into ``charmc/embedded-std/`` (charmc extracts it on first use).  Dev builds embed the empty directories (``.keep`` only).

charmc reads a pack directory from ``$CHARMI_VENDORED_PACK`` instead of its embedded one (tests).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

MAGIC = b"CVP1\n"
MAGIC_INDEXED = b"CVP2\n"
SUFFIX = ".cvp."
CHUNK = 15 * 1024 * 1024  # under charmc's embed.EMBED_LIMIT (16 MiB a file)
DIR_LIMIT = 64 * 1024 * 1024  # embed_dir_check.DIR_LIMIT
COMPLETE = "COMPLETE"
STAGE_DIR = os.path.join(ROOT, "charmc", "embedded-vendored")
LICENSES_DIR = os.path.join(ROOT, "charmc", "embedded-licenses")  # `charmc --licenses` (charmc/src/tools/licenses.charmi)
LICENSE_FILES = ("LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.txt")
KEEP = ".keep"
STD_SRC = os.path.join(ROOT, "std")
STD_STAGE_DIR = os.path.join(ROOT, "charmc", "embedded-std")  # `std.cvp.000`: charmc extracts it (vendored_embed.std_dir)
STD_ENTRY = "std"
# The first-party packages (`web = "toolchain"`), packed inside the std entry as `.pkg` (charmc's
# project.EMBEDDED_PKG_DIR): a release finds `std-<digest>/.pkg/web` beside its std.
PKG_SRC = os.path.join(ROOT, "pkg")
EMBEDDED_PKG_DIR = ".pkg"
# The targets charmc embeds, one `@embed_dir` each (charmc/src/build/vendored_embed.charmi PACKS).
PACK_TARGETS = ("x86_64-linux", "aarch64-linux", "aarch64-macos", "wasm32-wasi")
# The builders whose entries a program's link reads; charmc's own LLVM and the seed are not embedded.
EMBEDDED_TOOLS = ("llvm_libc_build.py", "awslc_build.py", "cdep_build.py", "libcxx_build.py")
# `deps.py build <entry>` steps whose entries a program's link reads (vendored.runtimes_step).
EMBEDDED_DEPS_ENTRIES = ("llvm-libc", "llvm-libc-wasm", "llvm-libc-macos", "libcxx")


def read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def entry_files(entry: str) -> list[str]:
    """The files of ``entry`` relative to it, ``/``-separated, sorted, ``COMPLETE`` last."""
    out: list[str] = []
    for d, dirs, files in os.walk(entry, followlinks=True):
        dirs.sort()
        for f in files:
            out.append(os.path.relpath(os.path.join(d, f), entry).replace(os.sep, "/"))
    out.sort(key=lambda p: (p == COMPLETE, p))
    return out


def encode(entry: str) -> bytes:
    """The uncompressed stream of ``entry``."""
    parts = [MAGIC]
    for rel in entry_files(entry):
        with open(os.path.join(entry, rel), "rb") as f:
            data = f.read()
        name = rel.encode()
        parts += [struct.pack("<I", len(name)), name, struct.pack("<Q", len(data)), data]
    return b"".join(parts)


def decode(stream: bytes) -> list[tuple[str, bytes]]:
    """The files of an uncompressed stream; ValueError when it is not one."""
    if not stream.startswith(MAGIC):
        raise ValueError("not a vendored pack stream")
    out, i = [], len(MAGIC)
    while i < len(stream):
        (n,) = struct.unpack_from("<I", stream, i)
        name = stream[i + 4:i + 4 + n].decode()
        (size,) = struct.unpack_from("<Q", stream, i + 4 + n)
        start = i + 12 + n
        if start + size > len(stream):
            raise ValueError("truncated vendored pack stream")
        out.append((name, stream[start:start + size]))
        i = start + size
    return out


def write_entry(entry: str, target_dir: str) -> int:
    """Writes ``entry`` as chunks into ``target_dir``; the compressed size."""
    data = zlib.compress(encode(entry), 9)
    name = os.path.basename(os.path.normpath(entry))
    for k in range(0, max(1, (len(data) + CHUNK - 1) // CHUNK)):
        with open(os.path.join(target_dir, f"{name}{SUFFIX}{k:03d}"), "wb") as f:
            f.write(data[k * CHUNK:(k + 1) * CHUNK])
    return len(data)


def _is_embedded_step(step: object) -> bool:
    """Whether a `vendored.Step` is packed into a release charmc (excludes charmc's own LLVM and seed)."""
    tool = getattr(step, "tool", "")
    args = getattr(step, "args", [])
    if "llvm" in args:  # `libc++ (llvm)` is charmc's own
        return False
    if tool in EMBEDDED_TOOLS:
        return True
    return tool == "deps.py" and len(args) >= 2 and args[0] == "build" and args[1] in EMBEDDED_DEPS_ENTRIES


def target_entries(target: str, host: str) -> list[str]:
    """The cache entries of ``target`` that a release embeds; SystemExit names a missing one."""
    import staticlink
    import vendored
    out: list[str] = []
    for step in vendored.steps_for(target, host):
        if not _is_embedded_step(step):
            continue
        found, why = step.where()
        if not found:
            raise SystemExit(f"embed_vendored: {target}: {step.label} is missing ({why}); {staticlink.vendored_hint('all')}")
        out.append(found)
    return out


def pack(out: str, spec: str) -> int:
    import vendored
    host = vendored.host_target()
    for target in vendored.resolve(spec, host):
        tdir = os.path.join(out, target)
        os.makedirs(tdir, exist_ok=True)
        total = 0
        for entry in target_entries(target, host):
            n = write_entry(entry, tdir)
            total += n
            print(f"embed_vendored: {target}: {os.path.basename(entry)} {n / 1048576:.1f} MiB")
        if total > DIR_LIMIT:
            raise SystemExit(f"embed_vendored: {target} packs to {total} bytes, over @embed_dir's {DIR_LIMIT}")
    return 0


def encode_indexed(entry: str) -> bytes:
    """Indexed per-file zlib pack (``CVP2\\n``) for O(log N) in-memory std lookups without extraction.

    Layout: ``CVP2\\n`` (5B), ``count: u32le``, ``names_len: u32le``, ``count`` x 64B records
    (``path_off: u32le``, ``path_len: u32le``, ``data_off: u64le``, ``comp_len: u64le``, ``raw_len: u64le``,
    ``sha256: 32B``) sorted by UTF-8 path, then concatenated path bytes, then per-file zlib payloads.
    """
    rels: list[str] = []
    for d, dirs, files in os.walk(entry, followlinks=True):
        dirs.sort()
        for f in files:
            rel = os.path.relpath(os.path.join(d, f), entry).replace(os.sep, "/")
            if rel != COMPLETE:
                rels.append(rel)
    rels.sort(key=lambda p: p.encode("utf-8"))
    names_parts: list[bytes] = []
    payloads: list[bytes] = []
    meta: list[tuple[int, int, int, int, bytes]] = []
    names_off = 0
    for rel in rels:
        nb = rel.encode("utf-8")
        raw = read_bytes(os.path.join(entry, rel))
        comp = zlib.compress(raw, 9)
        digest = hashlib.sha256(raw).digest()
        meta.append((names_off, len(nb), len(comp), len(raw), digest))
        names_parts.append(nb)
        payloads.append(comp)
        names_off += len(nb)
    header_size = len(MAGIC_INDEXED) + 8 + len(rels) * 64 + names_off
    records: list[bytes] = []
    data_off = header_size
    for path_off, path_len, comp_len, raw_len, digest in meta:
        records.append(struct.pack("<IIQQQ32s", path_off, path_len, data_off, comp_len, raw_len, digest))
        data_off += comp_len
    return b"".join([
        MAGIC_INDEXED,
        struct.pack("<II", len(rels), names_off),
        *records,
        *names_parts,
        *payloads,
    ])


def decode_indexed(stream: bytes) -> list[tuple[str, bytes]]:
    """The files of a ``CVP2\\n`` indexed pack; ValueError when corrupt."""
    if not stream.startswith(MAGIC_INDEXED) or len(stream) < len(MAGIC_INDEXED) + 8:
        raise ValueError("not an indexed vendored pack stream")
    count, names_len = struct.unpack_from("<II", stream, len(MAGIC_INDEXED))
    table_off = len(MAGIC_INDEXED) + 8
    names_off = table_off + count * 64
    if names_off + names_len > len(stream):
        raise ValueError("truncated indexed vendored pack header")
    out: list[tuple[str, bytes]] = []
    for i in range(count):
        p_off, p_len, d_off, c_len, r_len, digest = struct.unpack_from("<IIQQQ32s", stream, table_off + i * 64)
        if p_off + p_len > names_len or d_off + c_len > len(stream):
            raise ValueError("truncated indexed vendored pack entry")
        name = stream[names_off + p_off:names_off + p_off + p_len].decode("utf-8")
        raw = zlib.decompress(stream[d_off:d_off + c_len])
        if len(raw) != r_len or hashlib.sha256(raw).digest() != digest:
            raise ValueError(f"corrupt indexed vendored pack entry: {name}")
        out.append((name, raw))
    return out


def pack_std(out: str, src: str = STD_SRC, pkg_src: str = PKG_SRC) -> None:
    """The standard library tree ``src``, with the first-party packages ``pkg_src`` as its ``.pkg``, as the
    indexed pack ``std.cvp.000`` in ``out``."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        entry = os.path.join(tmp, STD_ENTRY)
        ignore = shutil.ignore_patterns("__pycache__", ".*", "target")
        shutil.copytree(src, entry, ignore=ignore)
        if os.path.isdir(pkg_src):
            shutil.copytree(pkg_src, os.path.join(entry, EMBEDDED_PKG_DIR), ignore=ignore)
        os.makedirs(out, exist_ok=True)
        data = encode_indexed(entry)
        for k in range(0, max(1, (len(data) + CHUNK - 1) // CHUNK)):
            with open(os.path.join(out, f"{STD_ENTRY}{SUFFIX}{k:03d}"), "wb") as f:
                f.write(data[k * CHUNK:(k + 1) * CHUNK])


# charmc's vendored_embed.STD_DIR_PREFIX and STD_DIGEST_HEX.
STD_DIR_PREFIX = "std-"
STD_DIGEST_HEX = 16


def std_cache_name(pack_dir: str) -> str:
    """The cache directory charmc extracts the std pack in ``pack_dir`` into: ``std-`` and the first hex digits of
    SHA-256 of its chunks' concatenated stream (vendored_embed.std_dir)."""
    h = hashlib.sha256()
    for f in sorted(n for n in os.listdir(pack_dir) if n.startswith(STD_ENTRY + SUFFIX)):
        with open(os.path.join(pack_dir, f), "rb") as fh:
            h.update(fh.read())
    return STD_DIR_PREFIX + h.hexdigest()[:STD_DIGEST_HEX]


def std_manifest_lines(std_dir: str) -> list[str]:
    """MANIFEST.txt lines for every chunk of ``std.cvp.NNN`` in ``std_dir`` (not only the first)."""
    lines = []
    for f in sorted(os.listdir(std_dir)):
        if f.startswith(STD_ENTRY + SUFFIX):
            with open(os.path.join(std_dir, f), "rb") as fh:
                lines.append(f"std/{f} {hashlib.sha256(fh.read()).hexdigest()}\n")
    return lines


def clear() -> None:
    shutil.rmtree(STD_STAGE_DIR, ignore_errors=True)
    os.makedirs(STD_STAGE_DIR)
    open(os.path.join(STD_STAGE_DIR, KEEP), "w").close()
    for target in PACK_TARGETS:
        d = os.path.join(STAGE_DIR, target)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        open(os.path.join(d, KEEP), "w").close()
    manifest = os.path.join(STAGE_DIR, "MANIFEST.txt")
    if os.path.exists(manifest):
        os.remove(manifest)
    clear_licenses()


def stage_licenses() -> None:
    """LICENSE, NOTICE and the generated THIRD_PARTY_LICENSES.txt into charmc/embedded-licenses."""
    import third_party_licenses
    os.makedirs(LICENSES_DIR, exist_ok=True)
    for f in LICENSE_FILES[:2]:
        shutil.copyfile(os.path.join(ROOT, f), os.path.join(LICENSES_DIR, f))
    third_party_licenses.main(["", os.path.join(LICENSES_DIR, LICENSE_FILES[2])])


def clear_licenses() -> None:
    for f in LICENSE_FILES:
        if os.path.exists(os.path.join(LICENSES_DIR, f)):
            os.remove(os.path.join(LICENSES_DIR, f))


def stage(packs: list[str]) -> int:
    """Copies the packs into charmc/embedded-vendored and writes MANIFEST.txt, the hashes of what is embedded
    (tools/chain_hash.py keys the release build on it)."""
    clear()
    stage_licenses()
    pack_std(STD_STAGE_DIR)
    lines = []
    for p in packs:
        for target in sorted(os.listdir(p)):
            if target not in PACK_TARGETS:
                raise SystemExit(f"embed_vendored: {p}/{target}: not a target charmc embeds ({', '.join(PACK_TARGETS)})")
            for f in sorted(os.listdir(os.path.join(p, target))):
                src = os.path.join(p, target, f)
                shutil.copyfile(src, os.path.join(STAGE_DIR, target, f))
                with open(src, "rb") as fh:
                    lines.append(f"{target}/{f} {hashlib.sha256(fh.read()).hexdigest()}\n")
    lines += std_manifest_lines(STD_STAGE_DIR)
    with open(os.path.join(STAGE_DIR, "MANIFEST.txt"), "w", encoding="utf-8") as f:
        f.writelines(sorted(lines))
    print(f"embed_vendored: staged {len(lines)} chunks into {os.path.relpath(STAGE_DIR, ROOT)}")
    return 0


def unpack(pack_dir: str, cache: str) -> int:
    """Extracts every entry of a pack into ``cache`` (the cache_entry protocol)."""
    import cache_entry
    for target in sorted(os.listdir(pack_dir)):
        chunks: dict[str, list[str]] = {}
        for f in sorted(os.listdir(os.path.join(pack_dir, target))):
            if SUFFIX in f:
                chunks.setdefault(f[:f.index(SUFFIX)], []).append(os.path.join(pack_dir, target, f))
        for name, files in chunks.items():
            entry = os.path.join(cache, name)
            with cache_entry.exclusive(entry):
                if cache_entry.is_complete(entry):
                    continue
                st = cache_entry.stage_dir(entry)
                data = b"".join(read_bytes(f) for f in files)
                for rel, body in decode(zlib.decompress(data)):
                    os.makedirs(os.path.dirname(os.path.join(st, rel)), exist_ok=True)
                    with open(os.path.join(st, rel), "wb") as fh:
                        fh.write(body)
                cache_entry.publish(st, entry)
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["pack"] and len(argv) in (2, 4) and (len(argv) == 2 or argv[2] == "--targets"):
        return pack(argv[1], argv[3] if len(argv) == 4 else "all")
    if argv[:1] == ["stage"] and len(argv) >= 2:
        return stage(argv[1:])
    if argv == ["clear"]:
        clear()
        return 0
    if argv[:1] == ["unpack"] and len(argv) == 3:
        return unpack(argv[1], argv[2])
    sys.stderr.write(__doc__ or "")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
