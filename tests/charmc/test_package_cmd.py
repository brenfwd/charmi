"""`charmi package` (the tarball and the hook seam of the app packager) from the outside.

Each test packages a fixture package in a fresh directory with `--prebuilt` (a hand-made static ELF, or a dynamic
system binary for the refusal), so no build runs:

* the same input packaged twice, in two directories with different umasks, is byte-identical;
* the layout: one top directory `NAME-VERSION-TARGET/`, sorted entries, every directory listed, owner root, fixed
  mtime, modes 0755 / 0644; the artifacts directory and the licenses are picked up;
* a dynamic executable is refused (nothing written);
* hooks run in order (post-link, then post-archive) with the placeholders filled and only PATH, HOME and `pass-env`
  in their environment, and the checksums cover the bytes the hooks left;
* `--format deb` / `[package.dist] formats`: a native .deb (ar, control.tar.gz, data.tar.gz) that dpkg-deb reads
  (when installed), installing below /usr with etc/ as conffiles; a misspelled or planned format is refused with help.

    uv run python -m unittest tests.charmc.test_package_cmd   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 300.0
EPOCH = "1700000000"
TARGET = "x86_64-linux"
TOP = f"greet-1.2.0-{TARGET}"
MANIFEST = '[package]\nname = "greet"\nversion = "1.2.0"\nlicense = "MIT"\n'


def slurp(path: str, mode: str = "r"):
    with open(path, mode) as f:
        return f.read()


def static_elf() -> bytes:
    """A 64-bit little-endian ELF with one PT_LOAD and no interpreter or dynamic section."""
    header = b"\x7fELF" + bytes([2, 1, 1, 0]) + bytes(8)
    header += struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0, 64, 0, 0, 64, 56, 1, 64, 0, 0)
    phdr = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, 0, 0, 4096)
    return header + phdr + b"code"


def elf_has_symtab(data: bytes) -> bool:
    """Whether a 64-bit little-endian ELF carries an SHT_SYMTAB (type 2) section."""
    if data[:5] != b"\x7fELF\x02":
        return False
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum = struct.unpack_from("<HH", data, 58)
    if e_shoff == 0 or e_shentsize < 8:
        return False
    for i in range(e_shnum):
        sh_type = struct.unpack_from("<I", data, e_shoff + i * e_shentsize + 4)[0]
        if sh_type == 2:  # SHT_SYMTAB
            return True
    return False


class PackageCase(unittest.TestCase):
    """A fresh directory and a static ELF per test; `project` writes a fixture package, `package` runs the command."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-package-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.elf = os.path.join(self.tmp, "greet.elf")
        with open(self.elf, "wb") as f:
            f.write(static_elf())

    def project(self, name: str, manifest: str = MANIFEST) -> str:
        """A package directory with artifacts and a license."""
        root = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(root, "target/release/artifacts/share/man/man1"))
        os.makedirs(os.path.join(root, "target/release/artifacts/etc/greet"))
        for rel, text in (("share/man/man1/greet.1", ".TH GREET 1\n"), ("etc/greet/greet.toml", "name = 1\n")):
            with open(os.path.join(root, "target/release/artifacts", rel), "w") as f:
                f.write(text)
        with open(os.path.join(root, "charmi.toml"), "w") as f:
            f.write(manifest)
        with open(os.path.join(root, "LICENSE"), "w") as f:
            f.write("MIT\n")
        return root

    def package(self, root: str, *args: str, umask: int = 0o022, extra_env: dict | None = None,
                prebuilt: str | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ, "HOME": self.tmp, "SOURCE_DATE_EPOCH": EPOCH, **(extra_env or {})}
        old = os.umask(umask)
        try:
            return subprocess.run([*_compiler.command(), "package", "--target", TARGET,
                                   "--prebuilt", prebuilt or self.elf, *args], cwd=root, env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        finally:
            os.umask(old)

    def archive(self, root: str) -> str:
        return os.path.join(root, "target/package", TOP + ".tar.gz")


class PackageTest(PackageCase):
    def test_same_input_twice_is_byte_identical(self) -> None:
        a, b = self.project("a"), self.project("b")
        self.assertEqual(self.package(a, umask=0o022).returncode, 0)
        self.assertEqual(self.package(b, umask=0o077).returncode, 0)
        with open(self.archive(a), "rb") as fa, open(self.archive(b), "rb") as fb:
            self.assertEqual(fa.read(), fb.read())
        with open(os.path.join(a, "target/package/SHA256SUMS")) as fa, \
                open(os.path.join(b, "target/package/SHA256SUMS")) as fb:
            self.assertEqual(fa.read(), fb.read())

    def test_cross_target_reads_the_triple_artifacts_dir(self) -> None:
        root = self.project("x")
        shutil.rmtree(os.path.join(root, "target/release/artifacts"))
        art = os.path.join(root, "target/release/x86_64-unknown-linux-gnu/artifacts")
        os.makedirs(os.path.join(art, "share/man/man1"))
        with open(os.path.join(art, "share/man/man1/greet.1"), "w") as f:
            f.write(".TH GREET 1\n")
        with open(os.path.join(art, ".manifest"), "w") as f:
            f.write("share/man/man1/greet.1\n")
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(self.archive(root)) as t:
            names = t.getnames()
        self.assertIn(TOP + "/share/man/man1/greet.1", names)
        self.assertFalse([n for n in names if n.endswith(".manifest")], names)

    def test_layout(self) -> None:
        root = self.project("p")
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(self.archive(root)) as t:
            members = t.getmembers()
            names = [m.name for m in members]
            self.assertEqual(names, sorted(names), "entries are sorted bytewise")
            self.assertEqual(names, [
                TOP, TOP + "/bin", TOP + "/bin/greet",
                TOP + "/etc", TOP + "/etc/greet", TOP + "/etc/greet/greet.toml",
                TOP + "/share", TOP + "/share/doc", TOP + "/share/doc/greet", TOP + "/share/doc/greet/LICENSE",
                TOP + "/share/doc/greet/THIRD_PARTY.md",
                TOP + "/share/man", TOP + "/share/man/man1", TOP + "/share/man/man1/greet.1",
            ])
            for m in members:
                self.assertEqual((m.uid, m.gid, m.uname, m.gname, m.mtime), (0, 0, "root", "root", int(EPOCH)), m.name)
                want = 0o755 if m.isdir() or m.name.endswith("/bin/greet") else 0o644
                self.assertEqual(m.mode, want, m.name)
            self.assertEqual(t.extractfile(TOP + "/bin/greet").read(), static_elf())
        sums = slurp(os.path.join(root, "target/package/SHA256SUMS"))
        digest = hashlib.sha256(slurp(self.archive(root), "rb")).hexdigest()
        self.assertEqual(sums, f"{digest}  {TOP}.tar.gz\n")
        self.assertEqual(slurp(self.archive(root) + ".sha256"), sums)

    def test_dynamic_binary_is_refused(self) -> None:
        root = self.project("d")
        r = self.package(root, prebuilt=shutil.which("ls"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not fully static", r.stderr)
        self.assertIn("dynamic loader", r.stderr)
        self.assertFalse(os.path.exists(self.archive(root)))

    def test_hooks_run_in_order_and_checksums_follow_them(self) -> None:
        hooks = (
            '[package.dist.hooks]\n'
            'post-link = "echo link {name} {target} >> hooks.log; printf signed >> {binary}"\n'
            'post-archive = "echo archive {name} >> hooks.log; printf notarized >> {archive}; env > hooks.env"\n'
            'pass-env = ["KEPT"]\n'
        )
        root = self.project("h", MANIFEST + hooks)
        r = self.package(root, extra_env={"KEPT": "yes", "SECRET": "no"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(slurp(os.path.join(root, "hooks.log")),
                         f"link greet {TARGET}\narchive greet\n")
        env_names = {line.split("=")[0] for line in slurp(os.path.join(root, "hooks.env")).splitlines()}
        self.assertIn("KEPT", env_names)
        self.assertNotIn("SECRET", env_names)
        data = slurp(self.archive(root), "rb")
        self.assertTrue(data.endswith(b"notarized"), "the post-archive hook's bytes are in the file")
        sums = slurp(os.path.join(root, "target/package/SHA256SUMS"))
        self.assertEqual(sums, f"{hashlib.sha256(data).hexdigest()}  {TOP}.tar.gz\n")

    def test_target_hook_wins_over_the_shared_one(self) -> None:
        hooks = (
            '[package.dist.hooks]\npost-link = "echo shared >> hooks.log"\n'
            f'[package.dist.hooks."{TARGET}"]\npost-link = "echo own >> hooks.log"\n'
        )
        root = self.project("t", MANIFEST + hooks)
        self.assertEqual(self.package(root).returncode, 0)
        self.assertEqual(slurp(os.path.join(root, "hooks.log")), "own\n")

    def test_a_failing_hook_fails_the_package(self) -> None:
        root = self.project("f", MANIFEST + '[package.dist.hooks]\npost-link = "exit 3"\n')
        r = self.package(root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("post-link hook failed", r.stderr)
        self.assertFalse(os.path.exists(self.archive(root)))


DEB = "greet_1.2.0_amd64.deb"
DEB_MANIFEST = MANIFEST + (
    'description = "Say hello to people"\n'
    'authors = ["Ada <ada@example.com>"]\n'
    'homepage = "https://example.com/greet"\n'
    '[package.dist]\nformats = ["deb"]\n'
    '[package.dist.deb]\nrecommends = ["cups"]\n'
)


def ar_members(data: bytes) -> list[tuple[str, bytes]]:
    """The members of an `ar` archive (deb(5)'s container), in order."""
    assert data.startswith(b"!<arch>\n"), data[:8]
    at, out = 8, []
    while at < len(data):
        header = data[at:at + 60]
        assert header.endswith(b"`\n"), header
        size = int(header[48:58])
        out.append((header[:16].decode().rstrip(" /"), data[at + 60:at + 60 + size]))
        at += 60 + size + size % 2
    return out


def tar_of(data: bytes) -> tarfile.TarFile:
    return tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")


class DebTest(PackageCase):
    def deb(self, root: str) -> str:
        return os.path.join(root, "target/package", DEB)

    def test_deb_layout_control_and_checksums(self) -> None:
        root = self.project("deb", DEB_MANIFEST)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Maintainer", r.stderr, "every control field was given")
        data = slurp(self.deb(root), "rb")
        members = ar_members(data)
        self.assertEqual([m[0] for m in members], ["debian-binary", "control.tar.gz", "data.tar.gz"])
        self.assertEqual(members[0][1], b"2.0\n")
        with tar_of(members[1][1]) as t:
            control = t.extractfile("./control").read().decode()
            self.assertNotIn("./conffiles", t.getnames(), "config files are created by postinst, never dpkg conffiles")
        self.assertIn("Package: greet\nVersion: 1.2.0\nArchitecture: amd64\nMaintainer: Ada <ada@example.com>\n",
                      control)
        for line in ("Recommends: cups", "Homepage: https://example.com/greet", "Description: Say hello to people"):
            self.assertIn(line + "\n", control)
        self.assertNotIn("Depends", control)
        with tar_of(members[2][1]) as t:
            names = t.getnames()
            for m in t.getmembers():
                self.assertEqual((m.uid, m.gid, m.mtime), (0, 0, int(EPOCH)), m.name)
            self.assertEqual(t.extractfile("./usr/bin/greet").read(), static_elf())
            man_gz = t.extractfile("./usr/share/man/man1/greet.1.gz").read()
            self.assertEqual(gzip.decompress(man_gz), b".TH GREET 1\n")
        for want in ("./usr/bin/greet", "./usr/share/greet/etc-defaults/greet/greet.toml.default",
                     "./usr/share/man/man1/greet.1.gz",
                     "./usr/share/doc/greet/LICENSE"):
            self.assertIn(want, names)
        self.assertNotIn("./usr/share/man/man1/greet.1", names)
        self.assertNotIn("./etc/greet/greet.toml", names)
        sums = slurp(os.path.join(root, "target/package/SHA256SUMS"))
        self.assertIn(f"{hashlib.sha256(data).hexdigest()}  {DEB}\n", sums)
        self.assertEqual(slurp(self.deb(root) + ".sha256"), f"{hashlib.sha256(data).hexdigest()}  {DEB}\n")

    def test_scripts_create_config_only_when_absent_and_purge_removes_it(self) -> None:
        """Upgrading over an edited config never prompts: postinst creates it only when absent (the scripts run
        against a scratch root: every quoted absolute path is rebased, the real /etc is never touched)."""
        root = self.project("conf", DEB_MANIFEST)
        self.assertEqual(self.package(root).returncode, 0)
        members = ar_members(slurp(self.deb(root), "rb"))
        with tar_of(members[1][1]) as t:
            scripts = {n: t.extractfile("./" + n).read().decode() for n in ("postinst", "postrm")}
        with tar_of(members[2][1]) as t:
            default = t.extractfile("./usr/share/greet/etc-defaults/greet/greet.toml.default").read()
        jail = tempfile.mkdtemp(prefix="deb-conf-")
        self.addCleanup(shutil.rmtree, jail, True)
        os.makedirs(os.path.join(jail, "usr/share/greet/etc-defaults/greet"))
        with open(os.path.join(jail, "usr/share/greet/etc-defaults/greet/greet.toml.default"), "wb") as f:
            f.write(default)
        conf = os.path.join(jail, "etc/greet/greet.toml")

        def run(script: str, *args: str) -> None:
            text = scripts[script].replace("'/", f"'{jail}/")
            self.assertNotIn("'/etc", text)
            r = subprocess.run(["sh", "-c", text, script, *args], capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stderr)

        run("postinst", "configure")  # fresh install
        self.assertEqual(slurp(conf, "rb"), default)
        with open(conf, "w") as f:
            f.write("edited = true\n")
        run("postinst", "configure", "1.0.0")  # upgrade over an edit
        self.assertEqual(slurp(conf), "edited = true\n")
        run("postrm", "remove")
        self.assertTrue(os.path.exists(conf))
        run("postrm", "purge")
        self.assertFalse(os.path.exists(conf))

    @unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb is not installed")
    def test_dpkg_reads_the_deb(self) -> None:
        root = self.project("dpkg", DEB_MANIFEST)
        self.assertEqual(self.package(root).returncode, 0)
        info = subprocess.run(["dpkg-deb", "--field", self.deb(root), "Package", "Version", "Architecture"],
                              capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(info.returncode, 0, info.stderr)
        self.assertEqual(info.stdout, "Package: greet\nVersion: 1.2.0\nArchitecture: amd64\n")
        listing = subprocess.run(["dpkg-deb", "--contents", self.deb(root)], capture_output=True, text=True,
                                 timeout=TIMEOUT)
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertIn("./usr/bin/greet", listing.stdout)
        out = os.path.join(self.tmp, "unpacked")
        self.assertEqual(subprocess.run(["dpkg-deb", "-x", self.deb(root), out], timeout=TIMEOUT).returncode, 0)
        self.assertEqual(slurp(os.path.join(out, "usr/bin/greet"), "rb"), static_elf())

    def test_the_same_input_makes_the_same_deb(self) -> None:
        a, b = self.project("a", DEB_MANIFEST), self.project("b", DEB_MANIFEST)
        self.assertEqual(self.package(a, umask=0o022).returncode, 0)
        self.assertEqual(self.package(b, umask=0o077).returncode, 0)
        self.assertEqual(slurp(self.deb(a), "rb"), slurp(self.deb(b), "rb"))

    def test_copyright(self) -> None:
        manifest = DEB_MANIFEST.replace('authors = ["Ada <ada@example.com>"]', 'authors = ["Ada <ada@example.com>", "Bo"]')
        root = self.project("copyright", manifest)
        with open(os.path.join(root, "LICENSE"), "w") as f:
            f.write("MIT License\n\nPermission is granted.\n")
        self.assertEqual(self.package(root).returncode, 0)
        with tar_of(ar_members(slurp(self.deb(root), "rb"))[2][1]) as t:
            text = t.extractfile("./usr/share/doc/greet/copyright").read().decode()
        self.assertEqual(text, (
            "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"
            "Upstream-Name: greet\nSource: https://example.com/greet\n\n"
            "Files: *\nCopyright: 2023 Ada <ada@example.com>\n 2023 Bo\n"
            "License: MIT\n MIT License\n .\n Permission is granted.\n"))

    def test_deb_needs_license(self) -> None:
        bare = DEB_MANIFEST.replace('license = "MIT"\n', "")
        root = self.project("nolic", bare)
        r = self.package(root)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("a .deb needs `[package] license`", r.stderr)
        self.assertIn('license = "LicenseRef-Proprietary"', r.stderr)
        self.assertFalse(os.path.exists(os.path.join(root, "target/package")))
        ref = self.project("noref", DEB_MANIFEST.replace('"MIT"', '"LicenseRef-Proprietary"'))
        os.remove(os.path.join(ref, "LICENSE"))
        r = self.package(ref)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("names no license text\n  = help: add a LICENSE file at the package root", r.stderr)

    def test_format_flag_and_defaults_note(self) -> None:
        root = self.project("flag")
        r = self.package(root, "--format=tar.gz,deb")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("note: the .deb's Maintainer is `greet maintainers`; set `authors = [", r.stderr)
        with tar_of(ar_members(slurp(self.deb(root), "rb"))[1][1]) as t:
            control = t.extractfile("./control").read().decode()
        self.assertIn("Maintainer: greet maintainers\n", control)
        self.assertIn("Description: greet\n", control)

    def test_a_unit_gets_reload_scripts(self) -> None:
        root = self.project("unit", DEB_MANIFEST)
        units = os.path.join(root, "target/release/artifacts/lib/systemd/system")
        os.makedirs(units)
        with open(os.path.join(units, "greet.service"), "w") as f:
            f.write("[Service]\nExecStart=/usr/bin/greet\n")
        self.assertEqual(self.package(root).returncode, 0)
        members = ar_members(slurp(self.deb(root), "rb"))
        with tar_of(members[1][1]) as t:
            for script in ("./postinst", "./postrm"):
                self.assertEqual(t.getmember(script).mode, 0o755)
                self.assertIn(b"systemctl daemon-reload", t.extractfile(script).read())
            self.assertIn(b"systemctl enable --now 'greet.service'", t.extractfile("./postinst").read())
        with tar_of(members[2][1]) as t:
            self.assertIn("./usr/lib/systemd/system/greet.service", t.getnames())

    def test_one_target_by_two_names_is_packaged_once(self) -> None:
        root = self.project("twice", DEB_MANIFEST)
        r = self.package(root, "--target", "x86_64-unknown-linux-gnu")
        self.assertEqual(r.returncode, 0, r.stderr)
        sums = slurp(os.path.join(root, "target/package/SHA256SUMS")).splitlines()
        self.assertEqual([line.split()[1] for line in sums], [TOP + ".tar.gz", DEB])

    def test_a_non_linux_target_gets_no_deb(self) -> None:
        root = self.project("mac", DEB_MANIFEST)
        r = subprocess.run([*_compiler.command(), "package", "--target", "aarch64-macos", "--prebuilt", self.elf],
                           cwd=root, env={**os.environ, "HOME": self.tmp, "SOURCE_DATE_EPOCH": EPOCH},
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Skipping the .deb of aarch64-macos", r.stderr)
        self.assertEqual(sorted(os.listdir(os.path.join(root, "target/package"))),
                         ["SHA256SUMS", "SHA256SUMS.unsigned", "greet-1.2.0-aarch64-macos.tar.gz", "greet-1.2.0-aarch64-macos.tar.gz.sha256",
                          "work"])

    def test_unknown_and_planned_formats_have_help(self) -> None:
        root = self.project("bad")
        r = self.package(root, "--format", "debian")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: unknown package format `debian`", r.stderr)
        self.assertIn("help: did you mean `deb`?", r.stderr)
        root = self.project("zip", MANIFEST + '[package.dist]\nformats = ["tar.zst"]\n')
        r = self.package(root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("the package format `tar.zst` is not supported yet", r.stderr)
        self.assertFalse(os.path.exists(self.archive(root)), "nothing is built before the formats are known")

    def test_a_real_build_packages_and_runs(self) -> None:
        """No --prebuilt: `charmi package` builds for the short target name (a `-gnu` triple is refused since
        builds are static) and the metadata keys are not reported as ignored by the build."""
        root = self.project("real", DEB_MANIFEST)
        os.makedirs(os.path.join(root, "src"))
        with open(os.path.join(root, "src/main.charmi"), "w") as f:
            f.write('import std.io\n\npub fn main(env: Env) !void {\n    defer env.finish()\n'
                    '    io.println(&mut env.stdout(), "hello from the deb")\n}\n')
        env = {**os.environ, "HOME": os.environ.get("HOME", self.tmp), "SOURCE_DATE_EPOCH": EPOCH}
        r = subprocess.run([*_compiler.command(), "package", "--target", TARGET], cwd=root, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("is ignored", r.stderr)
        with tar_of(ar_members(slurp(self.deb(root), "rb"))[2][1]) as t:
            binary = t.extractfile("./usr/bin/greet").read()
        self.assertFalse(elf_has_symtab(binary), "packaged Linux ELF should be stripped by default")
        exe = os.path.join(self.tmp, "greet")
        with open(exe, "wb") as f:
            f.write(binary)
        os.chmod(exe, 0o755)
        if platform.machine() in ("x86_64", "AMD64") and sys.platform.startswith("linux"):
            out = subprocess.run([exe], capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual(out.stdout, "hello from the deb\n")

    def test_strip_false_keeps_symtab(self) -> None:
        manifest = DEB_MANIFEST.replace('[package.dist]\n', '[package.dist]\nstrip = false\n')
        root = self.project("unstripped", manifest)
        os.makedirs(os.path.join(root, "src"))
        with open(os.path.join(root, "src/main.charmi"), "w") as f:
            f.write('import std.io\n\npub fn main(env: Env) !void {\n    defer env.finish()\n'
                    '    io.println(&mut env.stdout(), "ok")\n}\n')
        env = {**os.environ, "HOME": os.environ.get("HOME", self.tmp), "SOURCE_DATE_EPOCH": EPOCH}
        r = subprocess.run([*_compiler.command(), "package", "--target", TARGET], cwd=root, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tar_of(ar_members(slurp(self.deb(root), "rb"))[2][1]) as t:
            binary = t.extractfile("./usr/bin/greet").read()
        self.assertTrue(elf_has_symtab(binary), "strip = false should preserve SHT_SYMTAB")

    def test_help_flag_prints_usage_and_exits_zero(self) -> None:
        for flag in ("--help", "-h"):
            r = subprocess.run([*_compiler.command(), "package", flag], cwd=self.tmp,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stderr, "")
            self.assertIn("usage: charmi package", r.stdout)

    def test_sha256sums_includes_existing_artifacts_across_runs(self) -> None:
        root = self.project("multi", DEB_MANIFEST)
        env = {**os.environ, "HOME": self.tmp, "SOURCE_DATE_EPOCH": EPOCH}
        r1 = subprocess.run([*_compiler.command(), "package", "--target", "x86_64-linux", "--prebuilt", self.elf],
                            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            timeout=TIMEOUT)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        r2 = subprocess.run([*_compiler.command(), "package", "--target", "aarch64-linux", "--prebuilt", self.elf],
                            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            timeout=TIMEOUT)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        sums_text = slurp(os.path.join(root, "target/package/SHA256SUMS"))
        lines = [line for line in sums_text.splitlines() if line]
        expected_files = sorted([
            "greet-1.2.0-x86_64-linux.tar.gz",
            "greet_1.2.0_amd64.deb",
            "greet-1.2.0-aarch64-linux.tar.gz",
            "greet_1.2.0_arm64.deb",
        ])
        self.assertEqual([line.split("  ", 1)[1] for line in lines], expected_files)
        for line in lines:
            digest, name = line.split("  ", 1)
            actual = hashlib.sha256(slurp(os.path.join(root, "target/package", name), "rb")).hexdigest()
            self.assertEqual(digest, actual, name)

    def test_a_version_debian_refuses(self) -> None:
        root = self.project("ver", MANIFEST.replace("1.2.0", "v1") + '[package.dist]\nformats = ["deb"]\n')
        r = self.package(root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("cannot be a Debian or RPM package version", r.stderr)

    def test_completions_false_omits_shell_completions(self) -> None:
        manifest = DEB_MANIFEST.replace('[package.dist]\n', '[package.dist]\ncompletions = false\n')
        root = self.project("nocomp", manifest)
        art = os.path.join(root, "target/release/artifacts")
        for rel, body in (
            ("share/bash-completion/completions/greet", "_greet() { :; }\n"),
            ("share/zsh/site-functions/_greet", "#compdef greet\n"),
            ("share/fish/vendor_completions.d/greet.fish", "complete -c greet\n"),
        ):
            p = os.path.join(art, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(body)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(self.archive(root), "r:gz") as t:
            names = t.getnames()
        self.assertIn(TOP + "/share/man/man1/greet.1", names)
        for omit in ("bash-completion", "zsh", "fish"):
            self.assertFalse(any(omit in n for n in names), f"unexpected {omit} in {names}")
        with tar_of(ar_members(slurp(self.deb(root), "rb"))[2][1]) as t:
            deb_names = t.getnames()
        self.assertIn("./usr/share/man/man1/greet.1.gz", deb_names)
        for omit in ("bash-completion", "zsh", "fish"):
            self.assertFalse(any(omit in n for n in deb_names), f"unexpected {omit} in {deb_names}")


SERVICE_MANIFEST = DEB_MANIFEST + '[package.service]\nkind = "notify"\nlisten = "127.0.0.1:8737"\n'
UNIT = "lib/systemd/system/greet.service"
SOCKET = "lib/systemd/system/greet.socket"


class ServiceTest(PackageCase):
    """`[package.service]`: the systemd unit, the 0600 secrets file, the .deb's start/stop scripts, the plist."""

    def deb_members(self, root: str) -> list[tuple[str, bytes]]:
        return ar_members(slurp(os.path.join(root, "target/package", DEB), "rb"))

    def units_of(self, manifest: str, name: str, *members: str) -> dict[str, str]:
        """The named members of the archive that exist, by name."""
        root = self.project(name, manifest)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(self.archive(root)) as t:
            return {m: t.extractfile(f"{TOP}/{m}").read().decode() for m in members if f"{TOP}/{m}" in t.getnames()}

    def unit_of(self, manifest: str, name: str = "unit") -> str:
        return self.units_of(manifest, name, UNIT)[UNIT]

    def test_the_unit_the_secrets_file_and_the_scripts(self) -> None:
        root = self.project("svc", SERVICE_MANIFEST)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(self.archive(root)) as t:
            unit = t.extractfile(f"{TOP}/{UNIT}").read().decode()
            env_file = t.getmember(f"{TOP}/etc/greet/greet.env")
            self.assertEqual((env_file.mode, env_file.size), (0o600, 0))
        for line in ("Description=Say hello to people", "After=network-online.target", "Wants=network-online.target",
                     "Type=notify", "ExecStart=/usr/bin/greet", "Restart=on-failure", "DynamicUser=yes",
                     "StateDirectory=greet", "WorkingDirectory=/var/lib/greet", "EnvironmentFile=-/etc/greet/greet.env",
                     "ImportCredential=greet.*", "ProtectSystem=strict", "WantedBy=multi-user.target",
                     "# Listens on 127.0.0.1:8737."):
            self.assertIn(line + "\n", unit)
        self.assertNotIn("LoadCredential", unit)
        control, data = self.deb_members(root)[1][1], self.deb_members(root)[2][1]
        with tar_of(control) as t:
            self.assertNotIn("./conffiles", t.getnames())
            postinst = t.extractfile("./postinst").read().decode()
            prerm = t.extractfile("./prerm").read().decode()
            self.assertIn(b"daemon-reload", t.extractfile("./postrm").read())
        self.assertIn("systemctl enable --now 'greet.service'", postinst)
        self.assertIn("systemctl try-restart 'greet.service'", postinst)
        self.assertIn('[ "$1" = remove ]', prerm)
        self.assertIn("systemctl disable --now 'greet.service'", prerm)
        with tar_of(data) as t:
            self.assertEqual(t.extractfile("./usr/" + UNIT).read().decode(), unit)
            self.assertEqual(t.getmember("./usr/share/greet/etc-defaults/greet/greet.env.default").mode, 0o600)

    def test_before_systemd_254_credentials_are_loaded_by_name(self) -> None:
        unit = self.unit_of(SERVICE_MANIFEST + 'systemd = 252\ncredentials = ["gemini_api_key"]\n')
        self.assertIn("LoadCredential=greet.gemini_api_key:/etc/credstore/greet.gemini_api_key\n", unit)
        self.assertNotIn("ImportCredential", unit)

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd-analyze is not installed")
    def test_systemd_analyze_verifies_both_units(self) -> None:
        for i, extra in enumerate(("", 'systemd = 252\ncredentials = ["gemini_api_key"]\nuser = "root"\nkind = "oneshot"\n')):
            # verify checks that ExecStart exists: point it at a binary this host has
            units = self.units_of(SERVICE_MANIFEST.replace('kind = "notify"\n', "") + extra, f"unit-{i}", UNIT, SOCKET)
            unit = units[UNIT]
            unit = unit.replace("ExecStart=/usr/bin/greet", f"ExecStart={shutil.which('true')}")
            path = os.path.join(self.tmp, "greet.service")
            with open(path, "w") as f:
                f.write(unit)
            if SOCKET in units:  # verify loads the units a service requires
                with open(os.path.join(self.tmp, "greet.socket"), "w") as f:
                    f.write(units[SOCKET])
            r = subprocess.run(["systemd-analyze", "verify", "--man=no", path], capture_output=True, text=True, timeout=TIMEOUT)
            problems = [line for line in r.stderr.splitlines() if "greet.service" in line]
            self.assertEqual((r.returncode, problems), (0, []), r.stderr)

    def test_a_bad_service_key_is_refused_with_help(self) -> None:
        root = self.project("bad", MANIFEST + '[package.service]\nkind = "forking"\n')
        r = self.package(root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("unknown `[package.service] kind`: forking", r.stderr)
        self.assertIn("help: write `kind = \"notify\"`", r.stderr)

    def test_a_macos_target_gets_a_launchd_plist(self) -> None:
        root = self.project("mac", MANIFEST + "[package.service]\n")
        r = self.package_for(root, "aarch64-macos")
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(os.path.join(root, "target/package/greet-1.2.0-aarch64-macos.tar.gz")) as t:
            names = t.getnames()
            plist = t.extractfile("greet-1.2.0-aarch64-macos/share/greet/greet.plist").read().decode()
        self.assertIn("<string>/usr/local/bin/greet</string>", plist)
        self.assertNotIn("<key>Sockets</key>", plist)
        self.assertFalse([n for n in names if "systemd" in n or n.endswith(".env")], names)

    def test_a_macos_target_with_listen_gets_sockets(self) -> None:
        root = self.project("mac-sock", SERVICE_MANIFEST)
        r = self.package_for(root, "aarch64-macos")
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(os.path.join(root, "target/package/greet-1.2.0-aarch64-macos.tar.gz")) as t:
            plist = t.extractfile("greet-1.2.0-aarch64-macos/share/greet/greet.plist").read().decode()
        for want in ("<key>Sockets</key>", "<key>Listeners</key>",
                     "<key>SockNodeName</key>", "<string>127.0.0.1</string>",
                     "<key>SockServiceName</key>", "<string>8737</string>"):
            self.assertIn(want, plist)

    INSTANCES = DEB_MANIFEST + '[package.service]\nkind = "notify"\ninstances = true\nlabel = "com.example"\n'

    def package_for(self, root: str, target: str) -> subprocess.CompletedProcess:
        return subprocess.run([*_compiler.command(), "package", "--target", target, "--prebuilt", self.elf],
                              cwd=root, env={**os.environ, "HOME": self.tmp, "SOURCE_DATE_EPOCH": EPOCH},
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def test_instances_write_a_template_and_a_target_and_enable_nothing(self) -> None:
        root = self.project("inst", self.INSTANCES)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(self.archive(root)) as t:
            names = t.getnames()
            template = t.extractfile(f"{TOP}/lib/systemd/system/greet@.service").read().decode()
            target = t.extractfile(f"{TOP}/lib/systemd/system/greet.target").read().decode()
            tsock = t.extractfile(f"{TOP}/lib/systemd/system/greet@.socket").read().decode()
        self.assertNotIn(f"{TOP}/{UNIT}", names)
        self.assertNotIn(f"{TOP}/{SOCKET}", names)
        self.assertIn(f"{TOP}/lib/systemd/system/greet@.socket", names)
        for line in ("ExecStart=/usr/bin/greet --instance %i", "PartOf=greet.target",
                     "After=greet@%i.socket", "StateDirectory=greet/%i",
                     "LogsDirectory=greet/%i", "EnvironmentFile=-/etc/greet/%i.env",
                     "WantedBy=greet.target multi-user.target"):
            self.assertIn(line + "\n", template)
        self.assertIn("WantedBy=multi-user.target\n", target)
        self.assertIn("Service=greet@%i.service\n", tsock)
        control = self.deb_members(root)[1][1]
        with tar_of(control) as t:
            postinst = t.extractfile("./postinst").read().decode()
            prerm = t.extractfile("./prerm").read().decode()
        self.assertNotIn("enable", postinst)
        self.assertIn("systemctl try-restart 'greet.target'", postinst)
        self.assertIn("systemctl stop 'greet@*.service' 'greet@*.socket'", prerm)

    def test_listen_is_refused_with_instances(self) -> None:
        root = self.project("inst-listen", self.INSTANCES + 'listen = "8737"\n')
        r = self.package(root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("`[package.service] listen` cannot be set with `instances = true`", r.stderr)
        self.assertIn("help: put each instance's port or bind address in its own", r.stderr)

    def test_a_macos_target_with_instances_gets_a_plist_template(self) -> None:
        root = self.project("mac-inst", self.INSTANCES)
        r = self.package_for(root, "aarch64-macos")
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(os.path.join(root, "target/package/greet-1.2.0-aarch64-macos.tar.gz")) as t:
            names = t.getnames()
            plist = t.extractfile("greet-1.2.0-aarch64-macos/share/greet/greet@.plist.in").read().decode()
        self.assertNotIn("greet-1.2.0-aarch64-macos/share/greet/greet.plist", names)
        for text in ("<string>com.example.greet.INSTANCE</string>", "<string>--instance</string>",
                     "<string>INSTANCE</string>", "<key>KeepAlive</key>",
                     "<string>/Library/Logs/greet/INSTANCE/greet.log</string>"):
            self.assertIn(text, plist)

    def test_a_windows_target_gets_an_sc_exe_script(self) -> None:
        for name, manifest, want in (
            ("win", MANIFEST + "[package.service]\n", ['sc.exe create "greet" binPath=', 'obj= "NT SERVICE\\greet"']),
            ("win-inst", self.INSTANCES, ['sc.exe create "greet-%INSTANCE%" binPath=', "--instance %INSTANCE%",
                                          'set "STATE=%ProgramData%\\greet\\%INSTANCE%"']),
        ):
            root = self.project(name, manifest)
            r = self.package_for(root, "x86_64-windows")
            self.assertEqual(r.returncode, 0, r.stderr)
            out = os.path.join(root, "target/package")
            archive = "greet-1.2.0-x86_64-windows"
            with tarfile.open(os.path.join(out, archive + ".tar.gz")) as t:
                script = t.extractfile(f"{archive}/share/greet/greet-service.cmd").read().decode()
            for text in want + ["sc.exe failure", "restart/5000/restart/5000/restart/60000"]:
                self.assertIn(text, script)

    def test_service_goldens(self) -> None:
        goldens_dir = os.path.join(HERE, "goldens", "package")
        update = os.environ.get("CHARMI_UPDATE_PACKAGE_GOLDENS") == "1"
        got: dict[str, str] = {}

        # Single-instance Linux & macOS & Windows
        s_root = self.project("gold-single", SERVICE_MANIFEST)
        self.assertEqual(self.package(s_root).returncode, 0)
        with tarfile.open(self.archive(s_root)) as t:
            got["greet.service"] = t.extractfile(f"{TOP}/{UNIT}").read().decode()
            got["greet.socket"] = t.extractfile(f"{TOP}/{SOCKET}").read().decode()
        self.assertEqual(self.package_for(s_root, "aarch64-macos").returncode, 0)
        with tarfile.open(os.path.join(s_root, "target/package/greet-1.2.0-aarch64-macos.tar.gz")) as t:
            got["greet.plist"] = t.extractfile("greet-1.2.0-aarch64-macos/share/greet/greet.plist").read().decode()
        self.assertEqual(self.package_for(s_root, "x86_64-windows").returncode, 0)
        with tarfile.open(os.path.join(s_root, "target/package/greet-1.2.0-x86_64-windows.tar.gz")) as t:
            got["greet-service.cmd"] = t.extractfile(
                "greet-1.2.0-x86_64-windows/share/greet/greet-service.cmd"
            ).read().decode()

        # Multi-instance Linux & macOS & Windows
        i_root = self.project("gold-inst", self.INSTANCES)
        self.assertEqual(self.package(i_root).returncode, 0)
        with tarfile.open(self.archive(i_root)) as t:
            got["greet@.service"] = t.extractfile(f"{TOP}/lib/systemd/system/greet@.service").read().decode()
            got["greet@.socket"] = t.extractfile(f"{TOP}/lib/systemd/system/greet@.socket").read().decode()
            got["greet.target"] = t.extractfile(f"{TOP}/lib/systemd/system/greet.target").read().decode()
        self.assertEqual(self.package_for(i_root, "aarch64-macos").returncode, 0)
        with tarfile.open(os.path.join(i_root, "target/package/greet-1.2.0-aarch64-macos.tar.gz")) as t:
            got["greet@.plist.in"] = t.extractfile(
                "greet-1.2.0-aarch64-macos/share/greet/greet@.plist.in"
            ).read().decode()
        self.assertEqual(self.package_for(i_root, "x86_64-windows").returncode, 0)
        with tarfile.open(os.path.join(i_root, "target/package/greet-1.2.0-x86_64-windows.tar.gz")) as t:
            got["greet-inst-service.cmd"] = t.extractfile(
                "greet-1.2.0-x86_64-windows/share/greet/greet-service.cmd"
            ).read().decode()

        for fname, text in got.items():
            gpath = os.path.join(goldens_dir, fname)
            if update:
                os.makedirs(goldens_dir, exist_ok=True)
                with open(gpath, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
            else:
                self.assertTrue(os.path.isfile(gpath), f"missing golden {gpath}")
                with open(gpath, encoding="utf-8", newline="") as f:
                    self.assertEqual(text, f.read(), fname)


class ReleaseLayoutTest(PackageCase):
    """Symlinks (`[package.dist] links`), workspace-relative `include` (`../LICENSE`), `[package.dist] name`,
    and Charmi's own `charmc/charmi.toml` release layout."""

    def test_links_in_tarball_and_deb(self) -> None:
        manifest = DEB_MANIFEST.replace('[package.dist]\n', '[package.dist]\nlinks = { "bin/hi" = "greet" }\n')
        root = self.project("links", manifest)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(self.archive(root)) as t:
            m = t.getmember(TOP + "/bin/hi")
            self.assertTrue(m.issym())
            self.assertEqual(m.linkname, "greet")
            self.assertEqual((m.mode, m.size, m.uid, m.gid, m.mtime), (0o777, 0, 0, 0, int(EPOCH)))
        deb_path = os.path.join(root, "target/package", DEB)
        with tar_of(ar_members(slurp(deb_path, "rb"))[2][1]) as t:
            m = t.getmember("./usr/bin/hi")
            self.assertTrue(m.issym())
            self.assertEqual(m.linkname, "greet")
            self.assertEqual((m.mode, m.size, m.mtime), (0o777, 0, int(EPOCH)))
        if shutil.which("dpkg-deb"):
            listing = subprocess.run(["dpkg-deb", "--contents", deb_path], capture_output=True, text=True,
                                     timeout=TIMEOUT)
            self.assertEqual(listing.returncode, 0, listing.stderr)
            self.assertIn("./usr/bin/hi -> greet", listing.stdout)
            out = os.path.join(self.tmp, "unpacked-links")
            self.assertEqual(subprocess.run(["dpkg-deb", "-x", deb_path, out], timeout=TIMEOUT).returncode, 0)
            self.assertEqual(os.readlink(os.path.join(out, "usr/bin/hi")), "greet")

    def test_bad_links_and_include_paths_are_refused(self) -> None:
        cases = (
            ('[package.dist]\nlinks = ["bin/hi"]\n', "must be a table of string targets"),
            ('[package.dist]\nlinks = { "/bin/hi" = "greet" }\n', "not a clean archive path"),
            ('[package.dist]\nlinks = { "bin/../hi" = "greet" }\n', "not a clean archive path"),
            ('[package.dist]\nlinks = { "bin/hi" = "" }\n', "must be 1..100 bytes"),
            ('[package.dist]\ninclude = ["/etc/passwd"]\n', "not a relative file path"),
            ('[package.dist]\ninclude = ["a/../b"]\n', "not a relative file path"),
        )
        for i, (extra, want) in enumerate(cases):
            root = self.project(f"bad-{i}", MANIFEST + extra)
            r = self.package(root)
            self.assertEqual(r.returncode, 1, extra)
            self.assertIn(want, r.stderr, extra)

    def test_charmc_manifest_produces_charmi_tarball_and_debs(self) -> None:
        ws = os.path.join(self.tmp, "ws")
        pkg = os.path.join(ws, "charmc")
        os.makedirs(pkg)
        with open(os.path.join(ws, "charmi.toml"), "w") as f:
            f.write('[workspace]\nmembers = ["charmc"]\n')
        shutil.copy2(os.path.join(ROOT, "charmc/charmi.toml"), os.path.join(pkg, "charmi.toml"))
        for fname, body in (
            ("README.md", "# Charmi\n"),
            ("LICENSE", "Apache-2.0\n"),
            ("NOTICE", "Notice\n"),
            ("THIRD_PARTY_LICENSES.txt", "LLVM\n"),
            ("COMMIT", "deadbeef\n"),
        ):
            with open(os.path.join(ws, fname), "w") as f:
                f.write(body)
        env = {**os.environ, "HOME": self.tmp, "SOURCE_DATE_EPOCH": EPOCH}
        for tgt, deb_arch in (("x86_64-linux", "amd64"), ("aarch64-linux", "arm64")):
            r = subprocess.run([*_compiler.command(), "package", "--prebuilt", self.elf,
                                "--target", tgt, "--format", "deb"], cwd=pkg, env=env,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stderr)
            top = f"charmi-0.1.0-{tgt}"
            tgz = os.path.join(pkg, "target/package", f"{top}.tar.gz")
            deb = os.path.join(pkg, "target/package", f"charmi_0.1.0_{deb_arch}.deb")
            self.assertTrue(os.path.isfile(tgz), tgz)
            self.assertTrue(os.path.isfile(deb), deb)
            with tarfile.open(tgz) as t:
                names = t.getnames()
                self.assertIn(f"{top}/bin/charmc", names)
                sym = t.getmember(f"{top}/bin/charmi")
                self.assertTrue(sym.issym())
                self.assertEqual(sym.linkname, "charmc")
                for doc in ("README.md", "LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.txt", "COMMIT"):
                    self.assertIn(f"{top}/share/doc/charmi/{doc}", names)
            with tar_of(ar_members(slurp(deb, "rb"))[1][1]) as t:
                ctl = t.extractfile("./control").read().decode()
            self.assertIn(f"Package: charmi\nVersion: 0.1.0\nArchitecture: {deb_arch}\n", ctl)
            with tar_of(ar_members(slurp(deb, "rb"))[2][1]) as t:
                dnames = t.getnames()
                self.assertIn("./usr/bin/charmc", dnames)
                sym = t.getmember("./usr/bin/charmi")
                self.assertTrue(sym.issym())
                self.assertEqual(sym.linkname, "charmc")
                for doc in ("README.md", "LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.txt", "COMMIT"):
                    self.assertIn(f"./usr/share/doc/charmi/{doc}", dnames)


class SigningTest(PackageCase):
    def _run_pkg(self, root: str, *args: str, stdin_text: str | None = None,
                 extra_env: dict | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ, "HOME": self.tmp, "SOURCE_DATE_EPOCH": EPOCH}
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [*_compiler.command(), "package", *args],
            cwd=root,
            env=env,
            input=stdin_text,
            stdin=subprocess.DEVNULL if stdin_text is None else None,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        )

    def test_keygen_sign_verify_reproducible_and_tamper(self) -> None:
        root = self.project("signed")
        pw_file = os.path.join(root, "pw.txt")
        with open(pw_file, "w") as f:
            f.write("s3cr3t-pass\n")

        # keygen with passphrase file, 0600 permissions, refuse overwrite without --force.
        r = self._run_pkg(root, "keygen", "--out", "release", "--passphrase-file", pw_file)
        self.assertEqual(r.returncode, 0, r.stderr)
        key_path = os.path.join(root, "release.key")
        pub_path = os.path.join(root, "release.pub")
        self.assertTrue(os.path.isfile(key_path))
        self.assertTrue(os.path.isfile(pub_path))
        self.assertEqual(os.stat(key_path).st_mode & 0o777, 0o600)
        pub_b64 = ""
        for line in r.stdout.splitlines():
            if line.startswith("public key: "):
                pub_b64 = line.split("public key: ", 1)[1].strip()
        self.assertTrue(pub_b64.startswith("RW"), r.stdout)

        r_dup = self._run_pkg(root, "keygen", "--out", "release", "--passphrase-file", pw_file)
        self.assertEqual(r_dup.returncode, 1)
        self.assertIn("already exists", r_dup.stderr)

        # --force over a pre-existing world-readable key still ends 0600.
        os.chmod(key_path, 0o644)
        r_force = self._run_pkg(root, "keygen", "--out", "release", "--passphrase-file", pw_file, "--force")
        self.assertEqual(r_force.returncode, 0, r_force.stderr)
        self.assertEqual(os.stat(key_path).st_mode & 0o777, 0o600)
        pub_b64 = ""
        for line in r_force.stdout.splitlines():
            if line.startswith("public key: "):
                pub_b64 = line.split("public key: ", 1)[1].strip()

        # Sign tarball, deb and SHA256SUMS.
        r_pkg = self._run_pkg(
            root, "--prebuilt", self.elf, "--target", "x86_64-linux", "--format", "deb",
            "--sign", key_path, "--passphrase-file", pw_file,
        )
        self.assertEqual(r_pkg.returncode, 0, r_pkg.stderr)
        tgz = self.archive(root)
        deb = os.path.join(root, "target/package/greet_1.2.0_amd64.deb")
        sums = os.path.join(root, "target/package/SHA256SUMS")
        for f in (tgz, deb, sums):
            self.assertTrue(os.path.isfile(f + ".minisig"), f + ".minisig")

        # Verify with --pub and with raw --public-key.
        rv1 = self._run_pkg(root, "verify", tgz, "--pub", pub_path)
        self.assertEqual(rv1.returncode, 0, rv1.stderr)
        self.assertIn(f"timestamp:{EPOCH}\tfile:{TOP}.tar.gz", rv1.stdout)
        rv2 = self._run_pkg(root, "verify", deb, "--public-key", pub_b64)
        self.assertEqual(rv2.returncode, 0, rv2.stderr)
        rv3 = self._run_pkg(root, "verify", sums, "--pub", pub_path)
        self.assertEqual(rv3.returncode, 0, rv3.stderr)

        # Deterministic signatures with SOURCE_DATE_EPOCH.
        first_sig = slurp(tgz + ".minisig", "rb")
        r_pkg2 = self._run_pkg(
            root, "--prebuilt", self.elf, "--target", "x86_64-linux", "--format", "deb",
            "--sign", key_path, "--passphrase-file", pw_file,
        )
        self.assertEqual(r_pkg2.returncode, 0, r_pkg2.stderr)
        self.assertEqual(first_sig, slurp(tgz + ".minisig", "rb"))

        # Wrong passphrase is rejected.
        bad_pw = os.path.join(root, "bad.txt")
        with open(bad_pw, "w") as f:
            f.write("wrong\n")
        r_bad_pw = self._run_pkg(
            root, "--prebuilt", self.elf, "--target", "x86_64-linux",
            "--sign", key_path, "--passphrase-file", bad_pw,
        )
        self.assertEqual(r_bad_pw.returncode, 1)
        self.assertIn("wrong passphrase", r_bad_pw.stderr)

        # Passphrase via stdin prompt works.
        r_stdin = self._run_pkg(
            root, "--prebuilt", self.elf, "--target", "x86_64-linux",
            "--sign", key_path, stdin_text="s3cr3t-pass\n",
        )
        self.assertEqual(r_stdin.returncode, 0, r_stdin.stderr)

        # Tampered artifact fails verify.
        data = bytearray(slurp(tgz, "rb"))
        data[-1] ^= 0xFF
        with open(tgz, "wb") as f:
            f.write(data)
        rv_bad = self._run_pkg(root, "verify", tgz, "--pub", pub_path)
        self.assertEqual(rv_bad.returncode, 1)
        self.assertIn("does not match", rv_bad.stderr)

    def test_manifest_sign_key_unencrypted(self) -> None:
        root = self.project("autosign", MANIFEST + '[package.dist]\nsign-key = "ci.key"\n')
        r_kg = self._run_pkg(root, "keygen", "--out", "ci.key", "--no-passphrase")
        self.assertEqual(r_kg.returncode, 0, r_kg.stderr)
        r_pkg = self._run_pkg(root, "--prebuilt", self.elf, "--target", "x86_64-linux")
        self.assertEqual(r_pkg.returncode, 0, r_pkg.stderr)
        tgz = self.archive(root)
        self.assertTrue(os.path.isfile(tgz + ".minisig"))
        rv = self._run_pkg(root, "verify", tgz, "--pub", os.path.join(root, "ci.pub"))
        self.assertEqual(rv.returncode, 0, rv.stderr)

    def test_external_sign_hook_and_conflict(self) -> None:
        manifest = (
            MANIFEST
            + '[package.dist]\nsign = "printf \'%s:%s\' \\"$SIGN_TOKEN\\" \\"{file}\\" > \\"{file}.extsig\\""\n'
            + '[package.dist.hooks]\npass-env = ["SIGN_TOKEN"]\n'
        )
        root = self.project("hooked", manifest)
        r = self._run_pkg(
            root, "--prebuilt", self.elf, "--target", "x86_64-linux",
            extra_env={"SIGN_TOKEN": "tok42"},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        tgz = self.archive(root)
        sums = os.path.join(root, "target/package/SHA256SUMS")
        self.assertEqual(slurp(tgz + ".extsig"), f"tok42:target/package/{TOP}.tar.gz")
        self.assertEqual(slurp(sums + ".extsig"), "tok42:target/package/SHA256SUMS")

        # Conflict between external hook and --sign is refused.
        r_conflict = self._run_pkg(
            root, "--prebuilt", self.elf, "--target", "x86_64-linux", "--sign", "some.key",
        )
        self.assertEqual(r_conflict.returncode, 1)
        self.assertIn("cannot use both", r_conflict.stderr)

    @unittest.skipUnless(shutil.which("minisign"), "minisign not installed")
    def test_minisign_cli_interop(self) -> None:
        root = self.project("interop")
        r_kg = self._run_pkg(root, "keygen", "--out", "rel", "--no-passphrase")
        self.assertEqual(r_kg.returncode, 0, r_kg.stderr)
        r_pkg = self._run_pkg(root, "--prebuilt", self.elf, "--target", "x86_64-linux", "--sign", "rel.key")
        self.assertEqual(r_pkg.returncode, 0, r_pkg.stderr)
        tgz = self.archive(root)
        ms = subprocess.run(["minisign", "-V", "-p", "rel.pub", "-m", tgz], cwd=root,
                            capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(ms.returncode, 0, ms.stderr)


class SecurityHardeningTest(PackageCase):
    """Regression tests for App Packager security findings C-3, H-3, H-4, and M-3."""

    def test_c3_unit_validation_and_shell_quoting(self) -> None:
        root = self.project("c3-bad", DEB_MANIFEST)
        unit_dir = os.path.join(root, "target/release/artifacts/lib/systemd/system")
        os.makedirs(unit_dir, exist_ok=True)
        with open(os.path.join(unit_dir, "evil;id.service"), "w") as f:
            f.write("[Unit]\n")
        r = self.package(root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("invalid systemd unit path", r.stderr)

        # Valid unit + .d drop-in + @.service template: only the valid unit is enabled, shell-quoted.
        root2 = self.project("c3-ok", DEB_MANIFEST)
        u2 = os.path.join(root2, "target/release/artifacts/lib/systemd/system")
        os.makedirs(os.path.join(u2, "greet.service.d"), exist_ok=True)
        with open(os.path.join(u2, "greet.service"), "w") as f:
            f.write("[Unit]\n")
        with open(os.path.join(u2, "worker@.service"), "w") as f:
            f.write("[Unit]\n")
        with open(os.path.join(u2, "greet.service.d/override.conf"), "w") as f:
            f.write("[Service]\n")
        r2 = self.package(root2)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        with tar_of(ar_members(slurp(os.path.join(root2, "target/package", DEB), "rb"))[1][1]) as t:
            postinst = t.extractfile("./postinst").read().decode()
            prerm = t.extractfile("./prerm").read().decode()
        self.assertIn("systemctl enable --now 'greet.service'", postinst)
        self.assertIn("systemctl disable --now 'greet.service'", prerm)
        self.assertNotIn("worker@", postinst)
        self.assertNotIn("override.conf", postinst)

    def test_h3_include_confinement_links_and_metadata(self) -> None:
        cases = (
            (MANIFEST + '[package.dist]\ninclude = ["../../../../../../etc/passwd"]\n',
             "escapes the package or workspace root"),
            (MANIFEST + '[package.dist]\nlinks = { "share/out" = "../../../../tmp" }\n',
             "escapes the package prefix"),
            (MANIFEST + '[package.dist]\nlinks = { "bin/abs" = "/etc/passwd" }\n',
             "escapes the package prefix"),
            ('[package]\nname = "../evil"\nversion = "1.0.0"\n', "invalid [package] name"),
            (MANIFEST + '[package.dist]\nname = "../../../cron.d"\n', "invalid [package.dist] name"),
            ('[package]\nname = "greet"\nversion = "1.0/../x"\n', "invalid [package] version"),
        )
        for i, (manifest, want) in enumerate(cases):
            root = self.project(f"h3-{i}", manifest)
            r = self.package(root)
            self.assertEqual(r.returncode, 1, manifest)
            self.assertIn(want, r.stderr, manifest)

        # Invalid --target rejected.
        root_t = self.project("h3-tgt", MANIFEST)
        env = {**os.environ, "HOME": self.tmp, "SOURCE_DATE_EPOCH": EPOCH}
        rt = subprocess.run([*_compiler.command(), "package", "--prebuilt", self.elf,
                             "--target", "../bad"], cwd=root_t, env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(rt.returncode, 1)
        self.assertIn("invalid target name", rt.stderr)

        # Symlink-parent Tar-Slip collision refused.
        root_s = self.project("h3-slip", MANIFEST + '[package.dist]\nlinks = { "share/esc" = "../bin" }\n')
        os.makedirs(os.path.join(root_s, "target/release/artifacts/share/esc"), exist_ok=True)
        with open(os.path.join(root_s, "target/release/artifacts/share/esc/job"), "w") as f:
            f.write("x\n")
        rs = self.package(root_s)
        self.assertEqual(rs.returncode, 1)
        self.assertIn("collides with a staged file or directory", rs.stderr)

    def test_h4_sdunit_injection_and_credentials_refused(self) -> None:
        cases = (
            ('[package]\nname = "greet"\nversion = "1.2.0"\ndescription = "hi\\n[Service]\\nProtectSystem=no"\n'
             '[package.service]\n', "control character"),
            (MANIFEST + '[package.service]\nlisten = "127.0.0.1:80\\nExecStart=/bin/sh"\n',
             "control character"),
            (MANIFEST + '[package.service]\nsystemd = 252\ncredentials = ["k:/etc/shadow"]\n',
             "invalid credential ID"),
            (MANIFEST + '[package.service]\nsystemd = 252\ncredentials = ["../shadow"]\n',
             "invalid credential ID"),
        )
        for i, (manifest, want) in enumerate(cases):
            root = self.project(f"h4-{i}", manifest)
            r = self.package(root)
            self.assertEqual(r.returncode, 1, manifest)
            self.assertIn(want, r.stderr, manifest)

    def test_m3_prestaged_env_keeps_0600_mode(self) -> None:
        root = self.project("m3-env", DEB_MANIFEST + "[package.service]\n")
        env_dir = os.path.join(root, "target/release/artifacts/etc/greet")
        os.makedirs(env_dir, exist_ok=True)
        env_file = os.path.join(env_dir, "greet.env")
        with open(env_file, "w") as f:
            f.write("# template\n")
        os.chmod(env_file, 0o644)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(self.archive(root)) as t:
            m = t.getmember(f"{TOP}/etc/greet/greet.env")
            self.assertEqual(m.mode, 0o600)
        with tar_of(ar_members(slurp(os.path.join(root, "target/package", DEB), "rb"))[2][1]) as t:
            m = t.getmember("./usr/share/greet/etc-defaults/greet/greet.env.default")
            self.assertEqual(m.mode, 0o600)


def description_of(deb: str) -> str:
    """The deb's `Description` field (synopsis and extended lines), by dpkg-deb's reading of it."""
    out = subprocess.run(["dpkg-deb", "--field", deb, "Description"], capture_output=True, text=True, timeout=TIMEOUT)
    return out.stdout


@unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb is not installed")
class LongDescriptionTest(PackageCase):
    """The .deb's extended Description: `long-description`, else the program's `about.txt`, else the README."""

    README = "# greet\n\n[![CI](x.svg)](ci)\n\nGreets **people** with [style](https://e.org).\n\n## Install\n\nno\n"

    def deb(self, root: str) -> str:
        return os.path.join(root, "target/package", DEB)

    def test_long_description_from_the_manifest_override(self) -> None:
        root = self.project("ovr", DEB_MANIFEST.replace("recommends", 'long-description = "Override.\\n\\nMore."\nrecommends'))
        self.write(root, "README.md", self.README)
        self.assertEqual(self.package(root).returncode, 0)
        self.assertEqual(description_of(self.deb(root)), "Say hello to people\n Override.\n .\n More.\n")

    def test_long_description_from_cli_doc(self) -> None:
        root = self.project("about", DEB_MANIFEST)
        self.write(root, "target/release/artifacts/share/doc/greet/about.txt", "Greets people.\nTwice.")
        self.write(root, "README.md", self.README)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(description_of(self.deb(root)), "Say hello to people\n Greets people.\n Twice.\n")
        listing = subprocess.run(["dpkg-deb", "--contents", self.deb(root)], capture_output=True, text=True).stdout
        self.assertNotIn("share/doc/greet/about.txt", listing)
        with tarfile.open(self.archive(root)) as t:
            self.assertFalse([n for n in t.getnames() if n.endswith("/about.txt")])

    def test_long_description_from_readme(self) -> None:
        root = self.project("readme", DEB_MANIFEST)
        self.write(root, "README.md", self.README)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(description_of(self.deb(root)), "Say hello to people\n Greets people with style.\n")
        self.assertNotIn("extended description", r.stderr)

    def test_long_description_none_notes(self) -> None:
        root = self.project("none", DEB_MANIFEST)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("note: the .deb has no extended description: document the @cli.app struct or add a README",
                      r.stderr)
        self.assertEqual(description_of(self.deb(root)), "Say hello to people\n")

    def test_a_long_synopsis_warns(self) -> None:
        root = self.project("long", DEB_MANIFEST.replace("Say hello to people", "x" * 90))
        r = self.package(root)
        self.assertIn("`[package] description` is over 80 bytes", r.stderr)
        self.assertIn("the long text comes from the @cli.app doc or README", r.stderr)

    @staticmethod
    def write(root: str, rel: str, text: str) -> None:
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)


class ToolchainPinTest(PackageCase):
    """A workspace `toolchain` pin that is not this charmi: an error for `package`, a warning for `build`."""

    PIN = 'toolchain = "deadbeefcafe"\n'

    def test_mismatch_fails_package_with_help(self) -> None:
        root = self.project("pin", MANIFEST + self.PIN)
        r = self.package(root)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error: this workspace pins toolchain deadbeefcafe but charmi is ", r.stderr)
        self.assertIn("switch to that build", r.stderr)
        self.assertIn("charmi toolchain pin", r.stderr)
        self.assertIn("--allow-toolchain-mismatch", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(root, "target/package")))

    def test_the_flag_allows_it(self) -> None:
        root = self.project("pinok", MANIFEST + self.PIN)
        r = self.package(root, "--allow-toolchain-mismatch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("note: this workspace pins toolchain deadbeefcafe", r.stderr)
        self.assertTrue(os.path.exists(self.archive(root)))

    def test_build_still_only_warns(self) -> None:
        root = self.project("pinbuild", MANIFEST + self.PIN)
        os.makedirs(os.path.join(root, "src"))
        self.write_main(root)
        r = subprocess.run([*_compiler.command(), "check"], cwd=root, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning: this workspace pins toolchain deadbeefcafe", r.stderr)

    @staticmethod
    def write_main(root: str) -> None:
        with open(os.path.join(root, "src", "main.charmi"), "w") as f:
            f.write("pub fn main(env: Env) !void {\n    env.finish()\n    Ok()\n}\n")


class PlanAndEventsTest(PackageCase):
    """`--dry-run` (the sysroot plan, nothing written), `--json` (artifact events) and THIRD_PARTY.md."""

    def test_dry_run_prints_the_tree_and_writes_nothing(self) -> None:
        root = self.project("dry", MANIFEST + '[package.dist]\nlinks = { "bin/hi" = "greet" }\n')
        r = self.package(root, "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual(lines[0].split("  ", 1)[0], TOP + "/")
        rows = {ln.split()[1]: ln for ln in lines[1:]}
        size = len(static_elf())
        self.assertEqual(rows["bin/greet"].split(), [str(size), "bin/greet", "<-", self.elf])
        self.assertIn("<- build artifacts", rows["share/man/man1/greet.1"])
        self.assertIn("<- LICENSE* and [package.dist] include", rows["share/doc/greet/LICENSE"])
        self.assertIn("<- generated: the vendored dependencies' licenses", rows["share/doc/greet/THIRD_PARTY.md"])
        self.assertIn("bin/hi -> greet", rows["bin/hi"])
        self.assertIn("<- [package.dist] links", rows["bin/hi"])
        self.assertFalse(os.path.exists(self.archive(root)))
        self.assertFalse(os.path.exists(os.path.join(root, "target/package/SHA256SUMS")))

    def test_dry_run_json_emits_staged_manifest(self) -> None:
        root = self.project("both", MANIFEST + '[package.dist]\nlinks = { "bin/hi" = "greet" }\n')
        r = self.package(root, "--dry-run", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        events = [json.loads(ln) for ln in r.stdout.splitlines()]
        staged = [e for e in events if e["type"] == "staged"]
        self.assertTrue(staged, events)
        by_path = {e["path"]: e for e in staged}
        self.assertEqual(by_path["bin/greet"]["kind"], "binary")
        self.assertEqual(by_path["bin/greet"]["size"], len(static_elf()))
        self.assertEqual(by_path["bin/greet"]["source"], self.elf)
        self.assertEqual(by_path["share/man/man1/greet.1"]["kind"], "man")
        self.assertEqual(by_path["share/doc/greet/LICENSE"]["kind"], "doc")
        self.assertEqual(by_path["bin/hi"]["kind"], "symlink")
        self.assertEqual(by_path["bin/hi"]["size"], 0)
        self.assertEqual(by_path["bin/hi"]["link_target"], "greet")
        self.assertEqual(events[-1], {"type": "finished", "status": "ok", "exit": 0, "profile": "release"})
        self.assertFalse(os.path.exists(self.archive(root)))

    def test_show_prints_generated_unit_without_building(self) -> None:
        root = self.project("show", MANIFEST + '[package.service]\nkind = "notify"\n')
        # Remove source/binary requirement: --show runs with no build at all.
        r = subprocess.run([*_compiler.command(), "package", "--target", "x86_64-linux", "--show",
                            "lib/systemd/system/greet.service"],
                           cwd=root, env={**os.environ, "HOME": self.tmp},
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("[Service]\nType=notify\n", r.stdout)
        self.assertIn("ExecStart=/usr/bin/greet\n", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(root, "target/package")))

        missing = subprocess.run([*_compiler.command(), "package", "--target", "x86_64-linux", "--show",
                                  "lib/systemd/system/missing.service"],
                                 cwd=root, env={**os.environ, "HOME": self.tmp},
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(missing.returncode, 1)
        self.assertIn("no staged file at `lib/systemd/system/missing.service`", missing.stderr)

    def test_etc_stages_by_basename_and_explicit_dst(self) -> None:
        extra = (
            '[package.dist]\n'
            'etc = ["data/dist/greet.toml", { src = "data/dist/prod.toml", dst = "conf.d/override.toml" }]\n'
        )
        root = self.project("etc-base", MANIFEST + extra)
        os.makedirs(os.path.join(root, "data/dist"), exist_ok=True)
        with open(os.path.join(root, "data/dist/greet.toml"), "w") as f:
            f.write("port = 7777\n")
        with open(os.path.join(root, "data/dist/prod.toml"), "w") as f:
            f.write("prod = true\n")
        r = self.package(root, "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        staged = {e["path"]: e for e in (json.loads(ln) for ln in r.stdout.splitlines()) if e["type"] == "staged"}
        self.assertEqual(staged["etc/greet/greet.toml"]["source"], "data/dist/greet.toml")
        self.assertEqual(staged["etc/greet/greet.toml"]["kind"], "config")
        self.assertEqual(staged["etc/greet/conf.d/override.toml"]["source"], "data/dist/prod.toml")
        with tarfile.open(self.archive(root)) as t:
            names = t.getnames()
            self.assertNotIn(TOP + "/etc/greet/data/dist/greet.toml", names)
            self.assertEqual(t.extractfile(TOP + "/etc/greet/greet.toml").read(), b"port = 7777\n")
            self.assertEqual(t.extractfile(TOP + "/etc/greet/conf.d/override.toml").read(), b"prod = true\n")

    def test_etc_lints_bad_entries_duplicates_and_handwritten_units(self) -> None:
        bad_cases = (
            ('[package.dist]\netc = [123]\n', "must be strings or `{ src = \"...\", dst = \"...\" }` tables"),
            ('[package.dist]\netc = [{ src = "a.toml", dst = "../evil" }]\n', "is not clean"),
            ('[package.dist]\netc = [{ src = "a.toml", bogus = "x" }]\n', "unknown key `bogus`"),
            ('[package.dist]\netc = ["missing.toml"]\n', "does not exist"),
            ('[package.dist]\netc = ["a/same.toml", "b/same.toml"]\n', "two `[package.dist] etc` entries stage to"),
        )
        for i, (extra, want) in enumerate(bad_cases):
            root = self.project(f"etc-bad-{i}", MANIFEST + extra)
            os.makedirs(os.path.join(root, "a"), exist_ok=True)
            os.makedirs(os.path.join(root, "b"), exist_ok=True)
            for p in ("a.toml", "a/same.toml", "b/same.toml"):
                with open(os.path.join(root, p), "w") as f:
                    f.write("ok = true\n")
            r = self.package(root)
            self.assertEqual(r.returncode, 1, extra)
            self.assertIn(want, r.stderr, extra)

    def test_json_artifact_events(self) -> None:
        root = self.project("json")
        r = self.package(root, "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        events = [json.loads(ln) for ln in r.stdout.splitlines()]
        staged = [e for e in events if e["type"] == "staged"]
        self.assertTrue(staged, events)
        for e in staged:
            self.assertTrue({"path", "size", "source", "kind"} <= set(e.keys()), e)
        tail = [e for e in events if e["type"] != "staged"]
        self.assertEqual([e["type"] for e in tail], ["artifact", "artifact", "finished"])
        archive, sums, finished = tail
        self.assertEqual(archive["path"], f"target/package/{TOP}.tar.gz")
        data = slurp(self.archive(root), "rb")
        self.assertEqual((archive["size"], archive["sha256"]), (len(data), hashlib.sha256(data).hexdigest()))
        self.assertEqual(sums["path"], "target/package/SHA256SUMS")
        self.assertEqual(sums["sha256"], hashlib.sha256(slurp(os.path.join(root, "target/package/SHA256SUMS"), "rb")).hexdigest())
        self.assertEqual(finished, {"type": "finished", "status": "ok", "exit": 0, "profile": "release"})

    def test_third_party_markdown_is_staged_and_an_include_wins(self) -> None:
        root = self.project("tp")
        self.assertEqual(self.package(root).returncode, 0)
        with tarfile.open(self.archive(root)) as t:
            text = t.extractfile(TOP + "/share/doc/greet/THIRD_PARTY.md").read().decode()
        self.assertTrue(text.startswith("# Third-party licenses\n"), text[:60])
        mine = self.project("own", MANIFEST + '[package.dist]\ninclude = ["THIRD_PARTY.md"]\n')
        with open(os.path.join(mine, "THIRD_PARTY.md"), "w") as f:
            f.write("ours\n")
        self.assertEqual(self.package(mine).returncode, 0)
        with tarfile.open(self.archive(mine)) as t:
            self.assertEqual(t.extractfile(TOP + "/share/doc/greet/THIRD_PARTY.md").read(), b"ours\n")


if __name__ == "__main__":
    unittest.main()
