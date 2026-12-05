"""The compiler the test drivers run: `$CHARMC` when ci.sh exported it, else HEAD's charmc
as the wasm route builds it (`uv run python tests/charmc/wasm_build.py`: the checked-in wasm seed's stage 1, then
HEAD; cached host-wide by the hash of charmc/, std/, the level and the seed's manifest).  The wasm seed is the only
seed (docs/bootstrap.md)."""

from __future__ import annotations

import atexit
import os
import shutil
import signal
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _chain_hash():  # tools/chain_hash.py, which is not a package
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import chain_hash  # noqa: E402
    return chain_hash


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
    return "uv run python tests/charmc/wasm_build.py"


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
    wasm = wasm_local_binary()
    dev = os.path.join(ROOT, "build", "dev", "charmc")  # `./x q dev`
    return wasm if os.path.isfile(wasm) or not os.path.isfile(dev) else dev


def command() -> list[str]:
    """argv[0:] of the compiler (`build`, `run`, `test`, ... follow)."""
    b = charmc_binary()
    if not os.path.isfile(b):
        raise RuntimeError(f"no charmc at {b}: set CHARMC or run ./x dev (or build it with `{build_command()}`)")
    return [b]


def skip_without_charmc(case) -> None:
    """Skips unittest ``case`` when no charmc is built, but fails it under the gate (``CHARMI_REQUIRE_CHARMC=1``,
    tools/coord/gate.sh), where a missing charmc is a broken run, not a reason to skip.  For a module that has other
    skips (a ``performance`` test under ``CHARMI_PERF=skip``), where the ``REQUIRES_CHARMC = True`` marker of
    tests/run_tests.py would count those too."""
    if os.path.isfile(charmc_binary()):
        return
    if os.environ.get("CHARMI_REQUIRE_CHARMC", "") == "1":
        case.fail(f"no charmc at {charmc_binary()} (CHARMI_REQUIRE_CHARMC=1)")
    case.skipTest("no charmc built")


def pin_tool_caches() -> None:
    """Name the caller's build-tool caches in the environment before a test points `XDG_CACHE_HOME` elsewhere: the
    LLVM-libc of static builds (`CHARMI_LLVM_LIBC_CACHE`) and the WASI SDK (`CHARMI_WASI_SDK`) are
    build tools, not compile caches, so they stay `$XDG_CACHE_HOME/charmc/...` of the caller, as ci.sh does."""
    xdg = os.environ.get("XDG_CACHE_HOME", "") or os.path.join(os.path.expanduser("~"), ".cache")
    for var, sub in (("CHARMI_LLVM_LIBC_CACHE", "llvm-libc"), ("CHARMI_WASI_SDK", "wasi-sdk")):
        if os.environ.get(var, "") == "":
            os.environ[var] = os.path.join(xdg, "charmc", sub)


def share_c_facts(xdg: str) -> None:
    """Point a private ``XDG_CACHE_HOME``'s C-facts cache (``charmi/cheaders``: what charmc's clang probes of
    errno, `struct stat` and the like found) at one directory kept below the real home, so a cold build cache
    in a test does not run clang about ten times again.  Safe to share: every entry's key names the compiler,
    its stamp and the include directories it read.  A no-op where that directory cannot be made."""
    shared = os.path.join(os.path.expanduser("~"), ".cache", "charmi-ci", "cheaders")
    link = os.path.join(xdg, "charmi", "cheaders")
    try:
        os.makedirs(shared, exist_ok=True)
        os.makedirs(os.path.dirname(link), exist_ok=True)
        if not os.path.lexists(link):
            os.symlink(shared, link)
    except OSError:
        pass


def pid_alive(pid: int) -> bool:
    """Whether process ``pid`` exists (signal 0: no /proc on macOS, where every pid would read as dead)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # another user's process
        return True
    return True


def private_tmpdir(prefix: str) -> str:
    """A per-run directory under ``~/.cache/charmi-tmp`` (not the 15G tmpfs /tmp), named ``PREFIX<pid>-...``, removed
    at exit, on SIGTERM/SIGINT, and by the next run once its pid is dead (a SIGKILLed run cannot clean up itself)."""
    root = os.environ.get("CHARMI_TMP_ROOT") or os.path.join(os.path.expanduser("~"), ".cache", "charmi-tmp")
    os.makedirs(root, exist_ok=True)
    for name in os.listdir(root):
        pid = name[len(prefix):].split("-")[0]
        if name.startswith(prefix) and pid.isdigit() and not pid_alive(int(pid)):
            shutil.rmtree(os.path.join(root, name), ignore_errors=True)
    path = tempfile.mkdtemp(prefix=f"{prefix}{os.getpid()}-", dir=root)
    atexit.register(shutil.rmtree, path, True)
    for sig in (signal.SIGTERM, signal.SIGINT):
        previous = signal.getsignal(sig)

        def handler(num, frame, previous=previous):
            shutil.rmtree(path, ignore_errors=True)
            signal.signal(num, previous if callable(previous) else signal.SIG_DFL)
            os.kill(os.getpid(), num)

        signal.signal(sig, handler)
    return path


def use_private_tmp(prefix: str) -> None:
    """Point this process's temp files (and every child's, through ``TMPDIR``) at a per-run dir, so a test that
    makes a temp dir leaks nothing in /tmp when killed.  A process under a parent that did this keeps the parent's."""
    if os.environ.get("CHARMI_PRIVATE_TMP", "") != "":
        tempfile.tempdir = os.environ["TMPDIR"]
        return
    path = os.path.join(private_tmpdir(prefix), "tmp")
    os.makedirs(path)
    os.environ["TMPDIR"] = os.environ["CHARMI_PRIVATE_TMP"] = tempfile.tempdir = path


def identity() -> str:
    """What a build cache keyed on the compiler should include."""
    return charmc_binary()


if __name__ == "__main__":
    # `python tests/compiler.py`: the charmc binary the tests use (ci.sh)
    print(charmc_binary())
