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

The performance tests time the compiler, so the full ``./ci.sh`` keeps them
out of its parallel stages, where CPU contention makes them fail spuriously:
its unit stage runs with ``CHARMI_PERF=skip``, which skips them (with a
reason), and after every parallel stage has finished a serial
``performance`` stage runs ``tests/run_tests.py --perf``, which runs only
the performance-marked tests (found by their ``charmi_tier`` attribute,
``performance_ids``), one process at a time.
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


def perf_skipped() -> bool:
    """True under ``CHARMI_PERF=skip`` (./ci.sh's parallel unit stage)."""
    return os.environ.get("CHARMI_PERF", "") == "skip"


def full_tier(kind: str) -> Callable[[T], T]:
    """A decorator (test method or class): skipped by the quick tier, and a
    performance test also under ``CHARMI_PERF=skip``."""
    def mark(obj: T) -> T:
        setattr(obj, "charmi_tier", kind)
        obj = unittest.skipIf(quick_tier(), f"{kind} test: full tier only (./ci.sh, not --quick)")(obj)
        if kind == "performance":
            obj = unittest.skipIf(perf_skipped(),
                                  "performance test: CHARMI_PERF=skip (./ci.sh runs it in its serial "
                                  "performance stage)")(obj)
        return obj
    return mark


def tier_of(test: unittest.TestCase) -> str | None:
    """The ``full_tier`` kind of a loaded test: its method's, else its class's."""
    method = getattr(type(test), test._testMethodName, None)
    kind = getattr(method, "charmi_tier", None)
    if kind is None:
        kind = getattr(type(test), "charmi_tier", None)
    return kind if isinstance(kind, str) else None


def performance_ids(suite: unittest.TestSuite) -> list[str]:
    """The ids of the performance-marked tests of a loaded suite, in order."""
    out: list[str] = []
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            out.extend(performance_ids(t))
        elif isinstance(t, unittest.TestCase) and tier_of(t) == "performance":
            out.append(t.id())
    return out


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
