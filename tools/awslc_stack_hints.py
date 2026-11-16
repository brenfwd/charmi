"""Adds `@stack_hint(N)` to the aws-lc externs that Charmi's own C callbacks (extern "c" fn, which get
64 KiB, D-336) call: bindgen cannot know their stack use, and the default for an extern is the whole 64 KiB.
Run by tools/gen_std_awslc.sh on its output; idempotent.  Usage: awslc_stack_hints.py FILE"""

import re
import sys

HINT = 8192
# Called from the TLS ALPN / SNI callbacks of std/crypto/tls/config.charmi (plain accessors and
# reference-count or list operations; none recurses or allocates large buffers).
NAMES = [
    "SSL_select_next_proto",
    "SSL_get_servername",
    "SSL_use_certificate",
    "SSL_use_PrivateKey",
    "SSL_set1_chain",
    "SSL_add1_chain_cert",
    "OPENSSL_sk_new_null",
    "OPENSSL_sk_free",
    "X509_up_ref",
    "X509_free",
    "ERR_get_error",
    "ERR_clear_error",
]


def main(path: str) -> None:
    text = open(path).read()
    for name in NAMES:
        pat = re.compile(r"^(\s*)(?<!@stack_hint\(%d\)\n)fn %s\(" % (HINT, name), re.M)
        def add(m, name=name):
            before = text[: m.start()]
            if before.rstrip().endswith("@stack_hint(%d)" % HINT):
                return m.group(0)
            return "%s@stack_hint(%d)\n%sfn %s(" % (m.group(1), HINT, m.group(1), name)
        text = re.sub(r"^(\s*)fn %s\(" % name, add, text, flags=re.M)
    open(path, "w").write(text)


main(sys.argv[1])
