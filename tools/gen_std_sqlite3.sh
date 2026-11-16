#!/bin/sh
# Regenerates std/sqlite3.charmi, std.sqlite3's raw SQLite bindings, with `charmc bindgen` from sqlite3.h of the
# pinned amalgamation (third_party/deps.toml, fetched and sha256-checked by tools/deps.py).
#
#   tools/gen_std_sqlite3.sh [OUT.charmi]     (default std/sqlite3.charmi)
#
# The module doc (tools/sqlite3_doc.txt) is put in front of bindgen's output.  `SQLITE_HDR=path/sqlite3.h` uses
# another header (the default is the vendored copy examples/orm/orm/vendor/sqlite until the manifest has the entry).
set -eu
cd "$(dirname "$0")/.."
out=${1:-std/sqlite3.charmi}
hdr=${SQLITE_HDR:-examples/orm/orm/vendor/sqlite/sqlite3.h}
tmp=$(mktemp -d)
"${CHARMC:-$(uv run python tests/compiler.py)}" bindgen "$hdr" -o "$tmp/raw.charmi" \
    --target x86_64-unknown-linux-gnu --allow '.*/sqlite3\.h' ${SQLITE_LINK:+--link "$SQLITE_LINK"} --pub
cat tools/sqlite3_doc.txt "$tmp/raw.charmi" > "$out"
rm -rf "$tmp"
