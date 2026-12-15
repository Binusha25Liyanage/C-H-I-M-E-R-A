"""
Tests for scheduled jobs: frequencies, holidays, Pause / Skip today, the
grace window, never firing a slot twice, the legacy-schedule migration and
the clock check. No browser needed.

Run:  py -m unittest discover -s tests -v
"""

import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "backend"))

_TMP_HOME = tempfile.mkdtemp()
os.environ["HOME"] = _TMP_HOME
os.environ["USERPROFILE"] = _TMP_HOME

import db  # noqa: E402
db.APP_DATA_DIR = os.path.join(_TMP_HOME, "Chimera", "data")
db.DB_PATH = os.path.join(db.APP_DATA_DIR, "chimera.db")
import automation_store as AS  # noqa: E402
import schedule_store as SS  # noqa: E402
import scheduler  # noqa: E402


def job(**kw):
    base = {"name": "Test job", "job_type": "sfa_downloads", "frequency": "daily", "times": "10:00",
            "enabled": True, "skip_holidays": True, "options": {"report_day": "today"}}
    base.update(kw)
    ok, msg, j = SS.save_job(base)
    assert ok, msg
    return j


class ScheduleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        AS.init_schema()

    def setUp(self):
        conn = db.get_connection()
        for t in ("schedule_jobs", "holidays", "schedule_fires"):
            conn.execute(f"DROP TABLE IF EXISTS {t}")
        conn.execute("DELETE FROM automation_settings WHERE key='schedule_migrated'")
        conn.commit()
        conn.close()
        AS.save_automation_settings({"paused": "0", "skip_date": "", "run_times": "10:00,15:00", "weekdays": "1111100"})
        SS.init_schema()

    def tearDown(self):
        AS.save_automation_settings({"paused": "1"})

    def test_legacy_schedule_becomes_first_job_once(self):
        jobs = SS.list_jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual((jobs[0]["frequency"], jobs[0]["times"], jobs[0]["weekdays"]), ("weekly", "10:00,15:00", "1111100"))
        SS.delete_job(jobs[0]["id"])
        SS.init_schema()                       # deleting every job must not bring it back
        self.assertEqual(SS.list_jobs(), [])

    def test_weekly_grace_and_no_double_fire(self):
        mon_1010 = datetime(2026, 10, 26, 10, 10)
        due, _ = scheduler.due_jobs(mon_1010)
        self.assertEqual([t for _, t in due], ["10:00"])
        self.assertEqual(scheduler.due_jobs(datetime(2026, 10, 26, 9, 59))[0], [])
        self.assertEqual(scheduler.due_jobs(datetime(2026, 10, 26, 10, 45))[0], [])     # past the 45 min grace
        self.assertEqual(scheduler.due_jobs(datetime(2026, 10, 31, 10, 5))[0], [])      # Saturday off
        with mock.patch.object(scheduler, "_run_job", return_value={"ok": True, "status": "success", "message": "ok"}) as run:
            r = scheduler.run_due(now=mon_1010)
            self.assertEqual(run.call_count, 1)
            self.assertTrue(r["ran"])
            r = scheduler.run_due(now=mon_1010)               # same slot again (other trigger)
            self.assertEqual(run.call_count, 1)
        self.assertFalse(SS.record_fire(SS.list_jobs()[0]["id"], "2026-10-26", "10:00", "scheduled"))
        self.assertTrue(SS.last_fires()[0]["outcome"].startswith("success"))

    def test_pause_skip_and_holidays(self):
        mon_1010 = datetime(2026, 10, 26, 10, 10)
        AS.save_automation_settings({"skip_date": "2026-10-26"})
        self.assertEqual(scheduler.due_jobs(mon_1010), ([], "Skipping today."))
        AS.save_automation_settings({"skip_date": "", "paused": "1"})
        self.assertEqual(scheduler.due_jobs(mon_1010), ([], "Automation is paused."))
        self.assertIsNone(scheduler.next_run(mon_1010))
        AS.save_automation_settings({"paused": "0"})
        n, problems = SS.add_holidays("2026-10-26 Test Poya\n27/10/2026, Second\nnonsense")
        self.assertEqual((n, len(problems)), (2, 1))
        self.assertEqual(scheduler.due_jobs(mon_1010), ([], "Holiday: Test Poya."))
        self.assertEqual(scheduler.next_run(mon_1010), datetime(2026, 10, 28, 10, 0))   # 26 + 27 are holidays
        j = SS.list_jobs()[0]
        SS.save_job(dict(j, times=j["times_list"], skip_holidays=False))
        self.assertEqual(len(scheduler.due_jobs(mon_1010)[0]), 1)                        # this job runs on holidays

    def test_switched_off_type_doesnt_run(self):
        mon_1010 = datetime(2026, 10, 26, 10, 10)
        AS.save_automation_settings({"auto_sfa_downloads": "0"})
        try:
            self.assertEqual(scheduler.due_jobs(mon_1010)[0], [])
            self.assertIsNone(scheduler.next_run(mon_1010))
        finally:
            AS.save_automation_settings({"auto_sfa_downloads": "1"})
        self.assertEqual(len(scheduler.due_jobs(mon_1010)[0]), 1)

    def test_monthly_days_and_last_day(self):
        SS.delete_job(SS.list_jobs()[0]["id"])
        job(name="Month", frequency="monthly", month_days="1,31", times="06:00")
        job(name="Month end", frequency="monthly", month_days="last", times="20:00")
        runs = [o["at"] for o in SS.occurrences(datetime(2026, 11, 1), datetime(2027, 3, 1))]
        self.assertIn(datetime(2026, 11, 30, 6, 0), runs)      # 31 -> 30 Nov
        self.assertIn(datetime(2027, 2, 28, 6, 0), runs)       # 31 -> 28 Feb
        self.assertIn(datetime(2026, 12, 31, 20, 0), runs)
        self.assertIn(datetime(2027, 1, 1, 6, 0), runs)
        self.assertNotIn(datetime(2026, 11, 15, 6, 0), runs)
        self.assertEqual(scheduler.next_run(datetime(2026, 11, 2)), datetime(2026, 11, 30, 6, 0))

    def test_once(self):
        SS.delete_job(SS.list_jobs()[0]["id"])
        d = (date.today() + timedelta(days=3)).isoformat()
        job(name="One off", frequency="once", once_date=d, times="14:00")
        nxt = scheduler.next_run()
        self.assertEqual(nxt, datetime.fromisoformat(d + "T14:00"))
        ok, msg, _ = SS.save_job({"name": "Past", "frequency": "once", "once_date": "2020-01-01", "times": "10:00"})
        self.assertFalse(ok)

    def test_validation(self):
        bad = [{"name": ""}, {"times": "25:00"}, {"times": ""}, {"frequency": "weekly", "weekdays": "0000000"},
               {"frequency": "monthly", "month_days": "32"}, {"job_type": "visit_state"}, {"job_type": "nope"},
               {"options": {"report_day": "tomorrow"}}]
        for b in bad:
            ok, _, _ = SS.save_job(dict({"name": "x", "frequency": "daily", "times": "10:00"}, **b))
            self.assertFalse(ok, b)
        self.assertEqual(SS.describe(job(frequency="monthly", month_days="last,2,1"))
                         , "Monthly on the 1st, 2nd, last day at 10:00")

    def test_yesterday_report_date(self):
        j = job(name="Catch-up", options={"report_day": "yesterday"})
        import sfa_automation
        with mock.patch.object(sfa_automation, "run_automation", return_value={"ok": True, "status": "success"}) as ra:
            scheduler._run_job(SS.get_job(j["id"]), "10:00", "scheduled")
        self.assertEqual(ra.call_args.kwargs["report_date"], (date.today() - timedelta(days=1)).isoformat())

    def test_approval_per_time(self):
        j = job(name="Reports", times="10:00,15:00,17:30",
                options={"report_day": "today", "review_times": ["10:00", "09:00"]})   # 09:00 isn't a time of the job
        self.assertEqual(SS.get_job(j["id"])["options"]["review_times"], ["10:00"])
        import sfa_automation
        with mock.patch.object(sfa_automation, "run_automation", return_value={"ok": True, "status": "success"}) as ra:
            scheduler._run_job(SS.get_job(j["id"]), "10:00", "scheduled")
            self.assertIs(ra.call_args.kwargs["review"], True)       # asks first
            scheduler._run_job(SS.get_job(j["id"]), "15:00", "scheduled")
            self.assertIs(ra.call_args.kwargs["review"], False)      # sends automatically
            legacy = dict(SS.get_job(j["id"]), options={"report_day": "today", "profile_ids": []})
            scheduler._run_job(legacy, "15:00", "scheduled")
            self.assertIsNone(ra.call_args.kwargs["review"])         # older job: Daily Reports setting decides

    def test_job_can_build_only_chosen_reports(self):
        """A 9:05 job that builds only the Early Bills report; others keep the usual list."""
        j = job(name="Morning sync", times="09:05", options={"report_day": "today", "profile_ids": [],
                                                              "report_kinds": ["early", "bogus"]})
        self.assertEqual(SS.get_job(j["id"])["options"]["report_kinds"], ["early"])
        import sfa_automation
        with mock.patch.object(sfa_automation, "run_automation", return_value={"ok": True, "status": "success"}) as ra:
            scheduler._run_job(SS.get_job(j["id"]), "09:05", "scheduled")
            self.assertEqual(ra.call_args.kwargs["report_kinds"], ["early"])
            usual = job(name="Usual", times="12:15")
            scheduler._run_job(SS.get_job(usual["id"]), "12:15", "scheduled")
            self.assertIsNone(ra.call_args.kwargs["report_kinds"])          # the usual list

    def test_every_report_is_a_job_of_its_own(self):
        """Every report Chimera builds can be scheduled by itself: it downloads only what that report needs."""
        import report_pipeline
        for kind in report_pipeline.REPORT_KINDS:
            self.assertIn(f"report_{kind}", SS.JOB_TYPES, kind)
            self.assertTrue(SS.JOB_TYPES[f"report_{kind}"]["available"])
        j = job(name="Early bills", job_type="report_early", times="09:05",
                options={"report_day": "today", "review_times": ["09:05"], "profile_ids": [1, 2]})
        self.assertEqual(SS.get_job(j["id"])["options"], {"report_day": "today", "review_times": ["09:05"]})
        feeds = {p["id"]: p["feeds_into"] for p in AS.list_profiles()}
        import sfa_automation
        with mock.patch.object(sfa_automation, "run_automation", return_value={"ok": True, "status": "success"}) as ra:
            scheduler._run_job(SS.get_job(j["id"]), "09:05", "scheduled")
            kw = ra.call_args.kwargs
            self.assertEqual(kw["report_kinds"], ["early"])
            self.assertEqual(sorted(feeds[i] for i in kw["profile_ids"]), ["invoices", "sales_orders"])
            self.assertIs(kw["review"], True)
        # a needed download switched off: the job says so instead of building a report from stale data
        inv = next(p for p in AS.list_profiles() if p["feeds_into"] == "invoices")
        conn = db.get_connection(); conn.execute("UPDATE sfa_profiles SET enabled=0 WHERE id=?", (inv["id"],)); conn.commit(); conn.close()
        try:
            with mock.patch.object(sfa_automation, "run_automation") as ra:
                r = scheduler._run_job(SS.get_job(j["id"]), "09:05", "scheduled")
                ra.assert_not_called()
            self.assertFalse(r["ok"])
            self.assertIn("Invoices", r["message"])
        finally:
            conn = db.get_connection(); conn.execute("UPDATE sfa_profiles SET enabled=1 WHERE id=?", (inv["id"],)); conn.commit(); conn.close()
        self.assertTrue(SS.type_on(SS.get_job(j["id"]), {"auto_sfa_downloads": "1"}))
        self.assertFalse(SS.type_on(SS.get_job(j["id"]), {"auto_sfa_downloads": "0"}))   # same switch as downloads

    def test_task_times_cover_all_jobs(self):
        job(name="Morning", frequency="monthly", month_days="1", times="06:00,07:30")
        job(name="Off", times="23:00", enabled=False)
        self.assertEqual(scheduler.wanted_task_times(), ["06:00", "07:30", "10:00", "15:00"])

    def test_clock(self):
        self.assertIsNone(scheduler.record_clock("not a date", "x"))
        server = (datetime.now().astimezone() + timedelta(minutes=7)).strftime("%a, %d %b %Y %H:%M:%S %z")
        off = scheduler.record_clock(server, "test")
        self.assertAlmostEqual(off, 420, delta=3)
        st = scheduler.clock_status()
        self.assertEqual(st["level"], "bad")
        self.assertIn("behind", st["message"])
        scheduler.record_clock(datetime.now().astimezone().strftime("%a, %d %b %Y %H:%M:%S %z"), "test")
        self.assertEqual(scheduler.clock_status()["level"], "ok")


if __name__ == "__main__":
    unittest.main()


class RebuildAndPreviewTest(unittest.TestCase):
    """Schedules › Rebuild & preview: the job's reports again, waiting for approval (nothing sent until approved)."""

    def test_rebuild_from_downloaded_data_and_fresh(self):
        import types
        from unittest import mock
        try:
            import webview  # noqa: F401
        except ImportError:
            sys.modules["webview"] = types.SimpleNamespace(OPEN_DIALOG=0, windows=[])
        import api
        import report_pipeline
        import sfa_automation
        a = api.Api()
        ok, msg, job = SS.save_job({"name": "t sales", "job_type": "sfa_downloads", "frequency": "daily", "times": "12:15",
                                    "options": {"report_kinds": ["sku", "pivot"], "report_day": "yesterday"}})
        self.assertTrue(ok, msg)
        ok, msg, early = SS.save_job({"name": "t early", "job_type": "report_early", "frequency": "daily", "times": "09:00",
                                      "options": {}})
        self.assertTrue(ok, msg)
        built = {"run_id": 41, "status": "pending_review", "reports": [{"kind": "sku", "label": "SKU Report", "ok": True},
                                                                      {"kind": "pivot", "label": "Pivot Report", "ok": False,
                                                                       "reason": "Missing input(s): Invoices"}]}
        with mock.patch.object(report_pipeline, "run_reports", return_value=built) as rr:
            r = a.rebuild_job_reports(job["id"])
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["run_id"], 41)
            self.assertEqual(rr.call_args.kwargs["kinds"], ["sku", "pivot"])
            self.assertTrue(rr.call_args.kwargs["review"])                       # waits for approval
            self.assertEqual(rr.call_args.args[0], (datetime.now().date() - timedelta(days=1)).isoformat())
            self.assertEqual(r["skipped"], ["Pivot Report: Missing input(s): Invoices"])
            a.rebuild_job_reports(early["id"])
            self.assertEqual(rr.call_args.kwargs["kinds"], ["early"])
        with mock.patch.object(report_pipeline, "run_reports",
                               return_value={"run_id": None, "reports": [{"kind": "sku", "label": "SKU Report", "ok": False,
                                                                          "reason": "Missing input(s): Invoices"}]}):
            r = a.rebuild_job_reports(job["id"])
            self.assertFalse(r["ok"])
            self.assertIn("Download fresh from SFA first", r["message"])
        with mock.patch.object(sfa_automation, "start_background", return_value={"ok": True}) as sb:
            r = a.rebuild_job_reports(job["id"], True)
            self.assertTrue(r["ok"])
            self.assertTrue(sb.call_args.kwargs["review"])
            self.assertEqual(sb.call_args.kwargs["report_kinds"], ["sku", "pivot"])
        import rep_attendance_automation as RA
        ok, msg, att = SS.save_job({"name": "t att", "job_type": "rep_attendance", "frequency": "daily", "times": "20:30",
                                    "options": {}})
        with mock.patch.object(RA, "rebuild", return_value={"ok": True, "run_id": 9, "message": "Images ready."}) as rb:
            r = a.rebuild_job_reports(att["id"])
            self.assertEqual((r["ok"], r["run_id"], r["kind"]), (True, 9, "rep_attendance"))
            self.assertEqual(rb.call_args.args[0], date.today().isoformat())
        with mock.patch.object(RA, "start_background", return_value={"ok": True}) as sb:
            r = a.rebuild_job_reports(att["id"], True)
            self.assertEqual(r["open"], "rep-attendance")
            self.assertTrue(sb.call_args.kwargs["review"])                       # waits for approval, then sends
        ok, msg, ld = SS.save_job({"name": "t ld", "job_type": "loadings", "frequency": "daily", "times": "05:00",
                                   "options": {}})
        self.assertFalse(a.rebuild_job_reports(ld["id"])["ok"])                 # doesn't send to WhatsApp
        # every job type that sends to WhatsApp is flagged (Rebuild & preview, new times ask first)
        self.assertEqual({k for k, t in SS.JOB_TYPES.items() if t.get("whatsapp")},
                         {"sfa_downloads", "report_early", "report_sku", "report_pivot", "report_hourly", "rep_attendance"})
        for j in (job, early, att, ld):
            SS.delete_job(j["id"])


class RunNowEveryJobTypeTest(unittest.TestCase):
    """Run now works for every job type, not only report downloads."""

    def test_rep_attendance_loadings_and_distributors_start(self):
        import types
        from unittest import mock
        try:
            import webview  # noqa: F401
        except ImportError:
            sys.modules["webview"] = types.SimpleNamespace(OPEN_DIALOG=0, windows=[])
        import api
        import rep_attendance_automation as RA
        import distributor_sync
        import loading_automation as LA
        a = api.Api()
        made = {}
        for jt in ("rep_attendance", "distributors", "loadings"):
            ok, msg, job = SS.save_job({"name": f"t {jt}", "job_type": jt, "frequency": "daily", "times": "09:00",
                                        "options": {}})
            self.assertTrue(ok, msg)
            made[jt] = job["id"]
        with mock.patch.object(RA, "start_background", return_value={"ok": True}) as ra, \
                mock.patch.object(distributor_sync, "start_background", return_value={"ok": True}) as ds, \
                mock.patch.object(LA, "start_background", return_value={"ok": True}) as la:
            self.assertTrue(a.run_schedule_job_now(made["rep_attendance"])["ok"])
            self.assertTrue(ra.call_args.kwargs["send"])
            self.assertEqual(a.run_schedule_job_now(made["distributors"])["open"], "loadings")
            self.assertTrue(a.run_schedule_job_now(made["loadings"])["ok"])
            self.assertIs(la.call_args.args[0], LA.run_prepare)
            ds.assert_called_once()
        for i in made.values():
            SS.delete_job(i)
