#!/usr/bin/env bash
# Builds examples/scmjit (scmjit.charmi + dl.charmi + dl/) with charmc, linking the static LLVM that std.llvm
# uses, and the test shared object libscm.so (libscm.c) that foreign.scm loads.
# Usage: examples/scmjit/build.sh [-O2]   (Linux: wraps itself in the charmi.slice memory cap)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
charmc="${CHARMC:-$root/build/bin/charmc}"
[ -x "$charmc" ] || charmc="$HOME/source/charmi/build/bin/charmc"
[ -x "$charmc" ] || charmc="$(command -v charmc)"
# bash 3 (macOS) has no mapfile
words=()
while IFS= read -r w; do [ -n "$w" ] && words+=("$w"); done < <(cd "$root" && uv run -q python tools/llvm_config.py --link static | tr ' ' '\n')
cd "$here"
if [ "$(uname)" = Darwin ]; then
    # scmjit.charmi's dl* (`replace_libc`) serve the executable's own calls (LLVM's); libSystem keeps its own.
    extra=(--link-arg=-Wl,-exported_symbol,_scm_display)
    clang -dynamiclib -undefined dynamic_lookup -Wl,-fixup_chains -O2 -o libscm.so libscm.c
    run=()
else
    # LLVM-libc's static dlopen is a stub: scmjit.charmi defines dl* itself (`replace_libc`, dl.charmi).
    extra=(--link-arg=--export-dynamic-symbol=scm_*)
    clang -shared -fPIC -nostdlib -O2 -o libscm.so libscm.c
    run=("$root/x" run --)
fi
exec ${run[@]+"${run[@]}"} "$charmc" build "$here/scmjit.charmi" -o "$here/scmjit" "${words[@]}" "${extra[@]}" --main-stack 1G "$@"
