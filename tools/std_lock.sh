#!/bin/sh
# tools/std_lock.sh COMMAND...: run COMMAND, a whole-std build (`charmc test std ...`), holding
# $CHARMI_STD_LOCK when ci.sh set it and flock(1) is there; else run it as it is.  Since std.awslc
# (about 31,000 lines of aws-lc bindings) one `charmc test std` peaks near 4.6 GB, so the std,
# std -O2 -g and static stages' four such compiles at once overran the full tier's MemoryMax=8G
# scope and the kernel killed them (exit 137, no summary).  One at a time, each fits.
if [ -n "${CHARMI_STD_LOCK:-}" ] && command -v flock >/dev/null 2>&1; then
    exec flock "$CHARMI_STD_LOCK" "$@"
fi
exec "$@"
