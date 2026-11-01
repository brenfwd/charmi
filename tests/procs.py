"""A process pool for the corpus-wide tests (tests/unit, tests/lsp).

A test that checks every corpus program one after another is the longest
single job of ./ci.sh; ``each_result`` lets it compute the per-program part
in worker processes while it keeps its loop, its ``subTest``\\ s and its
assertions in the test process, in the same order::

    for path, get in each_result(check_one, paths):
        with self.subTest(path=path):
            got, want = get()      # raises what check_one raised
            self.assertEqual(got, want)

``fn`` must be a module-level function and the items and results
picklable.  ``CHARMI_TEST_PROCS`` sets the number of workers (default
min(4, CPUs)); 1 runs ``fn`` in the test process itself, lazily, exactly as
a plain loop would.

``corpus_wide`` and ``performance`` mark the tests that only the full tier
runs: ``./ci.sh --quick`` sets ``CHARMI_QUICK=1``, which skips them (each
skip names the tier); every other run, ``./ci.sh`` included, runs them.
"""

from __future__ import annotations

import functools
import multiprocessing
import os
import unittest
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from typing import TypeVar

T = TypeVar("T")
R = TypeVar("R")


def quick_tier() -> bool:
    """True under ``./ci.sh --quick`` (``CHARMI_QUICK=1``)."""
    return os.environ.get("CHARMI_QUICK", "") == "1"


def full_tier(kind: str) -> Callable[[T], T]:
    """A decorator (test method or class): skipped by the quick tier."""
    def mark(obj: T) -> T:
        setattr(obj, "charmi_tier", kind)
        return unittest.skipIf(quick_tier(), f"{kind} test: full tier only (./ci.sh, not --quick)")(obj)
    return mark


# A test over the whole corpus (every program, or every file).
corpus_wide = full_tier("corpus-wide")
# A test that measures time (a budget or a scaling bound).
performance = full_tier("performance")


def workers() -> int:
    raw = os.environ.get("CHARMI_TEST_PROCS", "").strip()
    try:
        n = int(raw)
    except ValueError:
        n = 0
    if n > 0:
        return n
    return max(1, min(4, os.cpu_count() or 1))


def each_result(fn: Callable[[T], R], items: list[T]) -> Iterator[tuple[T, Callable[[], R]]]:
    """(item, get) per item, in order; ``get()`` returns ``fn(item)``."""
    n = min(workers(), len(items))
    if n <= 1:
        for item in items:
            yield item, functools.partial(fn, item)
        return
    # spawn, not fork: the test process may hold LLVM state and threads.
    pool = ProcessPoolExecutor(max_workers=n, mp_context=multiprocessing.get_context("spawn"))
    try:
        futures = [pool.submit(fn, item) for item in items]
        for item, fut in zip(items, futures):
            yield item, fut.result
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
