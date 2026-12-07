"""Man pages and shell completions emitted by `std.cli.parse`, `charmi man [CMD]`,
and help/man agreement over the corpus's CLI programs.

    uv run python -m unittest tests.charmc.test_cli_man   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import gzip
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_package_cmd import ar_members, tar_of  # noqa: E402

_compiler.pin_tool_caches()

TIMEOUT = 300.0
EPOCH = "1700000000"

GREET_MAIN = """import std.cli
import std.io

@cli.arg("Say hello to people.")
const Args = struct {
    @cli.arg("Print in capitals", short = 's') pub shout: bool,
    @cli.arg("How many times", short = 'n', default = "1") pub count: u32,
    @cli.arg("Who to greet", positional) pub name: ?[]u8,
}

pub fn main(env: Env) !void {
    defer env.finish()
    defer let opts = cli.parse(Args, &env)
    let _ = opts.get()
    io.println(&mut env.stdout(), "hi")
}
"""


def write_file(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def extract_help_tokens(help_text: str) -> tuple[set[str], set[str]]:
    """Returns (options, subcommands) extracted from `cli.write_help` output."""
    options: set[str] = set()
    commands: set[str] = set()
    section = ""
    for raw in help_text.splitlines():
        line = raw.strip()
        if not raw.startswith(" ") and line.endswith(":"):
            section = line.lower()
            continue
        if not raw.startswith("  ") or not line:
            continue
        if section == "commands:":
            tok = line.split()[0]
            if tok and not tok.startswith("-"):
                commands.add(tok)
        elif section:
            # Extract option names from the left column (before the description).
            col = raw.lstrip().split("  ", 1)[0]
            for m in re.finditer(r"(?<![A-Za-z0-9-])(--[a-z][a-z0-9-]*|-[a-zA-Z])(?![A-Za-z0-9-])", col):
                options.add(m.group(1))
    return options, commands


def extract_man_tokens(man_text: str) -> tuple[set[str], set[str]]:
    """Returns (options, subcommands) extracted from `cli.man_text` / `cli.write_man` output."""
    options: set[str] = set()
    commands: set[str] = set()
    section = ""
    lines = man_text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(".SH "):
            section = line[4:].strip()
            continue
        if line != ".TP" or i + 1 >= len(lines):
            continue
        hdr = lines[i + 1].replace("\\-", "-")
        if section == "COMMANDS":
            m = re.search(r"\\fB([^\\]+)\\fR", hdr)
            if m:
                commands.add(m.group(1))
        elif section == "OPTIONS":
            for m in re.finditer(r"\\fB(--[a-z][a-z0-9-]*|-[a-zA-Z])\\fR", hdr):
                options.add(m.group(1))
    return options, commands


class CliManPackageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-cli-man-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def make_pkg(self, name: str, main_src: str, extra_toml: str = "") -> str:
        root = os.path.join(self.tmp, name)
        toml = f'[package]\nname = "{name}"\nversion = "1.2.0"\nlicense = "MIT"\n' + extra_toml
        write_file(os.path.join(root, "charmi.toml"), toml)
        write_file(os.path.join(root, "LICENSE"), "MIT\n")
        write_file(os.path.join(root, "src", "main.charmi"), main_src)
        return root

    def run_charmi(self, root: str, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "SOURCE_DATE_EPOCH": EPOCH}
        return subprocess.run(
            [*_compiler.command(), *args],
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        )

    def test_cli_parse_emits_man_and_completions_and_packages_them(self) -> None:
        root = self.make_pkg(
            "greet",
            GREET_MAIN,
            '[package.dist]\nformats = ["deb"]\n',
        )
        r = self.run_charmi(root, "package", "--target", "x86_64-linux")
        self.assertEqual(r.returncode, 0, r.stderr)

        tar_path = os.path.join(root, "target/package/greet-1.2.0-x86_64-linux.tar.gz")
        with tarfile.open(tar_path, "r:gz") as t:
            names = set(t.getnames())
            top = "greet-1.2.0-x86_64-linux"
            for want in (
                f"{top}/share/man/man1/greet.1",
                f"{top}/share/bash-completion/completions/greet",
                f"{top}/share/zsh/site-functions/_greet",
                f"{top}/share/fish/vendor_completions.d/greet.fish",
            ):
                self.assertIn(want, names)
            man_bytes = t.extractfile(f"{top}/share/man/man1/greet.1").read().decode()
            self.assertIn(".TH greet 1", man_bytes)
            self.assertIn("\\-\\-shout", man_bytes)
            self.assertIn("\\-\\-count", man_bytes)
            bash = t.extractfile(f"{top}/share/bash-completion/completions/greet").read().decode()
            self.assertIn("--shout", bash)
            zsh = t.extractfile(f"{top}/share/zsh/site-functions/_greet").read().decode()
            self.assertIn("#compdef greet", zsh)
            fish = t.extractfile(f"{top}/share/fish/vendor_completions.d/greet.fish").read().decode()
            self.assertIn("complete -c greet", fish)

        deb_path = os.path.join(root, "target/package/greet_1.2.0_amd64.deb")
        with open(deb_path, "rb") as f:
            members = ar_members(f.read())
        with tar_of(members[2][1]) as t:
            deb_names = set(t.getnames())
            self.assertIn("./usr/share/man/man1/greet.1.gz", deb_names)
            self.assertNotIn("./usr/share/man/man1/greet.1", deb_names)
            self.assertIn("./usr/share/bash-completion/completions/greet", deb_names)
            self.assertIn("./usr/share/zsh/vendor-completions/_greet", deb_names)
            self.assertNotIn("./usr/share/zsh/site-functions/_greet", deb_names)
            self.assertIn("./usr/share/fish/vendor_completions.d/greet.fish", deb_names)
            man_gz = t.extractfile("./usr/share/man/man1/greet.1.gz").read()
            self.assertEqual(gzip.decompress(man_gz).decode(), man_bytes)

    @unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb is not installed")
    def test_cli_program_deb_has_man_and_completions(self) -> None:
        root = self.make_pkg("greet", GREET_MAIN, '[package.dist]\nformats = ["deb"]\n')
        r = self.run_charmi(root, "package", "--target", "x86_64-linux")
        self.assertEqual(r.returncode, 0, r.stderr)
        deb = os.path.join(root, "target/package/greet_1.2.0_amd64.deb")
        listing = subprocess.run(["dpkg-deb", "--contents", deb], capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(listing.returncode, 0, listing.stderr)
        for want in ("usr/share/man/man1/greet.1.gz", "usr/share/bash-completion/completions/greet",
                     "usr/share/zsh/vendor-completions/_greet", "usr/share/fish/vendor_completions.d/greet.fish",
                     "usr/share/doc/greet/copyright"):
            self.assertIn("./" + want, listing.stdout)

    def test_charmi_man_command(self) -> None:
        root = self.make_pkg("greet", GREET_MAIN)
        r = self.run_charmi(root, "man", "--raw")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(".TH greet 1", r.stdout)
        self.assertIn("\\-\\-shout", r.stdout)

        # Piped stdout (not a tty) also prints raw roff without --raw.
        r2 = self.run_charmi(root, "man")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout, r.stdout)

        # Missing man page (no cli.parse call) gives a helpful refusal.
        plain = self.make_pkg("plain", "pub fn main() i32 { 0 }\n")
        r3 = self.run_charmi(plain, "man", "--raw")
        self.assertEqual(r3.returncode, 1)
        self.assertIn("no man page was emitted", r3.stderr)
        self.assertIn("std.cli.parse", r3.stderr)

        # Help works.
        r4 = self.run_charmi(root, "help", "man")
        self.assertEqual(r4.returncode, 0, r4.stderr)
        self.assertIn("usage: charmi man", r4.stdout)

    def test_help_and_man_agree_across_corpus_cli_programs(self) -> None:
        """Runs every corpus CLI program that calls `cli.parse` with `--help` and compares
        its options and subcommands against the man page emitted at compile time."""
        corpus_files = [
            "tests/run/cli_process.charmi",
            "tests/run/cli_process_help.charmi",
            "tests/run/cli_process_help_option.charmi",
            "tests/run/cli_parse_all.charmi",
            "tests/run/cli_fail.charmi",
            "tests/run/cli_app_print_config.charmi",
            "tests/run/cli_app_open.charmi",
        ]
        for rel in corpus_files:
            src_path = os.path.join(ROOT, rel)
            with open(src_path, encoding="utf-8") as f:
                src = f.read()
            slug = os.path.splitext(os.path.basename(rel))[0].replace("_", "-")
            pkg = self.make_pkg(slug, src)
            art = os.path.join(pkg, "target", "dev", "artifacts")
            bin_path = os.path.join(pkg, "target", "dev", slug)
            os.makedirs(os.path.dirname(bin_path), exist_ok=True)
            build = self.run_charmi(pkg, "build", f"--emit-artifacts={art}", "-o", bin_path)
            self.assertEqual(build.returncode, 0, f"{rel}: {build.stderr}")

            man_file = os.path.join(art, "share", "man", "man1", f"{slug}.1")
            self.assertTrue(os.path.exists(man_file), f"{rel}: missing emitted man page {man_file}")
            with open(man_file, encoding="utf-8") as f:
                man_text = f.read()

            help_run = subprocess.run(
                [bin_path, "--help"],
                cwd=pkg,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=TIMEOUT,
            )
            self.assertEqual(help_run.returncode, 0, f"{rel} --help failed: {help_run.stderr}")

            help_opts, help_cmds = extract_help_tokens(help_run.stdout)
            man_opts, man_cmds = extract_man_tokens(man_text)
            self.assertEqual(
                help_opts,
                man_opts,
                f"{rel}: options disagree\n--help:\n{help_run.stdout}\nman:\n{man_text}",
            )
            self.assertEqual(
                help_cmds,
                man_cmds,
                f"{rel}: subcommands disagree\n--help:\n{help_run.stdout}\nman:\n{man_text}",
            )

    def test_service_help_and_man_agree(self) -> None:
        with open(os.path.join(ROOT, "docs/by-example/63-multi-instance.charmi"), encoding="utf-8") as f:
            src = f.read()
        pkg = self.make_pkg("doorbell", src)
        art = os.path.join(pkg, "target", "dev", "artifacts")
        bin_path = os.path.join(pkg, "target", "dev", "doorbell")
        os.makedirs(os.path.dirname(bin_path), exist_ok=True)
        build = self.run_charmi(pkg, "build", f"--emit-artifacts={art}", "-o", bin_path)
        self.assertEqual(build.returncode, 0, build.stderr)
        with open(os.path.join(art, "share", "man", "man1", "doorbell.1"), encoding="utf-8") as f:
            man_text = f.read()
        help_run = subprocess.run([bin_path, "--help"], cwd=pkg, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(help_run.returncode, 0, help_run.stderr)
        help_opts, help_cmds = extract_help_tokens(help_run.stdout)
        man_opts, man_cmds = extract_man_tokens(man_text)
        self.assertEqual(help_opts, man_opts)
        self.assertEqual(help_cmds, man_cmds)
        self.assertIn("service", help_cmds)


if __name__ == "__main__":
    unittest.main()
