"""Extra checks run inside the corpus's own compile processes
(tests/run_tests.py ``--check-front-unchanged``, ``--trap-audit``), so that
./ci.sh's full tier does not compile the same programs again for the unit
tests that check the same (tests/front_digest.py, tests/trap_audit_hook.py).

``install(hooks)`` runs in the compile process before ``charmi0``'s
``main``: a forked child of tests/forkserver.py (the request's ``"hooks"``),
or ``python tests/corpus_hooks.py HOOKS_JSON ARGV...`` without a compile
server.  ``hooks`` is a dict::

    {"front_digests": PATH, "trap_audit": [PATH, ENTRY]}   (either or both)
"""

from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def install(hooks: dict) -> None:
    for p in (HERE, ROOT):
        if p not in sys.path:
            sys.path.insert(0, p)
    # The hooks look at the front end's own results and the back ends' IR,
    # so no variant may come from the build cache (phase 7c, D-440).
    from charmi0 import buildcache
    buildcache.STATE["no_build"] = True
    if hooks.get("front_digests"):
        import front_digest
        front_digest.install(hooks["front_digests"])
    if hooks.get("trap_audit"):
        import trap_audit_hook
        path, entry = hooks["trap_audit"]
        trap_audit_hook.install(path, entry)


def main(argv: list[str]) -> int:
    """``python tests/corpus_hooks.py HOOKS_JSON ARGV...``: ``python -m
    charmi0 ARGV...`` with ``install(json.loads(HOOKS_JSON))``."""
    install(json.loads(argv[0]))
    from charmi0 import __main__ as cli
    sys.argv = ["charmi0"] + argv[1:]
    rc = cli.main(argv[1:])
    return rc if isinstance(rc, int) else (0 if rc is None else 1)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
