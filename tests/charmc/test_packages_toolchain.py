"""First-party packages from the toolchain (`web = "toolchain"`, D-XXXX packages): resolution beside the toolchain's
std, `charmi add web`, and the diagnostics of a missing or unknown first-party package.  The toolchain is a temporary
tree (`std` linked to this checkout's, `pkg/web` a small fixture) named by `CHARMI_STDLIB`.

    uv run python -m unittest tests.charmc.test_packages_toolchain   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 300.0

WEB_MANIFEST = '[package]\nname = "web"\nversion = "0.1.0"\n'
WEB_SRC = (
    'import std.env.Env\n'
    'import std.http\n'
    'pub fn hello() []u8 { "hello from web" }\n'
    'pub fn tailscale_login(req: &http.Request) ?[]u8 { req.header("tailscale-user-login") }\n'
    'pub fn Live(comptime T: type) type {\n'
    '    struct {\n'
    '        pub value: T,\n'
    '        const Self = @This()\n'
    '        pub fn init(env: &Env, value: T) Self {\n'
    '            let _ = env\n'
    '            Self { value: value }\n'
    '        }\n'
    '    }\n'
    '}\n'
)

MAIN_IMPORTING_WEB = """import std.env.Env
import std.io
import web

const Holder = struct { web: u32 }

pub fn main(env: Env) void {
    defer env.finish()
    var out = env.stdout()
    let h = Holder { web: 7 }
    let _ = io.println(&mut out, "{} {}", web.hello(), h.web)
}
"""


class ToolchainCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-tcpkg-")
        self.toolchain = os.path.join(self.tmp, "toolchain")
        os.makedirs(self.toolchain)
        os.symlink(os.path.join(ROOT, "std"), os.path.join(self.toolchain, "std"))
        self.write(os.path.join(self.toolchain, "pkg", "web", "charmi.toml"), WEB_MANIFEST)
        self.write(os.path.join(self.toolchain, "pkg", "web", "src", "web.charmi"), WEB_SRC)
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def write(path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    @staticmethod
    def read(path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()

    def charmi(self, *args: str, cwd: str) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["CHARMI_STDLIB"] = os.path.join(self.toolchain, "std")
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        return subprocess.run([*_compiler.command(), *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=TIMEOUT)

    def app(self, deps: str, main: str = MAIN_IMPORTING_WEB) -> str:
        d = os.path.join(self.tmp, "app")
        self.write(os.path.join(d, "charmi.toml"), f'[package]\nname = "app"\n\n[dependencies]\n{deps}')
        self.write(os.path.join(d, "src", "main.charmi"), main)
        return d


class ToolchainPackageTests(ToolchainCase):
    def test_a_toolchain_dependency_imports_the_toolchains_package(self) -> None:
        app = self.app('web = "toolchain"\n')
        r = self.charmi("run", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "hello from web 7")

    def test_charmi_add_web_writes_a_toolchain_dependency(self) -> None:
        app = self.app("")
        r = self.charmi("add", "web", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('web = "toolchain"', self.read(os.path.join(app, "charmi.toml")))
        again = self.charmi("add", "web", cwd=app)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.read(os.path.join(app, "charmi.toml")).count("web ="), 1)
        run = self.charmi("run", cwd=app)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "hello from web 7")

    def test_charmi_add_web_says_what_toolchain_means(self) -> None:
        r = self.charmi("add", "web", cwd=self.app(""))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Adding web (toolchain) to [dependencies]", r.stderr)
        self.assertRegex(r.stderr, r"web: the package shipped with your toolchain \(charmc [0-9a-f]{12}\); use it with `import web`")

    def test_importing_a_first_party_package_that_is_not_a_dependency(self) -> None:
        app = self.app("")
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[N0201]: package `web` is not a dependency of `app`", r.stderr)
        self.assertIn("run `charmi add web`", r.stderr)
        self.assertIn("main.charmi:3", r.stderr)

    def test_toolchain_names_only_first_party_packages(self) -> None:
        app = self.app('util = "toolchain"\n', main="pub fn main() i32 { 0 }\n")
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("K0001", r.stderr)
        self.assertIn("which is not a first-party package", r.stderr)

    def test_a_toolchain_without_the_package(self) -> None:
        shutil.rmtree(os.path.join(self.toolchain, "pkg"))
        app = self.app('web = "toolchain"\n')
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("K0101", r.stderr)
        self.assertIn("the toolchain has no package `web`", r.stderr)


class PatchTests(ToolchainCase):
    """`[patch]`, `charmi.local.toml` and `charmi dev`."""

    def checkout(self) -> str:
        d = os.path.join(self.tmp, "checkout", "web")
        self.write(os.path.join(d, "charmi.toml"), WEB_MANIFEST)
        self.write(os.path.join(d, "src", "web.charmi"), 'pub fn hello() []u8 { "hello from a checkout" }\n')
        return d

    def test_charmi_dev_builds_the_dependency_from_a_checkout(self) -> None:
        self.checkout()
        app = self.app('web = "toolchain"\n')
        r = self.charmi("dev", "web", "../checkout/web", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('web = { path = "../checkout/web" }', self.read(os.path.join(app, "charmi.local.toml")))
        self.assertIn("charmi.local.toml", self.read(os.path.join(app, ".gitignore")))
        run = self.charmi("run", cwd=app)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "hello from a checkout 7")
        self.assertIn("web: using", run.stderr)
        # A second `charmi dev` does not add .gitignore's line again.
        self.assertEqual(self.charmi("dev", "web", "../checkout/web", cwd=app).returncode, 0)
        self.assertEqual(self.read(os.path.join(app, ".gitignore")).count("charmi.local.toml"), 1)
        off = self.charmi("dev", "web", "--off", cwd=app)
        self.assertEqual(off.returncode, 0, off.stderr)
        run = self.charmi("run", cwd=app)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "hello from web 7")
        self.assertNotIn("web: using", run.stderr)

    def test_a_committed_patch_in_charmi_toml(self) -> None:
        self.checkout()
        app = self.app('web = "toolchain"\n\n[patch]\nweb = { path = "../checkout/web" }\n')
        run = self.charmi("run", cwd=app)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "hello from a checkout 7")

    def test_a_patch_to_a_missing_directory_is_an_error_at_its_line(self) -> None:
        app = self.app('web = "toolchain"\n')
        self.write(os.path.join(app, "charmi.local.toml"), '[patch]\nweb = { path = "../nowhere" }\n')
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[K0101]: the `[patch]` of `web`", r.stderr)
        self.assertIn("charmi.local.toml:2", r.stderr)

    def test_a_patch_must_be_a_path(self) -> None:
        app = self.app('web = "toolchain"\n')
        self.write(os.path.join(app, "charmi.local.toml"), '[patch]\nweb = "toolchain"\n')
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("is not a local directory", r.stderr)


MAIN_BEFORE_THE_MOVE = """import std.env.Env
import std.http
import std.io
import std.web

fn who(req: &http.Request) ?[]u8 { http.tailscale_login(req) }

pub fn main(env: Env) void {
    defer env.finish()
    var out = env.stdout()
    let _ = who
    let live = web.Live(u32).init(env.allocator(), 7)
    let _ = io.println(&mut out, "{} {}", web.hello(), live.value)
}
"""


class FixTests(ToolchainCase):
    """`charmi fix` moves code from std.web to the package `web` (temporary, lsp.fix_web_move)."""

    def test_fix_rewrites_imports_adds_the_dependency_and_is_idempotent(self) -> None:
        app = self.app("", main=MAIN_BEFORE_THE_MOVE)
        r = self.charmi("fix", "--allow-dirty", cwd=app)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        main = self.read(os.path.join(app, "src", "main.charmi"))
        self.assertIn("\nimport web\n", main)
        self.assertNotIn("std.web", main)
        self.assertIn("web.tailscale_login(req)", main)
        self.assertIn("web.Live(u32).init(&env, 7)", main)
        self.assertIn('web = "toolchain"', self.read(os.path.join(app, "charmi.toml")))
        self.assertIn("http.tailscale_login -> web.tailscale_login", r.stdout)
        run = self.charmi("run", cwd=app)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "hello from web 7")
        again = self.charmi("fix", "--allow-dirty", cwd=app)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertNotIn("moved to web", again.stdout)
        self.assertEqual(self.read(os.path.join(app, "src", "main.charmi")), main)
        self.assertEqual(self.read(os.path.join(app, "charmi.toml")).count("web ="), 1)


MOVED_HELP = "(package `web`; run `charmi add web` / `charmi fix`)"


class MovedNameDiagnosticTests(ToolchainCase):
    """A removed std.web path or moved name says where it went (temporary, lsp.fix_web_moves)."""

    def check(self, main: str) -> str:
        r = self.charmi("check", cwd=self.app('web = "toolchain"\n', main=main))
        self.assertNotEqual(r.returncode, 0)
        return r.stderr

    def test_a_moved_name_through_its_module(self) -> None:
        err = self.check("import std.http\n\nfn who(req: &http.Request) ?[]u8 { http.tailscale_login(req) }\n"
                         "pub fn main() i32 { let _ = who\n0 }\n")
        self.assertIn("moved to `web.tailscale_login` " + MOVED_HELP, err)

    def test_a_moved_name_imported_by_item(self) -> None:
        err = self.check("import std.http.tailscale_login\n\npub fn main() i32 { 0 }\n")
        self.assertIn("moved to `web.tailscale_login` " + MOVED_HELP, err)

    def test_a_moved_std_web_module(self) -> None:
        err = self.check("import std.web.live\n\npub fn main() i32 { 0 }\n")
        self.assertIn("moved to `web.live` " + MOVED_HELP, err)

    def test_a_module_that_stayed_gets_no_move_help(self) -> None:
        err = self.check("import std.web.nothing\n\npub fn main() i32 { 0 }\n")
        self.assertNotIn("moved to", err)


if __name__ == "__main__":
    unittest.main()
