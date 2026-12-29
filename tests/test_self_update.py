"""
Update Chimera.bat (self_update.py): the open Chimera restarts with the new files when asked — after the runs
in progress, on the same screen — and the .bat can tell whether Chimera is open. No real window: a fake one.

Run:  py -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "backend"))
_TMP_HOME = tempfile.mkdtemp()
os.environ["HOME"] = _TMP_HOME
os.environ["USERPROFILE"] = _TMP_HOME

import self_update as SU  # noqa: E402

SU.DATA_DIR = os.path.join(_TMP_HOME, "Chimera", "data")
SU.RUNNING = os.path.join(SU.DATA_DIR, "running.json")
SU.REQUEST = os.path.join(SU.DATA_DIR, "update_request.json")
SU.STATUS = os.path.join(SU.DATA_DIR, "update_status.json")
SU.BEAT_S = 0.05
SU.POLL_S = 0.05


class FakeWindow:
    def __init__(self):
        self.js, self.destroyed = [], threading.Event()

    def evaluate_js(self, code):
        self.js.append(code)
        return "bill-cancel" if "querySelectorAll('.view')" in code else None

    def destroy(self):
        self.destroyed.set()


class FakeApi:
    closed = False

    def _on_window_closing(self):
        FakeApi.closed = True


class SelfUpdateTest(unittest.TestCase):
    def setUp(self):
        for p in (SU.RUNNING, SU.REQUEST, SU.STATUS):
            SU._remove(p)

    def test_not_open(self):
        self.assertIsNone(SU.open_chimera())
        with mock.patch.object(SU, "window_open", return_value=False):
            self.assertEqual(SU.request_restart(timeout_s=1, out=lambda *a: None), 2)
        with mock.patch.object(SU, "window_open", return_value=True):      # an older Chimera without the watcher
            self.assertEqual(SU.request_restart(timeout_s=1, out=lambda *a: None), 3)

    def test_restarts_after_the_runs_on_the_same_screen(self):
        win, busy, started = FakeWindow(), ["Loadings"], []
        with mock.patch.object(SU, "_busy", side_effect=lambda: list(busy)), \
                mock.patch.object(SU.subprocess, "Popen", side_effect=lambda cmd, **k: started.append(cmd)):
            SU.watch(FakeApi(), win)
            time.sleep(0.2)
            self.assertTrue(SU.open_chimera())                                # the heartbeat
            said = []
            t = threading.Thread(target=lambda: said.append(SU.request_restart(timeout_s=5, out=said.append)))
            t.start()
            time.sleep(0.5)
            self.assertEqual((SU._read(SU.STATUS) or {}).get("state"), "waiting")   # a run is going: waits
            self.assertFalse(win.destroyed.is_set())
            self.assertTrue(any("Loadings" in c for c in win.js))             # the note in the window
            busy.clear()                                                      # the run ends
            self.assertTrue(win.destroyed.wait(3))
            self.assertTrue(FakeApi.closed)
            cmd = started[0]
            self.assertIn("--after-pid", cmd)
            self.assertEqual(cmd[cmd.index("--view") + 1], "bill-cancel")
            # the new Chimera: it says it's up (another pid)
            SU._write(SU.STATUS, {"state": "done", "at": time.time(), "pid": -1})
            t.join(5)
        self.assertEqual(said[-1], 0)
        self.assertTrue(any("Waiting for this to finish first: Loadings" in str(x) for x in said))

    def test_new_chimera_waits_for_the_old_one_and_opens_its_screen(self):
        self.assertEqual(SU.after_start(["app.py", "--after-pid", "999999999", "--view", "loadings"]), "loadings")
        self.assertEqual(SU._read(SU.STATUS)["state"], "done")
        self.assertEqual(SU.after_start(["app.py"]), "")


if __name__ == "__main__":
    unittest.main()
