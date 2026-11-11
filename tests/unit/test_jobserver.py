"""tests/jobserver.py: a low-priority take finds the tokens of the named pipe
(on macOS, where FIONREAD on a pipe says 0, it waited forever and ./ci.sh's
corpus and examples stages hung)."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from unittest import mock

from tests import jobserver


class LowTakeTests(unittest.TestCase):
    def test_low_and_normal_takes_get_tokens(self) -> None:
        d = tempfile.mkdtemp(prefix="charmi-jobs-")
        fifo = os.path.join(d, "jobs")
        os.mkfifo(fifo)
        keep = os.open(fifo, os.O_RDWR)  # ./ci.sh keeps the pipe open
        try:
            os.write(keep, b"++")
            with mock.patch.dict(os.environ, {"CHARMI_JOBSERVER": fifo}), \
                    mock.patch.object(jobserver, "_FD", None), mock.patch.object(jobserver, "_NB_FD", None):
                done = []

                def take() -> None:
                    jobserver.acquire(low=True)
                    jobserver.acquire()
                    done.append(True)

                t = threading.Thread(target=take, daemon=True)
                t.start()
                t.join(10)
                self.assertEqual(done, [True], "a take waited for tokens the pipe holds")
                jobserver.release()
                jobserver.release()
                self.assertEqual(len(os.read(keep, 10)), 2)
                for fd in (jobserver._FD, jobserver._NB_FD):
                    if fd is not None:
                        os.close(fd)
        finally:
            os.close(keep)
            os.unlink(fifo)
            os.rmdir(d)


if __name__ == "__main__":
    unittest.main()
