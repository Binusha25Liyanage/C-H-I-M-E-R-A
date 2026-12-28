"""LiveState.snapshot: a lane's elapsed time works whether its start was stored as seconds or as an ISO time
(an auto add-loadings run once stored text, and every refresh of the Loadings screen failed).
Run:  py -m unittest tests.test_live_state -v
"""
import os
import sys
import time
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))
import sfa_automation as SA  # noqa: E402


class LiveStateTest(unittest.TestCase):
    def test_elapsed_from_seconds_or_iso(self):
        L = SA.LiveState("test")
        iso = (datetime.now() - timedelta(seconds=30)).isoformat(timespec="seconds")
        L.reset(lanes=[{"name": "a", "status": "running", "started": iso},
                       {"name": "b", "status": "running", "started": time.time() - 5},
                       {"name": "c", "status": "running", "started": "not a time"}])
        lanes = L.snapshot()["lanes"]
        self.assertAlmostEqual(lanes[0]["elapsed"], 30, delta=2)
        self.assertAlmostEqual(lanes[1]["elapsed"], 5, delta=2)
        self.assertNotIn("elapsed", lanes[2])


if __name__ == "__main__":
    unittest.main()
