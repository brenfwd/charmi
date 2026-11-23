"""The sampled gate: seeded choice of variants and cache-smoke cases."""

from __future__ import annotations

import shlex
import zlib

from .cases import TestCase


FULL_VARIANTS_EVERY = 8  # --sample-seed: one case in this many is built with every variant flag set


def sample_hash(seed: str, *parts: str) -> int:
    return zlib.crc32("\0".join(((seed,) if seed != "" else ()) + parts).encode("utf-8"))


def sample_variants(case_name: str, flag_sets: list[list[str]], seed: str) -> list[list[str]]:
    """The flag sets ``case_name`` is built with under ``--sample-seed``: every FULL_VARIANTS_EVERYth case (by
    a hash of the seed and its name) gets all of ``flag_sets``, the others one, so each set is still exercised
    on about a fifth of the corpus and the sets a case gets change with the seed."""
    if sample_hash(seed, case_name, "all") % FULL_VARIANTS_EVERY == 0:
        return flag_sets
    return [flag_sets[sample_hash(seed, case_name) % len(flag_sets)]]


def select_cache_smoke(cases: list[TestCase], seed: str = "") -> list[TestCase]:
    """Deterministic ~32-case representative sample across single/multi run, reject, and test cases (D-2485);
    a non-empty ``seed`` (--sample-seed) rotates which cases of each kind are picked."""
    quotas = {
        ("run", False): 12,
        ("run", True): 4,
        ("reject", False): 8,
        ("reject", True): 2,
        ("test", False): 5,
        ("test", True): 1,
    }
    picked: set[str] = set()
    for key, limit in quotas.items():
        bucket = [c for c in cases if (c.kind, c.multi) == key]
        bucket.sort(key=lambda c: (sample_hash(seed, c.name), c.name))
        for c in bucket[:limit]:
            picked.add(c.name)
    return [c for c in cases if c.name in picked]


def parse_flag_sets(text: str) -> list[list[str]]:
    return [shlex.split(part) for part in text.split(";")]
