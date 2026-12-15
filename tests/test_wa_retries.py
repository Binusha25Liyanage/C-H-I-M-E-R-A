"""
WhatsApp sending in a real browser against a stand-in WhatsApp Web page (tests/fake_whatsapp.py):

  * a chat whose + menu never opens still gets its images (pasted, like Ctrl+V);
  * a chat that gets stuck after its first message is tried again after the other chats, on a reloaded page,
    and only what didn't go is sent — nothing twice;
  * a chat that can't be found fails after the set number of tries, with a step-by-step record
    (Activity Monitor › Details) and a Resend button;
  * Resend sends just that chat again; the failed row then shows as put right.

Needs Playwright with Chrome/Chromium; skipped otherwise. Made-up chats and images only.
Run:  py -m unittest tests.test_wa_retries -v
"""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "backend"))
sys.path.insert(0, HERE)

_TMP_HOME = tempfile.mkdtemp()
os.environ["HOME"] = _TMP_HOME
os.environ["USERPROFILE"] = _TMP_HOME
os.environ["CHIMERA_WA_FORCE_HEADLESS"] = "1"

import db  # noqa: E402
db.APP_DATA_DIR = os.path.join(_TMP_HOME, "Chimera", "data")
db.DB_PATH = os.path.join(db.APP_DATA_DIR, "chimera.db")
import automation_store as AS  # noqa: E402
import report_pipeline  # noqa: E402
import whatsapp_sender as W  # noqa: E402
import activity  # noqa: E402
from fake_whatsapp import FakeWhatsApp  # noqa: E402

try:
    import playwright.async_api  # noqa: F401
    HAVE_PW = True
except Exception:
    HAVE_PW = False

RUN = {"id": 7, "status": "success", "report_date": "2026-11-30",
       "summary": {"reports": [{"kind": "sku", "label": "SKU Report", "ok": True, "outputs": [{"style": "classic"}]},
                               {"kind": "pivot", "label": "Pivot Report", "ok": True, "outputs": [{"style": "classic"}]}]}}


def _png(path):
    from PIL import Image
    Image.new("RGB", (40, 30), (200, 30, 30)).save(path)
    return path


@unittest.skipUnless(HAVE_PW, "Playwright not installed")
class WhatsAppRetryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        AS.init_schema()
        report_pipeline.init_schema()
        W.init_schema()
        AS.save_automation_settings({"wa_attempts": "2", "wa_show_browser": "0", "timeout_retries": "0"})
        folder = tempfile.mkdtemp()
        cls.sku = [_png(os.path.join(folder, f"sku_{i}.png")) for i in (1, 2)]
        cls.pivot = [_png(os.path.join(folder, "pivot_1.png"))]
        cls.wa = FakeWhatsApp(chats=["Daily Review", "Madam Lakmee", "Lakmee NSM Kelum", "Old Group"],
                              recent=["Daily Review"], broken_attach=["Madam Lakmee"],
                              break_after_first_send=["Lakmee NSM Kelum"])
        cls.rules = [{"id": i + 1, "chat_name": c, "kinds": ["sku", "pivot"], "groups": ["*"], "enabled": 1}
                     for i, c in enumerate(["Daily Review", "Madam Lakmee", "Lakmee NSM Kelum", "Ghost Chat"])]
        cls.patches = [mock.patch.object(W, "WA_URL", cls.wa.url),
                       mock.patch.object(report_pipeline, "get_run", lambda rid: RUN),
                       mock.patch.object(W, "daily_rules", lambda enabled_only=True: cls.rules),
                       mock.patch.object(W, "list_rules", lambda: cls.rules),
                       mock.patch.object(W, "plan_delivery", cls._plan)]
        for p in cls.patches:
            p.start()
        t0 = time.time()
        cls.result = W.deliver_run(7, wait=True)
        cls.took = time.time() - t0

    @classmethod
    def _plan(cls, run, rules=None):
        out = []
        for r in rules:
            batches = [{"kind": "sku", "label": "SKU Report", "files": cls.sku, "pages": [1, 2], "caption": "SKU Report - {date}"},
                       {"kind": "pivot", "label": "Pivot Report", "files": cls.pivot, "pages": [1], "caption": "Pivot Report"}]
            out.append({"rule_id": r["id"], "chat_name": r["chat_name"], "batches": batches, "pre_message": "",
                        "files": cls.sku + cls.pivot, "pdfs": [], "send_as": "images", "orientation": "portrait",
                        "pages": [1, 2, 1], "caption": "SKU Report, Pivot Report", "rule_kinds": ["sku", "pivot"],
                        "rule_groups": ["*"]})
        return out

    @classmethod
    def tearDownClass(cls):
        for p in cls.patches:
            p.stop()
        cls.wa.stop()

    def _rows(self):
        c = db.get_connection()            # this run's rows only (the whole suite shares one test database)
        rows = c.execute("SELECT id, chat_name, files, status, planned, retry_of, detail FROM wa_deliveries "
                         "WHERE report_run_id=7 ORDER BY id").fetchall()
        c.close()
        return rows

    def test_1_every_chat_that_exists_got_everything_once(self):
        names = lambda chat: sorted(os.path.basename(f) for f in self.wa.files_for(chat))
        want = ["pivot_1.png", "sku_1.png", "sku_2.png"]
        self.assertEqual(names("Daily Review"), want)
        self.assertEqual(names("Madam Lakmee"), want)            # + menu broken: pasted instead
        self.assertEqual(names("Lakmee NSM Kelum"), want)        # stuck after SKU: Pivot on try 2, SKU not again
        self.assertEqual(self.result["sent"], 3, self.result)
        self.assertEqual(self.result["failed"], 1, self.result)
        self.assertGreaterEqual(self.wa.loads, 2)                # the second try reloaded WhatsApp Web

    def test_2_records_and_details(self):
        import json
        rows = {r[1]: r for r in self._rows() if r[5] is None}
        kelum = json.loads(rows["Lakmee NSM Kelum"][6])
        self.assertEqual(len(kelum["tries"]), 2)
        self.assertEqual([t["result"] for t in kelum["tries"]], ["failed", "sent"])
        self.assertEqual(kelum["sent_files"], 3)
        ghost = rows["Ghost Chat"]
        self.assertEqual(ghost[3], "failed")
        self.assertEqual(ghost[4], 3)                            # planned
        ev = {e["title"]: e for e in activity.overview("2000-01-01", "2100-01-01")["events"] if e["process"] == "whatsapp"}
        self.assertIn("WhatsApp → Lakmee NSM Kelum: 3 file(s) sent on try 2", ev)
        bad = next(e for t, e in ev.items() if "Ghost Chat" in t)
        self.assertEqual(bad["status"], "fail")
        self.assertEqual(bad["rerun"]["label"], "Resend")
        txt = activity.detail("whatsapp", ghost[0])
        self.assertIn("── Try 1", txt)
        self.assertIn("── Try 2", txt)
        self.assertIn("No chat called 'Ghost Chat' found", txt)
        self.assertIn("Wait times:", txt)
        files = activity.detail_files("whatsapp", ghost[0])
        self.assertTrue(any(f["kind"] == "screenshot" for f in files))

    def test_3_resend_puts_it_right(self):
        ghost_id = next(r[0] for r in self._rows() if r[1] == "Ghost Chat" and r[5] is None)
        self.wa.chats.append("Ghost Chat")                       # the chat exists now
        self.assertEqual(activity.failed_deliveries(run_id=7), [ghost_id])
        r = W.resend([ghost_id])
        self.assertTrue(r["ok"], r)
        deadline = time.time() + 240
        while time.time() < deadline and not any(x[5] == ghost_id for x in self._rows()):
            time.sleep(1)
        again = [x for x in self._rows() if x[5] == ghost_id]
        self.assertEqual(len(again), 1)
        self.assertEqual(again[0][3], "sent")
        self.assertEqual(sorted(os.path.basename(f) for f in self.wa.files_for("Ghost Chat")),
                         ["pivot_1.png", "sku_1.png", "sku_2.png"])
        self.assertIn(ghost_id, activity.wa_fixed())
        self.assertEqual(activity.failed_deliveries(run_id=7), [])
        ev = next(e for e in activity.overview("2000-01-01", "2100-01-01")["events"] if e["ref"]["id"] == ghost_id
                  and e["ref"]["source"] == "whatsapp")
        self.assertEqual(ev["status"], "fixed")
        self.assertNotIn("rerun", ev)


if __name__ == "__main__":
    unittest.main()
