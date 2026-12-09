"""First-party packages from the toolchain (`web = "toolchain"`, D-XXXX packages): resolution beside the toolchain's
std, `charmi add web`, the diagnostics of a missing or unknown first-party package, the toolchain in `charmi.lock`,
diagnostics that name a package's files by the package, and git dependencies in a `subdir` of their repository.  The toolchain is a temporary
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
from tests import gitrepo  # noqa: E402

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
        env["CHARMI_ALLOW_HOSTS"] = "file"  # the git remotes of these tests are file: URLs
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_NOSYSTEM"] = "1"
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

    def test_a_typo_of_a_first_party_name(self) -> None:
        app = self.app("")
        r = self.charmi("add", "wbe", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("did you mean `web`? It comes with the toolchain: `charmi add web`", r.stderr)

    def test_toolchain_names_only_first_party_packages(self) -> None:
        app = self.app('util = "toolchain"\n', main="pub fn main() i32 { 0 }\n")
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("K0001", r.stderr)
        self.assertIn("which is not a first-party package", r.stderr)
        self.assertIn("the toolchain ships the packages `errors`, `image`, `linalg`, `pdf`, `wasm`, `web`;", r.stderr)

    def test_every_first_party_package_is_a_toolchain_dependency(self) -> None:
        for name in ("image", "linalg", "pdf", "wasm"):
            self.write(os.path.join(self.toolchain, "pkg", name, "charmi.toml"),
                       f'[package]\nname = "{name}"\nversion = "0.1.0"\n')
            self.write(os.path.join(self.toolchain, "pkg", name, "src", f"{name}.charmi"),
                       "pub fn id() u32 { 1 }\n")
            app = self.app(f'{name} = "toolchain"\n', main="pub fn main() i32 { 0 }\n")
            r = self.charmi("check", cwd=app)
            self.assertEqual(r.returncode, 0, f"{name}: {r.stderr}")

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

    def test_charmi_dev_checks_its_arguments_at_once(self) -> None:
        self.checkout()
        app = self.app('web = "toolchain"\n')
        r = self.charmi("dev", "zzz", "../checkout/web", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("`zzz` is not a dependency of this package", r.stderr)
        r = self.charmi("dev", "web", "../nowhere", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("`../nowhere` is not a package: it has no charmi.toml", r.stderr)
        self.write(os.path.join(self.tmp, "other", "charmi.toml"), '[package]\nname = "other"\n')
        r = self.charmi("dev", "web", "../other", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("`../other` holds the package `other`, not `web`", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(app, "charmi.local.toml")))
        off = self.charmi("dev", "web", "--off", cwd=app)
        self.assertEqual(off.returncode, 0, off.stderr)
        self.assertIn("web: no [patch] in charmi.local.toml, so nothing to turn off", off.stderr)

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


WEB_WITH_TYPES = """pub fn hello() []u8 { "hello from web" }

pub fn Live(comptime T: type) type {
    struct {
        v: T,
        pub fn make(v: T) Self { Self { v: v } }
    }
}
"""


class FixTests(ToolchainCase):
    """`charmi code fix` moves code from std.web to the package `web` (temporary, lsp.fix_web_move)."""

    def test_fix_rewrites_imports_adds_the_dependency_and_is_idempotent(self) -> None:
        app = self.app("", main=MAIN_BEFORE_THE_MOVE)
        r = self.charmi("code", "fix", cwd=app)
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
        again = self.charmi("code", "fix", cwd=app)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertNotIn("moved to web", again.stdout)
        self.assertEqual(self.read(os.path.join(app, "src", "main.charmi")), main)
        self.assertEqual(self.read(os.path.join(app, "charmi.toml")).count("web ="), 1)


MOVED_HELP = "(package `web`; run `charmi add web` / `charmi code fix`)"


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


class LockAndDisplayTests(ToolchainCase):
    """`charmi.lock`'s `toolchain`, and how diagnostics name a package's files and types."""

    def lock_toolchain(self, app: str) -> str:
        for line in self.read(os.path.join(app, "charmi.lock")).splitlines():
            if line.startswith("toolchain = "):
                return line.split('"')[1]
        self.fail("charmi.lock records no toolchain")

    def stale_lock(self, app: str) -> str:
        """The app's lock after `fetch`, with the toolchain of an older charmc; returns this one's id."""
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        now = self.lock_toolchain(app)
        self.assertRegex(now, r"^[0-9a-f]{12}$")
        # The lock is committed: no path of this machine in it.
        self.assertIn('source = "toolchain"', self.read(os.path.join(app, "charmi.lock")))
        lock = os.path.join(app, "charmi.lock")
        self.write(lock, self.read(lock).replace(now, "0123456789ab"))
        return now

    def test_every_command_re_records_a_toolchain_dependency(self) -> None:
        for command in (["check"], ["run"], ["build"], ["test"]):
            with self.subTest(command=command):
                shutil.rmtree(os.path.join(self.tmp, "app"), ignore_errors=True)
                shutil.rmtree(os.path.join(self.home, ".cache"), ignore_errors=True)  # a cached build skips the lock
                app = self.app('web = "toolchain"\n')
                now = self.stale_lock(app)
                run = self.charmi(*command, cwd=app)
                self.assertNotIn("K0101", run.stderr)
                self.assertIn(f"charmi.lock: web now follows toolchain {now}", run.stderr)
                self.assertEqual(self.lock_toolchain(app), now)
                # Recorded: the next command is silent.
                self.assertNotIn("now follows", self.charmi("check", cwd=app).stderr)

    def test_fetch_keeps_the_recorded_toolchain_and_only_update_moves_it(self) -> None:
        app = self.app('web = "toolchain"\n')
        now = self.stale_lock(app)
        self.assertEqual(self.charmi("fetch", "--locked", cwd=app).returncode, 0)
        self.assertEqual(self.lock_toolchain(app), "0123456789ab")
        up = self.charmi("update", "web", cwd=app)
        self.assertEqual(up.returncode, 0, up.stderr)
        self.assertEqual(self.lock_toolchain(app), now)

    def package(self, app: str, *flags: str) -> subprocess.CompletedProcess:
        return self.charmi("package", "--target", "x86_64-linux", *flags, cwd=app)

    def versioned_app(self) -> str:
        app = self.app('web = "toolchain"\n')
        manifest = os.path.join(app, "charmi.toml")
        self.write(manifest, self.read(manifest).replace('name = "app"', 'name = "app"\nversion = "1.0.0"'))
        self.write(os.path.join(app, "LICENSE"), "MIT\n")
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        return app

    def test_package_re_records_and_package_locked_refuses_another_toolchains_lock(self) -> None:
        app = self.versioned_app()
        now = self.lock_toolchain(app)
        lock = os.path.join(app, "charmi.lock")
        self.write(lock, self.read(lock).replace(now, "000000000000"))
        r = self.package(app, "--locked")
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("K0101", r.stderr)
        self.assertIn("charmi.lock records `web` from toolchain 000000000000", r.stderr)
        self.assertIn(f"but this charmc is {now}", r.stderr)
        self.assertIn("leave out `--locked`", r.stderr)
        self.assertEqual(self.lock_toolchain(app), "000000000000")
        ok = self.package(app)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn(f"charmi.lock: web now follows toolchain {now}", ok.stderr)
        self.assertEqual(self.lock_toolchain(app), now)

    def test_package_locked_refuses_a_legacy_path_lock_entry(self) -> None:
        app = self.versioned_app()
        lock = os.path.join(app, "charmi.lock")
        self.write(lock, self.read(lock).replace('source = "toolchain"', 'source = "path+../pkg/web"'))
        r = self.package(app, "--locked")
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("`charmi update web` records this toolchain in charmi.lock", r.stderr)

    def test_an_old_path_lock_entry_and_a_stale_id_are_noted_and_a_current_lock_is_quiet(self) -> None:
        app = self.app('web = "toolchain"\n')
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        lock = os.path.join(app, "charmi.lock")
        current = self.read(lock)
        now = self.lock_toolchain(app)
        quiet = self.charmi("check", cwd=app)
        self.assertNotIn("toolchain", quiet.stderr)
        # A lock from before toolchain dependencies.
        old = current.replace('source = "toolchain"', 'source = "path+../../source/charmi/pkg/web"')
        old = "\n".join(l for l in old.splitlines() if not l.startswith("toolchain = ")) + "\n"
        self.write(lock, old)
        r = self.charmi("check", cwd=app)
        self.assertIn(f"charmi.lock: web now follows toolchain {now}", r.stderr)
        self.assertEqual(self.read(lock), current)
        self.assertNotIn("toolchain", self.charmi("check", cwd=app).stderr)

    def test_diagnostics_name_a_package_file_by_the_package(self) -> None:
        self.write(os.path.join(self.toolchain, "pkg", "web", "src", "web.charmi"),
                   WEB_SRC + 'pub fn broken() u32 { "no" }\n')
        # A dependency's body is checked only when the program reaches it.
        app = self.app('web = "toolchain"\n', main=MAIN_IMPORTING_WEB.replace("web.hello()", "web.broken()"))
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"--> web@toolchain/src/web.charmi:{WEB_SRC.count(chr(10)) + 1}:", r.stderr)
        self.assertNotIn(os.path.join(self.toolchain, "pkg", "web", "src"), r.stderr)

    def test_a_package_type_is_named_as_users_import_it(self) -> None:
        # Regression: the facade's module path is `web.web`, and types printed as `web.web.Live(u32)`.
        self.write(os.path.join(self.toolchain, "pkg", "web", "src", "web.charmi"), WEB_WITH_TYPES)
        main = "import web\n\npub fn main() i32 {\n    let x: u32 = web.Live(u32).make(1)\n    0\n}\n"
        app = self.app('web = "toolchain"\n', main=main)
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("found `web.Live(u32)`", r.stderr)
        self.assertNotIn("web.web", r.stderr)


Z_SRC = 'pub fn hello() []u8 { "hello from z" }\n'

MAIN_IMPORTING_Z = """import std.env.Env
import std.io
import z

pub fn main(env: Env) void {
    defer env.finish()
    var out = env.stdout()
    let _ = io.println(&mut out, "{}", z.hello())
}
"""


class SubdirTests(ToolchainCase):
    """`subdir = "pkg/z"`: a package in a directory of a git repository (Go's nested modules)."""

    def monorepo(self, z_src: str = Z_SRC) -> gitrepo.Repo:
        repos = os.path.join(self.tmp, "repos")
        os.makedirs(repos, exist_ok=True)
        return gitrepo.make_bare_repo(repos, "mono", {
            "README": "a repository with a package in pkg/z\n",
            "pkg/z/charmi.toml": '[package]\nname = "z"\nversion = "1.0.0"\n',
            "pkg/z/src/z.charmi": z_src,
        }, tag="v1.0.0")

    def test_a_git_dependency_in_a_subdirectory(self) -> None:
        repo = self.monorepo()
        app = self.app(f'z = {{ git = "{repo.url}", subdir = "pkg/z", tag = "v1.0.0" }}\n', main=MAIN_IMPORTING_Z)
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        lock = self.read(os.path.join(app, "charmi.lock"))
        self.assertIn('subdir = "pkg/z"', lock)
        self.assertIn('tag = "v1.0.0"', lock)
        run = self.charmi("run", cwd=app)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "hello from z")
        self.assertEqual(self.charmi("check", "--locked", cwd=app).returncode, 0)

    def test_charmi_add_subdir(self) -> None:
        repo = self.monorepo()
        app = self.app("", main=MAIN_IMPORTING_Z)
        r = self.charmi("add", repo.url, "--subdir", "pkg/z", "--tag", "v1.0.0", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f'z = {{ git = "{repo.url}", subdir = "pkg/z", tag = "v1.0.0" }}',
                      self.read(os.path.join(app, "charmi.toml")))
        run = self.charmi("run", cwd=app)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "hello from z")

    def test_charmi_add_a_subdir_without_a_package(self) -> None:
        repo = self.monorepo()
        app = self.app("", main=MAIN_IMPORTING_Z)
        r = self.charmi("add", repo.url, "--subdir", "pkg/nope", "--tag", "v1.0.0", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("`pkg/nope` of", r.stderr)
        self.assertIn("has no charmi.toml with a `[package] name`", r.stderr)
        self.assertNotIn("nope", self.read(os.path.join(app, "charmi.toml")))

    def test_a_git_package_file_is_named_by_its_tag(self) -> None:
        repo = self.monorepo(Z_SRC + 'pub fn broken() u32 { "no" }\n')
        main = MAIN_IMPORTING_Z.replace("z.hello()", "z.broken()")  # a dependency's body is checked once reached
        app = self.app(f'z = {{ git = "{repo.url}", subdir = "pkg/z", tag = "v1.0.0" }}\n', main=main)
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--> z@v1.0.0/src/z.charmi:2:", r.stderr)

    def test_a_subdir_outside_the_repository_is_an_error_at_its_key(self) -> None:
        app = self.app('z = { git = "https://example.com/mono.git", subdir = "../z", tag = "v1" }\n',
                       main="pub fn main() i32 { 0 }\n")
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("must stay inside the repository (no `..`)", r.stderr)
        self.assertIn('such as `subdir = "pkg/z"`', r.stderr)

    def test_a_subdir_without_git(self) -> None:
        app = self.app('z = { path = "../z", subdir = "pkg/z" }\n', main="pub fn main() i32 { 0 }\n")
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("has `subdir` without `git`", r.stderr)


class ModuleClashTests(ToolchainCase):
    def test_a_project_module_named_like_a_dependency(self) -> None:
        app = self.app('web = "toolchain"\n')
        self.write(os.path.join(app, "src", "web.charmi"), 'pub fn hello() []u8 { "mine" }\n')
        r = self.charmi("check", cwd=app)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[K0101]: the dependency `web` has the name of the module `src/web.charmi`", r.stderr)
        self.assertIn("charmi.toml:5", r.stderr)
        self.assertIn("rename `src/web.charmi` (and its imports), or remove the dependency", r.stderr)


if __name__ == "__main__":
    unittest.main()
