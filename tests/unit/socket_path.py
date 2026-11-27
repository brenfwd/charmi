"""A unix-socket path that fits `sun_path` (108 bytes), whatever depth TMPDIR has."""

from __future__ import annotations

import os
import tempfile
import unittest


def short_socket_path(test: unittest.TestCase) -> str:
    """`notify.sock` in a fresh directory directly under /tmp, removed when `test` ends."""
    d = tempfile.TemporaryDirectory(prefix="charmi-sock-", dir="/tmp")
    test.addCleanup(d.cleanup)
    return os.path.join(d.name, "notify.sock")
