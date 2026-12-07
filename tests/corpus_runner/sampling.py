"""The sampled gate: seeded choice of variants and cache-smoke cases."""

from __future__ import annotations

import os
import shlex
import subprocess
import zlib

from .cases import TestCase
from .constants import ROOT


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


def parse_shard(text: str) -> tuple[int, int]:
    """``K/N`` -> (K, N), 1 <= K <= N."""
    k, _, n = text.partition("/")
    if not (k.isdigit() and n.isdigit() and 1 <= int(k) <= int(n)):
        raise ValueError(f"--shard wants K/N with 1 <= K <= N, got {text!r}")
    return int(k), int(n)


def select_shard(cases: list[TestCase], shard: tuple[int, int]) -> list[TestCase]:
    """The cases of shard K of N: a stable hash of the case's path (not the seed), so the N shards partition the corpus."""
    k, n = shard
    return [c for c in cases if sample_hash("", c.name) % n == k - 1]


def select_cache_smoke(cases: list[TestCase], seed: str = "", touched: list[TestCase] | None = None) -> list[TestCase]:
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
    picked: set[str] = {c.name for c in touched or []}
    for key, limit in quotas.items():
        bucket = [c for c in cases if (c.kind, c.multi) == key]
        bucket.sort(key=lambda c: (sample_hash(seed, c.name), c.name))
        for c in bucket[:limit]:
            picked.add(c.name)
    return [c for c in cases if c.name in picked]


def changed_paths(since: str) -> set[str]:
    """Repository-relative paths changed between ``since`` and the working tree (empty when git cannot say)."""
    out = subprocess.run(["git", "diff", "--name-only", since], cwd=ROOT, capture_output=True, text=True)
    return set(out.stdout.split()) if out.returncode == 0 else set()


def touched_cases(cases: list[TestCase], paths: set[str]) -> list[TestCase]:
    """The cases whose source file (or, for a package case, any file under its directory) is in ``paths``."""
    def rel(p: str) -> str:
        return os.path.relpath(p, ROOT).replace(os.sep, "/")
    out = []
    for c in cases:
        if c.multi:
            prefix = rel(c.root) + "/"
            hit = any(p.startswith(prefix) for p in paths)
        else:
            hit = rel(c.path) in paths
        if hit:
            out.append(c)
    return out


def select_rotation(cases: list[TestCase], seed: str, every: int, touched: list[TestCase]) -> list[TestCase]:
    """One case in ``every`` (by a hash of ``seed`` and its name, so the picks rotate with the seed) plus every
    case in ``touched``: what ``--cache-twice`` judges when it is sampled."""
    keep = {c.name for c in touched}
    return [c for c in cases if c.name in keep or sample_hash(seed, c.name, "cache") % every == 0]


def parse_flag_sets(text: str) -> list[list[str]]:
    return [shlex.split(part) for part in text.split(";")]
