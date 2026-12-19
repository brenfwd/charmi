"""End-to-end tests for packager-s6: std.service lifecycle (READY, WATCHDOG, STOPPING,
EXTEND_TIMEOUT_USEC), std.testing.service.ServiceCluster two-instance isolation,
and `charmi package` (Type=notify default, TimeoutStopSec, Documentation=man:NAME(1),
hardening opt-outs, man page, default config file, completions, and hand-written service lint)."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import tarfile
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler
from tests.unit.socket_path import short_socket_path

BUILD_TIMEOUT = 900
RUN_TIMEOUT = 60

DAEMON_SRC = """\
import std.cli
import std.collections.List
import std.io
import std.net
import std.service
import std.time.Duration

@cli.app("Isolated multi-instance test daemon", instances, service, name = "iso-srv")
pub const Config = struct {
    @cli.arg("TCP address to bind", per_instance, default = "127.0.0.1:0")
    pub listen: []u8,
    @cli.arg("Shared fleet tag", default = "none")
    pub shared_tag: []u8,
    @cli.arg("Secret API key")
    pub api_key: ?cli.Secret,
    @cli.arg("Extend stop timeout on shutdown")
    pub extend_on_stop: bool,
}

fn write_marker(env: &Env, dir: ?[]u8, file: []u8, content: []u8) void {
    let base = dir ?? return
    defer var p = List(u8).init(env.allocator())
    let _ = p.extend_from_slice(base)
    let _ = p.push(b'/')
    let _ = p.extend_from_slice(file)
    let _ = env.fs().write_file(p.as_slice(), content)
}

pub fn main(env: Env) !void {
    defer env.finish()
    defer var app = cli.parse(Config, &env)
    let cfg = app.get()
    let inst = app.instance_name() ?? "plain"
    let dirs = app.dirs(&env)
    defer var svc = app.service(&env)?
    defer var tcp = svc.listen_tcp(cfg.listen)?
    let _ = tcp.set_nonblocking(true)

    write_marker(&env, dirs.state, "started.txt", inst)
    write_marker(&env, dirs.logs, "log.txt", inst)

    svc.ready()

    // Event-driven wait: serve connections on `tcp` until SIGTERM/SIGINT arrives.
    loop {
        if svc.is_stopping() { break }
        match tcp.accept() {
            Ok(stream) => {
                var conn = stream
                defer var reply = List(u8).init(env.allocator())
                let _ = reply.extend_from_slice(inst)
                let _ = reply.push(b'|')
                let _ = reply.extend_from_slice(cfg.shared_tag)
                let _ = reply.push(b'|')
                let _ = reply.extend_from_slice(dirs.state ?? "")
                let _ = reply.push(b'\\n')
                let _ = conn.write_all(reply.as_slice())
                conn.close()
            },
            Err(_) => {
                if svc.wait_timeout(Duration.from_millis(20)).is_some() { break }
            },
        }
    }

    if cfg.extend_on_stop {
        svc.extend_stop(Duration.from_secs(30))
    }
    write_marker(&env, dirs.state, "stopped.txt", inst)
    Ok()
}
"""

CLUSTER_DRIVER_SRC = """\
import std.collections.List
import std.mem
import std.net
import std.testing
import std.testing.service
import std.time.Duration

fn fetch_line(env: &Env, addr: []u8) !List(u8) {
    errdefer var out = List(u8).init(env.allocator())
    let sa = net.SocketAddr.parse(addr) ?? return Err(testing.fail("bad addr"))
    defer var conn = net.TcpStream.connect(env.net(), sa)?
    var buf: [256]u8 = [0u8] ** 256
    loop {
        let n = conn.read(&mut buf)?
        if n == 0 { break }
        out.extend_from_slice(buf.slice(0, n) ?? "")?
    }
    Ok(out)
}

fn read_marker(env: &Env, dir: []u8, file: []u8) !List(u8) {
    defer var p = List(u8).init(env.allocator())
    p.extend_from_slice(dir)?
    p.push(b'/')?
    p.extend_from_slice(file)?
    env.fs().read_file(env.allocator(), p.as_slice())
}

test "two instances are isolated under ServiceCluster" (env: &Env) {
    let bin = env.vars().get("ISO_SRV_BIN") ?? return Err(testing.fail("ISO_SRV_BIN unset"))
    defer var cluster = service.ServiceCluster.init(env, "iso-srv", bin)?
    cluster.write_shared_config("shared-tag = \\"fleet-42\\"\\n")?

    let a_idx = cluster.start_instance("alpha", "listen = \\"127.0.0.1:{PORT}\\"\\n", Duration.from_secs(15))?
    let b_idx = cluster.start_instance("beta", "listen = \\"127.0.0.1:{PORT}\\"\\n", Duration.from_secs(15))?

    let a = cluster.instance(a_idx) ?? return Err(testing.fail("missing alpha"))
    let b = cluster.instance(b_idx) ?? return Err(testing.fail("missing beta"))

    testing.expect(a.port() != b.port())?
    testing.expect(not mem.eql(a.state_dir(), b.state_dir()))?
    testing.expect(not mem.eql(a.logs_dir(), b.logs_dir()))?

    defer let a_resp = fetch_line(env, a.addr())?
    defer let b_resp = fetch_line(env, b.addr())?
    testing.expect(mem.starts_with(a_resp.as_slice(), "alpha|fleet-42|"))?
    testing.expect(mem.starts_with(b_resp.as_slice(), "beta|fleet-42|"))?

    defer let a_state = read_marker(env, a.state_dir(), "started.txt")?
    defer let b_state = read_marker(env, b.state_dir(), "started.txt")?
    defer let a_log = read_marker(env, a.logs_dir(), "log.txt")?
    defer let b_log = read_marker(env, b.logs_dir(), "log.txt")?
    testing.expect_eq([]u8, "alpha", a_state.as_slice())?
    testing.expect_eq([]u8, "beta", b_state.as_slice())?
    testing.expect_eq([]u8, "alpha", a_log.as_slice())?
    testing.expect_eq([]u8, "beta", b_log.as_slice())?

    let a_stop = cluster.stop_instance(a_idx, Duration.from_secs(10))?
    let b_stop = cluster.stop_instance(b_idx, Duration.from_secs(10))?
    testing.expect(a_stop.status.success() and b_stop.status.success())?
    testing.expect(a_stop.saw_stopping and b_stop.saw_stopping)?

    let a2 = cluster.instance(a_idx) ?? return Err(testing.fail("missing alpha"))
    let b2 = cluster.instance(b_idx) ?? return Err(testing.fail("missing beta"))
    defer let a_done = read_marker(env, a2.state_dir(), "stopped.txt")?
    defer let b_done = read_marker(env, b2.state_dir(), "stopped.txt")?
    testing.expect_eq([]u8, "alpha", a_done.as_slice())?
    testing.expect_eq([]u8, "beta", b_done.as_slice())?
}
"""


class ServiceLifecycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="charmi-svc-life-")
        cls.daemon_src = os.path.join(cls.tmp.name, "iso_srv.charmi")
        with open(cls.daemon_src, "w", encoding="utf-8") as f:
            f.write(DAEMON_SRC)
        cls.daemon_exe = os.path.join(cls.tmp.name, "iso-srv")
        proc = subprocess.run(
            compiler.command() + ["build", cls.daemon_src, "-o", cls.daemon_exe],
            capture_output=True,
            text=True,
            timeout=BUILD_TIMEOUT,
        )
        if proc.returncode != 0:
            raise AssertionError(f"building iso-srv failed:\n{proc.stdout}{proc.stderr}")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def test_lifecycle_ready_watchdog_extend_stop_and_stopping(self) -> None:
        sock_path = short_socket_path(self)
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.bind(sock_path)
            sock.settimeout(RUN_TIMEOUT)
            env = {k: v for k, v in os.environ.items() if k not in ("NOTIFY_SOCKET", "WATCHDOG_USEC", "WATCHDOG_PID")}
            env["NOTIFY_SOCKET"] = sock_path
            env["WATCHDOG_USEC"] = "100000"  # 100 ms -> pings every 50 ms
            proc = subprocess.Popen(
                [self.daemon_exe, "--extend-on-stop"],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                seen: list[bytes] = []
                while b"READY=1" not in seen or b"WATCHDOG=1" not in seen:
                    seen.append(sock.recv(128))
                    if len(seen) > 32:
                        self.fail(f"missing READY/WATCHDOG in {seen!r}")

                proc.send_signal(signal.SIGTERM)
                stop_msgs: list[bytes] = []
                while b"STOPPING=1" not in stop_msgs or b"EXTEND_TIMEOUT_USEC=30000000" not in stop_msgs:
                    stop_msgs.append(sock.recv(128))
                    if len(stop_msgs) > 32:
                        self.fail(f"missing STOPPING/EXTEND in {stop_msgs!r}")

                _, err = proc.communicate(timeout=RUN_TIMEOUT)
                self.assertEqual(proc.returncode, 0, err)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=RUN_TIMEOUT)

    def test_service_cluster_two_instances_isolated(self) -> None:
        driver_src = os.path.join(self.tmp.name, "driver_test.charmi")
        with open(driver_src, "w", encoding="utf-8") as f:
            f.write(CLUSTER_DRIVER_SRC)
        env = dict(os.environ)
        env["ISO_SRV_BIN"] = self.daemon_exe
        run = subprocess.run(
            compiler.command() + ["test", driver_src],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=BUILD_TIMEOUT,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("1 passed; 0 failed", run.stdout)

    @gap("compiler/src/cli/TODO.md", "`charmi package`")
    def test_package_emits_notify_hardening_man_defaults_completions_and_lints_handwritten(self) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-pkg-s6-") as pkg_dir:
            os.makedirs(os.path.join(pkg_dir, "src"), exist_ok=True)
            with open(os.path.join(pkg_dir, "src", "main.charmi"), "w", encoding="utf-8") as f:
                f.write(DAEMON_SRC)
            with open(os.path.join(pkg_dir, "extra.toml"), "w", encoding="utf-8") as f:
                f.write("# extra conffile\nshared-tag = \"from-etc\"\n")
            manifest = """\
[package]
name = "iso-srv"
version = "0.1.0"
description = "Isolated multi-instance test daemon"
license = "Apache-2.0"

[package.dist]
etc = ["extra.toml"]

[package.service]
instances = true
socket = false
stop_timeout = "2m"
watchdog = "30s"
restart_delay = "10s"
open_files = 65536
protect_home = "no"
capabilities = ["CAP_NET_BIND_SERVICE"]
read_write_paths = ["/var/cache/iso-srv"]
"""
            with open(os.path.join(pkg_dir, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write(manifest)

            # 1. Checked-in hand-written unit in deploy/ triggers a warning with [package.service] help
            deploy_dir = os.path.join(pkg_dir, "deploy")
            os.makedirs(deploy_dir, exist_ok=True)
            with open(os.path.join(deploy_dir, "iso-srv@.service"), "w", encoding="utf-8") as f:
                f.write("[Unit]\nDescription=Handwritten\n[Service]\nExecStart=/usr/bin/iso-srv --instance %i\n")

            res = subprocess.run(
                compiler.command() + ["package", "--format", "tar.gz,deb,rpm"],
                cwd=pkg_dir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=BUILD_TIMEOUT,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("warning: hand-written systemd unit `deploy/iso-srv@.service`", res.stderr)
            self.assertIn("[package.service]", res.stderr)

            # Inspect the generated tarball
            pkg_out = os.path.join(pkg_dir, "target", "package")
            tarballs = [n for n in os.listdir(pkg_out) if n.endswith(".tar.gz")]
            self.assertEqual(len(tarballs), 1, tarballs)
            with tarfile.open(os.path.join(pkg_out, tarballs[0])) as tf:
                names = tf.getnames()
                top = names[0].split("/")[0]
                unit = tf.extractfile(f"{top}/lib/systemd/system/iso-srv@.service").read().decode()
                man = tf.extractfile(f"{top}/share/man/man1/iso-srv.1").read().decode()
                cfg = tf.extractfile(f"{top}/etc/iso-srv/iso-srv.toml").read().decode()
                extra_cfg = tf.extractfile(f"{top}/etc/iso-srv/extra.toml").read().decode()
                self.assertIn("from-etc", extra_cfg)
                self.assertNotIn(f"{top}/lib/systemd/system/iso-srv@.socket", names)
                self.assertIn(f"{top}/share/bash-completion/completions/iso-srv", names)
                self.assertIn(f"{top}/share/zsh/site-functions/_iso-srv", names)
                self.assertIn(f"{top}/share/fish/vendor_completions.d/iso-srv.fish", names)

            # Unit assertions
            self.assertIn("Documentation=man:iso-srv(1)\n", unit)
            self.assertIn("ConfigurationDirectory=iso-srv\n", unit)
            self.assertIn("StartLimitIntervalSec=60s\nStartLimitBurst=5\n", unit)
            self.assertNotIn("After=iso-srv@%i.socket", unit)
            self.assertIn("Type=notify\n", unit)
            self.assertIn("RestartSec=10s\n", unit)
            self.assertIn("TimeoutStopSec=120s\n", unit)
            self.assertIn("WatchdogSec=30s\n", unit)
            self.assertIn("LimitNOFILE=65536\n", unit)
            self.assertIn("DynamicUser=yes\n", unit)
            self.assertIn("StateDirectory=iso-srv/%i\n", unit)
            self.assertIn("LogsDirectory=iso-srv/%i\n", unit)
            self.assertIn("ProtectSystem=strict\n", unit)
            self.assertNotIn("ProtectHome=", unit)
            self.assertIn("AmbientCapabilities=CAP_NET_BIND_SERVICE\n", unit)
            self.assertIn("ReadWritePaths=/var/cache/iso-srv\n", unit)
            self.assertIn("WantedBy=iso-srv.target multi-user.target\n", unit)

            # Man page assertions
            self.assertIn(".TH ", man)
            self.assertIn("ISO_SRV_INSTANCE", man)
            self.assertIn("Precedence (highest to lowest)", man)
            self.assertNotIn("\\-\\-config", man)

            # Default config file assertions
            self.assertIn("# Default configuration for iso-srv.", cfg)
            self.assertIn("# listen = \"127.0.0.1:0\"  # per-instance: set in INSTANCE.toml", cfg)
            self.assertIn("# shared-tag = \"none\"", cfg)
            self.assertIn("# api-key = \"\"  # secret: set via $ISO_SRV_API_KEY", cfg)

            # 2. Including a hand-written service file via [package.dist] include is REFUSED
            with open(os.path.join(pkg_dir, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write(manifest.replace('etc = ["extra.toml"]', 'etc = ["extra.toml"]\ninclude = ["deploy/iso-srv@.service"]'))
            refused = subprocess.run(
                compiler.command() + ["package", "--format", "tar.gz"],
                cwd=pkg_dir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=BUILD_TIMEOUT,
            )
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("hand-written systemd unit `deploy/iso-srv@.service`", refused.stderr)
            self.assertIn("[package.service]", refused.stderr)

    @gap("compiler/src/cli/TODO.md", "`charmi package`")
    def test_unit_documentation_url_and_configuration_directory_rules(self) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-pkg-s8-unit-") as pkg_dir:
            os.makedirs(os.path.join(pkg_dir, "src"), exist_ok=True)
            with open(os.path.join(pkg_dir, "src", "main.charmi"), "w", encoding="utf-8") as f:
                f.write("pub fn main() void {}\n")
            with open(os.path.join(pkg_dir, "extra.toml"), "w", encoding="utf-8") as f:
                f.write("port = 8080\n")

            # 1. With homepage and [package.dist] etc (and [package.dist] name override):
            with open(os.path.join(pkg_dir, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write(
                    '[package]\n'
                    'name = "demo"\n'
                    'version = "0.1.0"\n'
                    'homepage = "https://example.com/demo"\n'
                    '[package.dist]\n'
                    'name = "demo-cfg"\n'
                    'etc = ["extra.toml"]\n'
                    '[package.service]\n'
                )
            res = subprocess.run(
                compiler.command() + ["package", "--show", "lib/systemd/system/demo.service"],
                cwd=pkg_dir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=BUILD_TIMEOUT,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("Documentation=man:demo(1) https://example.com/demo\n", res.stdout)
            self.assertIn("ConfigurationDirectory=demo-cfg\n", res.stdout)

            # 2. Empty `etc = []` and no homepage omit both extras.
            with open(os.path.join(pkg_dir, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write(
                    '[package]\n'
                    'name = "demo"\n'
                    'version = "0.1.0"\n'
                    '[package.dist]\n'
                    'etc = []\n'
                    '[package.service]\n'
                )
            res2 = subprocess.run(
                compiler.command() + ["package", "--show", "lib/systemd/system/demo.service"],
                cwd=pkg_dir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=BUILD_TIMEOUT,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertIn("Documentation=man:demo(1)\n", res2.stdout)
            self.assertNotIn("ConfigurationDirectory=", res2.stdout)

    @gap("compiler/src/driver/build/TODO.md", "ICE: a file outside every source root, or an unreadable one")
    def test_package_binary_in_package_and_skipped_when_unavailable(self) -> None:
        pkg_test_src = CLUSTER_DRIVER_SRC.replace(
            'let bin = env.vars().get("ISO_SRV_BIN") ?? return Err(testing.fail("ISO_SRV_BIN unset"))',
            'let bin = testing.package_binary()?',
        )
        # 1. Package with src/main.charmi + tests/cluster_test.charmi: `charmi test` builds main once & passes it.
        with tempfile.TemporaryDirectory(prefix="charmi-pkg-bin-") as pkg_dir:
            os.makedirs(os.path.join(pkg_dir, "src"), exist_ok=True)
            os.makedirs(os.path.join(pkg_dir, "tests"), exist_ok=True)
            with open(os.path.join(pkg_dir, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write('[package]\nname = "iso-srv"\nversion = "0.1.0"\n')
            with open(os.path.join(pkg_dir, "src", "main.charmi"), "w", encoding="utf-8") as f:
                f.write(DAEMON_SRC)
            with open(os.path.join(pkg_dir, "tests", "cluster_test.charmi"), "w", encoding="utf-8") as f:
                f.write(pkg_test_src)

            run = subprocess.run(
                compiler.command() + ["test"],
                cwd=pkg_dir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=BUILD_TIMEOUT,
            )
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("1 passed; 0 failed", run.stdout)

            # Single-file test inside the package also receives the package binary.
            run_file = subprocess.run(
                compiler.command() + ["test", os.path.join(pkg_dir, "tests", "cluster_test.charmi")],
                cwd=pkg_dir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=BUILD_TIMEOUT,
            )
            self.assertEqual(run_file.returncode, 0, run_file.stdout + run_file.stderr)
            self.assertIn("1 passed; 0 failed", run_file.stdout)

        # 2. Library package (no src/main.charmi): `testing.package_binary()` reports SKIPPED, not ok.
        with tempfile.TemporaryDirectory(prefix="charmi-lib-skip-") as lib_dir:
            os.makedirs(os.path.join(lib_dir, "src"), exist_ok=True)
            os.makedirs(os.path.join(lib_dir, "tests"), exist_ok=True)
            with open(os.path.join(lib_dir, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write('[package]\nname = "iso-lib"\nversion = "0.1.0"\n')
            with open(os.path.join(lib_dir, "src", "iso_lib.charmi"), "w", encoding="utf-8") as f:
                f.write("pub fn ok() bool { true }\n")
            with open(os.path.join(lib_dir, "tests", "cluster_test.charmi"), "w", encoding="utf-8") as f:
                f.write(pkg_test_src)

            skip_run = subprocess.run(
                compiler.command() + ["test"],
                cwd=lib_dir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=BUILD_TIMEOUT,
            )
            self.assertEqual(skip_run.returncode, 0, skip_run.stdout + skip_run.stderr)
            self.assertIn("... SKIPPED (package binary not available)", skip_run.stdout)
            self.assertIn("0 passed; 0 failed; 1 skipped", skip_run.stdout)


if __name__ == "__main__":
    unittest.main()
