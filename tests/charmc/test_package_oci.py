"""`charmi package --format oci`: the OCI image layout, its tar and the compose example, from the outside.

* the layout validates: `oci-layout`, `index.json` -> manifest -> config and layer, every blob at the path of its
  SHA-256 with the size its descriptor says, the config's diff id the digest of the uncompressed layer;
* the layer is the sysroot as a .deb installs it, the config runs the program with the instance rules' XDG roots;
* two builds in different directories and umasks give the same bytes (same digests);
* CA roots are bundled for a binary that links TLS, unless `ca-roots = false`;
* with podman installed, the image of a real program loads and runs (skipped otherwise).

    uv run python -m unittest tests.charmc.test_package_oci   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from tests.charmc.test_package_cmd import MANIFEST, TIMEOUT, PackageCase, slurp, static_elf  # noqa: E402

OCI_MANIFEST = MANIFEST + (
    'description = "Say hello"\nhomepage = "https://example.com/greet"\n'
    '[package.dist]\nformats = ["oci"]\n[package.service]\nlisten = "0.0.0.0:8737"\n'
)
STEM = "greet-1.2.0-oci"
# aws-lc's cipher-suite name, which only a binary that links TLS carries.
TLS_MARKER = b"TLS_AES_128" + b"_GCM_SHA256"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class OciCase(PackageCase):
    def layout(self, root: str) -> str:
        return os.path.join(root, "target/package", STEM)

    def blob(self, root: str, desc: dict) -> bytes:
        """The blob a descriptor names, checked against its digest and size."""
        algo, hexd = desc["digest"].split(":")
        self.assertEqual(algo, "sha256")
        with open(os.path.join(self.layout(root), "blobs/sha256", hexd), "rb") as f:
            data = f.read()
        self.assertEqual(sha(data), hexd)
        self.assertEqual(len(data), desc["size"])
        return data

    def image(self, root: str) -> tuple[dict, dict, bytes]:
        """The one platform's manifest, config and uncompressed layer, each validated."""
        with open(os.path.join(self.layout(root), "oci-layout")) as f:
            self.assertEqual(json.load(f), {"imageLayoutVersion": "1.0.0"})
        with open(os.path.join(self.layout(root), "index.json")) as f:
            index = json.load(f)
        self.assertEqual(index["schemaVersion"], 2)
        [desc] = index["manifests"]
        self.assertEqual(desc["mediaType"], "application/vnd.oci.image.manifest.v1+json")
        self.assertEqual(desc["platform"], {"architecture": "amd64", "os": "linux"})
        self.assertEqual(desc["annotations"]["org.opencontainers.image.ref.name"], "greet:1.2.0")
        manifest = json.loads(self.blob(root, desc))
        self.assertEqual(manifest["config"]["mediaType"], "application/vnd.oci.image.config.v1+json")
        config = json.loads(self.blob(root, manifest["config"]))
        [layer_desc] = manifest["layers"]
        self.assertEqual(layer_desc["mediaType"], "application/vnd.oci.image.layer.v1.tar+gzip")
        layer = gzip.decompress(self.blob(root, layer_desc))
        self.assertEqual(config["rootfs"], {"type": "layers", "diff_ids": ["sha256:" + sha(layer)]})
        return manifest, config, layer


class OciTest(OciCase):
    def test_layout_config_and_layer(self) -> None:
        root = self.project("oci", OCI_MANIFEST)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        _, config, layer = self.image(root)
        self.assertEqual((config["architecture"], config["os"]), ("amd64", "linux"))
        c = config["config"]
        self.assertEqual(c["Entrypoint"], ["/usr/bin/greet"])
        self.assertEqual(c["Env"], ["PATH=/usr/bin", "XDG_CONFIG_HOME=/etc", "XDG_STATE_HOME=/var/lib"])
        self.assertEqual(c["ExposedPorts"], {"8737/tcp": {}})
        self.assertNotIn("Healthcheck", c)
        self.assertEqual(c["Labels"]["org.opencontainers.image.url"], "https://example.com/greet")
        self.assertEqual(c["Labels"]["org.opencontainers.image.licenses"], "MIT")
        with tarfile.open(fileobj=io.BytesIO(layer)) as t:
            for m in t.getmembers():
                self.assertEqual((m.uid, m.gid, m.mtime), (0, 0, 1700000000), m.name)
            self.assertEqual(t.extractfile("./usr/bin/greet").read(), static_elf())
            names = t.getnames()
        for want in ("./etc/greet/greet.toml", "./usr/share/man/man1/greet.1.gz", "./usr/share/doc/greet/LICENSE",
                     "./usr/lib/systemd/system/greet.service"):
            self.assertIn(want, names)
        self.assertFalse(any("ca-certificates" in n for n in names), "no TLS, no CA roots")
        tar_path = self.layout(root) + ".tar"
        with open(tar_path, "rb") as f:
            tar = f.read()
        with tarfile.open(fileobj=io.BytesIO(tar)) as t:
            self.assertIn("./index.json", t.getnames())
            self.assertIn("./manifest.json", t.getnames())
        with open(os.path.join(root, "target/package/SHA256SUMS")) as f:
            self.assertIn(f"{sha(tar)}  {STEM}.tar\n", f.read())
        with open(os.path.join(root, "target/package/greet-compose.yaml")) as f:
            compose = f.read()
        for want in ("  greet:\n    image: greet:1.2.0\n", '"8737:8737"', "./state:/var/lib/greet\n"):
            self.assertIn(want, compose)

    def test_two_builds_same_digests(self) -> None:
        a, b = self.project("a", OCI_MANIFEST), self.project("b", OCI_MANIFEST)
        self.assertEqual(self.package(a, umask=0o022).returncode, 0)
        self.assertEqual(self.package(b, umask=0o077).returncode, 0)
        for rel in ("index.json", ".tar"):
            pa = self.layout(a) + ("/" + rel if rel != ".tar" else rel)
            pb = self.layout(b) + ("/" + rel if rel != ".tar" else rel)
            with open(pa, "rb") as fa, open(pb, "rb") as fb:
                self.assertEqual(fa.read(), fb.read(), rel)

    def test_tls_binary_bundles_ca_roots(self) -> None:
        tls_elf = os.path.join(self.tmp, "tls.elf")
        with open(tls_elf, "wb") as f:
            f.write(static_elf() + TLS_MARKER)
        pem = os.path.join(self.tmp, "roots.pem")
        with open(pem, "w") as f:
            f.write("-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----\n")
        root = self.project("tls", OCI_MANIFEST.replace("[package.service]", f'ca-roots = "{pem}"\n[package.service]'))
        r = self.package(root, prebuilt=tls_elf)
        self.assertEqual(r.returncode, 0, r.stderr)
        _, config, layer = self.image(root)
        self.assertIn("SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt", config["config"]["Env"])
        with tarfile.open(fileobj=io.BytesIO(layer)) as t:
            self.assertEqual(t.extractfile("./etc/ssl/certs/ca-certificates.crt").read().decode()[:27],
                             "-----BEGIN CERTIFICATE-----")
        labels = config["config"]["Labels"]
        self.assertEqual(labels["io.charmi.ca-roots.source"], pem)
        self.assertEqual(labels["io.charmi.ca-roots.sha256"], sha(slurp(pem, "rb")))
        off = self.project("off", OCI_MANIFEST.replace("[package.service]", "ca-roots = false\n[package.service]"))
        self.assertEqual(self.package(off, prebuilt=tls_elf).returncode, 0)
        self.assertNotIn("SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt", self.image(off)[1]["config"]["Env"])
        missing = self.project("missing", OCI_MANIFEST.replace(
            "[package.service]", f'ca-roots = "{self.tmp}/none.pem"\n[package.service]'))
        r = self.package(missing, prebuilt=tls_elf)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no CA roots could be read", r.stderr)

    def test_same_roots_file_same_digests(self) -> None:
        """The image depends on the bundle's bytes (named in its labels), not on the host: one file, one image."""
        tls_elf = os.path.join(self.tmp, "tls.elf")
        with open(tls_elf, "wb") as f:
            f.write(static_elf() + TLS_MARKER)
        pem = os.path.join(self.tmp, "roots.pem")
        with open(pem, "w") as f:
            f.write("-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----\n")
        manifest = OCI_MANIFEST.replace("[package.service]", f'ca-roots = "{pem}"\n[package.service]')
        a, b = self.project("a", manifest), self.project("b", manifest)
        self.assertEqual(self.package(a, prebuilt=tls_elf).returncode, 0)
        self.assertEqual(self.package(b, prebuilt=tls_elf, umask=0o077).returncode, 0)
        self.assertEqual(slurp(os.path.join(self.layout(a), "index.json"), "rb"),
                         slurp(os.path.join(self.layout(b), "index.json"), "rb"))
        other = os.path.join(self.tmp, "other.pem")
        with open(other, "w") as f:
            f.write("-----BEGIN CERTIFICATE-----\nAB==\n-----END CERTIFICATE-----\n")
        c = self.project("c", manifest.replace(pem, other))
        self.assertEqual(self.package(c, prebuilt=tls_elf).returncode, 0)
        self.assertNotEqual(slurp(os.path.join(self.layout(a), "index.json"), "rb"),
                            slurp(os.path.join(self.layout(c), "index.json"), "rb"))

    def test_entrypoint_and_healthcheck(self) -> None:
        root = self.project("bad", OCI_MANIFEST.replace('formats = ["oci"]', 'formats = ["oci"]\nentrypoint = "nope"'))
        r = self.package(root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("entrypoint `nope` is not a program of the package", r.stderr)
        self.assertIn("help:", r.stderr)
        ok = self.project("check", OCI_MANIFEST)
        with open(os.path.join(ok, "target/release/artifacts/share/man/man1/greet.1"), "w") as f:
            f.write(".TH GREET 1\n.B \\-\\-check\n")
        self.assertEqual(self.package(ok).returncode, 0)
        self.assertEqual(self.image(ok)[1]["config"]["Healthcheck"], {"Test": ["CMD", "/usr/bin/greet", "--check"]})

    def test_misspelled_format_suggests_oci(self) -> None:
        root = self.project("typo", MANIFEST + '[package.dist]\nformats = ["docker"]\n')
        r = self.package(root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("did you mean `oci`?", r.stderr)


@unittest.skipUnless(shutil.which("podman"), "podman is not installed: the image is not run")
class OciRunTest(OciCase):
    def test_podman_runs_the_image(self) -> None:
        root = self.project("run", MANIFEST + '[package.dist]\nformats = ["oci"]\n')
        os.makedirs(os.path.join(root, "src"))
        with open(os.path.join(root, "src/main.charmi"), "w") as f:
            f.write('import std.io\n\npub fn main(env: Env) !void {\n    defer env.finish()\n'
                    '    io.println(&mut env.stdout(), "hello from the image")\n}\n')
        elf = os.path.join(self.tmp, "real.elf")
        from tests import compiler as _compiler
        b = subprocess.run([*_compiler.command(), "build", "--release", "-o", elf, "src/main.charmi"], cwd=root,
                           capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(b.returncode, 0, b.stderr)
        self.assertEqual(self.package(root, prebuilt=elf).returncode, 0)
        load = subprocess.run(["podman", "load", "-i", self.layout(root) + ".tar"], capture_output=True, text=True,
                              timeout=TIMEOUT)
        self.assertEqual(load.returncode, 0, load.stderr)
        run = subprocess.run(["podman", "run", "--rm", "greet:1.2.0"], capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(run.stdout, "hello from the image\n", run.stderr)


if __name__ == "__main__":
    unittest.main()
