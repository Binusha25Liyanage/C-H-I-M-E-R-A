"""
Data Sync:
  * your own sync item, in a real browser against a stand-in SFA page (tests/fake_sfa.py): log in, set the
    filters, SEARCH, download the Excel, skip SFA's banner rows, keep the rows in Chimera; "no records" = 0 rows;
  * before a scheduled report: the ticked items are synced first; an item synced recently is skipped; a failed
    sync either lets the report run (noted in its message) or stops it — the setting decides;
  * a Data Sync job in Schedules runs the chosen items; everything shows in the Activity Monitor.
Made-up data only.
Run:  py -m unittest tests.test_data_sync -v
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "backend"))
sys.path.insert(0, HERE)

_TMP_HOME = tempfile.mkdtemp()
os.environ["HOME"] = _TMP_HOME
os.environ["USERPROFILE"] = _TMP_HOME

import db  # noqa: E402
db.APP_DATA_DIR = os.path.join(_TMP_HOME, "Chimera", "data")
db.DB_PATH = os.path.join(db.APP_DATA_DIR, "chimera.db")
import automation_store as AS  # noqa: E402
import schedule_store as SS  # noqa: E402
import sfa_config  # noqa: E402
import data_sync as DSY  # noqa: E402
import activity  # noqa: E402
import scheduler  # noqa: E402

try:
    import playwright.async_api  # noqa: F401
    HAVE_PW = True
except Exception:
    HAVE_PW = False


def setup_db():
    db.init_db()
    AS.init_schema()
    SS.init_schema()
    DSY.init_schema()
    try:
        import loading_store
        import sequence_store
        loading_store.init_schema()
        sequence_store.init_schema()
    except Exception:
        pass


class ItemsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        setup_db()

    def test_builtin_items_and_validation(self):
        keys = [i["key"] for i in DSY.items()]
        self.assertEqual(keys[:2], ["distributors", "routes"])
        self.assertFalse(DSY.save_custom({"name": "", "url": "https://x"})["ok"])
        self.assertFalse(DSY.save_custom({"name": "Bad", "url": "lakmee.salespro.lk"})["ok"])
        self.assertFalse(DSY.save_custom({"name": "Distributor list", "url": "https://x"})["ok"])   # built-in name
        self.assertFalse(DSY.save_custom({"name": "Dup", "url": "https://x",
                                          "filters": [{"label": "A", "type": "text"}, {"label": "a", "type": "text"}]})["ok"])
        r = DSY.save_custom({"name": "Outlets test", "url": "https://example.test/it/level-eight",
                             "filters": [{"label": "Status", "type": "dropdown", "value": "Active"},
                                         {"label": "Visit Date", "type": "date", "date_mode": "yesterday"}]})
        self.assertTrue(r["ok"], r)
        it = DSY.get_custom(r["id"])
        self.assertEqual([f["label"] for f in it["filters"]], ["Status", "Visit Date"])
        self.assertEqual(it["filters"][1]["date_mode"], "yesterday")
        self.assertIn(f"c{r['id']}", [i["key"] for i in DSY.items()])
        self.assertFalse(DSY.save_custom({"name": "outlets TEST", "url": "https://x"})["ok"])       # same name
        AS.save_automation_settings({"sync_before_items": f"distributors,c{r['id']}"})
        DSY.delete_custom(r["id"])
        self.assertEqual(AS.get_automation_settings()["sync_before_items"], "distributors")  # unticked when deleted
        AS.save_automation_settings({"sync_before_items": "distributors,routes"})

    def test_settings_limits(self):
        self.assertFalse(AS.save_automation_settings({"sync_before_items": "distributors,nonsense"})[0])
        self.assertFalse(AS.save_automation_settings({"sync_fresh_min": "9999"})[0])
        self.assertFalse(AS.save_automation_settings({"sync_fail_action": "maybe"})[0])
        self.assertTrue(AS.save_automation_settings({"sync_fresh_min": "15", "sync_fail_action": "stop"})[0])
        st = DSY.settings()
        self.assertEqual((st["fresh_min"], st["fail_action"]), (15, "stop"))
        AS.save_automation_settings({"sync_fresh_min": "30", "sync_fail_action": "continue"})

    def test_read_export_skips_the_banner(self):
        import fake_sfa
        path = os.path.join(tempfile.mkdtemp(), "x.xlsx")
        with open(path, "wb") as f:
            f.write(fake_sfa._xlsx(fake_sfa._rows("Active", ""), "Active"))
        cols, rows = DSY.read_export(path)
        self.assertEqual(cols, ["ROUTE CODE", "ROUTE NAME", "TERRITORY", "STATUS"])
        self.assertEqual([r["ROUTE CODE"] for r in rows], ["RT001", "RT002", "RT003"])


class BeforeReportsTest(unittest.TestCase):
    """The scheduler's hook, with the built-in syncs and the report itself replaced by stand-ins."""

    @classmethod
    def setUpClass(cls):
        setup_db()

    def setUp(self):
        self.calls = []
        self.fail = set()

        def fake_builtin(key, trigger, idx, headless):
            self.calls.append(key)
            if key in self.fail:
                return {"ok": False, "status": "failed", "message": "SFA didn't answer (test)."}
            return {"ok": True, "status": "done", "message": f"{key} synced (test)."}
        self.p1 = mock.patch.object(DSY, "_builtin", fake_builtin)
        self.p2 = mock.patch.object(DSY, "_builtin_ok", lambda key: None)        # never synced from their own screens
        self.p1.start()
        self.p2.start()
        db.get_connection().execute("DELETE FROM sync_runs").connection.commit()
        AS.save_automation_settings({"sync_before_reports": "1", "sync_before_items": "distributors,routes",
                                     "sync_fresh_min": "30", "sync_fail_action": "continue"})
        self.report_calls = []

        def fake_report(**kw):
            self.report_calls.append(kw)
            return {"ok": True, "status": "success", "message": "Reports built (test)."}
        self.p3 = mock.patch("sfa_automation.run_automation", side_effect=fake_report)
        self.p3.start()
        self.job = {"id": 1, "name": "Daily SFA", "job_type": "sfa_downloads", "type_label": "SFA report downloads",
                    "options": {"report_day": "today", "profile_ids": [], "review_times": [], "report_kinds": []}}

    def tearDown(self):
        self.p1.stop()
        self.p2.stop()
        self.p3.stop()

    def test_syncs_first_then_builds(self):
        r = scheduler._run_job(self.job, "09:30", "scheduled")
        self.assertEqual(self.calls, ["distributors", "routes"])
        self.assertEqual(len(self.report_calls), 1)
        self.assertEqual(r["message"], "Reports built (test).")
        runs = DSY.history()
        self.assertEqual({x["status"] for x in runs}, {"done"})
        self.assertTrue(all(x["trigger"] == "before Daily SFA 09:30" for x in runs))

    def test_recent_sync_is_skipped(self):
        scheduler._run_job(self.job, "09:30", "scheduled")
        self.calls.clear()
        scheduler._run_job(self.job, "10:00", "scheduled")              # 30 min freshness: both skipped
        self.assertEqual(self.calls, [])
        self.assertEqual(len(self.report_calls), 2)
        self.assertEqual([x["status"] for x in DSY.history(2)], ["skipped", "skipped"])
        AS.save_automation_settings({"sync_fresh_min": "0"})          # 0 = always sync
        scheduler._run_job(self.job, "10:30", "scheduled")
        self.assertEqual(self.calls, ["distributors", "routes"])

    def test_failed_sync_continue(self):
        self.fail = {"routes"}
        r = scheduler._run_job(self.job, "09:30", "scheduled")
        self.assertEqual(len(self.report_calls), 1)                       # still built …
        self.assertIn("Data Sync first failed", r["message"])             # … and says so
        self.assertIn("SFA didn't answer", r["message"])

    def test_failed_sync_stop(self):
        AS.save_automation_settings({"sync_fail_action": "stop"})
        self.fail = {"distributors"}
        r = scheduler._run_job(self.job, "09:30", "scheduled")
        self.assertEqual(self.report_calls, [])                           # not built
        self.assertFalse(r["ok"])
        self.assertIn("Not built", r["message"])

    def test_switched_off_or_nothing_ticked(self):
        AS.save_automation_settings({"sync_before_reports": "0"})
        scheduler._run_job(self.job, "09:30", "scheduled")
        AS.save_automation_settings({"sync_before_reports": "1", "sync_before_items": ""})
        scheduler._run_job(self.job, "10:00", "scheduled")
        self.assertEqual(self.calls, [])
        self.assertEqual(len(self.report_calls), 2)

    def test_other_jobs_dont_sync(self):
        with mock.patch("distributor_sync.run_sync", return_value={"ok": True, "status": "done", "message": "x"}):
            scheduler._run_job({**self.job, "job_type": "distributors"}, "09:30", "scheduled")
        self.assertEqual(self.calls, [])

    def test_data_sync_job_and_activity(self):
        ok, msg, saved = SS.save_job({"name": "Morning sync", "job_type": "master_sync", "frequency": "daily",
                                      "times": ["07:00"], "options": {"items": ["routes", "bogus"]}})
        self.assertTrue(ok, msg)
        self.assertEqual(saved["options"]["items"], ["routes"])
        self.fail = {"routes"}
        r = scheduler._run_job(saved, "07:00", "scheduled")
        self.assertEqual(self.calls, ["routes"])
        self.assertFalse(r["ok"])
        ev = [e for e in activity.events("2000-01-01", "2100-01-01") if e["process"] == "datasync"]
        self.assertEqual(ev[0]["status"], "fail")
        self.assertEqual(ev[0]["rerun"]["label"], "Sync again")
        self.assertIn("SFA didn't answer", activity.detail("datasync", ev[0]["ref"]["id"]))
        SS.delete_job(saved["id"])


@unittest.skipUnless(HAVE_PW, "Playwright not installed")
class CustomItemBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        setup_db()
        import fake_sfa
        cls.sfa = fake_sfa.FakeSFA()
        os.makedirs(sfa_config.CONFIG_DIR, exist_ok=True)
        with open(sfa_config.CONFIG_PATH, "w") as f:
            json.dump({"login_url": cls.sfa.url + "/login", "username": "tester", "password": "secret",
                       "browser": "chrome"}, f)
        AS.save_automation_settings({"side_by_side": "0"})

    @classmethod
    def tearDownClass(cls):
        cls.sfa.stop()

    def test_custom_item_end_to_end(self):
        r = DSY.save_custom({"name": "Routes of Test Territory A", "url": self.sfa.url + "/it/level-seven",
                             "filters": [{"label": "Status", "type": "dropdown", "value": "Active"},
                                         {"label": "Territory", "type": "text", "value": "Test Territory A"}]})
        self.assertTrue(r["ok"], r)
        res = DSY.run([f"c{r['id']}"], trigger="manual")
        self.assertTrue(res["ok"], res)
        cols, rows = DSY.rows(r["id"])
        self.assertEqual(cols, ["ROUTE CODE", "ROUTE NAME", "TERRITORY", "STATUS"])
        self.assertEqual([x["ROUTE NAME"] for x in rows], ["Sample Town", "River Road"])   # inactive one filtered by SFA
        self.assertEqual(self.sfa.exports[-1], {"status": "Active", "territory": "Test Territory A"})
        it = next(i for i in DSY.items() if i["key"] == f"c{r['id']}")
        self.assertEqual(it["rows"], 2)
        self.assertEqual(it["last_status"], "done")

        # SFA has nothing for these filters: 0 rows, not a failure
        DSY.save_custom({"id": r["id"], "name": "Routes of Test Territory A", "url": self.sfa.url + "/it/level-seven",
                         "filters": [{"label": "Status", "type": "dropdown", "value": "Active"},
                                     {"label": "Territory", "type": "text", "value": "Nowhere"}]})
        res = DSY.run([f"c{r['id']}"], trigger="manual")
        self.assertTrue(res["ok"], res)
        self.assertEqual(DSY.rows(r["id"])[1], [])
        self.assertIn("no data", res["results"][0]["message"])

        # a filter that isn't on the page: a clear failure, the earlier rows untouched
        DSY.save_custom({"id": r["id"], "name": "Routes of Test Territory A", "url": self.sfa.url + "/it/level-seven",
                         "filters": [{"label": "Region", "type": "dropdown", "value": "West"}]})
        AS.save_automation_settings({"page_timeout_seconds": "15"})
        res = DSY.run([f"c{r['id']}"], trigger="manual")
        self.assertFalse(res["ok"])
        self.assertIn("'Region' filter never appeared", res["message"])
        self.assertFalse(DSY.LIVE.snapshot()["active"])
        AS.save_automation_settings({"page_timeout_seconds": "60"})


if __name__ == "__main__":
    unittest.main()
