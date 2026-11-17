"""Turns bindgen's output for aws-lc's libssl headers into std.awslc.ssl's body.

    uv run python tools/awslc_split_ssl.py CRYPTO_RAW.charmi SSL_RAW.charmi

bindgen binds every type a declaration reaches, so SSL_RAW repeats the libcrypto types (`X509`, `EVP_PKEY`,
...) that CRYPTO_RAW (the same run over the other headers) binds.  A second copy would be a different Charmi
type, so each repeated declaration becomes an alias `pub const X509 = c.X509` of std.awslc's, and its layout
`comptime` block is dropped.  Rewrites SSL_RAW in place."""

import re
import sys

CONST = re.compile(r"^pub const (\w+)", re.M)
LAYOUT = re.compile(r"comptime if \(?(\w+)\.")


def main(crypto_path, ssl_path):
    bound = set(CONST.findall(open(crypto_path).read()))
    out = []
    for chunk in open(ssl_path).read().split("\n\n"):
        names = CONST.findall(chunk)
        layout = LAYOUT.search(chunk) if chunk.startswith("comptime {") else None
        if 'extern "c" {' in chunk:
            out.append(chunk)
        elif layout:
            if layout.group(1) not in bound:
                out.append(chunk)
        elif names and names[0] in bound:
            out.append("\n".join(f"pub const {n} = c.{n}" for n in names))
        else:
            out.append(chunk)
    open(ssl_path, "w").write("\n\n".join(out))


main(*sys.argv[1:])
