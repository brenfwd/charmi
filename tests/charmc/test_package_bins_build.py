"""Several programs of one package built from source (12o-11): `build --bin/--bins`, `run --bin`, `src/bin/`
discovery, the choice errors K0006 / K0007, and `charmi package` building every program itself, with a SEE ALSO in
each man page and the shared `PACKAGE(7)`.

    uv run python -m unittest tests.charmc.test_package_bins_build   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_package_cmd import EPOCH, TARGET, TIMEOUT  # noqa: E402

PROGRAM = """import std.cli
import std.io

@cli.app("The {name}.")
const Args = struct {{
    @cli.arg("Say it loudly", no_file) pub loud: bool,
}}

pub fn main(env: Env) !void {{
    defer env.finish()
    let app = cli.parse(Args, &env)
    defer app.deinit()
    io.println(&mut env.stdout(), "I am {name}")
}}
"""
MANIFEST = (
    '[package]\nname = "greet"\nversion = "1.0.0"\ndescription = "Say hello"\nlicense = "MIT"\n\n'
    '[[bin]]\nname = "greet"\n\n[[bin]]\nname = "greetd"\nmain = "daemon"\n'
)


class BinsBuildCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-bins-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = os.path.join(self.tmp, "greet")
        self.write("charmi.toml", MANIFEST)
        self.write("LICENSE", "MIT\n")
        self.write("src/bin/greet.charmi", PROGRAM.format(name="client"))
        self.write("src/daemon.charmi", PROGRAM.format(name="daemon"))

    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def charmi(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "HOME": os.environ.get("HOME", self.tmp), "SOURCE_DATE_EPOCH": EPOCH}
        return subprocess.run([*_compiler.command(), *args], cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=TIMEOUT)


class BuildTest(BinsBuildCase):
    def test_run_a_program_by_name(self) -> None:
        r = self.charmi("run", "--bin", "greetd")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "I am daemon\n")
        r = self.charmi("run", "--bin", "greet")
        self.assertEqual(r.stdout, "I am client\n")

    def test_bins_builds_each_program_to_its_own_file(self) -> None:
        r = self.charmi("build", "--bins")
        self.assertEqual(r.returncode, 0, r.stderr)
        for name, who in (("greet", "client"), ("greetd", "daemon")):
            out = subprocess.run([os.path.join(self.root, "target/dev", name)], capture_output=True, text=True,
                                 timeout=TIMEOUT)
            self.assertEqual(out.stdout, f"I am {who}\n")

    def test_several_programs_and_no_choice_is_K0006_listing_them(self) -> None:
        for command in ("run", "build"):
            r = self.charmi(command)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("K0006", r.stderr)
            self.assertIn("greet, greetd", r.stderr)
            self.assertIn("--bin NAME", r.stderr)

    def test_an_unknown_program_is_K0007_listing_the_programs(self) -> None:
        r = self.charmi("build", "--bin", "nope")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("K0007", r.stderr)
        self.assertIn("the package has no program `nope`", r.stderr)
        self.assertIn("greet, greetd", r.stderr)
        self.assertIn("help:", r.stderr)

    def test_files_of_src_bin_with_a_main_are_programs(self) -> None:
        """No `[[bin]]`: the package's own program plus each `src/bin/*.charmi` with a `main`."""
        self.write("charmi.toml", MANIFEST.split("[[bin]]")[0])
        self.write("src/main.charmi", PROGRAM.format(name="main"))
        self.write("src/bin/helper.charmi", PROGRAM.format(name="helper"))
        self.write("src/bin/notes.charmi", "// no entry point here\n")
        os.remove(os.path.join(self.root, "src/bin/greet.charmi"))
        r = self.charmi("run")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("(the programs: greet, helper)", r.stderr)
        r = self.charmi("run", "--bin", "helper")
        self.assertEqual(r.stdout, "I am helper\n", r.stderr)
        r = self.charmi("run", "--bin", "greet")
        self.assertEqual(r.stdout, "I am main\n", r.stderr)


class PackageTest(BinsBuildCase):
    def test_package_builds_every_program_with_pages(self) -> None:
        r = self.charmi("package", "--target", TARGET)
        self.assertEqual(r.returncode, 0, r.stderr)
        archive = os.path.join(self.root, "target/package", f"greet-1.0.0-{TARGET}.tar.gz")
        with tarfile.open(archive) as t:
            names = {n.split("/", 1)[1]: n for n in t.getnames() if "/" in n}
            for rel in ("bin/greet", "bin/greetd", "share/man/man1/greet.1", "share/man/man1/greetd.1",
                        "share/man/man7/greet.7"):
                self.assertIn(rel, names)
            client = t.extractfile(names["share/man/man1/greet.1"]).read().decode()
            daemon = t.extractfile(names["share/man/man1/greetd.1"]).read().decode()
            overview = t.extractfile(names["share/man/man7/greet.7"]).read().decode()
        self.assertIn(".SH SEE ALSO\n.BR greetd (1) ,\n.BR greet (7)", client)
        self.assertIn(".SH SEE ALSO\n.BR greet (1) ,\n.BR greet (7)", daemon)
        self.assertIn(".SH PROGRAMS", overview)
        self.assertIn(".BR greetd (1)", overview)

    def test_the_overview_file_is_the_body_of_PACKAGE_7(self) -> None:
        self.write("docs/overview.md", "# How it fits\n\nThe `greetd` daemon serves; `greet` asks.\n")
        self.write("charmi.toml", MANIFEST + '\n[package.dist]\noverview = "docs/overview.md"\n')
        r = self.charmi("package", "--target", TARGET)
        self.assertEqual(r.returncode, 0, r.stderr)
        archive = os.path.join(self.root, "target/package", f"greet-1.0.0-{TARGET}.tar.gz")
        with tarfile.open(archive) as t:
            page = t.extractfile(f"greet-1.0.0-{TARGET}/share/man/man7/greet.7").read().decode()
        self.assertIn(".SH How it fits", page)
        self.assertIn("The \\fBgreetd\\fR daemon serves", page)

    def test_two_programs_writing_different_bytes_to_one_file_are_refused(self) -> None:
        for name in ("greet", "greetd"):
            path = "src/bin/greet.charmi" if name == "greet" else "src/daemon.charmi"
            text = PROGRAM.format(name=name).replace(
                "pub fn main", 'comptime { std.build.emit("etc/greet/shared.toml", "' + name + '") }\n\npub fn main')
            self.write(path, "import std.build\n" + text)
        r = self.charmi("package", "--target", TARGET)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("different bytes to `etc/greet/shared.toml`", r.stderr)
        self.assertIn("help:", r.stderr)


if __name__ == "__main__":
    unittest.main()
