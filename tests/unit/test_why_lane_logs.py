"""./x why LANE: the lane's latest NEEDS-AUTHOR event, and only the shared fast-lane logs written during its run."""

from __future__ import annotations

import calendar
import io
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from xcli import run  # noqa: E402

EVENT_TIME = "2026-11-30T00:53:20Z"
EVENT_SECONDS = calendar.timegm(time.strptime(EVENT_TIME, "%Y-%m-%dT%H:%M:%SZ"))
HOUR = 3600


class WhyLaneTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.queue = os.path.join(tmp.name, "queue")
        self.logs = os.path.join(tmp.name, "logs")
        os.makedirs(self.queue)
        os.makedirs(os.path.join(self.logs, "queue-fast"))
        env = mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": self.queue, "CHARMI_GATE_LOG_DIR": self.logs})
        env.start()
        self.addCleanup(env.stop)
        with open(os.path.join(self.queue, "log"), "w") as f:
            f.write(f"{EVENT_TIME} NEEDS-AUTHOR mine FAST-RED preflight: style-lint: FAIL\n")

    def write_log(self, name: str, mtime: float) -> None:
        path = os.path.join(self.logs, "queue-fast", name)
        with open(path, "w") as f:
            f.write("VERIFY full=1 bootstrap=0\n")
        os.utime(path, (mtime, mtime))

    def why(self) -> str:
        out = io.StringIO()
        with redirect_stdout(out):
            run.cmd_why(mock.Mock(lane="mine", stage=None, k=None))
        return out.getvalue()

    def test_stale_log_of_another_lane_is_not_shown(self):
        self.write_log("stale.log", EVENT_SECONDS - 10 * HOUR)
        self.write_log("mine.log", EVENT_SECONDS - 60)
        out = self.why()
        self.assertIn(f"event: {EVENT_TIME} NEEDS-AUTHOR mine FAST-RED preflight", out)
        self.assertIn("mine.log", out)
        self.assertNotIn("stale.log", out)

    def test_event_line_alone_when_no_log_is_attributable(self):
        self.write_log("stale.log", EVENT_SECONDS - 10 * HOUR)
        out = self.why()
        self.assertIn("event:", out)
        self.assertNotIn("stale.log", out)


if __name__ == "__main__":
    unittest.main()


class WhyMasterCiTests(unittest.TestCase):
    """`why master-ci` reads only the run its `latest` verdict names, not an older run's stale stage table."""

    def test_only_the_latest_runs_logs(self):
        with tempfile.TemporaryDirectory() as logs:
            ci = os.path.join(logs, "master-ci")
            os.makedirs(ci)
            for sha, row in (("old0", "examples FAIL 3"), ("new1", "corpus FAIL 9")):
                with open(os.path.join(ci, f"{sha}.out"), "w") as f:
                    f.write(f"{row}\nGATE FAILED\n")
            with open(os.path.join(ci, "latest"), "w") as f:
                f.write("new1 RED corpus\n")
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"CHARMI_GATE_LOG_DIR": logs, "CHARMI_QUEUE_DIR": logs}), redirect_stdout(out):
                run.cmd_why(mock.Mock(lane="master-ci", k=None))
            self.assertIn("new1.out", out.getvalue())
            self.assertNotIn("old0", out.getvalue())

    def test_bootstrap_failure_lines_are_shown(self):
        with tempfile.TemporaryDirectory() as logs:
            ci = os.path.join(logs, "master-ci")
            os.makedirs(ci)
            with open(os.path.join(ci, "new1.bs.log"), "w") as f:
                f.write("stage1: /x/charmc\nstage2: FAIL (killed by signal 9) wall 230 s\n"
                        "bootstrap: FAIL (bootstrap exit 1; 237 s)\n")
            with open(os.path.join(ci, "latest"), "w") as f:
                f.write("new1 RED bootstrap\n")
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"CHARMI_GATE_LOG_DIR": logs, "CHARMI_QUEUE_DIR": logs}), redirect_stdout(out):
                run.cmd_why(mock.Mock(lane="master-ci", stage=None, k=None))
            self.assertIn("stage2: FAIL (killed by signal 9)", out.getvalue())
            self.assertIn("-- new1.bs.log", out.getvalue())
