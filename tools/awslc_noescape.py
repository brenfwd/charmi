"""Adds `@noescape` to the listed parameters of std/awslc.charmi's externs (spec 4.4).

Usage: awslc_noescape.py FILE.charmi
The raw bindings cannot say that a C function only reads or writes a buffer during the
call, so the borrow checker must assume it keeps the pointer; a safe wrapper that passes
its `&mut List(u8)` there would keep the list borrowed.  `NOESCAPE` names, per function,
the parameters of that kind (checked by eye against aws-lc's headers: the buffers are
used for the call only).  Idempotent.
"""
import re
import sys

NOESCAPE = {
    "EVP_AEAD_CTX_new": ["key"],
    "EVP_AEAD_CTX_seal": ["ctx", "out", "out_len", "nonce", "in_", "ad"],
    "EVP_AEAD_CTX_open": ["ctx", "out", "out_len", "nonce", "in_", "ad"],
}


def annotate(text: str) -> str:
    for fn, params in NOESCAPE.items():
        m = re.search(r"\bfn " + fn + r"\(([^)]*)\)", text)
        if m is None:
            raise SystemExit(f"awslc_noescape: no extern {fn}")
        args = m.group(1)
        for p in params:
            args = re.sub(r"(?<!@noescape )(?<!\w)(" + p + r"): ", r"@noescape \1: ", args)
        text = text[: m.start(1)] + args + text[m.end(1) :]
    return text


if __name__ == "__main__":
    path = sys.argv[1]
    with open(path) as f:
        src = f.read()
    with open(path, "w") as f:
        f.write(annotate(src))
