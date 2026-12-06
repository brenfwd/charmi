# VCS helper for shell scripts (POSIX sh; source with `. "$S/vcs.sh"`, S = tools/coord): every op runs
# tools/vcs.py, the one implementation, so git and jj (Jujutsu) checkouts behave the same.  See its module doc for
# detection (CHARMI_VCS=git|jj overrides) and `vcs help` for the operations.
#   vcs root | head | branch | status          the checkout at the current directory
#   vcs rev REF | is-ancestor A B | changed BASE [TIP] | show REF PATH
#   vcs commit MSG [PATH...] | fetch [REMOTE [REF...]] | push BRANCH [SRC] [--force]
#   vcs git ARGS...                            git plumbing; in a jj workspace it reads the shared .git
# no -e: sourced; the sourcing script owns the shell options

VCS_PY="$S/../vcs.py"

vcs() { python3 "$VCS_PY" "$@"; }
