#!/usr/bin/env bash
# User-local TLA+ toolchain for formal-spec bug finding (skill charmi-tla, docs/tooling.md "Model checking with TLA+").
# Dev tools only: nothing here is vendored into or linked by charmi.  No sudo; everything lands in $TLA_HOME.
#
#   tools/tla/install.sh            # tla2tools.jar (TLC, SANY, PlusCal), Apalache, and a JDK 21 if none is found
#   tools/tla/install.sh --specular # also a pinned checkout of Specular (agent-driven spec mining; not set up)
#
# Every download is pinned by version and sha256; a bump changes the pair below together.
set -euo pipefail

TLA_HOME="${CHARMI_TLA_HOME:-$HOME/.local/opt/charmi-tla}"

TLA2TOOLS_VERSION="v1.8.0"   # MIT; tlaplus/tlaplus release tag
TLA2TOOLS_SHA256="05d7411488abe0abaa2a9f6c8cbb2a1cfa5003e25775b3b8e4c80999bb32f63e"
APALACHE_VERSION="0.63.0"    # Apache-2.0
APALACHE_SHA256="a756e96af249bf33cd7629667a49472cb26ac8227c48583da139b414834d59df"
JDK_RELEASE="21.0.13.1_2"    # Eclipse Temurin (GPLv2+CE runtime, a dev tool only, never shipped)
JDK_TAG="jdk-21.0.13.1%2B2"
JDK_SHA256_x64="bb8a93f9ae6e7a693b2b721e85dbeff26ae1a77447985a8d7afcdd9c7cf6222e"
JDK_SHA256_aarch64="8c72816a6b308842d5ed1f13e5826b69c567da4784f7238d7e800efa71fe54b1"
SPECULAR_COMMIT="821af6f9ad4954f696657b6cd4f59821dd537fee"  # Apache-2.0; github.com/specular-org/Specular

fetch() {  # fetch URL DEST SHA256
    local url="$1" dest="$2" want="$3"
    if [[ -f "$dest" ]] && echo "$want  $dest" | sha256sum -c --status; then return 0; fi
    curl -fsSL --retry 3 -o "$dest.part" "$url"
    echo "$want  $dest.part" | sha256sum -c --status || { echo "sha256 mismatch: $url" >&2; rm -f "$dest.part"; exit 1; }
    mv "$dest.part" "$dest"
}

java_ok() { [[ -x "$1" ]] && "$1" -version 2>&1 | grep -Eq 'version "(1[7-9]|[2-9][0-9])'; }

mkdir -p "$TLA_HOME/dl"
fetch "https://github.com/tlaplus/tlaplus/releases/download/$TLA2TOOLS_VERSION/tla2tools.jar" "$TLA_HOME/tla2tools.jar" "$TLA2TOOLS_SHA256"

fetch "https://github.com/apalache-mc/apalache/releases/download/v$APALACHE_VERSION/apalache-$APALACHE_VERSION.tgz" \
    "$TLA_HOME/dl/apalache-$APALACHE_VERSION.tgz" "$APALACHE_SHA256"
if [[ ! -x "$TLA_HOME/apalache-$APALACHE_VERSION/bin/apalache-mc" ]]; then
    rm -rf "$TLA_HOME/apalache-$APALACHE_VERSION.tmp" && mkdir "$TLA_HOME/apalache-$APALACHE_VERSION.tmp"
    tar -xzf "$TLA_HOME/dl/apalache-$APALACHE_VERSION.tgz" -C "$TLA_HOME/apalache-$APALACHE_VERSION.tmp" --strip-components=1
    mv "$TLA_HOME/apalache-$APALACHE_VERSION.tmp" "$TLA_HOME/apalache-$APALACHE_VERSION"
fi
ln -sfn "apalache-$APALACHE_VERSION" "$TLA_HOME/apalache"

# A JDK >= 17: $TLA_JAVA, an existing user-local JDK 21, java on PATH, else a pinned Temurin tarball.
java_bin=""
for cand in "${TLA_JAVA:-}" "$TLA_HOME/jdk/bin/java" "$HOME/.local/opt/jdk21/bin/java" "$(command -v java || true)"; do
    if [[ -n "$cand" ]] && java_ok "$cand"; then java_bin="$cand"; break; fi
done
if [[ -z "$java_bin" ]]; then
    case "$(uname -m)" in
        x86_64) arch=x64; sha="$JDK_SHA256_x64" ;;
        aarch64) arch=aarch64; sha="$JDK_SHA256_aarch64" ;;
        *) echo "no pinned JDK for $(uname -m); set TLA_JAVA" >&2; exit 1 ;;
    esac
    tarball="OpenJDK21U-jdk_${arch}_linux_hotspot_${JDK_RELEASE}.tar.gz"
    fetch "https://github.com/adoptium/temurin21-binaries/releases/download/$JDK_TAG/$tarball" "$TLA_HOME/dl/$tarball" "$sha"
    rm -rf "$TLA_HOME/jdk" && mkdir "$TLA_HOME/jdk"
    tar -xzf "$TLA_HOME/dl/$tarball" -C "$TLA_HOME/jdk" --strip-components=1
    java_bin="$TLA_HOME/jdk/bin/java"
fi
ln -sfn "$java_bin" "$TLA_HOME/java"

if [[ "${1:-}" == "--specular" ]]; then
    if [[ ! -d "$TLA_HOME/specular/.git" ]]; then git clone -q https://github.com/specular-org/Specular.git "$TLA_HOME/specular"; fi
    git -C "$TLA_HOME/specular" fetch -q origin "$SPECULAR_COMMIT" && git -C "$TLA_HOME/specular" checkout -q "$SPECULAR_COMMIT"
    echo "specular: $TLA_HOME/specular @ ${SPECULAR_COMMIT:0:12} (see its README; \`specular setup\` edits agent config, run it by hand)"
fi

echo "tla2tools $TLA2TOOLS_VERSION, apalache $APALACHE_VERSION, java $("$TLA_HOME/java" -version 2>&1 | head -1) in $TLA_HOME"
