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
"""Marks the allowlisted parameters of aws-lc externs `@noescape` (tools/awslc_noescape.txt).
    uv run python tools/awslc_noescape.py ALLOWLIST RAW.charmi
Rewrites RAW.charmi in place.  An entry whose name matches no function, or a parameter found in none
of its functions, is an error (a typo would otherwise silently leave a parameter unmarked).
import fnmatch
DECL = re.compile(r"^(\s*(?:pub\s+)?fn )(\w+)\(", re.M)
def read_allowlist(path):
    entries = []
    for line in open(path):
        line = line.split("#", 1)[0].split()
        if line:
            entries.append((line[0], line[1:]))
    return entries
def signature_end(text, open_paren):
    depth = 0
    for i in range(open_paren, len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            return i
    raise SystemExit("unbalanced signature")
def mark(sig, param):
    return re.subn(rf"([(,]\s*){re.escape(param)}:", rf"\1@noescape {param}:", sig, count=1)
def main(allow_path, raw_path):
    entries = read_allowlist(allow_path)
    text = open(raw_path).read()
    found = {(pattern, p): False for pattern, params in entries for p in params}
    out, last = [], 0
    for m in DECL.finditer(text):
        open_paren = m.end() - 1
        end = signature_end(text, open_paren)
        sig = text[open_paren : end + 1]
        for pattern, params in entries:
            if not fnmatch.fnmatchcase(m.group(2), pattern):
                continue
            found.setdefault((pattern, None), True)
            for p in params:
                sig, n = mark(sig, p)
                found[(pattern, p)] = found[(pattern, p)] or n > 0
        out += [text[last:open_paren], sig]
        last = end + 1
    out.append(text[last:])
    missing = [f"{pat} {p}" for (pat, p), ok in found.items() if p is not None and not ok]
    if missing:
        raise SystemExit("awslc_noescape: no such function/parameter: " + "; ".join(missing))
    open(raw_path, "w").write("".join(out))
main(*sys.argv[1:3])
