"""tools/session_trailer.py: the no-`Claude-Session:`-trailer rule, on a fake repository."""

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import session_trailer as st  # noqa: E402

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@example.com"}


class SessionTrailerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        self.git("init", "-q", "-b", "master")
        self.commit("base")

    def git(self, *argv):
        return subprocess.run(["git", *argv], cwd=self.repo, env=ENV, check=True, capture_output=True,
                              text=True).stdout

    def commit(self, message):
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD").strip()[:9]

    def test_commits_with_the_trailer_are_found_and_others_are_not(self):
        self.git("tag", "base")
        self.commit("clean\n\nCo-Authored-By: A <a@example.com>")
        bad = self.commit("bad\n\nCo-Authored-By: A <a@example.com>\nClaude-Session: https://claude.ai/code/session_1")
        self.commit("clean again")
        self.assertEqual(st.offending_commits(self.repo, "base"), [bad])

    def test_a_trailer_before_the_base_is_not_this_lanes(self):
        self.commit("old\n\nClaude-Session: x")
        self.git("tag", "base")
        self.commit("new")
        self.assertEqual(st.offending_commits(self.repo, "base"), [])

    def test_the_refusal_names_the_commit_and_the_fix(self):
        text = st.refusal(["abc123456"])
        self.assertIn("abc123456", text)
        self.assertIn("without a Claude-Session trailer", text)

    def test_strip_trailer_keeps_co_authored_by(self):
        msg = "subject\n\nbody\n\nCo-Authored-By: A <a@example.com>\nClaude-Session: https://x/1\n"
        self.assertEqual(st.strip_trailer(msg), "subject\n\nbody\n\nCo-Authored-By: A <a@example.com>\n")
        self.assertEqual(st.strip_trailer("s\n\nClaude-Session: y\n"), "s\n")


if __name__ == "__main__":
    unittest.main()
