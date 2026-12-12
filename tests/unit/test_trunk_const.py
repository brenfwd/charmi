"""The trunk's name lives in tools/TRUNK only: no tool, hook, skill or CLAUDE.md spells it out ."""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import trunk  # noqa: E402

SCANNED = ("tools", ".claude", ".agents", "CLAUDE.md", "ci.sh", "x", ".xcli")
# The constant itself and the pinned copy of the x core (its own default base); a line marked `trunk-ok` names both
# the old and the new trunk on purpose.
EXEMPT = ("tools/TRUNK", "tools/xcore/")
# A trunk name used as a ref: `origin/NAME`, `HEAD:NAME`, `heads/NAME`.
REF_USE = re.compile(r"""origin/{n}\b|HEAD:{n}\b|heads/{n}\b""")
# The former trunk name as a quoted word (`main` is also an ordinary identifier in quotes).
LEGACY_QUOTED = re.compile(r"""["']master["']""")


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z", "--", *SCANNED], cwd=ROOT, capture_output=True, check=True).stdout
    return [p for p in out.decode().split("\0") if p and not p.startswith(EXEMPT)]


class TrunkConstTests(unittest.TestCase):
    def test_the_constant_is_one_branch_name(self) -> None:
        self.assertRegex(trunk.TRUNK, r"^[A-Za-z0-9._-]+$")
        self.assertEqual(trunk.ORIGIN_TRUNK, f"origin/{trunk.TRUNK}")

    def test_shell_and_python_read_the_same_value(self) -> None:
        got = subprocess.run(["python3", "-I", os.path.join(ROOT, "tools", "trunk.py")], capture_output=True, text=True)
        self.assertEqual(got.stdout.strip(), trunk.TRUNK)
        sh = subprocess.run(["sh", "-c", f'S={ROOT}/tools/coord; . "$S/trunk.sh"; echo "$ORIGIN_TRUNK"'], capture_output=True, text=True)
        self.assertEqual(sh.stdout.strip(), trunk.ORIGIN_TRUNK)

    def test_xcli_changed_base_is_the_trunk(self) -> None:
        # .xcli/config.toml cannot read tools/TRUNK, so its `[nav] base` is a literal (marked trunk-ok): it must agree.
        import tomllib

        with open(os.path.join(ROOT, ".xcli", "config.toml"), "rb") as f:
            self.assertEqual(tomllib.load(f)["nav"]["base"], trunk.ORIGIN_TRUNK)

    def test_no_file_hard_codes_the_trunk(self) -> None:
        names = {trunk.TRUNK, "master"}
        bad = []
        for path in tracked_files():
            full = os.path.join(ROOT, path)
            if not os.path.isfile(full) or os.path.islink(full):
                continue
            try:
                lines = pathlib.Path(full).read_text(encoding="utf-8").split("\n")
            except UnicodeDecodeError:
                continue
            for n, line in enumerate(lines, 1):
                if "trunk-ok" not in line and (LEGACY_QUOTED.search(line)
                                               or any(re.search(REF_USE.pattern.format(n=re.escape(name)), line) for name in names)):
                    bad.append(f"{path}:{n}: {line.strip()[:100]}")
        self.assertEqual(bad, [], "write the trunk as ORIGIN_TRUNK / $ORIGIN_TRUNK (tools/trunk.py, tools/coord/lib.sh) or origin/<trunk> in prose")


if __name__ == "__main__":
    unittest.main()
