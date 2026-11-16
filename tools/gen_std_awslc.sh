#!/bin/sh
# Regenerates std/awslc.charmi, std.awslc's raw aws-lc bindings, with `charmc bindgen`
# from every public header of the pinned aws-lc (third_party/deps.toml, fetched and sha256-checked by tools/deps.py).
#
#   tools/gen_std_awslc.sh [OUT.charmi]     (default std/awslc.charmi)
#
# The module doc (tools/awslc_doc.txt) is put in front of bindgen's output.  Bound: every
# declaration of include/openssl/*.h but the headers a C compiler cannot use (arm_arch.h,
# asm_base.h, boringssl_prefix_symbols*.h, span.h (C++), e_os2.h).  Not bound (bindgen's
# skips, listed in the output as `// skipped`): function-like and non-constant macros,
# the 60 `*_it` ASN.1 template globals, function types that are not pointers.
# Parameters in tools/awslc_noescape.txt (a reviewed allowlist) get `@noescape`.
set -eu
cd "$(dirname "$0")/.."
out=${1:-std/awslc.charmi}
src=$(uv run python tools/deps.py fetch aws-lc)/include
tmp=$(mktemp -d)
charmc=${CHARMC:-$(uv run python tests/compiler.py)}
for f in "$src"/openssl/*.h; do
    case $(basename "$f") in arm_arch.h|asm_base.h|boringssl_prefix_symbols*|span.h|e_os2.h) continue ;; esac
    echo "#include <openssl/$(basename "$f")>"
done > "$tmp/awslc_all.h"
"$charmc" bindgen "$tmp/awslc_all.h" -o "$tmp/raw.charmi" \
    --clang-arg "-I$src" --target x86_64-unknown-linux-gnu \
    --allow '.*/include/openssl/.*\.h' --link crypto --pub
uv run python tools/awslc_noescape.py tools/awslc_noescape.txt "$tmp/raw.charmi"
cat tools/awslc_doc.txt "$tmp/raw.charmi" > "$out"
uv run python tools/awslc_stack_hints.py "$out"
uv run python tools/awslc_noescape.py "$out"
"$charmc" fmt "$out"
rm -rf "$tmp"
