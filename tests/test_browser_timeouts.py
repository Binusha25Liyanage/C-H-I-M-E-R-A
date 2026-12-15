"""
Wait times (Settings › Network & Data): every browser wait is scaled by "Wait longer", page loads never wait less
than "Page load at least", and a WAIT that runs out is tried again (twice as long) — a click never is.
Real browser; skipped without Playwright.
Run:  py -m unittest tests.test_browser_timeouts -v
"""

import asyncio
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "backend"))

_TMP_HOME = tempfile.mkdtemp()
os.environ["HOME"] = _TMP_HOME
os.environ["USERPROFILE"] = _TMP_HOME

import db  # noqa: E402
db.APP_DATA_DIR = os.path.join(_TMP_HOME, "Chimera", "data")
db.DB_PATH = os.path.join(db.APP_DATA_DIR, "chimera.db")
import automation_store as AS  # noqa: E402
import browser_timeouts as BT  # noqa: E402

try:
    from playwright.async_api import async_playwright
    HAVE_PW = True
except Exception:
    HAVE_PW = False

LATE = "<div id='x'>x</div><script>setTimeout(() => { const d = document.createElement('p'); d.id = 'late'; " \
       "d.textContent = 'here'; document.body.appendChild(d); }, 1500);</script>"


def setw(**kw):
    ok, msg = AS.save_automation_settings({k: str(v) for k, v in kw.items()})
    assert ok, msg
    BT.settings(fresh=True)


class SettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        AS.init_schema()

    def test_scaling(self):
        setw(wait_factor=2, page_timeout_seconds=90, timeout_retries=1)
        self.assertEqual(BT.scaled("click", 6000), 12000)
        self.assertEqual(BT.scaled("goto", 10000), 90000)          # page loads: at least 90 s
        self.assertEqual(BT.scaled("goto", 120000), 240000)
        self.assertEqual(BT.scaled("wait_for_load_state", 8000), 16000)   # "has the page gone quiet?": no 90 s floor
        self.assertEqual(BT.scaled("click", 0), 0)                  # 0 = wait forever, left alone
        self.assertEqual(BT.ms(8000), 16000)
        self.assertIn("wait ×2", BT.describe())
        setw(wait_factor=1, page_timeout_seconds=60, timeout_retries=1)

    def test_limits(self):
        self.assertFalse(AS.save_automation_settings({"wait_factor": "5"})[0])
        self.assertFalse(AS.save_automation_settings({"wait_factor": "0.5"})[0])
        self.assertFalse(AS.save_automation_settings({"wa_upload_wait_s": "30"})[0])
        self.assertFalse(AS.save_automation_settings({"wa_attempts": "9"})[0])
        self.assertFalse(AS.save_automation_settings({"timeout_retries": "7"})[0])
        self.assertTrue(AS.save_automation_settings({"wait_factor": "1.5", "wa_upload_wait_s": "600", "wa_attempts": "4"})[0])
        self.assertEqual(AS.get_automation_settings()["wait_factor"], "1.5")
        setw(wait_factor=1, wa_attempts=3, wa_upload_wait_s=300)


@unittest.skipUnless(HAVE_PW, "Playwright not installed")
class BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        AS.init_schema()
        BT.install()

    def _go(self, body):
        async def main():
            async with async_playwright() as p:
                b = await p.chromium.launch(headless=True)
                try:
                    page = await b.new_page()
                    return await body(page)
                finally:
                    await b.close()
        return asyncio.run(main())

    def test_wait_longer_lets_a_slow_element_appear(self):
        setw(wait_factor=2, timeout_retries=0)

        async def body(page):
            await page.set_content(LATE)
            await page.locator("#late").wait_for(timeout=1000)       # 1 s asked × 2 = 2 s > 1.5 s
            return await page.inner_text("#late")
        self.assertEqual(self._go(body), "here")

    def test_a_slow_page_load_is_tried_again(self):
        setw(wait_factor=1, timeout_retries=1, page_timeout_seconds=15)
        notes = []
        BT.set_logger(lambda m, lvl: notes.append(m))
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Slow(BaseHTTPRequestHandler):           # answers after 16 s: past the 15 s page-load wait
            def log_message(self, *a):
                pass

            def do_GET(self):
                time.sleep(16)
                b = b"<p id='ok'>loaded</p>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        async def body(page):
            await page.goto(f"http://127.0.0.1:{srv.server_address[1]}/", timeout=5000)   # 5 s asked, 15 s at least
            return await page.inner_text("#ok")
        try:
            self.assertEqual(self._go(body), "loaded")
        finally:
            srv.shutdown()
            BT.set_logger(None)
            setw(page_timeout_seconds=60)
        self.assertTrue(any("trying again" in n for n in notes), notes)

    def test_a_check_for_something_is_not_retried(self):
        setw(wait_factor=1, timeout_retries=3)        # "is the login form there?" must stay quick when it isn't

        async def body(page):
            await page.set_content("<p>no form</p>")
            t = time.time()
            try:
                await page.locator("input[type=password]").wait_for(state="visible", timeout=700)
            except Exception:
                pass
            return time.time() - t
        self.assertLess(self._go(body), 2.5)

    def test_without_retries_it_times_out(self):
        setw(wait_factor=1, timeout_retries=1)

        async def body(page):
            await page.set_content(LATE)
            try:
                await page.locator("#late").wait_for(timeout=500)
            except Exception as e:
                return type(e).__name__
            return "no timeout"
        self.assertEqual(self._go(body), "TimeoutError")

    def test_a_click_is_never_retried(self):
        setw(wait_factor=1, timeout_retries=3)

        async def body(page):
            await page.set_content("<p>nothing to click</p>")
            t = time.time()
            try:
                await page.locator("#missing").click(timeout=700)
            except Exception:
                pass
            return time.time() - t
        self.assertLess(self._go(body), 2.5)                          # one 0.7 s wait, not 0.7 + 1.4 + 2.8 + 5.6

    def test_waits_without_a_timeout_keep_working(self):
        setw(wait_factor=1.5, timeout_retries=0)

        async def body(page):
            await page.set_content(LATE)
            async with page.expect_console_message() as m:          # a sync helper that takes a timeout
                await page.evaluate("console.log('hello')")
            await page.locator("#late").wait_for()                   # page default, scaled
            return (await m.value).text
        self.assertEqual(self._go(body), "hello")
        setw(wait_factor=1, timeout_retries=1)


if __name__ == "__main__":
    unittest.main()
