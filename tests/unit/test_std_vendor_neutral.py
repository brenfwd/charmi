"""std is vendor-neutral: no mention of Tailscale under std/ or docs/std/ (support lives in pkg/web)."""

from __future__ import annotations

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCANNED = ("std", "docs/std")
WORD = "tailscale"


def mentions() -> list[str]:
    hits = []
    for top in SCANNED:
        for dirpath, _, names in os.walk(os.path.join(ROOT, top)):
            for name in names:
                path = os.path.join(dirpath, name)
                with open(path, encoding="utf-8", errors="replace") as f:
                    hits += [f"{os.path.relpath(path, ROOT)}:{n}" for n, line in enumerate(f, 1) if WORD in line.lower()]
    return sorted(hits)


class StdVendorNeutralTests(unittest.TestCase):
    def test_std_never_mentions_tailscale(self) -> None:
        self.assertEqual(
            mentions(), [], "std is vendor-neutral; Tailscale support lives in pkg/web (move the text to pkg/web/docs)"
        )


if __name__ == "__main__":
    unittest.main()
