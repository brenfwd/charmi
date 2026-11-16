"""crypto.tls (package `crypto`, D-3043) against a local ``openssl s_server`` (w21 T20 part 3; decision tls-client).

No external network: a CA and a server certificate for ``localhost`` / ``127.0.0.1`` are made here with the
``openssl`` CLI, one ``s_server -rev`` (it sends each line back reversed) listens on 127.0.0.1 at a port the OS
chooses, and readiness is its ``ACCEPT 127.0.0.1:PORT`` line, never a sleep.  One client program, built once,
connects with the arguments ``ADDR NAME CA|- [dial]`` and prints ``reply <line>`` or ``error <TlsError variant>``.

* a good handshake with the custom CA trusted, and an echo round trip (by name, by IP address, and through
  ``dial``, which resolves ``localhost`` and skips addresses that refuse);
* a certificate for another name is ``HostnameMismatch``;
* the system roots do not trust the test CA: ``CertificateInvalid``;
* a CA that did not sign the server's certificate is ``CertificateInvalid`` too.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CRYPTO_PACKAGE = os.path.join(ROOT, "packages", "crypto")

CLIENT = r"""
import std.io
import std.net.SocketAddr
import std.net.TcpStream
import std.str.String
import crypto.tls.Config
import crypto.tls.TlsError
import crypto.tls.TlsStream

fn variant(e: TlsError) []u8 {
    match e {
        .CertificateInvalid(_) => "CertificateInvalid",
        .HostnameMismatch => "HostnameMismatch",
        .HandshakeFailed(_) => "HandshakeFailed",
        .Io(_) => "Io",
        .Resolve(_) => "Resolve",
        .InvalidServerName => "InvalidServerName",
        .InvalidCertificate => "InvalidCertificate",
        .OutOfMemory => "OutOfMemory",
    }
}

fn config(env: &Env, ca: []u8) !Config {
    if ca == "-" { return Config.new() }
    var pem = String.init(env.allocator())
    defer pem.deinit()
    let _ = env.fs().read_to_string(ca, &mut pem)?
    Config.with_roots_pem(pem.as_bytes())
}

fn open(env: &Env, cfg: &Config, addr: SocketAddr, name: []u8, mode: []u8) TlsError!TlsStream {
    if mode == "dial" { return cfg.dial(env.net(), name, addr.port()) }
    if mode == "addr" { return cfg.dial_addr(env.net(), addr, name) }
    let tcp = TcpStream.connect(env.net(), addr)?
    cfg.connect(tcp, name)
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let args = env.args()
    let addr = SocketAddr.parse(args.get(1) ?? "") ?? return Err(error.Usage)
    let name = args.get(2) ?? ""
    let cfg = match config(&env, args.get(3) ?? "-") {
        Ok(c) => c,
        Err(_) => {
            io.println(&mut out, "error InvalidCertificate")?
            return Ok()
        },
    }
    defer cfg.deinit()
    var conn = match open(&env, &cfg, addr, name, args.get(4) ?? "connect") {
        Ok(c) => c,
        Err(e) => {
            io.println(&mut out, "error {}", variant(e))?
            return Ok()
        },
    }
    defer conn.close()
    conn.write_all("hello tls\n")?
    var buf: [64]u8 = [0u8] ** 64
    var n: usize = 0
    while n < buf.len {
        let whole: []mut u8 = &mut buf
        let rest = whole.slice_mut(n, whole.len) ?? break
        let k = conn.read(rest)?
        if k == 0 { break }
        n = n +% k
        if buf.get(n -% 1) is Some(c) and *c == b'\n' { break }
    }
    io.print(&mut out, "reply {}", buf.slice(0, n) ?? "")?
    Ok()
}
"""


def openssl(*args: str, cwd: str) -> None:
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True, timeout=60)


def make_ca(d: str, name: str) -> None:
    openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "2",
            "-subj", "/CN=" + name, "-keyout", name + ".key", "-out", name + ".pem", cwd=d)


def make_leaf(d: str, name: str, ca: str, san: str) -> None:
    openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=" + name,
            "-keyout", name + ".key", "-out", name + ".csr", cwd=d)
    with open(os.path.join(d, name + ".ext"), "w") as fh:
        fh.write("subjectAltName=" + san + "\nbasicConstraints=CA:FALSE\n")
    openssl("x509", "-req", "-in", name + ".csr", "-CA", ca + ".pem", "-CAkey", ca + ".key", "-CAcreateserial",
            "-days", "2", "-extfile", name + ".ext", "-out", name + ".pem", cwd=d)


class Server:
    """An ``openssl s_server -rev`` on 127.0.0.1, ready once it printed ``ACCEPT``."""

    def __init__(self, d: str, cert: str) -> None:
        self.proc = subprocess.Popen(
            ["openssl", "s_server", "-accept", "127.0.0.1:0", "-cert", cert + ".pem", "-key", cert + ".key",
             "-rev"], cwd=d, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addr = ""
        self.drain = threading.Thread()
        assert self.proc.stdout is not None
        for line in self.proc.stdout:  # ends at EOF if the server dies
            if line.startswith("ACCEPT "):
                self.addr = line.split()[1]
                break
        if self.addr == "":
            self.stop()
            raise AssertionError("s_server printed no ACCEPT line")
        # The rest of its output is drained by a thread so it never blocks on a full pipe.
        self.drain = threading.Thread(target=self.proc.stdout.read, daemon=True)
        self.drain.start()

    def stop(self) -> None:
        self.proc.terminate()
        self.proc.wait(timeout=30)
        if self.drain.ident is not None:  # started: it ends at the pipe's EOF
            self.drain.join(timeout=30)
        if self.proc.stdout is not None:
            self.proc.stdout.close()


@unittest.skipIf(shutil.which("openssl") is None, "no openssl CLI")
class TlsClient(unittest.TestCase):
    tmp = ""
    exe = ""
    server: Server | None = None
    build_flags: list[str] = []

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="charmi-tls-")
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)  # also when the build or the server fails
        make_ca(cls.tmp, "ca")
        make_ca(cls.tmp, "other-ca")
        make_leaf(cls.tmp, "server", "ca", "DNS:localhost,IP:127.0.0.1")
        pkg = os.path.join(cls.tmp, "client.pkg")  # a package: TLS is the dependency `crypto`
        os.makedirs(os.path.join(pkg, "src"))
        with open(os.path.join(pkg, "charmi.toml"), "w") as fh:
            fh.write('[package]\nname = "client"\n\n[dependencies]\ncrypto = { path = "' + CRYPTO_PACKAGE + '" }\n')
        with open(os.path.join(pkg, "src", "main.charmi"), "w") as fh:
            fh.write(CLIENT)
        cls.exe = os.path.join(cls.tmp, "client")
        r = subprocess.run([*compiler.command(), "build", "--leak-check", *cls.build_flags, "-o", cls.exe], cwd=pkg,
                           capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise AssertionError(r.stdout + r.stderr)
        cls.server = Server(cls.tmp, "server")
        cls.addClassCleanup(cls.server.stop)

    def client(self, name: str, ca: str, *extra: str) -> str:
        assert self.server is not None
        ca_arg = os.path.join(self.tmp, ca + ".pem") if ca != "-" else "-"
        # An empty trust directory stands for the system roots: the result cannot depend on the host's store.
        env = dict(os.environ, SSL_CERT_DIR=self.tmp, SSL_CERT_FILE=os.path.join(self.tmp, "none.pem"))
        p = subprocess.run(["timeout", "60", self.exe, self.server.addr, name, ca_arg, *extra], capture_output=True,
                           text=True, timeout=90, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout.strip()

    def test_custom_ca_handshake_and_echo(self) -> None:
        self.assertEqual(self.client("localhost", "ca"), "reply slt olleh")

    def test_ip_address_name(self) -> None:
        self.assertEqual(self.client("127.0.0.1", "ca"), "reply slt olleh")

    def test_dial_resolves_localhost(self) -> None:
        self.assertEqual(self.client("localhost", "ca", "dial"), "reply slt olleh")

    def test_dial_addr_verifies_the_given_name(self) -> None:
        self.assertEqual(self.client("localhost", "ca", "addr"), "reply slt olleh")
        self.assertEqual(self.client("example.com", "ca", "addr"), "error HostnameMismatch")

    def test_hostname_mismatch_is_rejected(self) -> None:
        self.assertEqual(self.client("example.com", "ca"), "error HostnameMismatch")

    def test_untrusted_ca_is_rejected(self) -> None:
        self.assertEqual(self.client("localhost", "-"), "error CertificateInvalid")

    def test_another_ca_is_rejected(self) -> None:
        self.assertEqual(self.client("localhost", "other-ca"), "error CertificateInvalid")

    def test_trailing_dot_name_is_accepted(self) -> None:
        self.assertEqual(self.client("localhost.", "ca"), "reply slt olleh")

    def test_corrupt_second_certificate_is_rejected(self) -> None:
        with open(os.path.join(self.tmp, "ca.pem")) as fh:
            good = fh.read()
        corrupt = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
        with open(os.path.join(self.tmp, "mixed.pem"), "w") as fh:
            fh.write(good + corrupt)
        self.assertEqual(self.client("localhost", "mixed"), "error InvalidCertificate")


class StaticTlsTests(TlsClient):
    """The same cases with the client built ``--static`` (LLVM-libc, OpenSSL's libssl.a and libcrypto.a; T35).
    Needs the entries of tools/llvm_libc_build.py and tools/openssl_build.py: ci.sh's ``static`` stage runs it."""

    build_flags = ["--static"]

    @classmethod
    def setUpClass(cls) -> None:
        if os.environ.get("CHARMI_STATIC", "") == "skip":
            raise unittest.SkipTest("CHARMI_STATIC=skip: ./ci.sh runs these in its own `static` stage")
        import sys
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import staticlink
        libc, _ = staticlink.find_libc("x86_64", None)
        if libc == "" or staticlink.find_openssl("x86_64", libc, None)[0] == "":
            if os.environ.get("CHARMI_CI", "") == "1":
                raise AssertionError("no LLVM-libc / OpenSSL entry; ci.sh's static stage builds them")
            raise unittest.SkipTest("no LLVM-libc / OpenSSL entry (tools/llvm_libc_build.py, tools/openssl_build.py)")
        super().setUpClass()


TLS_SOURCE = os.path.join(CRYPTO_PACKAGE, "src", "tls.charmi")


def split_top(text: str) -> list[str]:
    """``text`` split at the commas outside parentheses."""
    parts, depth, cur = [], 0, ""
    for ch in text:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    return parts + [cur]


def extern_signatures(block: str) -> dict[str, tuple[list[str], str]]:
    """``fn NAME(params) RET`` of each extern function: parameter types and result without names, spaces, `?` or
    attributes; C ``char`` (bindgen's ``i8``) is read as ``u8`` and opaque types by their typedef names."""
    flat = " ".join(ln.split("//")[0] for ln in block.splitlines())
    flat = re.sub(r"@\w+(\([^)]*\))?", "", flat)
    out: dict[str, tuple[list[str], str]] = {}
    for m in re.finditer(r"\bfn\s+(\w+)\s*\(", flat):
        depth, i = 1, m.end()
        while depth:
            depth += (flat[i] == "(") - (flat[i] == ")")
            i += 1
        params = [p.split(":", 1)[1] for p in split_top(flat[m.end():i - 1]) if p.strip()]
        ret = re.match(r"\s*([^\s{}]*)", flat[i:]).group(1)
        if ret in ("", "fn"):
            ret = "void"

        def norm(t: str) -> str:
            t = re.sub(r"\s+", "", t).replace("?", "").replace("i8", "u8").replace("x509_store_ctx_st", "X509_STORE_CTX")
            return t.replace("SSL_verify_cb", 'extern"c"fn(i32,*mutX509_STORE_CTX)i32')
        out[m.group(1)] = ([norm(p) for p in params], norm(ret))
    return out


class Signatures(unittest.TestCase):
    """The hand-written libssl block and constants of packages/crypto/src/tls.charmi against the host's headers."""

    def test_extern_block_matches_the_headers(self) -> None:
        with open(TLS_SOURCE) as fh:
            text = fh.read()
        block = text[text.index('extern "c" {'):]
        ours = extern_signatures(block[:block.index("\n}")])
        self.assertGreaterEqual(len(ours), 25)
        tmp = tempfile.mkdtemp(prefix="charmi-ssl-")
        try:
            hdr = os.path.join(tmp, "ssl.h")
            with open(hdr, "w") as fh:
                fh.write("#include <openssl/ssl.h>\n#include <openssl/pem.h>\n#include <openssl/x509v3.h>\n")
            p = subprocess.run([*compiler.command(), "bindgen", hdr, "--allow", "|".join(sorted(ours))], cwd=ROOT,
                               capture_output=True, text=True, timeout=300)
            if p.returncode == 2:
                self.skipTest("no libclang: " + p.stderr.strip()[:200])
            self.assertEqual(p.returncode, 0, p.stderr)
            theirs = extern_signatures(p.stdout[p.stdout.index('extern "c" {'):])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        for name, sig in ours.items():
            self.assertIn(name, theirs, "bindgen found no `%s`" % name)
            self.assertEqual(sig, theirs[name], name)

    def test_constants_match_the_headers(self) -> None:
        with open(TLS_SOURCE) as fh:
            consts = dict(re.findall(r"pub\(package\) const (\w+): i32 = (0x[0-9a-f]+|-?\d+)", fh.read()))
        self.assertIn("X509_V_ERR_HOSTNAME_MISMATCH", consts)
        cc = shutil.which("cc")
        if cc is None:
            self.skipTest("no C compiler")
        tmp = tempfile.mkdtemp(prefix="charmi-ssl-")
        try:
            src = os.path.join(tmp, "c.c")
            with open(src, "w") as fh:
                fh.write("#include <stdio.h>\n#include <openssl/ssl.h>\n#include <openssl/x509_vfy.h>\nint main(void){\n")
                for n in sorted(consts):
                    fh.write('printf("%%s %%d\\n", "%s", (int)(%s));\n' % (n, n))
                fh.write("return 0;}\n")
            exe = os.path.join(tmp, "c")
            r = subprocess.run([cc, src, "-o", exe], capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = subprocess.run([exe], capture_output=True, text=True, timeout=60).stdout
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        got = dict(line.split() for line in out.splitlines() if line)
        self.assertEqual(set(got), set(consts))
        for n, v in consts.items():
            self.assertEqual(int(v, 0), int(got[n]), n)


if __name__ == "__main__":
    unittest.main()
