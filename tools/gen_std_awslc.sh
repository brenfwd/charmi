#!/bin/sh
# Regenerates std.awslc's raw aws-lc bindings with `charmi bindgen` from every public header of the pinned
# aws-lc (third_party/deps.toml, fetched and sha256-checked by tools/deps.py): std/awslc.charmi (libcrypto) and
# std/awslc/ssl.charmi (libssl: ssl.h, tls1.h, dtls1.h, ssl3.h).
#
#   tools/gen_std_awslc.sh [OUT.charmi [SSL_OUT.charmi]]   (default std/awslc.charmi, std/awslc/ssl.charmi)
#
# The module docs (tools/awslc_doc.txt, tools/awslc_ssl_doc.txt) are put in front of bindgen's output.  Bound:
# every declaration of include/openssl/*.h but the headers a C compiler cannot use (arm_arch.h,
# asm_base.h, boringssl_prefix_symbols*.h, span.h (C++), e_os2.h).  Not bound (bindgen's
# skips, listed in the output as `// skipped`): function-like and non-constant macros,
# the 60 `*_it` ASN.1 template globals, function types that are not pointers.
# Parameters in tools/awslc_noescape.txt (a reviewed allowlist) get `@noescape`.
set -eu
cd "$(dirname "$0")/.."
out=${1:-std/awslc.charmi}
ssl_out=${2:-std/awslc/ssl.charmi}
src=$(uv run python tools/deps.py fetch aws-lc)/include
tmp=$(mktemp -d)
charmi=${CHARMI:-$(uv run python tests/compiler.py)}
ssl_headers=' ssl.h tls1.h dtls1.h ssl3.h '   # libssl's; every other header is libcrypto's
for f in "$src"/openssl/*.h; do
    h=$(basename "$f")
    case $h in arm_arch.h|asm_base.h|boringssl_prefix_symbols*|span.h|e_os2.h) continue ;; esac
    case "$ssl_headers" in *" $h "*) list=ssl_all.h ;; *) list=crypto_all.h ;; esac
    echo "#include <openssl/$h>" >> "$tmp/$list"
done
bind() { # HEADER OUT LIB ALLOW-REGEX
    "$charmi" bindgen "$1" -o "$2" --clang-arg "-I$src" --target x86_64-unknown-linux-gnu \
        --allow "$4" --link "$3" --pub
}
bind "$tmp/crypto_all.h" "$tmp/crypto.charmi" crypto '.*/include/openssl/.*\.h'
bind "$tmp/ssl_all.h" "$tmp/ssl.charmi" ssl '.*/include/openssl/(ssl|tls1|dtls1|ssl3)\.h'
uv run python tools/awslc_split_ssl.py "$tmp/crypto.charmi" "$tmp/ssl.charmi"
# The allowlists name functions of both modules: apply them to the two bodies as one, then split it again.
mark='==== std.awslc.ssl ===='
{ cat "$tmp/crypto.charmi"; echo; echo "$mark"; cat "$tmp/ssl.charmi"; } > "$tmp/raw.charmi"
uv run python tools/awslc_noescape.py tools/awslc_noescape.txt "$tmp/raw.charmi"
uv run python tools/awslc_stack_hints.py tools/awslc_stack_hints.txt "$tmp/raw.charmi"
sed "/^$mark\$/,\$d" "$tmp/raw.charmi" > "$tmp/crypto.charmi"
sed "1,/^$mark\$/d" "$tmp/raw.charmi" > "$tmp/ssl.charmi"
cat tools/awslc_doc.txt "$tmp/crypto.charmi" > "$out"
mkdir -p "$(dirname "$ssl_out")"
cat tools/awslc_ssl_doc.txt "$tmp/ssl.charmi" > "$ssl_out"
"$charmi" fmt "$out" "$ssl_out"
rm -rf "$tmp"
