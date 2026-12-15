"""
WhatsApp: Chimera doesn't close the browser while a report is still uploading. Real browser against the stand-in
WhatsApp Web page (tests/fake_whatsapp.py), where — as in the real one — a message only arrives once its upload
has finished, so closing early would lose it.

  * a slow upload (longer than the per-message wait) still arrives: before closing, Chimera reopens every chat it
    sent to and keeps WhatsApp open until none shows the clock; the delivery is then recorded as sent;
  * if an upload doesn't move at all for the whole wait, the delivery is marked "pending" and WhatsApp is opened
    again later to finish it (nothing is resent).
Made-up chats and images only.  Run:  py -m unittest tests.test_wa_upload_wait -v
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
import browser_timeouts as BT  # noqa: E402
import report_pipeline  # noqa: E402
import whatsapp_sender as W  # noqa: E402
from fake_whatsapp import FakeWhatsApp  # noqa: E402

try:
    import playwright.async_api  # noqa: F401
    HAVE_PW = True
except Exception:
    HAVE_PW = False

RUN = {"id": 8, "status": "success", "report_date": "2026-12-11",
       "summary": {"reports": [{"kind": "sku", "label": "SKU Report", "ok": True, "outputs": [{"style": "classic"}]}]}}
FAST_WAITS = {"wait_factor": 1.0, "page_timeout_seconds": 60, "timeout_retries": 0, "wa_upload_wait_s": 4}


def _png(path):
    from PIL import Image
    Image.new("RGB", (40, 30), (30, 30, 200)).save(path)
    return path


@unittest.skipUnless(HAVE_PW, "Playwright not installed")
class UploadWaitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        AS.init_schema()
        report_pipeline.init_schema()
        W.init_schema()
        AS.save_automation_settings({"wa_attempts": "1", "wa_show_browser": "0"})
        folder = tempfile.mkdtemp()
        cls.files = [_png(os.path.join(folder, f"sku_{i}.png")) for i in (1, 2)]

    def _plan(self, run, rules=None):
        return [{"rule_id": r["id"], "chat_name": r["chat_name"], "pre_message": "", "pdfs": [], "files": self.files,
                 "batches": [{"kind": "sku", "label": "SKU Report", "files": self.files, "pages": [1, 2],
                              "caption": "SKU Report"}], "send_as": "images", "orientation": "portrait",
                 "pages": [1, 2], "caption": "SKU Report", "rule_kinds": ["sku"], "rule_groups": ["*"]} for r in rules]

    def _deliver(self, wa, chats, final_idle):
        deadline = time.time() + 180                 # another test's WhatsApp task may still be closing
        while W.WA.snapshot().get("active") and time.time() < deadline:
            time.sleep(1)
        rules = [{"id": i + 1, "chat_name": c, "kinds": ["sku"], "groups": ["*"], "enabled": 1} for i, c in enumerate(chats)]
        later = []
        with mock.patch.object(W, "WA_URL", wa.url), mock.patch.object(report_pipeline, "get_run", lambda rid: RUN), \
                mock.patch.object(W, "daily_rules", lambda enabled_only=True: rules), \
                mock.patch.object(W, "plan_delivery", self._plan), \
                mock.patch.object(BT, "settings", lambda fresh=False: FAST_WAITS), \
                mock.patch.object(W, "FINAL_IDLE_MIN_S", final_idle), \
                mock.patch.object(W, "_schedule_finish", lambda chats, run_id=None, tries=1: later.append((chats, run_id))):
            r = W.deliver_run(8, wait=True)
        return r, later

    def _row(self, chat):
        c = db.get_connection()
        r = c.execute("SELECT status, message FROM wa_deliveries WHERE chat_name=? ORDER BY id DESC LIMIT 1", (chat,)).fetchone()
        c.close()
        return r

    def test_slow_upload_is_waited_for(self):
        wa = FakeWhatsApp(chats=["Fast Chat", "Slow Group"], recent=["Fast Chat", "Slow Group"], slow={"Slow Group": 15})
        try:
            t0 = time.time()
            r, later = self._deliver(wa, ["Slow Group", "Fast Chat"], final_idle=60)
            self.assertGreaterEqual(time.time() - t0, 14, r)       # stayed open for the slow upload
        finally:
            wa.stop()
        self.assertEqual(sorted(os.path.basename(f) for f in wa.files_for("Slow Group")), ["sku_1.png", "sku_2.png"])
        self.assertEqual(len(wa.files_for("Fast Chat")), 2)
        self.assertEqual(later, [])                                # nothing left for later
        st, msg = self._row("Slow Group")
        self.assertEqual(st, "sent")
        self.assertIn("finished uploading before WhatsApp closed", msg)
        self.assertEqual((r["sent"], r["failed"], r["pending"]), (2, 0, 0), r)

    def test_clock_in_chat_list_keeps_whatsapp_open(self):
        # An earlier message to "Old Group" is still uploading (only the chat-list clock shows it); Chimera sends
        # to "Fast Chat" and must not close WhatsApp until the Old Group message has gone too.
        wa = FakeWhatsApp(chats=["Fast Chat", "Old Group"], recent=["Old Group", "Fast Chat"], queued={"Old Group": 18})
        try:
            t0 = time.time()
            r, later = self._deliver(wa, ["Fast Chat"], final_idle=60)
            self.assertGreaterEqual(time.time() - t0, 15, r)
        finally:
            wa.stop()
        self.assertEqual(wa.files_for("Old Group"), ["earlier.png"])   # it arrived before WhatsApp closed
        self.assertEqual(len(wa.files_for("Fast Chat")), 2)
        self.assertEqual(later, [])

    def test_stuck_upload_is_left_pending_and_finished_later(self):
        wa = FakeWhatsApp(chats=["Stuck Group"], recent=["Stuck Group"], slow={"Stuck Group": 600})
        try:
            r, later = self._deliver(wa, ["Stuck Group"], final_idle=3)
        finally:
            wa.stop()
        self.assertEqual(wa.files_for("Stuck Group"), [])            # never arrived while we watched
        self.assertEqual(later, [(["Stuck Group"], 8)])              # WhatsApp is opened again later
        st, msg = self._row("Stuck Group")
        self.assertEqual(st, "pending")
        self.assertIn("opened again", msg)


class FinishLaterTest(unittest.TestCase):
    def test_reopens_hidden_and_marks_sent_when_done(self):
        calls = []

        async def fake_finish(page):
            return {"pending": [], "failed": []}

        def fake_run(action, headless, fn):
            import asyncio
            calls.append((action, headless))
            return asyncio.run(fn(None))
        deadline = time.time() + 180                 # another test's WhatsApp task may still be closing
        while W.WA.snapshot().get("active") and time.time() < deadline:
            time.sleep(1)
        db.init_db()
        W.init_schema()
        W._log_delivery(9, "Later Group", 2, "pending", "Still uploading.")
        with mock.patch.object(W, "FINISH_RETRY_S", 0.05), mock.patch.object(W, "_run", fake_run), \
                mock.patch.object(W, "_finish_sending", fake_finish):
            W._schedule_finish(["Later Group"], 9)
            time.sleep(0.6)
        self.assertEqual(calls, [("finish", True)])                 # hidden browser, its own WhatsApp task
        c = db.get_connection()
        st, msg = c.execute("SELECT status, message FROM wa_deliveries WHERE chat_name='Later Group'").fetchone()
        c.close()
        self.assertEqual(st, "sent")
        self.assertIn("opened again", msg)
        W.WA.finish({"ok": True, "message": "done"})


if __name__ == "__main__":
    unittest.main()
