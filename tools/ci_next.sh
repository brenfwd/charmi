#!/bin/sh
# ci.sh's `next` stage: the new compiler's package (charmc2/): every module passes the front end and the CIR checks, its `test` blocks pass, and the
# layering and clean-room tests hold.  Part of the quick tier.  ci.sh runs inside the memory cap already.
set -eu
cd "$(dirname "$0")/.." || exit 2
CHARMI_X_NO_SLICE=1
export CHARMI_X_NO_SLICE
./x next check
./x next test
./x next lint
./x next fmt
