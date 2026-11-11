"""The compiler the test drivers run (decisions D-1374): charmc, HEAD's
charmc as scripts/bootstrap_chain.sh builds it (`uv run python
tests/charmc/build.py`), or `$CHARMC` when ci.sh exported it."""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def charmc_binary() -> str:
    b = os.environ.get("CHARMC", "")
    if b:
        return b
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import chain_hash  # noqa: E402
    return os.path.join(ROOT, "build", "chain", "head", chain_hash.chain_hash(chain_hash.HEAD_LEVEL), "charmc")


def command() -> list[str]:
    """argv[0:] of the compiler (`build`, `run`, `test`, ... follow)."""
    b = charmc_binary()
    if not os.path.isfile(b):
        raise RuntimeError(f"no charmc at {b}: build it with `uv run python tests/charmc/build.py`")
    return [b]


def identity() -> str:
    """What a build cache keyed on the compiler should include."""
    return charmc_binary()


if __name__ == "__main__":
    # `python tests/compiler.py`: the charmc binary the tests use (ci.sh)
    print(charmc_binary())
