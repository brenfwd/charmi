"""The compiler the test drivers run (decisions D-1374, D-1951): `$CHARMC` when ci.sh exported it, else HEAD's charmc
as the wasm route builds it (`uv run python tests/charmc/wasm_build.py`: the checked-in wasm seed's stage 1, then
HEAD; cached host-wide by the hash of charmc/, std/, the level and the seed's manifest), or, with
CHARMI_HEAD_ROUTE=chain (the default on macOS), as the Python-rooted chain builds it (`uv run python
tests/charmc/build.py`, the audit path)."""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _chain_hash():  # scripts/chain_hash.py, which is not a package
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import chain_hash  # noqa: E402
    return chain_hash


def route() -> str:
    """`wasm` (the default) or `chain`.  macOS takes the chain: charmc's charmi.toml asks for the GNU-only
    `--build-id=none`, which only scripts/bootstrap_chain.sh takes out for ld64."""
    r = os.environ.get("CHARMI_HEAD_ROUTE", "")
    if r in ("wasm", "chain"):
        return r
    return "chain" if sys.platform == "darwin" else "wasm"


def chain_binary() -> str:
    """HEAD's charmc as scripts/bootstrap_chain.sh builds it (tests/charmc/build.py)."""
    ch = _chain_hash()
    return os.path.join(ROOT, "build", "chain", "head", ch.chain_hash(ch.HEAD_LEVEL), "charmc")


def wasm_head_dir() -> str:
    """Where the wasm route keeps HEAD's charmc, one directory per key, shared by every checkout on the host."""
    d = os.environ.get("CHARMI_WASM_HEAD", "")
    if d:
        return d
    cache = os.environ.get("XDG_CACHE_HOME", "") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(cache, "charmi-chain", "wasm-head")


def wasm_binary() -> str:
    """HEAD's charmc as the wasm route builds it (tests/charmc/wasm_build.py)."""
    ch = _chain_hash()
    return os.path.join(wasm_head_dir(), ch.wasm_head_hash(ch.HEAD_LEVEL), "charmc")


def build_command() -> str:
    """The command that builds charmc_binary()."""
    return "uv run python tests/charmc/" + ("wasm_build.py" if route() == "wasm" else "build.py")


def wasm_local_binary() -> str:
    """This checkout's link to wasm_binary() (tests/charmc/wasm_build.py places it): charmc finds the std above its
    own executable (driver.default_stdlib), so the binary the tests run lives in the checkout, whose std it then
    uses; the shared one in wasm_head_dir() has no std beside it."""
    ch = _chain_hash()
    return os.path.join(ROOT, "build", "wasm-bin", ch.wasm_head_hash(ch.HEAD_LEVEL), "charmc")


def charmc_binary() -> str:
    b = os.environ.get("CHARMC", "")
    if b:
        return b
    return wasm_local_binary() if route() == "wasm" else chain_binary()


def command() -> list[str]:
    """argv[0:] of the compiler (`build`, `run`, `test`, ... follow)."""
    b = charmc_binary()
    if not os.path.isfile(b):
        raise RuntimeError(f"no charmc at {b}: build it with `{build_command()}`")
    return [b]


def identity() -> str:
    """What a build cache keyed on the compiler should include."""
    return charmc_binary()


if __name__ == "__main__":
    # `python tests/compiler.py`: the charmc binary the tests use (ci.sh)
    print(charmc_binary())
