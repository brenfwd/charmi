"""`charmi package` with several programs (`[[bin]]`), every format, from the outside.

The fixture package `greet` ships the client `greet` and the daemon `greetd`, which alone declares a service:

* the tarball, .deb, .rpm and image carry both programs in `bin/`, a man page and completions for each;
* only `greetd` gets a unit (and its secrets file); the .deb and .rpm scriptlets enable that unit alone;
* the brew formula installs both programs and runs the daemon as its service;
* the OCI entrypoint is the program with a service, or `[package.dist] entrypoint`;
* a `[package.service]` with no program named like the package, a missing `--prebuilt` and a real build of
  several programs are refused with help.

    uv run python -m unittest tests.charmc.test_package_bins   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import gzip
import os
import io
import subprocess
import sys
import tarfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_package_cmd import (  # noqa: E402
    EPOCH, MANIFEST, TARGET, TIMEOUT, TOP, PackageCase, ar_members, slurp, static_elf, tar_of)
from tests.charmc.test_package_oci import OciCase  # noqa: E402
from tests.charmc.test_package_rpm import TAGS, cpio_entries, parse  # noqa: E402

DAEMON_ELF = static_elf() + b"daemon"
URL = "https://example.com/greet/v{version}/{archive}"
BINS = (
    '[[bin]]\nname = "greet"\n\n'
    '[[bin]]\nname = "greetd"\nservice = { kind = "notify", user = "root", listen = "0.0.0.0:8737" }\n'
)
MANIFEST_BINS = (
    MANIFEST + 'description = "Say hello"\nhomepage = "https://example.com/greet"\n'
    'authors = ["Ada <ada@example.com>"]\n' + BINS +
    f'\n[package.dist]\nformats = ["deb", "rpm", "brew", "oci"]\nurl = "{URL}"\n'
)
PAGES = {
    "share/man/man1/greetd.1": ".TH GREETD 1\n",
    "share/bash-completion/completions/greet": "_greet() { :; }\n",
    "share/bash-completion/completions/greetd": "_greetd() { :; }\n",
    "share/zsh/site-functions/_greet": "#compdef greet\n",
    "share/zsh/site-functions/_greetd": "#compdef greetd\n",
}
ARTIFACTS = [
    "bin/greet", "bin/greetd", "share/man/man1/greet.1", "share/man/man1/greetd.1",
    "share/bash-completion/completions/greet", "share/bash-completion/completions/greetd",
    "share/zsh/site-functions/_greet", "share/zsh/site-functions/_greetd",
]


class BinsCase(OciCase):
    def setUp(self) -> None:
        super().setUp()
        self.daemon = os.path.join(self.tmp, "greetd.elf")
        with open(self.daemon, "wb") as f:
            f.write(DAEMON_ELF)

    def project(self, name: str, manifest: str = MANIFEST_BINS) -> str:
        root = super().project(name, manifest)
        for rel, text in PAGES.items():
            path = os.path.join(root, "target/release/artifacts", rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
        return root

    def package_bins(self, root: str, *args: str, prebuilt: list[str] | None = None) -> subprocess.CompletedProcess:
        specs = prebuilt if prebuilt is not None else [f"greet={self.elf}", f"greetd={self.daemon}"]
        argv = [*_compiler.command(), "package", "--target", TARGET]
        for s in specs:
            argv += ["--prebuilt", s]
        env = {**os.environ, "HOME": self.tmp, "SOURCE_DATE_EPOCH": EPOCH}
        return subprocess.run([*argv, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=TIMEOUT)

    def built(self, name: str = "bins", manifest: str = MANIFEST_BINS) -> str:
        root = self.project(name, manifest)
        r = self.package_bins(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        return root


class TarballTest(BinsCase):
    def test_both_programs_pages_and_completions_one_unit(self) -> None:
        root = self.built()
        with tarfile.open(self.archive(root)) as t:
            names = t.getnames()
            self.assertEqual(t.extractfile(TOP + "/bin/greet").read(), static_elf())
            self.assertEqual(t.extractfile(TOP + "/bin/greetd").read(), DAEMON_ELF)
        for rel in ARTIFACTS:
            self.assertIn(f"{TOP}/{rel}", names)
        self.assertIn(f"{TOP}/lib/systemd/system/greetd.service", names)
        self.assertIn(f"{TOP}/etc/greetd/greetd.env", names)
        self.assertNotIn(f"{TOP}/lib/systemd/system/greet.service", names)
        self.assertNotIn(f"{TOP}/etc/greet/greet.env", names)

    def test_a_unit_is_the_programs_own(self) -> None:
        root = self.built()
        with tarfile.open(self.archive(root)) as t:
            unit = t.extractfile(f"{TOP}/lib/systemd/system/greetd.service").read().decode()
        self.assertIn("Type=notify\nExecStart=/usr/bin/greetd\n", unit)
        self.assertIn("EnvironmentFile=-/etc/greetd/greetd.env\n", unit)
        self.assertNotIn("User=", unit, "user = root")

    def test_the_package_shorthand_belongs_to_the_program_named_like_it(self) -> None:
        text = MANIFEST_BINS.replace(' service = { kind = "notify", user = "root", listen = "0.0.0.0:8737" }', "")
        text = text.replace('name = "greetd"\nservice = { kind = "notify", user = "root", listen = "0.0.0.0:8737" }\n',
                            'name = "greetd"\n')
        text = text.replace('[package.dist]', '[package.service]\nkind = "notify"\n\n[package.dist]', 1)
        root = self.built("short", text)
        with tarfile.open(self.archive(root)) as t:
            names = t.getnames()
        self.assertIn(f"{TOP}/lib/systemd/system/greet.service", names)
        self.assertNotIn(f"{TOP}/lib/systemd/system/greetd.service", names)


class DebRpmTest(BinsCase):
    def test_deb_carries_both_programs_and_enables_the_daemon_alone(self) -> None:
        root = self.built()
        members = ar_members(slurp(os.path.join(root, "target/package/greet_1.2.0_amd64.deb"), "rb"))
        with tar_of(members[2][1]) as t:
            names = t.getnames()
            self.assertEqual(t.extractfile("./usr/bin/greetd").read(), DAEMON_ELF)
            self.assertEqual(gzip.decompress(t.extractfile("./usr/share/man/man1/greetd.1.gz").read()),
                             b".TH GREETD 1\n")
        for rel in ARTIFACTS:
            gz = ".gz" if "man1" in rel else ""
            deb_rel = rel.replace("zsh/site-functions", "zsh/vendor-completions")  # Debian's zsh directory
            self.assertIn(f"./usr/{deb_rel}{gz}", names)
        self.assertIn("./usr/lib/systemd/system/greetd.service", names)
        self.assertNotIn("./usr/lib/systemd/system/greet.service", names)
        with tar_of(members[1][1]) as t:
            post = t.extractfile("./postinst").read().decode()
        self.assertIn("'greetd.service'", post)
        self.assertNotIn("'greet.service'", post)

    def test_rpm_carries_both_programs_and_enables_the_daemon_alone(self) -> None:
        root = self.built()
        _, h, payload = parse(slurp(os.path.join(root, "target/package/greet-1.2.0-1.x86_64.rpm"), "rb"))
        dirs, ix, bases = h[TAGS["DIRNAMES"]], h[TAGS["DIRINDEXES"]], h[TAGS["BASENAMES"]]
        paths = [dirs[i] + b for i, b in zip(ix, bases)]
        for rel in ARTIFACTS:
            self.assertIn(f"/usr/{rel}", paths)
        self.assertIn("/usr/lib/systemd/system/greetd.service", paths)
        self.assertNotIn("/usr/lib/systemd/system/greet.service", paths)
        self.assertIn("systemctl enable --now 'greetd.service'", h[TAGS["POSTIN"]])
        self.assertNotIn("'greet.service'", h[TAGS["POSTIN"]])
        bodies = {e[0]: e[2] for e in cpio_entries(gzip.decompress(payload))}
        self.assertEqual(bodies["./usr/bin/greetd"], DAEMON_ELF)


class BrewTest(BinsCase):
    def test_formula_installs_both_programs_and_runs_the_daemon(self) -> None:
        root = self.built()
        text = slurp(os.path.join(root, "target/package/greet.rb"))
        self.assertIn('    bin.install "bin/greet"\n    bin.install "bin/greetd"\n', text)
        self.assertIn('    run [opt_bin/"greetd"]\n', text)
        self.assertIn('    assert_predicate bin/"greet", :executable?\n    assert_predicate bin/"greetd", :executable?\n',
                      text)
        self.assertIn('    bash_completion.install "share/bash-completion/completions/greet"\n', text)


class OciTest(BinsCase):
    def test_entrypoint_is_the_program_with_a_service(self) -> None:
        root = self.built()
        _, config, layer = self.image(root)
        self.assertEqual(config["config"]["Entrypoint"], ["/usr/bin/greetd"])
        self.assertEqual(config["config"]["ExposedPorts"], {"8737/tcp": {}})
        with tarfile.open(fileobj=io.BytesIO(layer)) as t:
            names = t.getnames()
        for want in ("./usr/bin/greet", "./usr/bin/greetd", "./usr/share/man/man1/greet.1.gz",
                     "./usr/share/man/man1/greetd.1.gz", "./usr/lib/systemd/system/greetd.service"):
            self.assertIn(want, names)

    def test_dist_entrypoint_picks_the_client(self) -> None:
        text = MANIFEST_BINS.replace('formats = ["deb", "rpm", "brew", "oci"]',
                                     'formats = ["oci"]\nentrypoint = "greet"')
        root = self.built("client", text)
        self.assertEqual(self.image(root)[1]["config"]["Entrypoint"], ["/usr/bin/greet"])


class RefusalTest(BinsCase):
    def refused(self, manifest: str, *, prebuilt: list[str] | None = None, want: str) -> None:
        root = self.project("bad", manifest)
        r = self.package_bins(root, prebuilt=prebuilt)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn(want, r.stderr)
        self.assertIn("help:", r.stderr)

    def test_shorthand_without_a_program_named_like_the_package(self) -> None:
        text = MANIFEST_BINS.replace('name = "greet"\n\n', 'name = "hello"\n\n') + "\n[package.service]\n"
        self.refused(text, want="`[package.service]` has no program")

    def test_a_program_without_its_prebuilt_binary(self) -> None:
        self.refused(MANIFEST_BINS, prebuilt=[f"greet={self.elf}"], want="no --prebuilt for the program greetd")

    def test_a_real_build_of_several_programs_is_not_written_yet(self) -> None:
        self.refused(MANIFEST_BINS, prebuilt=[], want="building the programs of a `[[bin]]` package is not written yet")

    def test_two_programs_with_one_name(self) -> None:
        self.refused(MANIFEST_BINS.replace('name = "greetd"', 'name = "greet"'), want="two `[[bin]]` entries are named")

    def test_a_bad_unit_value_names_its_program(self) -> None:
        self.refused(MANIFEST_BINS.replace('kind = "notify"', 'kind = "bogus"'), want="the service of the program `greetd`")


if __name__ == "__main__":
    unittest.main()
