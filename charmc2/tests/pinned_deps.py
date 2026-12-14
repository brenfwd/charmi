"""The vendored libraries the driver links (`driver/build/toolchain.charmi`, `VENDORS`) name the versions
`third_party/deps.toml` pins: a cache entry is `NAME-VERSION-ARCH-HASH`, so a version that drifts from the
pin would link another build.  Run by `./x next lint`."""
import os
import re
import tomllib
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TOOLCHAIN = os.path.join(REPO, "charmc2", "src", "driver", "build", "toolchain.charmi")
DEPS = os.path.join(REPO, "third_party", "deps.toml")

# The cache entry's name of each dependency the deps table names differently.
ENTRY_NAMES = {"aws-lc": "awslc", "libjpeg-turbo": "libjpeg-turbo", "wamr": "wamr"}


def pinned_versions() -> dict[str, str]:
    """Entry prefix of each dependency in deps.toml, with its version."""
    with open(DEPS, "rb") as f:
        table = tomllib.load(f)
    return {ENTRY_NAMES.get(name, name): dep["version"] for name, dep in table.items() if "version" in dep}


def vendor_entries() -> list[tuple[str, str]]:
    """(name, version) of each `entry: "NAME-VERSION-x86_64-"` of the `VENDORS` table."""
    with open(TOOLCHAIN, encoding="utf-8") as f:
        text = f.read()
    return re.findall(r'entry: "([a-z-]+?)-([0-9][^"]*?)-x86_64-"', text)


class Pinned(unittest.TestCase):
    def test_vendors_use_the_pinned_versions(self) -> None:
        pins = pinned_versions()
        found = vendor_entries()
        self.assertTrue(found)
        for name, version in found:
            self.assertEqual(pins.get(name), version, name)


if __name__ == "__main__":
    unittest.main()
