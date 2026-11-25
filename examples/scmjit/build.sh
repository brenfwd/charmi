#!/usr/bin/env bash
# Builds examples/scmjit (single file) with charmc, linking the static LLVM that std.llvm uses.
# Usage: examples/scmjit/build.sh [-O2]   (run from anywhere; wraps itself in the charmi.slice memory cap)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
charmc="${CHARMC:-$root/build/bin/charmc}"
[ -x "$charmc" ] || charmc="$HOME/source/charmi/build/bin/charmc"
mapfile -t words < <(cd "$root" && uv run -q python tools/llvm_config.py --link static | tr ' ' '\n' | grep -v '^$')
cd "$here"
exec "$root/x" run -- "$charmc" build "$here/scmjit.charmi" -o "$here/scmjit" "${words[@]}" --link-arg=--wrap=dlopen --link-arg=--wrap=dlsym --link-arg=--wrap=dlerror --link-arg=--wrap=dlclose --link-arg=--export-dynamic-symbol=scm_* --main-stack 1G "$@"
