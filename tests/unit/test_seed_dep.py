"""The wasm seed as a fetched dependency (third_party/deps.toml `seed`, tools/deps.py, docs/bootstrap.md).

* ManifestTests: the `seed` entry names a release asset and a sha256; `set_entry` bumps it in place.
* FetchTests: a single-file (`unpack = false`) dependency is fetched, sha256-checked and kept as downloaded; a
  mismatch is fatal and leaves no complete entry; an unreachable url falls back to the `git` blob; `adopt`
  installs a local file only when its sha256 is the pin's.
* BootstrapTests: bootstrap/wasm_bootstrap.sh reads the seed from the deps cache ($CHARMI_DEPS_CACHE).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

import deps

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SEED = "seed"


def file_dep(path: str, sha: str) -> dict[str, str]:
    return {"version": "1", "url": "file://" + path, "sha256": sha, "unpack": False}  # type: ignore[dict-item]


class TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-seed-dep-")
        self.cache = os.path.join(self.tmp, "cache")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, name: str, data: bytes) -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data)
        return path


class ManifestTests(unittest.TestCase):
    def test_seed_entry_is_a_release_asset_with_a_hash(self) -> None:
        d = deps.manifest()[SEED]
        self.assertRegex(d["url"], r"^https://github\.com/[^/]+/[^/]+/releases/download/seed-[0-9a-f]+/charmc\.wasm\.gz$")
        self.assertRegex(d["sha256"], r"^[0-9a-f]{64}$")
        self.assertIs(d["unpack"], False)

    def test_set_entry_changes_only_the_named_table(self) -> None:
        text = '[a]\nurl = "x"\nsha256 = "1"\n\n[seed]\nurl = "old"  # c\nsha256 = "2"\ngit = "r:p"\n'
        got = deps.set_entry(text, SEED, {"url": "new", "git": None, "version": "v"})
        self.assertEqual(got, '[a]\nurl = "x"\nsha256 = "1"\n\n[seed]\nversion = "v"\nurl = "new"\nsha256 = "2"\n')

    def test_set_entry_finds_a_table_whose_header_has_a_comment(self) -> None:
        # `./x seed-step` stopped with "no [seed] table" on deps.toml's `[seed]   # the wasm seed ...` (2026-11-17).
        got = deps.set_entry('[seed]   # c\nurl = "old"\n', SEED, {"url": "new"})
        self.assertEqual(got, '[seed]   # c\nurl = "new"\n')


class FetchTests(TmpCase):
    def test_file_dependency_is_checked_and_kept_whole(self) -> None:
        src = self.write("charmc.wasm.gz", b"seed bytes")
        got = deps.fetch(SEED, {SEED: file_dep(src, deps.sha256_of(src))}, self.cache)
        self.assertEqual(os.path.basename(got), "charmc.wasm.gz")
        with open(got, "rb") as f:
            self.assertEqual(f.read(), b"seed bytes")

    def test_hash_mismatch_is_fatal(self) -> None:
        src = self.write("charmc.wasm.gz", b"tampered")
        d = file_dep(src, "0" * 64)
        with self.assertRaises(SystemExit) as e:
            deps.fetch(SEED, {SEED: d}, self.cache)
        self.assertIn("sha256", str(e.exception))
        self.assertFalse(os.path.exists(os.path.join(deps.entry_dir(SEED, d, self.cache), "COMPLETE")))

    def test_unreachable_url_falls_back_to_git(self) -> None:
        repo = os.path.join(self.tmp, "repo")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", repo]
        os.makedirs(repo)
        subprocess.run(["git", "init", "-q", repo], check=True)
        blob = os.path.join(repo, "s.gz")
        with open(blob, "wb") as f:
            f.write(b"from git")
        subprocess.run([*git, "add", "s.gz"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "s"], check=True)
        d = file_dep(os.path.join(self.tmp, "missing.gz"), deps.sha256_of(blob))
        d["git"] = "HEAD:s.gz"
        saved, deps.ROOT = deps.ROOT, repo
        self.addCleanup(setattr, deps, "ROOT", saved)
        with open(deps.fetch(SEED, {SEED: d}, self.cache), "rb") as f:
            self.assertEqual(f.read(), b"from git")

    def test_adopt_needs_the_pinned_hash(self) -> None:
        src = self.write("charmc.wasm.gz", b"built")
        with self.assertRaises(SystemExit):
            deps.adopt(SEED, file_dep("/nonexistent/charmc.wasm.gz", "1" * 64), src, self.cache)
        d = file_dep("/nonexistent/charmc.wasm.gz", deps.sha256_of(src))
        with open(deps.adopt(SEED, d, src, self.cache), "rb") as f:
            self.assertEqual(f.read(), b"built")


class FakeResponse(io.BytesIO):
    pass  # BytesIO is already a context manager


class PrivateReleaseTests(TmpCase):
    """A private repository's release asset answers 404 unauthenticated; the API serves it with a token."""

    URL = "https://github.com/o/r/releases/download/seed-1/charmc.wasm.gz"
    BODY = b"private seed"

    def setUp(self) -> None:
        super().setUp()
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.token = "tok"
        env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
        for patcher in (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(deps, "open_url", self.fake_open),
            mock.patch.object(deps, "github_token", lambda: os.environ.get("GITHUB_TOKEN") or self.token),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake_open(self, req: urllib.request.Request) -> FakeResponse:
        headers = {k.lower(): v for k, v in req.header_items()}
        self.requests.append((req.full_url, headers))
        if req.full_url == self.URL:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b"Not Found"))  # type: ignore[arg-type]
        if req.full_url.endswith("/releases/tags/seed-1"):
            return FakeResponse(json.dumps({"assets": [{"name": "x", "id": 1}, {"name": "charmc.wasm.gz", "id": 7}]}).encode())
        if req.full_url.endswith("/releases/assets/7"):
            return FakeResponse(self.BODY)
        raise AssertionError(req.full_url)

    def dep(self, sha: str) -> dict[str, str]:
        return {"version": "1", "url": self.URL, "sha256": sha, "unpack": False}  # type: ignore[dict-item]

    def test_404_then_authenticated_api_download(self) -> None:
        got = deps.fetch(SEED, {SEED: self.dep(hashlib.sha256(self.BODY).hexdigest())}, self.cache)
        with open(got, "rb") as f:
            self.assertEqual(f.read(), self.BODY)
        self.assertEqual(self.requests[0][0], self.URL)
        self.assertNotIn("authorization", self.requests[0][1])
        self.assertEqual(self.requests[-1][1]["authorization"], "Bearer tok")
        self.assertEqual(self.requests[-1][1]["accept"], "application/octet-stream")

    def test_env_token_skips_the_plain_fetch(self) -> None:
        os.environ["GITHUB_TOKEN"] = "envtok"
        deps.fetch(SEED, {SEED: self.dep(hashlib.sha256(self.BODY).hexdigest())}, self.cache)
        self.assertNotEqual(self.requests[0][0], self.URL)
        self.assertEqual(self.requests[0][1]["authorization"], "Bearer envtok")

    def test_authenticated_hash_mismatch_is_rejected(self) -> None:
        d = self.dep("0" * 64)
        with self.assertRaises(SystemExit) as e:
            deps.fetch(SEED, {SEED: d}, self.cache)
        self.assertIn("sha256", str(e.exception))
        self.assertFalse(os.path.exists(os.path.join(deps.entry_dir(SEED, d, self.cache), "COMPLETE")))

    def test_no_token_is_fatal_with_a_hint(self) -> None:
        self.token = ""
        with self.assertRaises(SystemExit) as e:
            deps.fetch(SEED, {SEED: self.dep("0" * 64)}, self.cache)
        self.assertIn("gh auth login", str(e.exception))


class BootstrapTests(TmpCase):
    def bootstrap(self, cache: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, CHARMI_DEPS_CACHE=cache)
        env.pop("CHARMI_SEED_GZ", None)
        return subprocess.run(["sh", "bootstrap/wasm_bootstrap.sh", "--print-stage1", "--out", os.path.join(self.tmp, "out")],
                              cwd=REPO, env=env, capture_output=True, text=True, timeout=300)

    def test_bootstrap_reads_the_seed_from_the_deps_cache(self) -> None:
        d = deps.manifest()[SEED]
        # A complete cache entry whose file is not gzip: the bootstrap must read exactly that file.
        bad = os.path.join(deps.entry_dir(SEED, d, self.cache), "tree", "charmc.wasm.gz")
        os.makedirs(os.path.dirname(bad))
        with open(bad, "wb") as f:
            f.write(b"not gzip")
        with open(os.path.join(os.path.dirname(os.path.dirname(bad)), "COMPLETE"), "w") as f:
            f.write("ok\n")
        r = self.bootstrap(self.cache)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cannot decompress " + bad, r.stderr)
        # The real seed in that entry: the bootstrap gets past the seed's sha256 check.
        shutil.copyfile(deps.fetch(SEED, deps.manifest()), bad)
        r = self.bootstrap(self.cache)
        self.assertNotIn("sha256", r.stderr)
        self.assertNotIn("cannot decompress", r.stderr)


if __name__ == "__main__":
    unittest.main()
