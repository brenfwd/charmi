"""Output size: static hello world and a std.crypto hash program (tests/charmc/size/*.charmi), built at the default
profile and with `--release`, must not grow past their golden sizes (tests/charmc/goldens/output_size.json) by more
than ``TOLERANCE``.  A link's size is deterministic for one toolchain and vendored-library recipe, so this is no
wall-clock test.  The goldens are per host target; another host skips.

    uv run python -m unittest tests.charmc.test_output_size   (CHARMC=path overrides the binary)
    CHARMI_SIZE_GOLDEN_UPDATE=1 ...   rewrites this host's goldens with the measured sizes
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 600.0
TOLERANCE = 0.05
GOLDEN = os.path.join(HERE, "goldens", "output_size.json")
PROGRAMS = ("hello", "sha256")
PROFILES = {"dev": [], "release": ["--release"]}
UPDATE = os.environ.get("CHARMI_SIZE_GOLDEN_UPDATE") == "1"


def host_target() -> str:
    os_name = {"linux": "linux", "darwin": "macos"}.get(sys.platform, sys.platform)
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    return arch + "-" + os_name


def read_goldens() -> dict[str, dict[str, int]]:
    with open(GOLDEN, encoding="utf-8") as f:
        return json.load(f)


def build_size(program: str, flags: list[str], out_dir: str) -> int:
    src = os.path.join(HERE, "size", program + ".charmi")
    out = os.path.join(out_dir, program)
    r = subprocess.run(_compiler.command() + ["build", src, "--static", "-o", out] + flags, capture_output=True,
                       text=True, timeout=TIMEOUT, check=False)
    if r.returncode != 0:
        raise AssertionError("charmc build " + program + " " + " ".join(flags) + " failed:\n" + r.stderr[-3000:])
    return os.path.getsize(out)


class OutputSizeTests(unittest.TestCase):
    def test_static_outputs_do_not_grow(self) -> None:
        try:
            _compiler.command()
        except RuntimeError as e:
            self.skipTest(str(e))
        goldens = read_goldens()
        target = host_target()
        if target not in goldens and not UPDATE:
            self.skipTest("no output-size goldens for " + target)
        want = goldens.get(target, {})
        got: dict[str, int] = {}
        with tempfile.TemporaryDirectory() as tmp:
            for program in PROGRAMS:
                for profile, flags in PROFILES.items():
                    got[program + " " + profile] = build_size(program, flags, tmp)
        if UPDATE:
            goldens[target] = got
            with open(GOLDEN, "w", encoding="utf-8") as f:
                json.dump(goldens, f, indent=2, sort_keys=True)
                f.write("\n")
            return
        grown = [name + ": " + str(size) + " bytes, golden " + str(want[name]) for name, size in sorted(got.items())
                 if name in want and size > want[name] * (1 + TOLERANCE)]
        missing = sorted(set(got) - set(want))
        self.assertEqual(missing, [], "no golden size for these; rerun with CHARMI_SIZE_GOLDEN_UPDATE=1")
        self.assertEqual(grown, [], "output grew more than " + str(int(TOLERANCE * 100)) + "% over "
                         + os.path.relpath(GOLDEN, ROOT) + " (if intended, rerun with CHARMI_SIZE_GOLDEN_UPDATE=1)")


if __name__ == "__main__":
    unittest.main()
