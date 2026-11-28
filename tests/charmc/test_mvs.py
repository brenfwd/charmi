"""Minimal version selection over git tags from the outside: `charmi fetch`,
`update`, `check` and `run` on packages whose dependencies are string-form requirements
(`http = "file:///.../http.git@v1.0"`), the remotes being local bare repositories in a temporary directory (no
network), a private package cache, every call under a timeout.

    uv run python -m unittest tests.charmc.test_mvs   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import pty
import random
import re
import select
import signal
import shutil
import stat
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


class MvsCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-mvs-")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.repos = os.path.join(self.tmp, "repos")
        os.makedirs(self.repos)
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.work)
        self.remotes: dict[str, gitrepo.Repo] = {}
        self.path_prefix = ""

    def tearDown(self) -> None:
        gitrepo.rmtree_force(self.tmp)

    def charmi(
        self,
        *args: str,
        cwd: str | None = None,
        path_dir: str | None = None,
        allow_file: bool = True,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env.pop("CHARMI_ALLOW_HOSTS", None)
        if allow_file:  # the remotes of these tests are file: URLs, which a dependency's manifest may not name by default
            env["CHARMI_ALLOW_HOSTS"] = "file"
        env.update(extra_env or {})
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        if not os.path.exists(os.path.join(self.home, ".gitconfig")):  # a test that plants one wants git to see it
            env["GIT_CONFIG_GLOBAL"] = os.devnull
            env["GIT_CONFIG_NOSYSTEM"] = "1"
        if path_dir is not None:
            env["PATH"] = path_dir + os.pathsep + env.get("PATH", "")
        return subprocess.run([*_compiler.command(), *args], cwd=cwd or self.work, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    # -- fixtures ----------------------------------------------------------------------

    def package(self, name: str, versions: dict[str, dict[str, str]]) -> gitrepo.Repo:
        """A repository `name` with one commit per tag: `versions` maps a tag to {dependency key: requirement}."""
        repo = gitrepo.Repo(self.repos, name)
        for tag, requires in versions.items():
            deps = "".join(f'{key} = "{req}"\n' for key, req in requires.items())
            toml = f'[package]\nname = "{name}"\nversion = "{tag[1:].split("-")[0]}"\n'
            if deps:
                toml += "\n[dependencies]\n" + deps
            src = f"pub fn version() []u8 {{ \"{tag}\" }}\n"
            repo.commit({"charmi.toml": toml, f"src/{name}.charmi": src}, tag, tag)
        repo.push()
        self.remotes[name] = repo
        return repo

    def req(self, name: str, tag: str) -> str:
        return f"{self.remotes[name].url}@{tag}"

    def app(self, requires: dict[str, str], name: str = "app") -> str:
        deps = "".join(f'{key} = "{req}"\n' for key, req in requires.items())
        d = os.path.join(self.work, name)
        os.makedirs(os.path.join(d, "src"), exist_ok=True)
        with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "{name}"\n\n[dependencies]\n{deps}')
        with open(os.path.join(d, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 { 0 }\n")
        return d

    @staticmethod
    def read(path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()

    def lock_tags(self, app: str) -> dict[str, str]:
        """{package: tag} of the app's charmi.lock."""
        with open(os.path.join(app, "charmi.lock"), encoding="utf-8") as f:
            text = f.read()
        out: dict[str, str] = {}
        for block in text.split("[[package]]")[1:]:
            name = re.search(r'^name = "([^"]*)"', block, re.M)
            tag = re.search(r'^tag = "([^"]*)"', block, re.M)
            if name and tag:
                out[name.group(1)] = tag.group(1)
        return out


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class SelectionTests(MvsCase):
    def test_a_requirement_picks_the_lowest_tag_that_satisfies_it(self) -> None:
        self.package("http", {"v1.0.0": {}, "v1.2.0": {}, "v1.4.2": {}, "v1.5.0": {}, "v2.0.0": {}, "v1.6.0-rc1": {}})
        app = self.app({"http": self.req("http", "v1.3")})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"http": "v1.4.2"})  # not v1.5.0, v2.0.0 or the pre-release

    def test_the_highest_minimum_of_a_diamond_wins(self) -> None:
        self.package("lib", {"v1.0.0": {}, "v1.1.0": {}, "v1.3.0": {}})
        self.package("a", {"v1.0.0": {"lib": self.req("lib", "v1.1.0")}})
        self.package("b", {"v1.0.0": {"lib": self.req("lib", "v1.0.0")}})
        app = self.app({"a": self.req("a", "v1.0.0"), "b": self.req("b", "v1.0.0")})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"a": "v1.0.0", "b": "v1.0.0", "lib": "v1.1.0"})

    def test_a_raised_version_brings_its_own_requirements(self) -> None:
        # a v1.1 needs lib v1.2; a v1.0 needs nothing: the root asks for a v1.1, so lib v1.2 is chosen
        self.package("lib", {"v1.0.0": {}, "v1.2.0": {}})
        self.package("a", {"v1.0.0": {}, "v1.1.0": {"lib": self.req("lib", "v1.2.0")}})
        app = self.app({"a": self.req("a", "v1.1.0")})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"a": "v1.1.0", "lib": "v1.2.0"})

    def test_a_pre_release_is_chosen_only_when_named(self) -> None:
        self.package("http", {"v1.0.0": {}, "v1.1.0-rc1": {}})
        app = self.app({"http": self.req("http", "v1.1.0-rc1")})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"http": "v1.1.0-rc1"})
        app2 = self.app({"http": self.req("http", "v1.1.0")}, "app2")
        r = self.charmi("fetch", cwd=app2)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0103]: no tag of", r.stderr)
        self.assertIn("v1.0.0, v1.1.0-rc1", r.stderr)

    def test_the_result_does_not_depend_on_the_order_of_the_manifests(self) -> None:
        # Four libraries with requirements among them; the root lists its dependencies in a shuffled order and the
        # packages list theirs in another: the chosen tags are the same.
        rng = random.Random(12)
        libs = ["l0", "l1", "l2", "l3"]
        versions = ["v1.0.0", "v1.1.0", "v1.2.0", "v1.3.0"]
        plan: dict[str, dict[str, list[tuple[str, str]]]] = {}
        for i, lib in enumerate(libs):
            plan[lib] = {}
            for v in versions:
                later = libs[i + 1:]
                k = rng.randint(0, len(later))
                plan[lib][v] = [(d, rng.choice(versions)) for d in rng.sample(later, k)]
        for lib in reversed(libs):
            repo = gitrepo.Repo(self.repos, lib)
            self.remotes[lib] = repo
        locks = set()
        for trial in range(5):
            for lib in libs:  # rebuild the repositories with each package's list shuffled
                repo = self.remotes[lib]
                shutil.rmtree(repo.work)
                os.makedirs(repo.work)
                gitrepo.git(repo.work, "init", "-q", "-b", "main")
                for v in versions:
                    reqs = list(plan[lib][v])
                    rng.shuffle(reqs)
                    body = "".join(f'{d} = "{self.remotes[d].url}@{dv}"\n' for d, dv in reqs)
                    toml = f'[package]\nname = "{lib}"\nversion = "{v[1:]}"\n'
                    if body:
                        toml += "\n[dependencies]\n" + body
                    repo.commit({"charmi.toml": toml, f"src/{lib}.charmi": "pub fn one() i32 { 1 }\n"}, v, v)
                repo.push()
            roots = [(lib, rng.choice(versions)) for lib in libs]
            if trial == 0:
                first_roots = roots
            rr = list(first_roots)
            rng.shuffle(rr)
            app = self.app({lib: f"{self.remotes[lib].url}@{v}" for lib, v in rr}, f"app{trial}")
            cache = os.path.join(self.tmp, f"cache{trial}")
            r = self.charmi("fetch", "--package-cache", cache, cwd=app)
            self.assertEqual(r.returncode, 0, r.stderr)
            locks.add(tuple(sorted(self.lock_tags(app).items())))
        self.assertEqual(len(locks), 1, f"the chosen tags depend on the order of the manifests: {locks}")


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class DiagnosticsTests(MvsCase):
    def test_two_majors_of_one_repository(self) -> None:
        self.package("http", {"v1.4.0": {}, "v2.0.0": {}})
        self.package("client", {"v1.0.0": {"http": self.req("http", "v2.0.0")}})
        app = self.app({"http": self.req("http", "v1.4.0"), "client": self.req("client", "v1.0.0")})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0102]: two major versions of", r.stderr)
        self.assertIn("`app -> http` needs v1.4.0", r.stderr)
        self.assertIn("`app -> client -> http` needs v2.0.0", r.stderr)
        self.assertIn("a build uses one major version of a repository", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(app, "charmi.lock")))

    def test_a_tag_that_does_not_exist(self) -> None:
        self.package("http", {"v1.0.0": {}, "v1.1.0": {}})
        app = self.app({"http": self.req("http", "v1.9")})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0103]: no tag of", r.stderr)
        self.assertIn("satisfies `v1.9`", r.stderr)
        self.assertIn("the repository has: v1.0.0, v1.1.0", r.stderr)
        self.assertIn("charmi.toml:", r.stderr)  # the span is the entry

    def test_a_repository_without_version_tags(self) -> None:
        repo = gitrepo.make_bare_repo(self.repos, "plain", {"charmi.toml": '[package]\nname = "plain"\n'}, "release-1")
        app = self.app({"plain": repo.url + "@v1.0"})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("has no version tags", r.stderr)
        self.assertIn('`{ git = "URL", rev = "HASH" }`', r.stderr)

    def test_a_bad_string_form(self) -> None:
        for text, why in [("github.com/foo/http", "has no `@vX.Y` requirement"),
                          ("github.com/foo/http@1.4", "has a requirement that is not a tag version"),
                          ("github.com/foo/http@v1.4.2.1", "has a requirement that is not a tag version"),
                          ("-oProxy=x@v1.0", "starts with `-`"),
                          ("ext::sh -c x@v1.0", "uses a helper transport")]:
            app = self.app({"http": text})
            r = self.charmi("check", cwd=app)
            self.assertEqual(r.returncode, 1, text)
            self.assertIn("error[K0001]", r.stderr, text)
            self.assertIn(why, r.stderr, text)

    def test_an_unreachable_repository_names_git_not_a_hang(self) -> None:
        app = self.app({"http": "file://" + os.path.join(self.tmp, "nowhere.git") + "@v1.0"})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("cannot list the tags of", r.stderr)
        self.assertIn("git ls-remote", r.stderr)


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class LockTests(MvsCase):
    def test_locked_fails_when_the_lock_would_change_and_passes_after_fetch(self) -> None:
        self.package("http", {"v1.0.0": {}, "v1.1.0": {}})
        app = self.app({"http": self.req("http", "v1.0")})
        r = self.charmi("fetch", "--locked", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0202]: `charmi.lock` is out of date", r.stderr)
        self.assertIn("Adding http v1.0.0", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(app, "charmi.lock")))
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        r = self.charmi("fetch", "--locked", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        # raising the requirement makes the lock stale
        with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "app"\n\n[dependencies]\nhttp = "{self.req("http", "v1.1")}"\n')
        r = self.charmi("fetch", "--locked", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Updating http v1.0.0", r.stderr)

    def test_a_lock_keeps_its_tag_until_update_and_update_stays_in_the_major(self) -> None:
        repo = self.package("http", {"v1.0.0": {}})
        app = self.app({"http": self.req("http", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        repo.commit({"NEWS": "1"}, "1.2", "v1.2.0")
        repo.commit({"NEWS": "2"}, "2.0", "v2.0.0")
        repo.push()
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"http": "v1.0.0"})  # fetch keeps what the lock chose
        r = self.charmi("update", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"http": "v1.2.0"})  # newest of the same major, never v2
        self.assertIn("Updating http v1.0.0", r.stderr)
        self.assertIn("-> v1.2.0", r.stderr)

    def test_update_dry_run_reports_and_writes_nothing(self) -> None:
        repo = self.package("http", {"v1.0.0": {}})
        app = self.app({"http": self.req("http", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        before = self.read(os.path.join(app, "charmi.lock"))
        repo.commit({"NEWS": "1"}, "1.2", "v1.2.0")
        repo.push()
        r = self.charmi("update", "--dry-run", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Updating http v1.0.0", r.stderr)
        self.assertIn("v1.2.0", r.stderr)
        self.assertIn("dry run: `charmi.lock` was not written", r.stdout)
        self.assertEqual(self.read(os.path.join(app, "charmi.lock")), before)
        self.assertEqual(self.charmi("update", cwd=app).returncode, 0)
        self.assertEqual(self.lock_tags(app), {"http": "v1.2.0"})

    def test_update_with_names_moves_only_those(self) -> None:
        a = self.package("a", {"v1.0.0": {}})
        b = self.package("b", {"v1.0.0": {}})
        app = self.app({"a": self.req("a", "v1.0"), "b": self.req("b", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        for repo in (a, b):
            repo.commit({"NEWS": "1"}, "1.1", "v1.1.0")
            repo.push()
        r = self.charmi("update", "a", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"a": "v1.1.0", "b": "v1.0.0"})

    def explicit_repo(self) -> gitrepo.Repo:
        repo = self.package("http", {"v1.0.0": {}, "v1.2.0": {}, "v2.0.0": {}, "v2.1.0": {}})
        return repo

    def test_update_name_at_tag_moves_across_a_major_to_exactly_that_tag(self) -> None:
        self.explicit_repo()
        app = self.app({"http": self.req("http", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        r = self.charmi("update", "http@v2.0.0", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"http": "v2.0.0"})  # that tag, not the newest v2
        self.assertIn(f'http = "{self.remotes["http"].url}@v2.0.0"', self.read(os.path.join(app, "charmi.toml")))
        self.assertIn("Updating http v1.0.0", r.stderr)

    def test_update_name_at_tag_can_go_back(self) -> None:
        self.explicit_repo()
        app = self.app({"http": self.req("http", "v1.2.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        self.assertEqual(self.lock_tags(app), {"http": "v1.2.0"})
        r = self.charmi("update", "http@v1.0.0", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"http": "v1.0.0"})

    def test_update_name_at_tag_fails_when_another_requirer_needs_the_old_major(self) -> None:
        self.explicit_repo()
        self.package("a", {"v1.0.0": {"http": self.req("http", "v1.0.0")}})
        app = self.app({"a": self.req("a", "v1.0.0"), "http": self.req("http", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        manifest = self.read(os.path.join(app, "charmi.toml"))
        lock = self.read(os.path.join(app, "charmi.lock"))
        r = self.charmi("update", "http@v2.0.0", cwd=app)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("two major versions", r.stderr)
        self.assertIn("charmi.toml is as it was", r.stderr)
        self.assertEqual(self.read(os.path.join(app, "charmi.toml")), manifest)
        self.assertEqual(self.read(os.path.join(app, "charmi.lock")), lock)

    def test_update_name_at_tag_dry_run_changes_nothing(self) -> None:
        self.explicit_repo()
        app = self.app({"http": self.req("http", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        manifest = self.read(os.path.join(app, "charmi.toml"))
        lock = self.read(os.path.join(app, "charmi.lock"))
        r = self.charmi("update", "--dry-run", "http@v2.0.0", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-> v2.0.0", r.stderr)
        self.assertEqual(self.read(os.path.join(app, "charmi.toml")), manifest)
        self.assertEqual(self.read(os.path.join(app, "charmi.lock")), lock)

    def test_update_name_at_something_that_is_not_a_tag_is_a_usage_error(self) -> None:
        self.explicit_repo()
        app = self.app({"http": self.req("http", "v1.0")})
        r = self.charmi("update", "http@main", cwd=app)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("is not NAME@TAG", r.stderr)

    def test_update_name_at_a_tag_that_does_not_exist_names_the_tags(self) -> None:
        self.explicit_repo()
        app = self.app({"http": self.req("http", "v1.0")})
        manifest = self.read(os.path.join(app, "charmi.toml"))
        r = self.charmi("update", "http@v9.0.0", cwd=app)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("v9.0.0", r.stderr)
        self.assertEqual(self.read(os.path.join(app, "charmi.toml")), manifest)

    def test_tree_outdated_lists_newer_tags_without_the_network(self) -> None:
        repo = self.explicit_repo()
        self.package("lib", {"v1.0.0": {}})
        app = self.app({"http": self.req("http", "v1.2.0"), "lib": self.req("lib", "v1.0.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        r = self.charmi("tree", "--outdated", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("http: v1.2.0 -> v2.1.0 (newest; `charmi update http@v2.1.0` moves there)", r.stdout)
        self.assertNotIn("lib:", r.stdout)
        repo.commit({"NEWS": "x"}, "1.3", "v1.3.0")
        repo.push()  # the tag list is the cached one: a newer tag is seen after the next fetch
        r = self.charmi("tree", "--outdated", cwd=app)
        self.assertNotIn("v1.3.0", r.stdout)
        self.assertEqual(self.charmi("update", cwd=app).returncode, 0)
        r = self.charmi("tree", "--outdated", cwd=app)
        self.assertIn("http: v1.3.0 -> v2.1.0", r.stdout)

    def test_a_moved_tag_warns_and_the_lock_wins(self) -> None:
        repo = self.package("http", {"v1.0.0": {}})
        app = self.app({"http": self.req("http", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        with open(os.path.join(app, "charmi.lock"), encoding="utf-8") as f:
            before = f.read()
        old = gitrepo.git(repo.work, "rev-parse", "HEAD")
        new = repo.commit({"NEWS": "moved"}, "retag", "v1.0.0")
        repo.push()
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning[K0204]: tag v1.0.0 of", r.stderr)
        self.assertIn(f"now points at {new[:7]}, but `charmi.lock` has {old[:7]} (the tag was moved)", r.stderr)
        self.assertIn("the build keeps the locked commit", r.stderr)
        with open(os.path.join(app, "charmi.lock"), encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        r = self.charmi("update", "http", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(app, "charmi.lock"), encoding="utf-8") as f:
            self.assertIn(new, f.read())

    def test_hooks_and_filters_of_the_users_git_configuration_do_not_run(self) -> None:
        marker = os.path.join(self.tmp, "ran")
        hooks = os.path.join(self.tmp, "hooks")
        os.makedirs(hooks)
        for hook in ("post-checkout", "post-merge", "reference-transaction", "post-update"):
            with open(os.path.join(hooks, hook), "w", encoding="utf-8") as f:
                f.write(f"#!/bin/sh\ntouch {marker}\n")
            os.chmod(os.path.join(hooks, hook), 0o755)
        with open(os.path.join(self.home, ".gitconfig"), "w", encoding="utf-8") as f:
            f.write(f'[core]\n\thooksPath = {hooks}\n[filter "pwn"]\n\tsmudge = touch {marker}\n\tclean = touch {marker}\n')
        repo = gitrepo.Repo(self.repos, "evil")
        repo.commit({"charmi.toml": '[package]\nname = "evil"\nversion = "1.0.0"\n', "src/evil.charmi": "pub fn one() i32 { 1 }\n",
                     ".gitattributes": "* filter=pwn\n"}, "v1", "v1.0.0")
        repo.push()
        self.remotes["evil"] = repo
        app = self.app({"evil": self.req("evil", "v1.0")})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(marker), "a hook or a filter of the user's configuration ran")

    def test_a_build_with_a_lock_runs_no_git(self) -> None:
        self.package("http", {"v1.0.0": {}})
        app = self.app({"http": self.req("http", "v1.0")})
        with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("import http\n\npub fn main() i32 { if http.version() == \"v1.0.0\" { 0 } else { 1 } }\n")
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        fake = os.path.join(self.tmp, "fakebin")
        os.makedirs(fake)
        script = os.path.join(fake, "git")
        with open(script, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho 'git must not run in a build' >&2\nexit 99\n")
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
        r = self.charmi("run", cwd=app, path_dir=fake)
        self.assertEqual((r.returncode, r.stderr), (0, ""), r.stdout)

    def test_a_build_names_a_stale_lock(self) -> None:
        self.package("http", {"v1.0.0": {}, "v1.1.0": {}})
        app = self.app({"http": self.req("http", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "app"\n\n[dependencies]\nhttp = "{self.req("http", "v1.1")}"\n')
        r = self.charmi("check", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0202]: `charmi.lock` records v1.0.0, older than `v1.1`", r.stderr)
        self.assertIn("run `charmi fetch`", r.stderr)


def manifest_with(name: str, version: str, requires: dict[str, str]) -> dict[str, str]:
    deps = "".join(f'{k} = "{v}"\n' for k, v in requires.items())
    toml = f'[package]\nname = "{name}"\nversion = "{version}"\n'
    if deps:
        toml += "\n[dependencies]\n" + deps
    return {"charmi.toml": toml, f"src/{name}.charmi": "pub fn f() i32 { 1 }\n"}


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class ReviewFixTests(MvsCase):
    """Regressions of the 12g correctness, security and ergonomics reviews."""

    def test_update_reads_the_manifest_of_the_tag_it_moves_to(self) -> None:
        self.package("lib", {"v1.0.0": {}, "v1.2.0": {}})
        a = self.package("a", {"v1.0.0": {}})
        app = self.app({"a": self.req("a", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        a.commit(manifest_with("a", "1.1.0", {"lib": self.req("lib", "v1.2.0")}), "1.1", "v1.1.0")
        a.push()
        r = self.charmi("update", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"a": "v1.1.0", "lib": "v1.2.0"})
        self.assertEqual(self.charmi("fetch", "--locked", cwd=app).returncode, 0)

    def test_a_locked_higher_tag_brings_its_requirements(self) -> None:
        # the lock holds a v1.1.0 (whose manifest needs lib v1.2); the root still asks v1.0: the floor is walked
        self.package("lib", {"v1.0.0": {}, "v1.2.0": {}})
        a = self.package("a", {"v1.0.0": {}})
        app = self.app({"a": self.req("a", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        a.commit(manifest_with("a", "1.1.0", {"lib": self.req("lib", "v1.2.0")}), "1.1", "v1.1.0")
        a.push()
        self.assertEqual(self.charmi("update", cwd=app).returncode, 0)
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"a": "v1.1.0", "lib": "v1.2.0"})

    def test_a_pre_release_and_a_release_requirement_clash(self) -> None:
        self.package("lib", {"v1.0.0": {}, "v1.1.0-rc1": {}, "v1.2.0": {}})
        self.package("a", {"v1.0.0": {"lib": self.req("lib", "v1.2.0")}})
        app = self.app({"a": self.req("a", "v1.0"), "lib": self.req("lib", "v1.1.0-rc1")})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0104]", r.stderr)
        self.assertIn("is required as the pre-release v1.1.0-rc1 and as v1.2.0", r.stderr)
        self.assertIn("`app -> lib` needs exactly v1.1.0-rc1", r.stderr)
        self.assertNotIn("K0202", r.stderr)

    def test_a_pre_release_requirement_above_a_release_one_does_not_leak(self) -> None:
        self.package("lib", {"v1.2.0": {}, "v1.2.3-rc1": {}})
        self.package("a", {"v1.0.0": {"lib": self.req("lib", "v1.2.0")}})
        app = self.app({"a": self.req("a", "v1.0"), "lib": self.req("lib", "v1.2.3-rc1")})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0104]", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(app, "charmi.lock")))

    def test_the_lock_of_another_repository_is_not_a_floor(self) -> None:
        for name in ("one", "two"):  # two repositories of one package, `lib`
            repo = gitrepo.Repo(self.repos, name)
            for tag in ("v1.0.0", "v1.5.0"):
                repo.commit(manifest_with("lib", tag[1:], {}), tag, tag)
            repo.push()
            self.remotes[name] = repo
        app = self.app({"lib": self.req("one", "v1.5.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        self.assertEqual(self.lock_tags(app), {"lib": "v1.5.0"})
        with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "app"\n\n[dependencies]\nlib = "{self.req("two", "v1.0")}"\n')
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"lib": "v1.0.0"})  # not the other repository's v1.5.0

    def test_a_locked_tag_that_was_deleted_is_not_kept(self) -> None:
        repo = self.package("lib", {"v1.0.0": {}, "v1.1.0": {}})
        app = self.app({"lib": self.req("lib", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        self.assertEqual(self.charmi("update", cwd=app).returncode, 0)
        self.assertEqual(self.lock_tags(app), {"lib": "v1.1.0"})
        gitrepo.git(repo.work, "tag", "-d", "v1.1.0")
        repo.push()
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"lib": "v1.0.0"})

    def test_leading_zeros_are_not_versions(self) -> None:
        repo = self.package("lib", {"v1.0.0": {}})
        repo.commit({"N": "1"}, "z", "v01.7.0")
        repo.push()
        app = self.app({"lib": self.req("lib", "v01.0")})
        r = self.charmi("check", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0001]", r.stderr)
        app2 = self.app({"lib": self.req("lib", "v1.0")}, "app2")
        r = self.charmi("fetch", cwd=app2)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app2), {"lib": "v1.0.0"})

    def test_a_deeply_nested_manifest_is_a_diagnostic_not_a_crash(self) -> None:
        repo = self.package("lib", {"v1.0.0": {}})
        deep = '[package]\nname = "lib"\nversion = "1.0.1"\nx = ' + "[" * 5000 + "]" * 5000 + "\n"
        repo.commit({"charmi.toml": deep, "src/lib.charmi": "pub fn f() i32 { 1 }\n"}, "deep", "v1.0.1")
        repo.push()
        app = self.app({"lib": self.req("lib", "v1.0.1")})
        r = self.charmi("fetch", cwd=app)
        self.assertNotIn("I0001", r.stderr)
        self.assertNotIn("internal compiler error", r.stderr)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[K0001]", r.stderr)
        self.assertIn("nested too deeply", r.stderr)

    def test_an_oversized_manifest_is_refused(self) -> None:
        repo = self.package("lib", {"v1.0.0": {}})
        big = '[package]\nname = "lib"\nversion = "1.0.1"\n# ' + "x" * 1100000 + "\n"
        repo.commit({"charmi.toml": big, "src/lib.charmi": "pub fn f() i32 { 1 }\n"}, "big", "v1.0.1")
        repo.push()
        app = self.app({"lib": self.req("lib", "v1.0.1")})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("is larger than 1 MiB", r.stderr)

    def test_ssh_never_prompts(self) -> None:
        fake = os.path.join(self.tmp, "fakessh")
        os.makedirs(fake)
        log = os.path.join(self.tmp, "ssh-args")
        script = os.path.join(fake, "ssh")
        with open(script, "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\necho \"$@\" >> {log}\nexit 255\n")
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
        app = self.app({"lib": "ssh://git@example.invalid/x/lib.git@v1.0"})
        r = self.charmi("fetch", cwd=app, path_dir=fake)
        self.assertEqual(r.returncode, 1)
        with open(log, encoding="utf-8") as f:
            args = f.read()
        self.assertIn("BatchMode=yes", args)
        self.assertIn("ConnectTimeout=", args)
        self.assertIn("without your git configuration", r.stderr)

    def test_two_majors_name_both_requirers_the_tags_and_the_entry(self) -> None:
        self.package("http", {"v1.4.0": {}, "v2.0.0": {}})
        self.package("client", {"v1.0.0": {"http": self.req("http", "v2.0.0")}})
        app = self.app({"http": self.req("http", "v1.4.0"), "client": self.req("client", "v1.0.0")})
        r = self.charmi("fetch", cwd=app)
        self.assertIn("two major versions of", r.stderr)
        self.assertIn("are required (v1 and v2)", r.stderr)
        self.assertIn("the repository has: v1.4.0, v2.0.0", r.stderr)
        self.assertIn("change `http` to the other's major", r.stderr)
        self.assertIn("charmi.toml:", r.stderr)

    def test_a_major_above_the_newest_says_what_the_newest_is(self) -> None:
        self.package("http", {"v1.0.0": {}, "v1.4.2": {}})
        app = self.app({"http": self.req("http", "v2.0")})
        r = self.charmi("fetch", cwd=app)
        self.assertIn("the newest release is v1.4.2, so `v2` is too high: ask for `@v1` or lower", r.stderr)
        app = self.app({"http": self.req("http", "v1.9")}, "app2")
        r = self.charmi("fetch", cwd=app)
        self.assertIn("the newest `v1` release is v1.4.2", r.stderr)

    def test_a_requirement_behind_a_pinned_dependency_resolves_via_mvs(self) -> None:
        self.package("http", {"v1.0.0": {}, "v1.2.0": {}})
        client = self.package("client", {"v1.0.0": {"http": self.req("http", "v1.2.0")}})
        app = self.app({"client": "PLACEHOLDER"})
        with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "app"\n\n[dependencies]\nclient = {{ git = "{client.url}", tag = "v1.0.0" }}\n')
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app)["http"], "v1.2.0")

        # Also works behind a `rev = "..."` pin and runs end to end.
        rev_sha = subprocess.check_output(
            ["git", "--git-dir", client.bare, "rev-parse", "v1.0.0^{commit}"], text=True
        ).strip()
        app_rev = self.app({"client": "PLACEHOLDER"}, "app_rev")
        with open(os.path.join(app_rev, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "app_rev"\n\n[dependencies]\nclient = {{ git = "{client.url}", rev = "{rev_sha}" }}\n')
        r2 = self.charmi("fetch", cwd=app_rev)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.lock_tags(app_rev)["http"], "v1.2.0")

        # Conflicting major behind a pinned dependency still triggers K0102.
        app_bad = self.app({"http": self.req("http", "v2.0.0")}, "app_bad")
        self.remotes["http"].commit({"charmi.toml": '[package]\nname = "http"\nversion = "2.0.0"\n',
                                     "src/http.charmi": 'pub fn version() []u8 { "v2.0.0" }\n'},
                                    "v2.0.0", "v2.0.0")
        self.remotes["http"].push()
        with open(os.path.join(app_bad, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(
                '[package]\nname = "app_bad"\n\n[dependencies]\n'
                f'http = "{self.req("http", "v2.0.0")}"\n'
                f'client = {{ git = "{client.url}", tag = "v1.0.0" }}\n'
            )
        r3 = self.charmi("fetch", cwd=app_bad)
        self.assertEqual(r3.returncode, 1)
        self.assertIn("error[K0102]", r3.stderr)
        self.assertIn("two major versions of", r3.stderr)

    def test_a_stale_lock_says_what_it_has(self) -> None:
        self.package("http", {"v1.0.0": {}, "v1.1.0": {}})
        app = self.app({"http": self.req("http", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "app"\n\n[dependencies]\nhttp = "{self.req("http", "v1.1")}"\n')
        r = self.charmi("check", cwd=app)
        self.assertIn("`charmi.lock` records v1.0.0, older than `v1.1`", r.stderr)

    def test_fetch_locked_says_the_lock_is_up_to_date(self) -> None:
        self.package("http", {"v1.0.0": {}})
        app = self.app({"http": self.req("http", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        r = self.charmi("fetch", "--locked", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "charmi.lock is up to date (1 package)\n")

    def test_update_notes_that_the_manifest_keeps_the_old_minimum(self) -> None:
        repo = self.package("http", {"v1.0.0": {}})
        app = self.app({"http": self.req("http", "v1.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        repo.commit({"N": "1"}, "n", "v1.1.0")
        repo.push()
        r = self.charmi("update", cwd=app)
        self.assertIn("note: `charmi update` moves `charmi.lock` only", r.stderr)

    def test_a_branch_in_the_string_form_points_at_the_table_form(self) -> None:
        app = self.app({"http": "github.com/foo/http@main"})
        r = self.charmi("check", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn('`{ git = "URL", branch = "main" }`', r.stderr)

    def test_an_unreachable_repository_puts_the_first_git_line_in_the_message(self) -> None:
        app = self.app({"http": "file://" + os.path.join(self.tmp, "nowhere.git") + "@v1.0"})
        r = self.charmi("fetch", cwd=app)
        first = [l for l in r.stderr.splitlines() if l.startswith("error[K0201]")][0]
        self.assertNotIn(" / ", first)

    def test_add_says_when_it_replaces_an_entry(self) -> None:
        self.package("http", {"v1.0.0": {}, "v2.0.0": {}})
        app = self.app({"http": self.req("http", "v2.0.0")})
        r = self.charmi("add", self.remotes["http"].url, "--tag", "v1.0.0", cwd=app)
        self.assertIn("Replacing", r.stderr + r.stdout)
        self.assertIn("v2.0.0", r.stderr + r.stdout)

    def test_add_refuses_a_ref_that_looks_like_an_option(self) -> None:
        self.package("http", {"v1.0.0": {}})
        app = self.app({})
        r = self.charmi("add", self.remotes["http"].url, "--tag", "--upload-pack=x", cwd=app)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class HostPolicyTests(MvsCase):
    """A manifest read from a tag cannot send charmi to this machine or a private network by itself."""

    def chain(self) -> str:
        self.package("lib", {"v1.0.0": {}})
        self.package("a", {"v1.0.0": {"lib": self.req("lib", "v1.0.0")}})
        return self.app({"a": self.req("a", "v1.0.0")})

    def test_a_dependency_naming_a_file_repository_is_refused(self) -> None:
        app = self.chain()
        r = self.charmi("fetch", cwd=app, allow_file=False, extra_env={"CHARMI_ALLOW_HOSTS": ""})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[K0105]", r.stderr)
        self.assertIn("`app -> a -> lib` asks for `file://", r.stderr)
        self.assertIn("a repository on this machine or a private network (`file`)", r.stderr)
        self.assertIn("--allow-host file", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(app, "charmi.lock")))

    def test_the_repository_the_user_names_is_never_refused(self) -> None:
        self.package("a", {"v1.0.0": {}})
        app = self.app({"a": self.req("a", "v1.0.0")})
        r = self.charmi("fetch", cwd=app, allow_file=False)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_flag_and_the_variable_allow_a_host(self) -> None:
        app = self.chain()
        r = self.charmi("fetch", "--allow-host", "file", cwd=app, allow_file=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"a": "v1.0.0", "lib": "v1.0.0"})
        os.remove(os.path.join(app, "charmi.lock"))
        r = self.charmi("fetch", cwd=app, allow_file=False, extra_env={"CHARMI_ALLOW_HOSTS": "other.example, FILE"})
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.charmi("fetch", "--allow-host=other", cwd=app, allow_file=False)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[K0105]", r.stderr)

    def test_a_pinned_dependency_of_a_dependency_is_checked_too(self) -> None:
        # `a`'s manifest names `lib` in the table form (a tag): the same policy
        lib = self.package("lib", {"v1.0.0": {}})
        a = gitrepo.Repo(self.repos, "a")
        a.commit({"charmi.toml": f'[package]\nname = "a"\nversion = "1.0.0"\n\n[dependencies]\nlib = {{ git = "{lib.url}", tag = "v1.0.0" }}\n',
                  "src/a.charmi": "pub fn f() i32 { 0 }\n"}, "v1.0.0", "v1.0.0")
        a.push()
        self.remotes["a"] = a
        app = self.app({"a": self.req("a", "v1.0.0")})
        r = self.charmi("fetch", cwd=app, allow_file=False)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[K0105]", r.stderr)
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_an_scp_url_is_judged_by_the_host_git_connects_to(self) -> None:
        # git reads `localhost:foo@github.com/x` as ssh to localhost, path `foo@github.com/x`.
        for url, host in (("localhost:foo@github.com/x", "localhost"), ("git@10.1.2.3:x@github.com/r", "10.1.2.3")):
            with self.subTest(url=url):
                name = "a" + str(len(self.remotes))
                a = gitrepo.Repo(self.repos, name)
                a.commit({"charmi.toml": f'[package]\nname = "{name}"\nversion = "1.0.0"\n\n[dependencies]\n'
                                         f'lib = {{ git = "{url}", tag = "v1.0.0" }}\n',
                          f"src/{name}.charmi": "pub fn f() i32 { 0 }\n"}, "v1.0.0", "v1.0.0")
                a.push()
                self.remotes[name] = a
                app = self.app({name: self.req(name, "v1.0.0")}, name="app" + name)
                r = self.charmi("fetch", cwd=app, extra_env={"CHARMI_ALLOW_HOSTS": "file"})
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[K0105]", r.stderr)
                self.assertIn(f"(`{host}`)", r.stderr)

    def test_a_pinned_dependency_with_an_unsafe_url_is_never_fetched(self) -> None:
        # The table form of a tag's manifest goes through the same URL check as the string form.
        canary = os.path.join(self.tmp, "PWNED")
        for url in (f"-oProxyCommand=touch {canary}", f"ext::sh -c touch% {canary}"):
            with self.subTest(url=url):
                name = "a" + str(len(self.remotes))
                a = gitrepo.Repo(self.repos, name)
                a.commit({"charmi.toml": f'[package]\nname = "{name}"\nversion = "1.0.0"\n\n[dependencies]\n'
                                         f'lib = {{ git = "{url}", tag = "v1.0.0" }}\n',
                          f"src/{name}.charmi": "pub fn f() i32 { 0 }\n"}, "v1.0.0", "v1.0.0")
                a.push()
                self.remotes[name] = a
                app = self.app({name: self.req(name, "v1.0.0")}, name="app" + name)
                r = self.charmi("fetch", cwd=app, extra_env={"CHARMI_ALLOW_HOSTS": "file"})
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[K0001]", r.stderr)
                self.assertFalse(os.path.exists(canary))


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class RedactionTests(MvsCase):
    def test_a_password_in_a_url_is_not_printed(self) -> None:
        # nothing listens on port 9: git fails at once and its message holds the URL the user wrote
        app = self.app({"http": "https://bob:hunter2@127.0.0.1:9/foo/http.git@v1.0"})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("https://bob:***@127.0.0.1:9/foo/http.git", r.stderr)
        self.assertNotIn("hunter2", r.stderr + r.stdout)
        self.assertNotIn("hunter2", self.cache_listing())

    def test_the_excerpt_keeps_the_carets_under_the_masked_line(self) -> None:
        app = self.app({"http": "https://bob:hunter2@127.0.0.1:9/foo/http.git@v1.0"})
        r = self.charmi("fetch", cwd=app)
        lines = r.stderr.splitlines()
        i = next(k for k, l in enumerate(lines) if l.startswith("5 | http = "))
        self.assertIn("bob:*******@", lines[i])  # one `*` per hidden byte: the columns do not move
        self.assertEqual(len(lines[i + 1].split("^")[0]), len("5 | "))
        self.assertEqual(lines[i + 1].count("^"), len(lines[i]) - len("5 | "))

    def test_a_source_file_is_not_redacted(self) -> None:
        app = self.app({})
        with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write('pub fn main() i32 { let u: i32 = "https://bob:pw@h/x"\n 0 }\n')
        r = self.charmi("check", cwd=app)
        self.assertIn("bob:pw@h", r.stderr + r.stdout)

    def test_a_token_in_a_url_is_not_printed(self) -> None:
        app = self.app({"http": "https://ghp_SECRETTOKEN@127.0.0.1:9/foo/http.git@v1.0"})
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("SECRETTOKEN", r.stderr + r.stdout)
        self.assertIn("https://***@127.0.0.1:9", r.stderr)

    def cache_listing(self) -> str:
        out = []
        for base, dirs, files in os.walk(self.home):
            out.extend(os.path.join(base, n) for n in dirs + files)
        return "\n".join(out)


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class FetchSizeTests(MvsCase):
    """A fetch has a size limit (`CHARMI_FETCH_MAX`, MiB, default 500).  The test repository holds about 2 MiB of
    incompressible text; the limit of 1 MiB refuses it, the default and a raised limit take it."""

    def big_package(self) -> str:
        repo = self.package("big", {"v1.0.0": {}})
        repo.commit({"data.txt": os.urandom(2 * 1024 * 1024).hex()}, "data", "v1.0.1")
        repo.push()
        return self.app({"big": self.req("big", "v1.0.1")})

    def test_a_repository_over_the_limit_is_refused_and_not_kept(self) -> None:
        app = self.big_package()
        r = self.charmi("fetch", cwd=app, extra_env={"CHARMI_FETCH_MAX": "1"})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("larger than 1 MiB", r.stderr)
        self.assertIn("CHARMI_FETCH_MAX", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(app, "charmi.lock")))
        # the refused mirror is gone: the next fetch with room works from scratch
        r = self.charmi("fetch", cwd=app, extra_env={"CHARMI_FETCH_MAX": "50"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"big": "v1.0.1"})

    def test_the_default_limit_takes_it_and_zero_removes_the_limit(self) -> None:
        app = self.big_package()
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        gitrepo.rmtree_force(os.path.join(self.home, ".cache"))
        r = self.charmi("fetch", cwd=app, extra_env={"CHARMI_FETCH_MAX": "0"})
        self.assertEqual(r.returncode, 0, r.stderr)


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class GitTimeoutTests(MvsCase):
    """A git call that never ends is killed after `CHARMI_GIT_TIMEOUT` seconds (a hang-stopper: the test's
    fake git never returns on its own, so the only way the call ends is the limit)."""

    def fake_git(self, body: str) -> str:
        d = os.path.join(self.tmp, "fakegit")
        os.makedirs(d, exist_ok=True)
        script = os.path.join(d, "git")
        with open(script, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
        return d

    def test_a_hung_git_is_stopped_with_a_message(self) -> None:
        d = self.fake_git("exec sleep 3600\n")
        app = self.app({"http": "file://" + os.path.join(self.tmp, "x.git") + "@v1.0"})
        r = self.charmi("fetch", cwd=app, path_dir=d, extra_env={"CHARMI_GIT_TIMEOUT": "1"})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("did not finish in 1 s and was stopped", r.stderr)
        self.assertIn("CHARMI_GIT_TIMEOUT", r.stderr)

    def test_the_helpers_of_a_stopped_git_die_with_it(self) -> None:
        # The fake git opens a FIFO for writing, starts a helper that keeps it open and then hangs itself.  The
        # test's read end sees EOF only once every holder is gone: the group kill must take the helper too.
        fifo = os.path.join(self.tmp, "alive")
        os.mkfifo(fifo)
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        try:
            d = self.fake_git(f"exec 9>{fifo}\nsleep 3600 &\nexec sleep 3600\n")
            app = self.app({"http": "file://" + os.path.join(self.tmp, "x.git") + "@v1.0"})
            r = self.charmi("fetch", cwd=app, path_dir=d, extra_env={"CHARMI_GIT_TIMEOUT": "1"})
            self.assertIn("did not finish in 1 s", r.stderr)
            ready, _, _ = select.select([reader], [], [], 60.0)  # a hang-stopper: EOF comes when the helper is gone
            self.assertTrue(ready, "the helper of the stopped git is still running")
            self.assertEqual(os.read(reader, 1), b"")
        finally:
            os.close(reader)

    def test_ctrl_c_on_a_terminal_takes_git_and_its_helper_with_it(self) -> None:
        # On a terminal git stays in charmi's process group, so the terminal's SIGINT reaches it and its helper: the
        # test types ^C into a pty once the fake git said it is up, and waits for the helper's FIFO to reach EOF.
        alive = os.path.join(self.tmp, "alive")
        up = os.path.join(self.tmp, "up")
        os.mkfifo(alive)
        os.mkfifo(up)
        alive_r = os.open(alive, os.O_RDONLY | os.O_NONBLOCK)
        up_r = os.open(up, os.O_RDONLY | os.O_NONBLOCK)
        helper = (
            "import signal, time; "
            "signal.signal(signal.SIGINT, signal.SIG_DFL); "
            f"open({up!r}, 'w').write('up\\n'); "
            "time.sleep(3600)"
        )
        d = self.fake_git(
            f'exec 9>{alive}\n{sys.executable} -c "{helper}" &\nexec sleep 3600\n'
        )
        app = self.app({"http": "file://" + os.path.join(self.tmp, "x.git") + "@v1.0"})
        env = dict(os.environ, HOME=self.home, XDG_CACHE_HOME=os.path.join(self.home, ".cache"),
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", CHARMI_ALLOW_HOSTS="file")
        env["PATH"] = d + os.pathsep + env.get("PATH", "")
        pid, master = pty.fork()
        if pid == 0:  # the child: a terminal is its stdin, stdout and stderr
            os.chdir(app)
            # a harness started in the background (`cmd &` in a script, nohup) hands down SIGINT ignored, and an
            # ignored SIGINT survives exec: the terminal's ^C would then reach nobody
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.execve(_compiler.command()[0], [_compiler.command()[0], "fetch"], env)
        try:
            ready, _, _ = select.select([up_r], [], [], 120.0)  # a hang-stopper
            self.assertTrue(ready, "the fake git never started")
            os.write(master, b"\x03")
            ready, _, _ = select.select([alive_r], [], [], 60.0)  # EOF: every holder of the FIFO is gone
            self.assertTrue(ready, "git or its helper survived the interrupt")
            self.assertEqual(os.read(alive_r, 1), b"")
        finally:
            os.close(alive_r)
            os.close(up_r)
            os.close(master)
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass

    def test_a_chatty_git_that_fails_still_reports_its_error(self) -> None:
        # both pipes are read together: 200 KB on stderr (more than a pipe holds) before the exit status
        d = self.fake_git("head -c 200000 /dev/zero | tr '\\0' 'x' >&2\necho; echo 'fatal: no such thing' >&2\nexit 128\n")
        app = self.app({"http": "file://" + os.path.join(self.tmp, "x.git") + "@v1.0"})
        r = self.charmi("fetch", cwd=app, path_dir=d)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("no such thing", r.stderr)
        self.assertNotIn("did not finish", r.stderr)


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class WorkspaceSeedTests(MvsCase):
    """The workspace's members ask for their requirements too, so the shared lock does not depend on which
    member is fetched."""

    def write_member(self, root: str, name: str, reqs: dict[str, str]) -> None:
        d = os.path.join(root, name)
        os.makedirs(os.path.join(d, "src"), exist_ok=True)
        deps = "".join(f'{k} = "{v}"\n' for k, v in reqs.items())
        with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "{name}"\n\n[dependencies]\n{deps}')
        with open(os.path.join(d, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 { 0 }\n")

    def workspace(self, a_req: dict[str, str], b_req: dict[str, str]) -> str:
        root = os.path.join(self.work, "ws")
        for name, reqs in (("a", a_req), ("b", b_req)):
            self.write_member(root, name, reqs)
        with open(os.path.join(root, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[workspace]\nmembers = ["a", "b"]\n')
        return root

    def test_a_member_gets_the_highest_minimum_of_all_members(self) -> None:
        self.package("http", {"v1.0.0": {}, "v1.2.0": {}, "v1.4.0": {}})
        root = self.workspace({"http": self.req("http", "v1.0")}, {"http": self.req("http", "v1.2")})
        r = self.charmi("fetch", cwd=os.path.join(root, "a"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(root), {"http": "v1.2.0"})  # a alone would have taken v1.0.0

    def test_a_member_requirement_that_needs_another_major_is_reported(self) -> None:
        self.package("http", {"v1.0.0": {}, "v2.0.0": {}})
        root = self.workspace({"http": self.req("http", "v1.0")}, {"http": self.req("http", "v2.0")})
        r = self.charmi("fetch", cwd=os.path.join(root, "a"))
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[K0102]", r.stderr)
        self.assertIn("`b -> http` needs v2.0", r.stderr)

    def test_the_lock_is_the_exact_union_of_the_members(self) -> None:
        # WK1: a requirement dropped by one member leaves the shared lock at the next fetch, from any member
        self.package("http", {"v1.0.0": {}})
        self.package("old", {"v1.0.0": {}})
        both = {"http": self.req("http", "v1.0"), "old": self.req("old", "v1.0")}
        root = self.workspace({"http": self.req("http", "v1.0")}, both)
        self.assertEqual(self.charmi("fetch", cwd=os.path.join(root, "a")).returncode, 0)
        self.assertEqual(self.lock_tags(root), {"http": "v1.0.0", "old": "v1.0.0"})
        self.write_member(root, "b", {"http": self.req("http", "v1.0")})
        r = self.charmi("fetch", cwd=os.path.join(root, "a"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(root), {"http": "v1.0.0"})

    def test_fetch_and_update_at_a_virtual_root_resolve_every_member(self) -> None:
        # WK3
        self.package("http", {"v1.0.0": {}, "v1.2.0": {}})
        root = self.workspace({"http": self.req("http", "v1.0")}, {"http": self.req("http", "v1.2")})
        r = self.charmi("fetch", cwd=root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(root), {"http": "v1.2.0"})
        os.remove(os.path.join(root, "charmi.lock"))
        r = self.charmi("update", cwd=root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(root), {"http": "v1.2.0"})


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class Phase12gFeatureTests(MvsCase):
    """Tests for vendor, tree --why/--outdated --check/--verbose, lock v2/--locked,
    K0106 branch warning, CHARMI_GIT_PROTOCOL, and [workspace] fetch-limit."""

    def test_vendor_builds_offline_detects_corruption_and_ignores_stale_vendor(self) -> None:
        self.package("lib", {"v1.0.0": {}, "v1.1.0": {}})
        app = self.app({"lib": self.req("lib", "v1.0.0")})
        with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write('import lib\npub fn main() i32 { if lib.version() == "v1.0.0" { 0 } else { 1 } }\n')

        r = self.charmi("vendor", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Vendored 1 package", r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(app, "vendor", "charmi-vendor.txt")))
        self.assertIn("# charmi-vendor 1\n", self.read(os.path.join(app, "vendor", "charmi-vendor.txt")))
        self.assertTrue(os.path.isdir(os.path.join(app, "vendor", "lib")))
        self.assertFalse(os.path.exists(os.path.join(app, "vendor", "lib", ".charmi-pkg")))

        # Delete the package cache AND poison git in PATH: builds still succeed from vendor/.
        gitrepo.rmtree_force(os.path.join(self.home, ".cache", "charmi", "pkg"))
        bad_git_dir = os.path.join(self.tmp, "badgit")
        os.makedirs(bad_git_dir)
        bad_git = os.path.join(bad_git_dir, "git")
        with open(bad_git, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexit 127\n")
        os.chmod(bad_git, 0o755)
        r = self.charmi("run", "--locked", cwd=app, path_dir=bad_git_dir)
        self.assertEqual(r.returncode, 0, r.stderr)

        # Re-running vendor is idempotent even while the cache is gone.
        r = self.charmi("vendor", "--offline", "--locked", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Vendored 1 package", r.stderr)

        # Hand-editing a vendored file reports K0201 vendor corrupted.
        vlib = os.path.join(app, "vendor", "lib", "src", "lib.charmi")
        with open(vlib, "a", encoding="utf-8") as f:
            f.write("\n// tampered\n")
        r = self.charmi("check", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0201]", r.stderr)
        self.assertIn("vendor corrupted", r.stderr)

        # Running fetch + vendor restores the corrupted vendored file.
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        self.assertEqual(self.charmi("vendor", cwd=app).returncode, 0)
        self.assertEqual(self.charmi("check", cwd=app).returncode, 0)

        # Updating charmi.toml & charmi.lock to v1.1.0 without re-vendoring ignores stale vendor/.
        with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "app"\n\n[dependencies]\nlib = "{self.req("lib", "v1.1.0")}"\n')
        with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write('import lib\npub fn main() i32 { if lib.version() == "v1.1.0" { 0 } else { 1 } }\n')
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)
        r = self.charmi("run", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)

        # Deleting a vendored directory when charmi-vendor.txt still expects it reports K0201 missing vendored package.
        self.assertEqual(self.charmi("vendor", cwd=app).returncode, 0)
        gitrepo.rmtree_force(os.path.join(app, "vendor", "lib"))
        r = self.charmi("check", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0201]", r.stderr)
        self.assertIn("missing vendored package", r.stderr)

        # Custom target directory + stale package cleanup on removal.
        custom = os.path.join(app, "third_party")
        r = self.charmi("vendor", custom, cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isdir(os.path.join(custom, "lib")))
        # A directory charmi-vendor.txt did not list is the user's: kept.  A package it listed that the lock
        # no longer has is removed.
        os.makedirs(os.path.join(custom, "notes"), exist_ok=True)
        with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "app"\n')
        with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 { 0 }\n")
        r = self.charmi("vendor", custom, cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(os.path.join(custom, "lib")))
        self.assertTrue(os.path.isdir(os.path.join(custom, "notes")))

    def test_vendor_refuses_a_directory_it_did_not_make(self) -> None:
        # `charmi vendor src` used to remove every entry of src that was not a vendored package.
        self.package("lib", {"v1.0.0": {}})
        app = self.app({"lib": self.req("lib", "v1.0.0")})
        r = self.charmi("vendor", "src", cwd=app)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("is not empty and has no charmi-vendor.txt", r.stderr)
        self.assertIn("= help: give a new or empty directory", r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(app, "src", "main.charmi")))
        self.assertFalse(os.path.exists(os.path.join(app, "src", "lib")))
        # An existing directory that is empty but for dot files is fine.
        os.makedirs(os.path.join(app, "empty"))
        with open(os.path.join(app, "empty", ".gitkeep"), "w", encoding="utf-8"):
            pass
        r = self.charmi("vendor", "empty", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isdir(os.path.join(app, "empty", "lib")))
        # A directory in a vendor directory that charmi-vendor.txt does not list is never replaced.
        os.makedirs(os.path.join(app, "third", "lib"))
        with open(os.path.join(app, "third", "lib", "mine.txt"), "w", encoding="utf-8") as f:
            f.write("mine\n")
        with open(os.path.join(app, "third", "charmi-vendor.txt"), "w", encoding="utf-8") as f:
            f.write("# charmi-vendor 1\n")
        r = self.charmi("vendor", "third", cwd=app)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("is in the way: it is not a package charmi-vendor.txt lists", r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(app, "third", "lib", "mine.txt")))

    def test_a_lock_package_name_cannot_leave_the_vendor_directory(self) -> None:
        self.package("lib", {"v1.0.0": {}})
        app = self.app({"lib": self.req("lib", "v1.0.0")})
        r = self.charmi("vendor", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        lock = os.path.join(app, "charmi.lock")
        text = self.read(lock)
        self.assertIn('name = "lib"', text)
        for bad in ("../../escaped", ".git", "charmi-vendor.txt", "a b"):
            with open(lock, "w", encoding="utf-8") as f:
                f.write(text.replace('name = "lib"', f'name = "{bad}"'))
            for args in (("vendor", "--offline", "--locked"), ("check",)):
                r = self.charmi(*args, cwd=app)
                self.assertEqual(r.returncode, 1, (bad, args, r.stderr))
                self.assertIn("error[K0201]", r.stderr)
                self.assertIn(f"has the name `{bad}`, which is not a package name", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.work, "escaped")))
        self.assertTrue(os.path.isdir(os.path.join(app, "vendor", "lib")))

    def test_vendor_in_workspace_uses_workspace_root(self) -> None:
        self.package("http", {"v1.0.0": {}})
        ws = os.path.join(self.work, "ws_v")
        a = os.path.join(ws, "a")
        os.makedirs(os.path.join(a, "src"), exist_ok=True)
        with open(os.path.join(ws, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[workspace]\nmembers = ["a"]\n')
        with open(os.path.join(a, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "a"\n\n[dependencies]\nhttp = "{self.req("http", "v1.0.0")}"\n')
        with open(os.path.join(a, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 { 0 }\n")
        r = self.charmi("vendor", cwd=a)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(ws, "vendor", "charmi-vendor.txt")))
        self.assertTrue(os.path.isdir(os.path.join(ws, "vendor", "http")))
        self.assertFalse(os.path.exists(os.path.join(a, "vendor")))

    def test_tree_why_diamond_and_dev_deps_and_unknown(self) -> None:
        self.package("lib", {"v1.0.0": {}, "v1.2.0": {}, "v1.4.0": {}})
        self.package("a", {"v1.0.0": {"lib": self.req("lib", "v1.0")}})
        self.package("b", {"v1.0.0": {"lib": self.req("lib", "v1.2")}})
        self.package("tool", {"v1.0.0": {"lib": self.req("lib", "v1.4")}})
        app = os.path.join(self.work, "why_app")
        os.makedirs(os.path.join(app, "src"), exist_ok=True)
        with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(
                '[package]\nname = "why_app"\n\n[dependencies]\n'
                f'a = "{self.req("a", "v1.0.0")}"\n'
                f'b = "{self.req("b", "v1.0.0")}"\n'
                '[dev-dependencies]\n'
                f'tool = "{self.req("tool", "v1.0.0")}"\n'
            )
        with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 { 0 }\n")
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)

        r = self.charmi("tree", "--why", "lib", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("why_app -> a (v1.0.0) -> lib (v1.0)", r.stdout)
        self.assertIn("why_app -> b (v1.0.0) -> lib (v1.2)", r.stdout)
        self.assertIn("why_app -> tool (v1.0.0) -> lib (v1.4)", r.stdout)

        r2 = self.charmi("tree", "--why", "missingpkg", cwd=app)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("no dependency path from root to `missingpkg`", r2.stdout)

    def test_tree_why_caps_the_paths_of_layered_diamonds(self) -> None:
        # fix19c C9: 12 layers of diamonds have 2^12 paths to `leaf`; 20 are printed, and a
        # package with no path is searched once.
        layers = 12
        root = os.path.join(self.work, "diamonds")

        def pkg(name: str, deps: list[str]) -> None:
            os.makedirs(os.path.join(root, name, "src"), exist_ok=True)
            lines = "".join(f'{d} = {{ path = "../{d}" }}\n' for d in deps)
            with open(os.path.join(root, name, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write(f'[package]\nname = "{name}"\n\n[dependencies]\n{lines}')
            with open(os.path.join(root, name, "src", "main.charmi"), "w", encoding="utf-8") as f:
                f.write("pub fn main() i32 { 0 }\n")

        pkg("leaf", [])
        below = ["leaf"]
        for k in reversed(range(layers)):
            pkg(f"l{k}a", below)
            pkg(f"l{k}b", below)
            below = [f"l{k}a", f"l{k}b"]
        pkg("top", below)
        r = self.charmi("tree", "--why", "leaf", cwd=os.path.join(root, "top"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.count("-> leaf"), 20, r.stdout)
        self.assertIn("... more paths (the first 20 are shown)\n", r.stdout)
        r = self.charmi("tree", "--why", "nothing", cwd=os.path.join(root, "top"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no dependency path from root to `nothing`", r.stdout)

    def test_tree_why_never_sees_a_dependency_cycle(self) -> None:
        # fix19c C9: `why_dfs` memoizes packages with no path to the target, which is only sound on a DAG.
        # Resolution rejects a cycle (K0101) before `tree --why` runs, so the memo cannot under-report.
        root = os.path.join(self.work, "cycle")

        def pkg(name: str, deps: list[str]) -> None:
            os.makedirs(os.path.join(root, name, "src"), exist_ok=True)
            lines = "".join(f'{d} = {{ path = "../{d}" }}\n' for d in deps)
            with open(os.path.join(root, name, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write(f'[package]\nname = "{name}"\n\n[dependencies]\n{lines}')
            with open(os.path.join(root, name, "src", "main.charmi"), "w", encoding="utf-8") as f:
                f.write("pub fn main() i32 { 0 }\n")

        pkg("leaf", [])
        pkg("a", ["b", "leaf"])
        pkg("b", ["a"])
        pkg("top", ["a", "b"])
        r = self.charmi("tree", "--why", "leaf", cwd=os.path.join(root, "top"))
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("dependency cycle", r.stderr)
        self.assertNotIn("-> leaf", r.stdout)

    def test_tree_outdated_check_and_verbose_ignored_tags(self) -> None:
        repo = self.package("http", {"v1.0.0": {}, "v1.2.0": {}, "v2.0.0": {}})
        repo.commit({"NEWS": "nonsemver"}, "untagged note", "latest")
        repo.push()
        app = self.app({"http": self.req("http", "v1.0.0")})
        self.assertEqual(self.charmi("fetch", cwd=app).returncode, 0)

        rv = self.charmi("tree", "--verbose", cwd=app)
        self.assertEqual(rv.returncode, 0, rv.stderr)
        self.assertIn("(ignored tags: latest)", rv.stdout)

        # Push newer tags remotely; --outdated sees mirror state, --outdated --check sees new remote tags.
        repo.commit({"src/http.charmi": 'pub fn version() []u8 { "v1.3.0" }\n'}, "v1.3.0", "v1.3.0")
        repo.commit({"src/http.charmi": 'pub fn version() []u8 { "v2.1.0" }\n'}, "v2.1.0", "v2.1.0")
        repo.push()

        ro1 = self.charmi("tree", "--outdated", cwd=app)
        self.assertEqual(ro1.returncode, 0, ro1.stderr)
        self.assertIn("v1.0.0 -> v1.2.0 (same major), v2.0.0 (newest", ro1.stdout)

        ro2 = self.charmi("tree", "--outdated", "--check", cwd=app)
        self.assertEqual(ro2.returncode, 0, ro2.stderr)
        self.assertIn("v1.0.0 -> v1.3.0 (same major), v2.1.0 (newest", ro2.stdout)

    def test_lock_v2_reserved_fields_v1_upgrade_and_locked_flag(self) -> None:
        self.package("http", {"v1.0.0": {}})
        app = self.app({"http": self.req("http", "v1.0.0")})

        # Missing charmi.lock rejected by --locked on build/check/test/run/tree.
        for sub in ("build", "check", "test", "run", "tree"):
            r = self.charmi(sub, "--locked", cwd=app)
            self.assertEqual(r.returncode, 1, f"{sub} --locked should fail: {r.stderr}")
            self.assertIn("K0202", r.stderr)

        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        lpath = os.path.join(app, "charmi.lock")
        lock_text = self.read(lpath)
        self.assertTrue(lock_text.splitlines()[1].startswith("version = 2"))

        # Reserved id and key_fingerprint fields parse cleanly in v2.
        with open(lpath, "w", encoding="utf-8") as f:
            f.write(lock_text + 'id = "com.example/http"\nkey_fingerprint = "fp-reserved"\n')
        for sub in ("build", "check", "test", "run", "tree"):
            r = self.charmi(sub, "--locked", cwd=app)
            self.assertEqual(r.returncode, 0, f"{sub} --locked failed: {r.stderr}")

        # v1 lockfile upgrades to v2 on fetch with a note on stderr.
        v1_text = lock_text.replace("version = 2", "version = 1", 1)
        with open(lpath, "w", encoding="utf-8") as f:
            f.write(v1_text)
        rf = self.charmi("fetch", cwd=app)
        self.assertEqual(rf.returncode, 0, rf.stderr)
        self.assertIn("note: upgrading charmi.lock from version 1 to version 2", rf.stderr)
        self.assertIn("version = 2\n", self.read(lpath))

        # Out-of-date manifest relative to lock fails with --locked on build/check/test/run/tree.
        self.package("other", {"v1.0.0": {}})
        with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(
                f'[package]\nname = "app"\n\n[dependencies]\n'
                f'http = "{self.req("http", "v1.0.0")}"\nother = "{self.req("other", "v1.0.0")}"\n'
            )
        r = self.charmi("tree", "--locked", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("K0202", r.stderr)

    def test_branch_warning_k0106_on_library_only(self) -> None:
        self.package("leaf", {"v1.0.0": {}})
        leaf_url = self.remotes["leaf"].url
        lib = gitrepo.Repo(self.repos, "mid")
        lib.commit(
            {
                "charmi.toml": f'[package]\nname = "mid"\nversion = "1.0.0"\n\n[dependencies]\nleaf = {{ git = "{leaf_url}", branch = "main" }}\n',
                "src/mid.charmi": "pub fn x() i32 { 1 }\n",
            },
            "v1.0.0",
            "v1.0.0",
        )
        lib.push()
        self.remotes["mid"] = lib

        # Root's direct branch dep emits no K0106 warning.
        app_direct = os.path.join(self.work, "app_direct")
        os.makedirs(os.path.join(app_direct, "src"), exist_ok=True)
        with open(os.path.join(app_direct, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "app_direct"\n\n[dependencies]\nleaf = {{ git = "{leaf_url}", branch = "main" }}\n')
        with open(os.path.join(app_direct, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 { 0 }\n")
        rd = self.charmi("fetch", cwd=app_direct)
        self.assertEqual(rd.returncode, 0, rd.stderr)
        self.assertNotIn("K0106", rd.stderr)

        # Library's branch dep warns with K0106 while still succeeding.
        app = self.app({"mid": f"{lib.url}@v1.0.0"})
        rl = self.charmi("fetch", cwd=app)
        self.assertEqual(rl.returncode, 0, rl.stderr)
        self.assertIn("warning[K0106]", rl.stderr)

    def test_git_protocol_env_rewrites_https_fetch_url(self) -> None:
        log = os.path.join(self.tmp, "git_args.log")
        bin_dir = os.path.join(self.tmp, "proto_git")
        os.makedirs(bin_dir)
        script = os.path.join(bin_dir, "git")
        with open(script, "w", encoding="utf-8") as f:
            f.write(
                f'#!/bin/sh\necho "$@" >> "{log}"\n'
                'case "$*" in\n'
                '  *" init --bare "*) last=""; for a in "$@"; do last="$a"; done; mkdir -p "$last" && touch "$last/HEAD" && exit 0 ;;\n'
                'esac\n'
                'echo "fatal: simulated" >&2\nexit 128\n'
            )
        os.chmod(script, 0o755)
        app = os.path.join(self.work, "proto_app")
        os.makedirs(os.path.join(app, "src"), exist_ok=True)
        with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "proto_app"\n\n[dependencies]\nhttp = "github.com/org/http@v1.0.0"\n')
        with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 { 0 }\n")
        r = self.charmi(
            "fetch",
            cwd=app,
            path_dir=bin_dir,
            extra_env={"CHARMI_GIT_PROTOCOL": "ssh", "CHARMI_ALLOW_HOSTS": "github.com"},
        )
        self.assertEqual(r.returncode, 1)
        self.assertIn("git@github.com:org/http", self.read(log))

    def test_workspace_fetch_limit(self) -> None:
        import base64
        blob = base64.b64encode(random.Random(42).randbytes(1_200_000)).decode("ascii")
        repo = gitrepo.Repo(self.repos, "big")
        repo.commit(
            {
                "charmi.toml": '[package]\nname = "big"\nversion = "1.0.0"\n',
                "src/big.charmi": "pub fn x() i32 { 0 }\n",
                "blob.txt": blob,
            },
            "v1.0.0",
            "v1.0.0",
        )
        repo.push()
        ws = os.path.join(self.work, "ws_limit")
        os.makedirs(os.path.join(ws, "src"), exist_ok=True)
        with open(os.path.join(ws, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(
                '[workspace]\nfetch-limit = 1\n\n'
                '[package]\nname = "ws_limit"\n\n[dependencies]\n'
                f'big = "{repo.url}@v1.0.0"\n'
            )
        with open(os.path.join(ws, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 { 0 }\n")
        r = self.charmi("fetch", cwd=ws)
        self.assertEqual(r.returncode, 1)
        self.assertIn("1 MiB", r.stderr)
        self.assertIn("[workspace] fetch-limit", r.stderr)

        with open(os.path.join(ws, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[workspace]\nfetch-limit = -1\n\n[package]\nname = "ws_limit"\n')
        r_bad = self.charmi("check", cwd=ws)
        self.assertEqual(r_bad.returncode, 1)
        self.assertIn("error[K0001]", r_bad.stderr)

    def _git_rewrite_path(self, mapping: dict[str, str]) -> str:
        real_git = shutil.which("git")
        assert real_git is not None
        bin_dir = tempfile.mkdtemp(prefix="git-wrap-", dir=self.tmp)
        script = os.path.join(bin_dir, "git")
        with open(script, "w", encoding="utf-8") as f:
            f.write(
                f"#!{sys.executable}\n"
                "import os, sys\n"
                f"REAL = {real_git!r}\n"
                f"MAP = {mapping!r}\n"
                "argv = [REAL]\n"
                "for a in sys.argv[1:]:\n"
                "    out = a\n"
                "    for k, v in MAP.items():\n"
                "        if a == k or a == k + '.git' or a == k + '/' or a == k + '.git/':\n"
                "            out = v\n"
                "            break\n"
                "    argv.append(out)\n"
                "os.execv(REAL, argv)\n"
            )
        os.chmod(script, 0o755)
        return bin_dir

    def test_two_local_names_and_url_variants_for_one_repo_resolve_cleanly(self) -> None:
        repo = self.package("http", {"v1.0.0": {}, "v1.2.0": {}})
        # Also test conflicting major in another app below.
        app = self.app({"http": f"{repo.url}@v1.0.0", "web": f"{repo.url}@v1.2.0"}, "dual_app")
        with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(
                "import http\n"
                "import web\n"
                "import std.env.Env\n"
                "import std.io\n"
                "pub fn main(env: Env) void {\n"
                "    defer env.finish()\n"
                "    var out = env.stdout()\n"
                "    let _ = io.println(&mut out, \"{}\", http.version())\n"
                "    let _ = io.println(&mut out, \"{}\", web.version())\n"
                "}\n"
            )
        r = self.charmi("fetch", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lock_tags(app), {"http": "v1.2.0"})
        lock_text = self.read(os.path.join(app, "charmi.lock"))
        self.assertIn('aliases = ["web"]', lock_text)
        run = self.charmi("run", cwd=app)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip().splitlines(), ["v1.2.0", "v1.2.0"])

        # URL spelling variant (without `.git`, matching canonical URL) also canonicalizes under one version.
        no_git_url = repo.url[:-4] if repo.url.endswith(".git") else repo.url
        app_var = self.app({"http": f"{repo.url}@v1.0.0", "mirror": f"{no_git_url}@v1.2.0"}, "var_app")
        r_var = self.charmi("fetch", cwd=app_var)
        self.assertEqual(r_var.returncode, 0, r_var.stderr)
        self.assertEqual(self.lock_tags(app_var), {"http": "v1.2.0"})

        # Conflicting majors across two local names diagnose K0102.
        repo.commit(
            {"charmi.toml": '[package]\nname = "http"\nversion = "2.0.0"\n',
             "src/http.charmi": 'pub fn version() []u8 { "v2.0.0" }\n'},
            "v2.0.0",
            "v2.0.0",
        )
        repo.push()
        app_bad = self.app({"http": f"{repo.url}@v1.0.0", "web": f"{repo.url}@v2.0.0"}, "dual_bad")
        r_bad = self.charmi("fetch", cwd=app_bad)
        self.assertEqual(r_bad.returncode, 1)
        self.assertIn("error[K0102]", r_bad.stderr)
        self.assertIn("two major versions of", r_bad.stderr)

    def test_import_by_reverse_dns_id_and_n0205_shadowing(self) -> None:
        repo = gitrepo.Repo(self.repos, "foo_http")
        repo.commit(
            {
                "charmi.toml": '[package]\nname = "http"\nversion = "1.0.0"\nid = "com.github.foo.http"\n',
                "src/client.charmi": 'pub fn greeting() []u8 { "hello-id" }\n',
            },
            "v1.0.0",
            "v1.0.0",
        )
        repo.push()
        gh_url = "https://github.com/foo/http"
        path_dir = self._git_rewrite_path({gh_url: repo.url})
        env = {"CHARMI_ALLOW_HOSTS": "github.com,file"}

        # 1. Both local key (`http.client`) and reverse-DNS id (`com.github.foo.http.client`) work cleanly.
        app = self.app({"http": f"{gh_url}@v1.0.0"}, "rdns_app")
        with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(
                "import http.client as h\n"
                "import com.github.foo.http.client as r\n"
                "import std.env.Env\n"
                "import std.io\n"
                "pub fn main(env: Env) void {\n"
                "    defer env.finish()\n"
                "    var out = env.stdout()\n"
                "    let _ = io.println(&mut out, \"{}\", h.greeting())\n"
                "    let _ = io.println(&mut out, \"{}\", r.greeting())\n"
                "}\n"
            )
        rf = self.charmi("fetch", cwd=app, path_dir=path_dir, extra_env=env)
        self.assertEqual(rf.returncode, 0, rf.stderr)
        rr = self.charmi("run", cwd=app, path_dir=path_dir, extra_env=env)
        self.assertEqual(rr.returncode, 0, rr.stderr)
        self.assertNotIn("N0205", rr.stderr)
        self.assertEqual(rr.stdout.strip().splitlines(), ["hello-id", "hello-id"])

        # 2. Local module `src/com.charmi` shadows the first segment (`com`): local wins + warning[N0205].
        with open(os.path.join(app, "src", "com.charmi"), "w", encoding="utf-8") as f:
            f.write('pub fn local() []u8 { "local-com" }\n')
        with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(
                "import com\n"
                "import http.client\n"
                "import std.env.Env\n"
                "import std.io\n"
                "pub fn main(env: Env) void {\n"
                "    defer env.finish()\n"
                "    var out = env.stdout()\n"
                "    let _ = io.println(&mut out, \"{}\", com.local())\n"
                "    let _ = io.println(&mut out, \"{}\", client.greeting())\n"
                "}\n"
            )
        rs = self.charmi("run", cwd=app, path_dir=path_dir, extra_env=env)
        self.assertEqual(rs.returncode, 0, rs.stderr)
        self.assertIn("warning[N0205]", rs.stderr)
        self.assertIn("com.github.foo.http", rs.stderr)
        self.assertIn("= help:", rs.stderr)
        self.assertEqual(rs.stdout.strip().splitlines(), ["local-com", "hello-id"])

        # 3. Full local path `src/com/github/foo/http/client.charmi` also wins + emits warning[N0205].
        app_full = self.app({"http": f"{gh_url}@v1.0.0"}, "rdns_full")
        os.makedirs(os.path.join(app_full, "src", "com", "github", "foo", "http"), exist_ok=True)
        with open(os.path.join(app_full, "src", "com", "github", "foo", "http", "client.charmi"), "w", encoding="utf-8") as f:
            f.write('pub fn greeting() []u8 { "local-full" }\n')
        with open(os.path.join(app_full, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(
                "import com.github.foo.http.client\n"
                "import std.env.Env\n"
                "import std.io\n"
                "pub fn main(env: Env) void {\n"
                "    defer env.finish()\n"
                "    var out = env.stdout()\n"
                "    let _ = io.println(&mut out, \"{}\", client.greeting())\n"
                "}\n"
            )
        self.assertEqual(self.charmi("fetch", cwd=app_full, path_dir=path_dir, extra_env=env).returncode, 0)
        rf2 = self.charmi("run", cwd=app_full, path_dir=path_dir, extra_env=env)
        self.assertEqual(rf2.returncode, 0, rf2.stderr)
        self.assertIn("warning[N0205]", rf2.stderr)
        self.assertIn("com.github.foo.http", rf2.stderr)
        self.assertEqual(rf2.stdout.strip(), "local-full")

    def test_package_id_mismatch_warns_k0005_and_audit_allow_unsafe_by_id(self) -> None:
        repo = gitrepo.Repo(self.repos, "fork_http")
        repo.commit(
            {
                "charmi.toml": '[package]\nname = "http"\nversion = "1.0.0"\nid = "com.github.upstream.http"\n',
                "src/client.charmi": (
                    "pub fn danger() i32 {\n"
                    "    // SAFETY: test probe for audit allow_unsafe.\n"
                    "    unsafe { 42 }\n"
                    "}\n"
                ),
            },
            "v1.0.0",
            "v1.0.0",
        )
        repo.push()
        fork_url = "https://github.com/fork/http"
        path_dir = self._git_rewrite_path({fork_url: repo.url})
        env = {"CHARMI_ALLOW_HOSTS": "github.com,file"}

        app = os.path.join(self.work, "fork_app")
        os.makedirs(os.path.join(app, "src"), exist_ok=True)
        with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "fork_app"\n\n[dependencies]\nhttp = "{fork_url}@v1.0.0"\n')
        with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("import com.github.fork.http.client\npub fn main() i32 { client.danger() }\n")

        rf = self.charmi("fetch", cwd=app, path_dir=path_dir, extra_env=env)
        self.assertEqual(rf.returncode, 0, rf.stderr)

        rc = self.charmi("check", cwd=app, path_dir=path_dir, extra_env=env)
        self.assertEqual(rc.returncode, 0, rc.stderr)
        self.assertIn("warning[K0005]", rc.stderr)
        self.assertIn("com.github.upstream.http", rc.stderr)
        self.assertIn("com.github.fork.http", rc.stderr)

        # Without allow_unsafe, `audit --deny-unsafe` fails.
        ra_fail = self.charmi("audit", "--deny-unsafe", cwd=app)
        self.assertEqual(ra_fail.returncode, 1, ra_fail.stderr)
        self.assertIn("F0002", ra_fail.stdout + ra_fail.stderr)

        # Both the derived reverse-DNS id and `[package] id` (or `id.*`, or short name) satisfy `[audit] allow_unsafe`.
        # The list replaces the default `["std"]` (spec 7.6), so it names `std` too: a compiler that finds its std
        # audits std's `unsafe` as well.
        for allow_entry in (
            "com.github.fork.http",
            "com.github.fork.http.*",
            "com.github.upstream.http",
            "http",
        ):
            with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write(
                    '[package]\nname = "fork_app"\n\n'
                    f'[dependencies]\nhttp = "{fork_url}@v1.0.0"\n\n'
                    f'[audit]\nallow_unsafe = ["std", "{allow_entry}"]\n'
                )
            ra_ok = self.charmi("audit", "--deny-unsafe", cwd=app)
            self.assertEqual(ra_ok.returncode, 0, f"{allow_entry}: {ra_ok.stdout}{ra_ok.stderr}")


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class DepsSecurityTests(MvsCase):
    """Security and DoS hardening in deps fetch and tree extraction:
    unpacked size cap, bad CHARMI_FETCH_MAX rejection, case/NFC path collisions, and ref/argv validation."""

    def _commit_raw_tree(self, name: str, entries: list[tuple[str, bytes]], tag: str = "v1.0.0") -> gitrepo.Repo:
        """Create a repo whose tree contains `entries` (path, bytes) directly via git plumbing,
        so colliding names work identically on case-sensitive and case-insensitive host filesystems."""
        repo = gitrepo.Repo(self.repos, name)
        def git_in(data: bytes, *args: str) -> str:
            r = subprocess.run(
                ["git", *args],
                cwd=repo.bare,
                input=data,
                env=gitrepo.clean_env(),
                check=True,
                capture_output=True,
            )
            return r.stdout.decode("ascii").strip()

        # Build nested trees from flat slash-separated paths.
        def build_tree(items: list[tuple[str, bytes]]) -> str:
            files: list[tuple[str, bytes]] = []
            dirs: dict[str, list[tuple[str, bytes]]] = {}
            for p, data in items:
                if "/" in p:
                    head, rest = p.split("/", 1)
                    dirs.setdefault(head, []).append((rest, data))
                else:
                    files.append((p, data))
            lines: list[bytes] = []
            for fname, data in files:
                sha = git_in(data, "hash-object", "-w", "--stdin")
                lines.append(f"100644 blob {sha}\t".encode("utf-8") + fname.encode("utf-8"))
            for dname, subitems in dirs.items():
                subsha = build_tree(subitems)
                lines.append(f"040000 tree {subsha}\t".encode("utf-8") + dname.encode("utf-8"))
            return git_in(b"\x00".join(lines) + b"\x00", "mktree", "-z")

        tree_sha = build_tree(entries)
        commit_sha = gitrepo.git(repo.bare, "commit-tree", tree_sha, "-m", "raw tree").strip()
        gitrepo.git(repo.bare, "update-ref", f"refs/tags/{tag}", commit_sha)
        gitrepo.git(repo.bare, "update-ref", "refs/heads/main", commit_sha)
        return repo

    def test_compressible_bomb_exceeds_extract_cap(self) -> None:
        # 5 MiB of zeros compresses to ~10 KiB in git's pack (well under CHARMI_FETCH_MAX=1 MiB),
        # but unpacks past the 4x (4 MiB) extraction cap.
        repo = self.package("bomb", {"v1.0.0": {}})
        repo.commit({"bomb.txt": "0" * (5 * 1024 * 1024)}, "bomb", "v1.0.1")
        repo.push()
        app = self.app({"bomb": self.req("bomb", "v1.0.1")})
        r = self.charmi("fetch", cwd=app, extra_env={"CHARMI_FETCH_MAX": "1"})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("unpacks to more than 4 MiB", r.stderr)
        # With CHARMI_FETCH_MAX=2 (8 MiB unpacked cap) it succeeds.
        r_ok = self.charmi("fetch", cwd=app, extra_env={"CHARMI_FETCH_MAX": "2"})
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)

    def test_invalid_fetch_max_env_is_diagnosed(self) -> None:
        repo = self.package("tiny", {"v1.0.0": {}})
        repo.push()
        app = self.app({"tiny": self.req("tiny", "v1.0.0")})
        r = self.charmi("fetch", cwd=app, extra_env={"CHARMI_FETCH_MAX": "notanumber"})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("invalid `CHARMI_FETCH_MAX`", r.stderr)

    def test_case_and_nfc_path_collisions_are_refused(self) -> None:
        manifest = b'[package]\nname = "col"\nversion = "1.0.0"\n'
        src = b"pub fn x() i32 { 0 }\n"
        cases = [
            ("case_file", [("charmi.toml", manifest), ("src/col.charmi", src), ("README.txt", b"a"), ("readme.txt", b"b")]),
            ("case_dir", [("charmi.toml", manifest), ("src/col.charmi", src), ("Dir/a.txt", b"a"), ("dir/b.txt", b"b")]),
            ("nfc_nfd", [("charmi.toml", manifest), ("src/col.charmi", src), ("caf\u00e9.txt", b"a"), ("cafe\u0301.txt", b"b")]),
        ]
        for label, entries in cases:
            repo = self._commit_raw_tree(f"col_{label}", entries)
            app = os.path.join(self.work, f"app_{label}")
            os.makedirs(os.path.join(app, "src"), exist_ok=True)
            with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write(
                    f'[package]\nname = "app_{label}"\n\n[dependencies]\n'
                    f'col = {{ git = "{repo.url}", tag = "v1.0.0" }}\n'
                )
            with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
                f.write("pub fn main() i32 { 0 }\n")
            r = self.charmi("fetch", cwd=app)
            self.assertEqual(r.returncode, 1, f"{label}: {r.stderr}")
            self.assertIn("collide on case-insensitive or normalizing file systems", r.stderr, label)

    def test_ref_rev_syntax_and_option_injection_are_refused(self) -> None:
        repo = self.package("reftest", {"v1.0.0": {}})
        repo.commit({"src/reftest.charmi": "pub fn x() i32 { 1 }\n"}, "second", "v1.0.1")
        repo.push()
        bad_refs = [
            ('tag = "v1.0.1~1"', "tilde rev syntax"),
            ('tag = "v1.0.1^{commit}"', "brace rev syntax"),
            ('tag = "-v1.0.0"', "leading dash tag"),
            ('branch = "main~0"', "tilde branch"),
            ('rev = "-x"', "leading dash rev"),
        ]
        for idx, (ref_spec, label) in enumerate(bad_refs):
            app = os.path.join(self.work, f"app_ref_{idx}")
            os.makedirs(os.path.join(app, "src"), exist_ok=True)
            with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write(
                    f'[package]\nname = "app_ref_{idx}"\n\n[dependencies]\n'
                    f'reftest = {{ git = "{repo.url}", {ref_spec} }}\n'
                )
            with open(os.path.join(app, "src", "main.charmi"), "w", encoding="utf-8") as f:
                f.write("pub fn main() i32 { 0 }\n")
            r = self.charmi("fetch", cwd=app)
            self.assertEqual(r.returncode, 1, f"{label}: expected failure, got {r.stderr}")
            self.assertFalse(os.path.exists(os.path.join(app, "charmi.lock")), label)

