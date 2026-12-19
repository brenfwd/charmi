"""The front-end fuzzer (tools/fuzz/front.py, docs/tooling.md): a seeded smoke campaign of 30 (quick tier) or 100 mutated inputs
must pass every oracle (no crash, no internal error, no hang of `charmi check`, `fmt` idempotent and
diagnostics-preserving, the language server alive), and the fuzzer's own parts are deterministic.

    ./x test tests.unit.test_fuzz_front   (CHARMI=path overrides the compiler)
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from tests.unit.gaps import gap
from tests import compiler  # noqa: E402
from tools.fuzz import front  # noqa: E402

SEED = 20261116
# The quick tier (CHARMI_QUICK=1, the smoke) runs a shorter campaign; the full tier runs 100 inputs.
COUNT = 30 if os.environ.get("CHARMI_QUICK", "") == "1" else 100

class ChildLimitTests(unittest.TestCase):
    def test_a_child_starts_under_the_limits(self):
        # macOS refused the RLIMIT_AS cap, so every child failed in preexec_fn (2026-11-17).
        r = front.run([sys.executable, "-c", "print(7)"])
        self.assertEqual((r.status, r.out), (0, "7\n"))

    def test_a_child_may_reserve_address_space(self):
        # A static charmi's Scudo reserves ~180 GiB (PROT_NONE) up front; under the old RLIMIT_AS cap it
        # aborted with "internal map failure" (signal 6) on every input (2026-11-17).
        reserve = ("import mmap; m = mmap.mmap(-1, 180 << 30, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS, prot=0);"
                   " print(7)")
        r = front.run([sys.executable, "-c", reserve])
        self.assertEqual((r.status, r.out), (0, "7\n"), r.err)

class GeneratorTests(unittest.TestCase):
    def test_inputs_are_a_function_of_seed_and_index(self):
        corpus = front.load_corpus()
        self.assertGreater(len(corpus), 100)
        a = [front.generate(SEED, n, corpus) for n in range(20)]
        b = [front.generate(SEED, n, corpus) for n in range(20)]
        self.assertEqual(a, b)
        self.assertNotEqual(a, [front.generate(SEED + 1, n, corpus) for n in range(20)])

    def test_tokens_round_trip(self):
        for _path, text in front.load_corpus()[:50]:
            self.assertEqual("".join(front.tokenize(text)), text)

    def test_ddmin_finds_the_minimal_sublist(self):
        items = [str(i) for i in range(40)]
        self.assertEqual(front.ddmin(items, lambda xs: "7" in xs and "31" in xs), ["7", "31"])

    def test_signature_ignores_numbers_and_names(self):
        a = front.Finding("check", "internal", "error[I0001]: bad span 12..40 for `foo` in /tmp/a/b.charmi")
        b = front.Finding("check", "internal", "error[I0001]: bad span 3..9 for `bar` in /x/y.charmi")
        self.assertEqual(a.signature, b.signature)


class HangTests(unittest.TestCase):
    def test_a_server_that_never_answers_is_reported_as_a_hang(self):
        # A fake `charmi lsp --stdio` that reads stdin and never replies: only the hang timeout ends the wait.
        fake = tempfile.mkdtemp(prefix="fuzz-front-fake-")
        try:
            path = os.path.join(fake, "charmi")
            with open(path, "w") as f:
                f.write("#!/bin/sh\ncat >/dev/null\n")
            os.chmod(path, 0o755)
            err = front.Lsp(path, timeout=1.0).probe("fn main() {}\n")
            self.assertEqual(err[0], "timeout", err)
        finally:
            shutil.rmtree(fake, ignore_errors=True)

    def test_a_child_that_hangs_is_a_timeout_crash(self):
        r = front.run([sys.executable, "-c", "import time; time.sleep(60)"], timeout=1.0)
        self.assertEqual(front.crash_kind(r), "timeout")


class SmokeCampaignTests(unittest.TestCase):
    @gap("compiler/src/sema/TODO.md", "ICE: closure: an undeclared parameter")
    def test_seeded_campaign_has_no_findings(self):
        binary = compiler.command()[0]
        out = tempfile.mkdtemp(prefix="fuzz-front-")
        try:
            cc = front.Charmi(binary, os.path.join(out, "scratch"))
            camp = front.Campaign(SEED, COUNT, os.path.join(out, "findings"), shrink=False)
            found = camp.run(cc, front.load_corpus(), log=lambda *a, **k: None)
            self.assertEqual({sig: info["index"] for sig, info in found.items()}, {},
                             f"replay one with: uv run python tools/fuzz/front.py --seed {SEED} --print INDEX")
            # The campaign reached every oracle: some inputs were formatted, some rejected.
            self.assertGreater(camp.stats.get("formatted", 0), 0, camp.stats)
            self.assertGreater(camp.stats.get("checked with errors", 0), 0, camp.stats)
        finally:
            shutil.rmtree(out, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
