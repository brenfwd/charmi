"""std.net's RFCOMM streams against a real classic-Bluetooth device.

Skipped unless ``CHARMI_TEST_RFCOMM_ADDR`` names one, as ``ADDR`` or ``ADDR/CHANNEL`` (channel 1 when left out):
``CHARMI_TEST_RFCOMM_ADDR=3A:9F:3B:3D:C4:E5/1 ./x q test tests.unit.test_net_rfcomm``.  The program connects,
writes ``ESC @`` (ESC/POS "initialize printer": nothing is printed), closes, and reconnects at once, retrying
through the moment the old link is still closing (``Busy``) with ``RfcommStream.should_retry``.  The parts that
need no device (address parsing and printing, the ``sockaddr_rc`` bytes, the error kinds) are the test blocks of
std/net/rfcomm.charmi.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ADDR_VAR = "CHARMI_TEST_RFCOMM_ADDR"
DEFAULT_CHANNEL = 1

PROGRAM = """
import std.net.BtAddr
import std.net.RfcommStream
import std.time.Duration

const ESC_AT: [2]u8 = [0x1B, 0x40]
const MAX_RETRIES: u32 = 40

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let addr = BtAddr.parse("@ADDR@")?
    errdefer var link = RfcommStream.connect(env.net(), addr, @CHANNEL@)?
    link.set_timeout(Some(Duration.from_secs(10)))?
    link.write_all(&ESC_AT)?
    link.close()
    var retries: u32 = 0
    loop {
        match RfcommStream.connect(env.net(), addr, @CHANNEL@) {
            Ok(again) => {
                again.close()
                break
            },
            Err(e) => {
                if not RfcommStream.should_retry(&e) or retries == MAX_RETRIES { return Err(e) }
                retries +%= 1
                env.clock().sleep(Duration.from_millis(250))
            },
        }
    }
    out.println("rfcomm ok: {} wrote ESC @ and reconnected", addr)?
    Ok()
}
"""


def target() -> tuple[str, int] | None:
    """The device and channel ``CHARMI_TEST_RFCOMM_ADDR`` names, or None when it is unset."""
    raw = os.environ.get(ADDR_VAR, "").strip()
    if not raw:
        return None
    addr, _, channel = raw.partition("/")
    return addr, int(channel) if channel else DEFAULT_CHANNEL


class LiveRfcomm(unittest.TestCase):
    @unittest.skipUnless(target(), f"{ADDR_VAR} is not set (ADDR or ADDR/CHANNEL of a real RFCOMM device)")
    def test_connect_write_reconnect(self) -> None:
        addr, channel = target()
        tmp = tempfile.mkdtemp(prefix="charmi-rfcomm-")
        self.addCleanup(shutil.rmtree, tmp, True)
        src = os.path.join(tmp, "live.charmi")
        with open(src, "w") as fh:
            fh.write(PROGRAM.replace("@ADDR@", addr).replace("@CHANNEL@", str(channel)))
        exe = os.path.join(tmp, "live")
        r = subprocess.run([*compiler.command(), "build", src, "-O0", "-o", exe], cwd=ROOT,
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        p = subprocess.run([exe], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("rfcomm ok", p.stdout)


if __name__ == "__main__":
    unittest.main()
