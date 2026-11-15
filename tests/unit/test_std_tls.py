"""std.tls against a local ``openssl s_server`` (w21 T20 part 3; decision tls-client).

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
import shutil
import subprocess
import tempfile
import threading
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CLIENT = r"""
import std.io
import std.net.SocketAddr
import std.net.TcpStream
import std.str.String
import std.tls.Config
import std.tls.TlsError
import std.tls.TlsStream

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

fn open(env: &Env, cfg: &Config, addr: SocketAddr, name: []u8, dial: bool) TlsError!TlsStream {
    if dial { return cfg.dial(env.net(), name, addr.port()) }
    let tcp = TcpStream.connect(env.net(), addr)?
    cfg.connect(tcp, name)
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let args = env.args()
    let addr = SocketAddr.parse(args.get(1) ?? "") ?? return Err(error.Usage)
    let name = args.get(2) ?? ""
    let cfg = config(&env, args.get(3) ?? "-")?
    defer cfg.deinit()
    var conn = match open(&env, &cfg, addr, name, args.get(4) is Some(_)) {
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
        assert self.proc.stdout is not None
        for line in self.proc.stdout:  # ends at EOF if the server dies
            if line.startswith("ACCEPT "):
                self.addr = line.split()[1]
                break
        if self.addr == "":
            self.stop()
            raise AssertionError("s_server printed no ACCEPT line")
        # The rest of its output is drained by a thread so it never blocks on a full pipe.
        threading.Thread(target=self.proc.stdout.read, daemon=True).start()

    def stop(self) -> None:
        self.proc.terminate()
        self.proc.wait(timeout=30)


@unittest.skipIf(shutil.which("openssl") is None, "no openssl CLI")
class TlsClient(unittest.TestCase):
    tmp = ""
    exe = ""
    server: Server | None = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="charmi-tls-")
        make_ca(cls.tmp, "ca")
        make_ca(cls.tmp, "other-ca")
        make_leaf(cls.tmp, "server", "ca", "DNS:localhost,IP:127.0.0.1")
        src = os.path.join(cls.tmp, "client.charmi")
        with open(src, "w") as fh:
            fh.write(CLIENT)
        cls.exe = os.path.join(cls.tmp, "client")
        r = subprocess.run([*compiler.command(), "build", src, "--leak-check", "-o", cls.exe], cwd=ROOT,
                           capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise AssertionError(r.stdout + r.stderr)
        cls.server = Server(cls.tmp, "server")

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.server is not None:
            cls.server.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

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

    def test_hostname_mismatch_is_rejected(self) -> None:
        self.assertEqual(self.client("example.com", "ca"), "error HostnameMismatch")

    def test_untrusted_ca_is_rejected(self) -> None:
        self.assertEqual(self.client("localhost", "-"), "error CertificateInvalid")

    def test_another_ca_is_rejected(self) -> None:
        self.assertEqual(self.client("localhost", "other-ca"), "error CertificateInvalid")


if __name__ == "__main__":
    unittest.main()
