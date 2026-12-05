"""wasm_build.place_local: racing placements of the checkout's link leave one complete, executable binary."""

import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from tests.charmc import wasm_build  # noqa: E402

RACERS = 8
ROUNDS = 25


class PlaceLocalRace(unittest.TestCase):
    def test_racing_placements_leave_one_complete_link(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            shared = os.path.join(d, "shared", "charmc")
            os.makedirs(os.path.dirname(shared))
            payload = b"\x7fELF" + b"x" * 100_000
            with open(shared, "wb") as f:
                f.write(payload)
            os.chmod(shared, 0o755)
            top = os.path.join(d, "wasm-bin")
            local = os.path.join(top, "key", "charmc")
            for i, name in enumerate(("oldest", "older")):  # stale keys: the newest one stays, the other goes
                os.makedirs(os.path.join(top, name))
                os.utime(os.path.join(top, name), (1000 + i, 1000 + i))
            go = threading.Barrier(RACERS)  # all racers start together: events, not timing
            failures: list[BaseException] = []

            def racer() -> None:
                try:
                    go.wait()
                    for _ in range(ROUNDS):
                        self.assertEqual(wasm_build.place_local(shared), local)
                        with open(local, "rb") as f:  # complete the moment the name exists
                            self.assertEqual(f.read(), payload)
                        self.assertTrue(os.access(local, os.X_OK))
                except BaseException as e:  # noqa: BLE001 - reported on the main thread
                    failures.append(e)

            with mock.patch.object(wasm_build.compiler, "wasm_local_binary", return_value=local):
                threads = [threading.Thread(target=racer) for _ in range(RACERS)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
            self.assertEqual(failures, [])
            self.assertEqual(sorted(os.listdir(top)), ["key", "older"])
            self.assertEqual(os.listdir(os.path.dirname(local)), ["charmc"])  # no temp name left behind


if __name__ == "__main__":
    unittest.main()
