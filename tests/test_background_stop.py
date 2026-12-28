"""
Stopping a job that runs in the background Chimera (another process — the scheduled runner) from the window:
  * Running now lists it (lane, what, process) from its lock;
  * Stop leaves a flag that the run sees at its next safe point (LIVE.cancelled() / checkpoint()) -> it stops;
  * Force stop ends a run that doesn't stop and frees the lane.
Run:  py -m unittest tests.test_background_stop -v
"""

import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(HERE, "..", "backend")
sys.path.insert(0, BACKEND)
_TMP_HOME = tempfile.mkdtemp()
os.environ["HOME"] = _TMP_HOME
os.environ["USERPROFILE"] = _TMP_HOME

import db  # noqa: E402
db.APP_DATA_DIR = os.path.join(_TMP_HOME, "Chimera", "data")
db.DB_PATH = os.path.join(db.APP_DATA_DIR, "chimera.db")
import automation_store as AS  # noqa: E402
import running_now  # noqa: E402

CHILD = textwrap.dedent("""
    import os, sys, time
    sys.path.insert(0, {backend!r})
    import db
    db.APP_DATA_DIR = os.path.join({home!r}, "Chimera", "data"); db.DB_PATH = os.path.join(db.APP_DATA_DIR, "chimera.db")
    import automation_store as AS, loading_automation as L
    assert AS.acquire_lock(owner="add loading (05:54)", lane="loadings")
    L.LIVE.reset(kind="add", trigger="scheduled")
    print("READY", flush=True)
    for _ in range(600):
        if {obey} and L.LIVE.cancelled():
            print("STOPPED", flush=True); AS.release_lock(lane="loadings"); sys.exit(0)
        time.sleep(0.1)
""")


class BackgroundStopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        AS.init_schema()

    def _child(self, obey):
        env = dict(os.environ, HOME=_TMP_HOME, USERPROFILE=_TMP_HOME)
        p = subprocess.Popen([sys.executable, "-c", CHILD.format(backend=BACKEND, home=_TMP_HOME, obey=obey)],
                             stdout=subprocess.PIPE, text=True, env=env)
        self.assertEqual(p.stdout.readline().strip(), "READY")
        return p

    def test_stop_asks_the_run_to_stop(self):
        p = self._child(True)
        try:
            bg = running_now.background()
            self.assertEqual([(b["lane"], b["owner"], b["pid"]) for b in bg], [("loadings", "add loading (05:54)", p.pid)])
            r = running_now.stop_background("loadings")
            self.assertTrue(r["ok"], r)
            self.assertTrue(running_now.background()[0]["stop_asked"])
            self.assertEqual(p.stdout.readline().strip(), "STOPPED")
            p.wait(10)
            self.assertEqual(running_now.background(), [])
            self.assertTrue(AS.acquire_lock(owner="me", lane="loadings"))   # the lane is free again
            AS.release_lock(lane="loadings")
        finally:
            p.kill()

    def test_force_stop_ends_a_stuck_run(self):
        p = self._child(False)
        try:
            self.assertTrue(running_now.stop_background("loadings")["ok"])
            time.sleep(3)
            self.assertIsNone(p.poll())                                     # it ignores the request
            r = running_now.stop_background("loadings", force=True)
            self.assertTrue(r["ok"], r)
            p.wait(10)
            self.assertEqual(running_now.background(), [])
            self.assertTrue(AS.acquire_lock(owner="me", lane="loadings"))
            AS.release_lock(lane="loadings")
        finally:
            p.kill()

    def test_a_hidden_job_here_can_be_stopped(self):
        """e.g. one Add loading left holding the loadings lane: no live view, but Running now shows it and Stop frees it."""
        import json
        self.assertTrue(AS.acquire_lock(owner="add loading (05:54)", lane="loadings"))
        path = AS._lock_path("loadings")
        with open(path) as f:
            info = json.load(f)
        info["since"] -= 120                                                # held for two minutes
        with open(path, "w") as f:
            json.dump(info, f)
        bg = running_now.background()
        self.assertEqual([(b["lane"], b["where"], b["owner"]) for b in bg], [("loadings", "here", "add loading (05:54)")])
        r = running_now.stop_background("loadings")
        self.assertTrue(r["ok"], r)
        self.assertIsNone(AS.lock_holder("loadings"))

    def test_nothing_in_background(self):
        self.assertFalse(running_now.stop_background("sales")["ok"])


if __name__ == "__main__":
    unittest.main()
