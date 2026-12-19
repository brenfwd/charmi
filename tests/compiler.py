"""The compiler the test drivers run: `$CHARMI` when set, else this checkout's build/bin/charmi (`./x build`)."""

from __future__ import annotations

import atexit
import os
import shutil
import signal
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def charmi_binary() -> str:
    return os.environ.get("CHARMI", "") or os.path.join(ROOT, "build", "bin", "charmi")


def command() -> list[str]:
    """argv[0:] of the compiler (`build`, `run`, `test`, ... follow)."""
    b = charmi_binary()
    if not os.path.isfile(b):
        raise RuntimeError(f"no charmi at {b}: run ./x build (or set CHARMI)")
    return [b]


def skip_without_charmi(case) -> None:
    """Skips unittest ``case`` when no charmi is built, but fails it under ``CHARMI_REQUIRE_CHARMI=1`` (a run that
    must have one), where a missing charmi is a broken run, not a reason to skip.  For a module that has other
    skips (a ``performance`` test under ``CHARMI_PERF=skip``), where the ``REQUIRES_CHARMI = True`` marker of
    tests/run_tests.py would count those too."""
    if os.path.isfile(charmi_binary()):
        return
    if os.environ.get("CHARMI_REQUIRE_CHARMI", "") == "1":
        case.fail(f"no charmi at {charmi_binary()} (CHARMI_REQUIRE_CHARMI=1)")
    case.skipTest("no charmi built")


def pin_tool_caches() -> None:
    """Name the caller's build-tool caches in the environment before a test points `XDG_CACHE_HOME` elsewhere: the
    LLVM-libc cache (`CHARMI_LLVM_LIBC_CACHE`, which holds Linux, macOS and wasm32 LLVM-libc entries) is a build
    tool, not a compile cache, so it stays `$XDG_CACHE_HOME/charmc/llvm-libc` of the caller, as ci.sh does."""
    xdg = os.environ.get("XDG_CACHE_HOME", "") or os.path.join(os.path.expanduser("~"), ".cache")
    if os.environ.get("CHARMI_LLVM_LIBC_CACHE", "") == "":
        os.environ["CHARMI_LLVM_LIBC_CACHE"] = os.path.join(xdg, "charmc", "llvm-libc")


def share_c_facts(xdg: str) -> None:
    """Point a private ``XDG_CACHE_HOME``'s C-facts cache (``charmi/cheaders``: what charmi's clang probes of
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
    return charmi_binary()


if __name__ == "__main__":
    # `python tests/compiler.py`: the charmi binary the tests use
    print(charmi_binary())
