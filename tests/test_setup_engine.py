"""
Chimera's setup (installer/setup_engine.py): a fresh install, an update that keeps the data, a failed update that
puts the old version and the data back, a cancelled one, the "newer one is installed" stop, the move from the first
(Inno) setup, and the open Chimera closing itself for the setup (backend/self_update.py). All in temporary folders
with made-up data; nothing is downloaded — the "Python" here is the one running the tests.

Run:  py -m unittest discover -s tests -v
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "installer"))
sys.path.insert(0, os.path.join(HERE, "..", "backend"))

import setup_engine as E  # noqa: E402

UPGRADE_OK = '''
import json, sqlite3, sys, os
out = sys.argv[sys.argv.index("--out") + 1]
db = os.path.join(os.environ["CHIMERA_TEST_DATA"], "chimera.db")
c = sqlite3.connect(db)
cols = [r[1] for r in c.execute("PRAGMA table_info(territories)")]
if "sale_model" not in cols:
    c.execute("ALTER TABLE territories ADD COLUMN sale_model TEXT")
c.commit(); c.close()
json.dump({"ok": True, "done": ["chimera.db: tables and columns up to date"]}, open(out, "w"))
'''
UPGRADE_BAD = '''
import json, sqlite3, sys, os
out = sys.argv[sys.argv.index("--out") + 1]
db = os.path.join(os.environ["CHIMERA_TEST_DATA"], "chimera.db")
c = sqlite3.connect(db); c.execute("DELETE FROM territories"); c.commit(); c.close()   # a bad upgrade wrecks the data
json.dump({"ok": False, "done": [], "error": "bill_cancel_store: OperationalError: no such column", "detail": "x"}, open(out, "w"))
sys.exit(1)
'''


def make_payload(folder, version, upgrade=UPGRADE_OK, whats_new="- A new thing\n# a comment\n- Another thing\n"):
    os.makedirs(folder, exist_ok=True)
    with zipfile.ZipFile(os.path.join(folder, "app.zip"), "w") as z:
        z.writestr("backend/app.py", f"# Chimera {version}\n")
        z.writestr("backend/upgrade_check.py", upgrade)
        z.writestr("frontend/index.html", f"<p>{version}</p>")
        z.writestr("frontend/assets/chimera.ico", "ico")
        z.writestr("requirements.txt", "pip\n")                 # already there: nothing to download
        z.writestr("VERSION", version + "\n")
    with open(os.path.join(folder, "version.json"), "w") as f:
        json.dump({"version": version, "python": ""}, f)
    with open(os.path.join(folder, "whats_new.txt"), "w") as f:
        f.write(whats_new)
    with open(os.path.join(folder, "uninstall.ps1"), "w") as f:
        f.write("# uninstall")
    return E.Payload(folder)


class SetupCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.paths = E.Paths(install_dir=os.path.join(self.tmp, "Programs", "Chimera"), home=os.path.join(self.tmp, "Chimera"))
        os.environ["CHIMERA_TEST_DATA"] = self.paths.data
        # Chimera's own Python = the one running these tests
        bin_dir = os.path.join(self.paths.python, "bin")
        os.makedirs(bin_dir)
        os.symlink(sys.executable, os.path.join(bin_dir, "python3"))
        self.patches = [mock.patch.object(E.Setup, "online", return_value=True)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def data_with_rows(self):
        os.makedirs(self.paths.data)
        os.makedirs(self.paths.config)
        c = sqlite3.connect(os.path.join(self.paths.data, "chimera.db"))
        c.execute("CREATE TABLE territories (territory TEXT PRIMARY KEY, group_name TEXT)")
        c.executemany("INSERT INTO territories VALUES (?, ?)", [("T-001", "North"), ("T-002", "South")])
        c.commit(); c.close()
        with open(os.path.join(self.paths.config, "sfa_config.json"), "w") as f:
            json.dump({"username": "made-up", "password": "made-up"}, f)
        os.makedirs(os.path.join(self.paths.home, "whatsapp_profile"))
        with open(os.path.join(self.paths.home, "whatsapp_profile", "Cookies"), "w") as f:
            f.write("session")

    def old_install(self, version):
        os.makedirs(os.path.join(self.paths.app, "backend"))
        with open(os.path.join(self.paths.app, "backend", "app.py"), "w") as f:
            f.write(f"# Chimera {version}\n")
        E.write_json(self.paths.info, {"version": version, "python": ""})

    def run_setup(self, payload, answers=None, cancel_at=None):
        s = E.Setup(self.paths, payload, {"desktop": True})
        s.start()
        t0 = time.time()
        while s.result is None and time.time() - t0 < 120:
            q = s.question
            if q and answers and q["id"] in answers:
                s.answer(q["id"], answers[q["id"]])
            if cancel_at and s.cur_step == cancel_at:
                s.cancel()
            time.sleep(0.05)
        self.assertIsNotNone(s.result, "the setup didn't finish")
        return s

    def rows(self):
        c = sqlite3.connect(os.path.join(self.paths.data, "chimera.db"))
        try:
            return c.execute("SELECT territory FROM territories ORDER BY 1").fetchall(), \
                   [r[1] for r in c.execute("PRAGMA table_info(territories)")]
        finally:
            c.close()

    def app_says(self):
        with open(os.path.join(self.paths.app, "backend", "app.py")) as f:
            return f.read().strip()


class TestPlans(SetupCase):
    def test_versions(self):
        self.assertLess(E.parse_version("1.0.9"), E.parse_version("1.0.10"))
        self.assertEqual(E.parse_version("1.2"), (1, 2, 0, 0))

    def test_what_it_will_do(self):
        p = make_payload(os.path.join(self.tmp, "pl"), "1.0.4")
        self.assertEqual(E.plan(self.paths, p)["mode"], "install")
        self.old_install("1.0.3")
        self.assertEqual(E.plan(self.paths, p)["mode"], "update")
        E.write_json(self.paths.info, {"version": "1.0.4"})
        self.assertEqual(E.plan(self.paths, p)["mode"], "repair")
        E.write_json(self.paths.info, {"version": "2.0.0"})
        self.assertEqual(E.plan(self.paths, p)["mode"], "newer_installed")
        self.assertEqual(p.whats_new(), ["A new thing", "Another thing"])

    def test_first_setup_is_always_older(self):
        os.makedirs(self.paths.install, exist_ok=True)
        open(os.path.join(self.paths.install, "Chimera.exe"), "w").close()
        p = make_payload(os.path.join(self.tmp, "pl"), "1.0.0")
        pl = E.plan(self.paths, p)
        self.assertEqual((pl["mode"], pl["from_kind"]), ("update", "inno"))


class TestRuns(SetupCase):
    def test_fresh_install(self):
        p = make_payload(os.path.join(self.tmp, "pl"), "1.0.0")
        s = self.run_setup(p)
        self.assertTrue(s.result["ok"], s.result)
        self.assertEqual(self.app_says(), "# Chimera 1.0.0")
        self.assertEqual(E.read_json(self.paths.info)["version"], "1.0.0")
        states = {x["id"]: x["state"] for x in s.snapshot()["steps"]}
        self.assertEqual(states["backup"], "skipped")              # no data yet
        self.assertEqual(states["packages"], "skipped")            # nothing new to download
        self.assertTrue(os.path.exists(os.path.join(self.paths.install, "uninstall.ps1")))
        self.assertEqual(s.progress(), 1.0)

    def test_update_keeps_the_data(self):
        self.data_with_rows()
        self.old_install("1.0.3")
        s = self.run_setup(make_payload(os.path.join(self.tmp, "pl"), "1.0.4"))
        self.assertTrue(s.result["ok"], s.result)
        rows, cols = self.rows()
        self.assertEqual(rows, [("T-001",), ("T-002",)])            # every row kept
        self.assertIn("sale_model", cols)                           # and upgraded by the new version
        with open(os.path.join(self.paths.config, "sfa_config.json")) as f:
            self.assertEqual(json.load(f)["username"], "made-up")
        self.assertTrue(os.path.exists(os.path.join(self.paths.home, "whatsapp_profile", "Cookies")))
        self.assertEqual(self.app_says(), "# Chimera 1.0.4")
        self.assertFalse(os.path.exists(self.paths.app + ".old"))
        backup = s.result["backup"]
        self.assertTrue(os.path.exists(os.path.join(backup, "data", "chimera.db")))
        self.assertTrue(os.path.exists(os.path.join(backup, "config", "sfa_config.json")))
        self.assertEqual(E.read_json(self.paths.info)["previous"], "1.0.3")

    def test_failed_upgrade_puts_everything_back(self):
        self.data_with_rows()
        self.old_install("1.0.3")
        s = self.run_setup(make_payload(os.path.join(self.tmp, "pl"), "1.0.4", upgrade=UPGRADE_BAD))
        self.assertFalse(s.result["ok"])
        self.assertIn("couldn't open your data", s.result["message"])
        self.assertEqual(self.app_says(), "# Chimera 1.0.3")         # the old version is back
        self.assertEqual(self.rows()[0], [("T-001",), ("T-002",)])  # and so are the rows the bad upgrade deleted
        self.assertEqual(E.read_json(self.paths.info)["version"], "1.0.3")
        self.assertTrue(any("previous files" in x for x in s.result["restored"]))
        self.assertTrue(any("backup" in x for x in s.result["restored"]))
        self.assertEqual({x["id"]: x["state"] for x in s.snapshot()["steps"]}["upgrade"], "failed")

    def test_cancel_changes_nothing(self):
        self.data_with_rows()
        self.old_install("1.0.3")
        with mock.patch.object(E.Setup, "step_files", lambda self: (time.sleep(0.6), self.check_cancel())):
            s = self.run_setup(make_payload(os.path.join(self.tmp, "pl"), "1.0.4"), cancel_at="files")
        self.assertFalse(s.result["ok"])
        self.assertTrue(s.result["cancelled"])
        self.assertEqual(self.app_says(), "# Chimera 1.0.3")
        self.assertEqual(self.rows()[0], [("T-001",), ("T-002",)])

    def test_newer_installed_is_left_alone(self):
        self.old_install("2.0.0")
        s = self.run_setup(make_payload(os.path.join(self.tmp, "pl"), "1.0.4"))
        self.assertFalse(s.result["ok"])
        self.assertIn("newer", s.result["message"])
        self.assertEqual(self.app_says(), "# Chimera 2.0.0")

    def test_from_the_first_setup(self):
        self.data_with_rows()
        os.makedirs(os.path.join(self.paths.install, "_internal"))
        open(os.path.join(self.paths.install, "Chimera.exe"), "w").close()
        s = self.run_setup(make_payload(os.path.join(self.tmp, "pl"), "1.0.0"))
        self.assertTrue(s.result["ok"], s.result)
        self.assertFalse(os.path.exists(os.path.join(self.paths.install, "Chimera.exe")))
        self.assertFalse(os.path.exists(os.path.join(self.paths.install, "_internal")))
        self.assertEqual(self.rows()[0], [("T-001",), ("T-002",)])

    def test_waits_for_the_open_chimera(self):
        """The open Chimera is asked to close; the setup waits for it (here a fake heartbeat that stops)."""
        self.data_with_rows()
        self.old_install("1.0.3")
        beat = os.path.join(self.paths.data, "running.json")
        stop = threading.Event()

        def chimera():                                   # a pretend open Chimera that closes when asked
            while not stop.is_set():
                E.write_json(beat, {"pid": os.getpid(), "at": time.time()})
                req = E.read_json(os.path.join(self.paths.data, "close_request.json"))
                if req:
                    E.write_json(os.path.join(self.paths.data, "update_status.json"),
                                 {"state": "closing", "for": "close", "at": time.time()})
                    os.remove(beat)
                    return
                time.sleep(0.1)

        threading.Thread(target=chimera, daemon=True).start()
        time.sleep(0.3)
        with mock.patch.object(E, "pid_alive", side_effect=lambda pid: os.path.exists(beat)):
            s = self.run_setup(make_payload(os.path.join(self.tmp, "pl"), "1.0.4"))
        stop.set()
        self.assertTrue(s.result["ok"], s.result)
        self.assertTrue(s.undo["was_open"])
        self.assertEqual(self.app_says(), "# Chimera 1.0.4")


class TestPieces(unittest.TestCase):
    def test_pip_progress(self):
        pp = E.PipProgress(3)
        for line in ["Collecting pandas>=2.0.0", "  Downloading pandas-2.3.3-cp314-cp314-win_amd64.whl.metadata (91 kB)",
                     "  Downloading pandas-2.3.3-cp314-cp314-win_amd64.whl (11.4 MB)",
                     "Progress 5700000 of 11400000"]:
            pp.feed(line)
        self.assertIn("pandas 2.3.3", pp.words)
        self.assertIn("50%", pp.words)
        self.assertAlmostEqual(pp.fraction(), 0.5 / 3 * 0.88, places=3)
        pp.feed("  Using cached numpy-2.3.4-cp314-cp314-win_amd64.whl (12.9 MB)")
        pp.feed("Installing collected packages: numpy, pandas, tzdata")
        self.assertEqual(pp.words, "Installing 3 packages…")
        pp.feed("Successfully installed numpy-2.3.4 pandas-2.3.3 tzdata-2025.2")
        self.assertEqual(pp.fraction(), 1.0)

    def test_pth(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "python314._pth"), "w") as f:
            f.write("python314.zip\n.\n\n# Uncomment to run site.main() automatically\n#import site\n")
        E.patch_pth(d)
        with open(os.path.join(d, "python314._pth")) as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[-1], "import site")
        self.assertIn("Lib\\site-packages", lines)
        self.assertIn("..\\app\\backend", lines)
        self.assertEqual(sum(1 for l in lines if "import site" in l), 1)
        shutil.rmtree(d)

    def test_backups_are_pruned(self):
        d = tempfile.mkdtemp()
        p = E.Paths(install_dir=os.path.join(d, "i"), home=os.path.join(d, "h"))
        os.makedirs(p.data)
        with open(os.path.join(p.data, "x.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(p.data, "photo.jpg"), "w") as f:
            f.write("big")
        for i in range(5):
            with mock.patch.object(E, "datetime", mock.Mock(now=lambda: __import__("datetime").datetime(2026, 12, 1, 10, 0, i))):
                dest, n = E.make_backup(p, f"1.0.{i}")
            self.assertTrue(os.path.isdir(dest))
            self.assertEqual(n, 1)                       # the photo isn't copied
        left = sorted(os.listdir(p.backups))
        self.assertEqual(len(left), E.KEEP_BACKUPS)
        self.assertTrue(left[-1].startswith("before_1.0.4_"))
        shutil.rmtree(d)


class TestChimeraClosesForTheSetup(unittest.TestCase):
    def test_close_request(self):
        import self_update as SU
        d = tempfile.mkdtemp()
        with mock.patch.multiple(SU, DATA_DIR=d, RUNNING=os.path.join(d, "running.json"), REQUEST=os.path.join(d, "u.json"),
                                 STATUS=os.path.join(d, "update_status.json"), CLOSE_REQUEST=os.path.join(d, "close_request.json"),
                                 BEAT_S=0.05), mock.patch.object(SU, "_busy", side_effect=[["Bill cancellation"]] * 3 + [[]] * 50):
            win = mock.Mock()
            api = mock.Mock()
            SU.watch(api, win)
            time.sleep(0.1)
            E.write_json(SU.CLOSE_REQUEST, {"at": time.time(), "by": "setup", "to": "1.0.4"})
            t0 = time.time()
            seen_waiting = False
            while not win.destroy.called and time.time() - t0 < 10:
                st = E.read_json(SU.STATUS) or {}
                seen_waiting |= st.get("state") == "waiting" and st.get("busy") == ["Bill cancellation"]
                time.sleep(0.02)
            self.assertTrue(seen_waiting, "it waits for the run first")
            self.assertTrue(win.destroy.called)
            self.assertTrue(api._on_window_closing.called)          # runs stopped cleanly, run lock freed
            self.assertEqual((E.read_json(SU.STATUS) or {}).get("state"), "closing")
            self.assertFalse(os.path.exists(SU.RUNNING))
        shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
