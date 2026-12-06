#!/usr/bin/env python3
"""Generates THIRD_PARTY_LICENSES.txt: for every entry of third_party/deps.toml its name, version, SPDX license and the
license text found in its fetched source (`license_files`, relative to the tree) or in this repository
(`license_text`), then the Linux UAPI syscall note.  Release packages ship it beside LICENSE and NOTICE, and
the release charmc embeds all three (`charmc --licenses`; tools/embed_vendored.py stage).

    uv run python tools/third_party_licenses.py [OUT]       # default: THIRD_PARTY_LICENSES.txt at the root
"""

from __future__ import annotations

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import deps  # noqa: E402

RULE = "=" * 78
HEADER_COMMENT = re.compile(r"/\*(.*?)\*/", re.S)
# What the bundled Linux UAPI headers (LLVM-libc is built against them, tools/llvm_libc_build.py) are under.
UAPI_NOTE = """Linux kernel UAPI headers (linux/*.h, asm/*.h, asm-generic/*.h)
SPDX: GPL-2.0 WITH Linux-syscall-note

LLVM-libc, and so every program Charmi links, is built against the Linux kernel's user-space API headers.  They are
under the GNU GPL version 2 with the Linux-syscall-note, which reads (from the kernel's LICENSES/exceptions/
Linux-syscall-note):

   NOTE! This copyright does *not* cover user programs that use kernel services by normal system calls - this is
   merely considered normal use of the kernel, and does *not* fall under the heading of "derived work".  Also note
   that the GPL below is copyrighted by the Free Software Foundation, but the instance of code that it refers to
   (the Linux kernel) is copyrighted by me and others who actually wrote it.

   Also note that the only valid version of the GPL as far as the kernel is concerned is _this_ particular version
   of the license (ie v2, not v2.2 or v3.x or whatever), unless explicitly otherwise stated.

                                                                    Linus Torvalds

Programs that include these headers and use the system-call interface are therefore not derived works of the kernel.
"""


def license_text(path: str, rel: str) -> str:
    """The license text of file ``path``: a header's leading comment block, otherwise the whole file."""
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    if rel.endswith(".h"):
        m = HEADER_COMMENT.search(text)
        text = m.group(1) if m else text
        text = "\n".join(line.lstrip("*").rstrip() for line in text.strip().splitlines())
    return text.strip("\n")


def texts(name: str, d: dict[str, str], manifest: dict[str, dict[str, str]], cache: str = "") -> list[tuple[str, str]]:
    """``(file, text)`` for each license file of dependency ``name``; raises ``ValueError`` when there is none."""
    if not d.get("license"):
        raise ValueError(f"[{name}] has no `license` (an SPDX id)")
    if d.get("license_text"):
        path = os.path.join(ROOT, d["license_text"])
        if not os.path.isfile(path):
            raise ValueError(f"[{name}] license_text {d['license_text']} is not a file of this repository")
        return [(d["license_text"], license_text(path, path))]
    files = d.get("license_files")
    if not files:
        raise ValueError(f"[{name}] needs `license_files` (in its tree) or `license_text` (in this repository)")
    tree = deps.fetch(name, manifest, cache)
    out = []
    for rel in files:
        path = os.path.join(tree, rel)
        if not os.path.isfile(path):
            raise ValueError(f"[{name}] license file {rel} is not in its fetched source {tree}")
        out.append((rel, license_text(path, rel)))
    return out


def generate(manifest: dict[str, dict[str, str]], cache: str = "") -> str:
    parts = ["Charmi bundles the third-party software below.  Charmi itself is Apache-2.0 WITH LLVM-exception (LICENSE).\n"]
    for name, d in deps.primary(manifest).items():  # a `source = ...` entry is its source's code
        parts.append(f"{RULE}\n{name} {d['version']}\nSPDX: {d['license']}\n{RULE}\n")
        for rel, text in texts(name, d, manifest, cache):
            parts.append(f"--- {rel} ---\n{text}\n")
    parts.append(f"{RULE}\n{UAPI_NOTE}")
    return "\n".join(parts)


def main(argv: list[str]) -> int:
    out = argv[1] if len(argv) > 1 else os.path.join(ROOT, "THIRD_PARTY_LICENSES.txt")
    try:
        text = generate(deps.manifest())
    except ValueError as e:
        sys.exit(f"third_party_licenses: {e}")
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"third_party_licenses: wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))


# SPDX ids compatible with Apache-2.0 WITH LLVM-exception (permissive only; no copyleft or non-commercial terms).
ALLOWED_LICENSES = frozenset({
    "MIT", "BSD-2-Clause", "BSD-3-Clause", "ISC", "Apache-2.0", "Apache-2.0 WITH LLVM-exception", "Zlib",
    "BSL-1.0", "0BSD", "Unlicense", "CC0-1.0", "blessing", "OpenSSL", "SSLeay", "LicenseRef-Public-Domain",
    "IJG",  # the Independent JPEG Group license (libjpeg-turbo): BSD-style, attribution only
})


def disallowed(expr: str) -> list[str]:
    """The ids of SPDX expression ``expr`` that keep it from being allowed: an OR holds if any branch does,
    an AND needs every part, ``X WITH E`` is the single id ``X WITH E``."""
    toks = expr.replace("(", " ( ").replace(")", " ) ").split()
    pos = 0

    def atom() -> list[str]:
        nonlocal pos
        if toks[pos] == "(":
            pos += 1
            bad = alt()
            if pos >= len(toks) or toks[pos] != ")":
                raise ValueError(f"unbalanced parentheses in license {expr!r}")
            pos += 1
            return bad
        ident = toks[pos]
        pos += 1
        if pos < len(toks) and toks[pos] == "WITH":
            ident += " WITH " + toks[pos + 1]
            pos += 2
        return [] if ident in ALLOWED_LICENSES else [ident]

    def conj() -> list[str]:
        nonlocal pos
        bad = atom()
        while pos < len(toks) and toks[pos] == "AND":
            pos += 1
            bad += atom()
        return bad

    def alt() -> list[str]:
        nonlocal pos
        branches = [conj()]
        while pos < len(toks) and toks[pos] == "OR":
            pos += 1
            branches.append(conj())
        return [] if any(not b for b in branches) else [i for b in branches for i in b]

    bad = alt()
    if pos != len(toks):
        raise ValueError(f"cannot parse license {expr!r}")
    return bad
