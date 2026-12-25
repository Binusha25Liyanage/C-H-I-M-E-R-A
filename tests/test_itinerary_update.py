"""
Itinerary Update (Route wise Target Planner sheets -> SR itineraries in SFA):
  * reading: the Excel template round trip; a Claude API answer (mocked — no network) with a fenced reply;
    routes matched by code / name (misspellings, 'to', spacing), unknown routes and routes on a Sunday marked
    for checking, poya days and written holidays; the month template proposed from the sheets;
  * review: a plan can't be approved until every written route has an SFA route and the distributor is set;
  * SFA, in a real browser against stand-in pages (tests/fake_itinerary_sfa.py, modelled on the screenshots):
      - dry run: everything filled in, nothing saved;
      - for real: the missing month template is created (with the poya day), the itinerary saved with each day's
        type and route, then approved in Itinerary Approval;
      - the same rep and month again: SFA already has it -> nothing added, the run says so.
Made-up distributors, reps and routes only.
Run:  py -m unittest tests.test_itinerary_update -v
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import date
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
import outlet_store as OS  # noqa: E402
import sequence_store as SS  # noqa: E402
import sfa_config  # noqa: E402
import itinerary_planner as IP  # noqa: E402
import itinerary_update as IU  # noqa: E402

try:
    import playwright.async_api  # noqa: F401
    HAVE_PW = True
except Exception:
    HAVE_PW = False

TERR = "Test Territory"
ROUTES = [{"code": "TR001", "name": "Sample Town", "territory": TERR},
          {"code": "TR002", "name": "River Road to Hill Side", "territory": TERR},
          {"code": "TR003", "name": "Old Market Junction", "territory": TERR},
          {"code": "OT001", "name": "Sample Town", "territory": "Other Territory"}]


def setup_db():
    db.init_db()
    AS.init_schema()
    OS.init_schema()
    SS.init_schema()
    IP.init_schema()
    SS.apply_routes([dict(r) for r in ROUTES], complete=True)
    OS.add_territory(TERR)


def fresh():
    conn = db.get_connection()
    for t in ("ip_plans", "ip_days", "ip_templates", "ip_runs"):
        conn.execute(f"DELETE FROM {t}")
    conn.commit()
    conn.close()


class ReadingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        setup_db()

    def setUp(self):
        fresh()

    def test_matching(self):
        routes = IP.routes_for(TERR)
        self.assertEqual(len(routes), 3)
        self.assertEqual(IP.match_route("", "tr002", "", routes)[1], "code")
        hit, how, _s = IP.match_route("Sampel  town", "", "", routes)
        self.assertEqual((hit["code"], how), ("TR001", "sure"))
        hit, how, _s = IP.match_route("River rd Hill side", "", "", routes)
        self.assertEqual(hit["code"], "TR002")
        self.assertEqual(IP.match_route("Somewhere Else", "", "", routes)[1], "none")
        self.assertEqual(IP.match_territory("test teritory")[0], TERR)
        self.assertEqual(IP.parse_month("December/26"), (2026, 12))
        self.assertEqual(IP.parse_month("Jan-2027"), (2027, 1))

    def test_plan_from_reading(self):
        reading = {"month_text": "February/27", "territory": "Test teritory", "rep": "A.B. Writer", "distributor": "Writer Dist",
                   "days": [{"day": 1, "route": "Sample Town"}, {"day": 2, "route": "River road hill side"},
                            {"day": 3, "route": "Unknown Place"}, {"day": 5, "route": "", "note": "Mercantile Holiday"},
                            {"day": 7, "route": "Sample Town"},                       # 7 Feb 2027 is a Sunday
                            {"day": 12, "route": "Poya Day"}, {"day": 13, "route": "Old market jnc"}],
                   "warnings": ["Day 13 is hard to read."]}
        pid = IP.build_plan(reading, "sheet.jpg", reader="claude")
        p = IP.get_plan(pid)
        d = {x["day"]: x for x in p["days"]}
        self.assertEqual(len(p["days"]), 28)
        self.assertEqual(p["territory"], TERR)
        self.assertEqual((d[1]["route_code"], d[1]["match"]), ("TR001", "sure"))
        self.assertEqual(d[2]["route_code"], "TR002")
        self.assertEqual((d[3]["route"], d[3]["match"]), ("", "none"))
        self.assertEqual(d[5]["day_type"], "H")
        self.assertEqual(d[7]["day_type"], "WD")
        self.assertIn("Sunday", d[7]["check_msg"])
        self.assertEqual(d[12]["day_type"], "PD")
        self.assertEqual(d[14]["day_type"], "H")                                     # a Sunday with nothing on it
        self.assertEqual(d[13]["route_code"], "TR003")
        self.assertIn("Day 13 is hard to read.", p["warnings"])
        probs = IP.problems(p)
        self.assertTrue(any("day 3" in x for x in probs), probs)                     # unknown route
        self.assertTrue(any("distributor" in x for x in probs), probs)
        self.assertFalse(IP.approve(pid)[0])
        ok, _m = IP.update_plan(pid, {"distributor": "Test Distributor",
                                      "days": [{"day": 3, "day_type": "WD", "route_code": "TR003", "changed": True}]})
        self.assertTrue(ok)
        self.assertTrue(IP.approve(pid)[0])
        self.assertEqual(IP.get_plan(pid)["status"], "approved")
        IP.update_plan(pid, {"days": [{"day": 4, "day_type": "H", "route_code": ""}]})  # a change -> check again
        self.assertEqual(IP.get_plan(pid)["status"], "review")
        tpl = IP.get_template(2027, 2)
        self.assertEqual(tpl["days"][12], "PD")
        self.assertEqual(tpl["days"][7], "H")                                        # Sunday stays a holiday
        self.assertEqual(tpl["days"][1], "WD")

    def test_excel_template_round_trip(self):
        import openpyxl
        path = os.path.join(_TMP_HOME, "planner.xlsx")
        IP.make_template(path, 2027, 3, TERR, "Test Rep", "Test Distributor")
        wb = openpyxl.load_workbook(path)
        ws = wb.active
        ws["C9"] = "TR002"                    # 1 March
        ws["D10"] = "Sample Town"             # 2 March
        ws["D11"] = "Poya Day"                # 3 March
        wb.save(path)
        res = IP.add_files([path])
        self.assertTrue(res[0]["ok"], res)
        p = IP.get_plan(res[0]["plan_ids"][0])
        d = {x["day"]: x for x in p["days"]}
        self.assertEqual((p["year"], p["month"], p["territory"], p["reader"]), (2027, 3, TERR, "excel"))
        self.assertEqual(d[1]["route_code"], "TR002")
        self.assertEqual(d[2]["route_code"], "TR001")
        self.assertEqual(d[3]["day_type"], "PD")
        again = IP.add_files([path])                                                # same file: not added twice
        self.assertFalse(again[0]["ok"])

    def test_claude_reader_is_mocked(self):
        img = os.path.join(_TMP_HOME, "sheet.png")
        from PIL import Image
        Image.new("RGB", (60, 80), (255, 255, 255)).save(img)
        reply = "```json\n" + json.dumps({"planners": [{"month_text": "April/27", "year": 2027, "month": 4,
                                                      "territory": TERR, "rep": "x", "distributor": "y",
                                                      "days": [{"day": 1, "route": "Sample Town", "sfa_route": "Sample Town"}],
                                                      "warnings": []}]}) + "\n```"
        self.assertFalse(IP.add_files([img])[0]["ok"])                              # no API key yet
        IP.save_key("sk-ant-test-key")
        try:
            with mock.patch.object(IP, "_ask_claude", return_value=reply) as ask:
                res = IP.add_files([img])
            self.assertTrue(res[0]["ok"], res)
            block, prompt = ask.call_args[0][0], ask.call_args[0][1]
            self.assertEqual(block["type"], "image")
            self.assertIn("Test Territory: ", prompt)                                # known routes help the reading
            p = IP.get_plan(res[0]["plan_ids"][0])
            self.assertEqual((p["month"], p["reader"], p["days"][0]["route_code"]), (4, "claude", "TR001"))
            self.assertFalse(os.path.abspath(IP.KEY_PATH).startswith(os.path.abspath(os.path.join(HERE, ".."))))
        finally:
            IP.save_key("")


class GeminiReaderTest(unittest.TestCase):
    """Gemini, with Google's answers simulated (no network): picks the newest Flash model, moves on when a model
    isn't in the key's free tier, keeps both keys side by side."""

    @classmethod
    def setUpClass(cls):
        setup_db()

    def setUp(self):
        fresh()
        IP._GEMINI_CACHE.update(key="", models=[], at=0.0)

    @staticmethod
    def _http_error(code, message):
        import io
        import urllib.error
        body = json.dumps({"error": {"code": code, "message": message, "status": "RESOURCE_EXHAUSTED"}}).encode()
        return urllib.error.HTTPError("https://x", code, message, {}, io.BytesIO(body))

    def test_keys_side_by_side(self):
        try:
            self.assertTrue(IP.save_key("sk-ant-claude-key", "claude")[0])
            self.assertTrue(IP.save_key("AIzaSyTestKeyForGeminiOnly-1234567890", "gemini")[0])
            self.assertEqual(IP.api_key("claude"), "sk-ant-claude-key")
            self.assertTrue(IP.api_key("gemini").startswith("AIza"))
            self.assertFalse(IP.save_key("short", "gemini")[0])
        finally:
            IP.save_key("", "claude")
            IP.save_key("", "gemini")

    def test_reads_with_the_next_free_model(self):
        img = os.path.join(_TMP_HOME, "gsheet.png")
        from PIL import Image
        Image.new("RGB", (60, 80), (255, 255, 255)).save(img)
        models = {"models": [
            {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.7-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.8-flash-tts", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.1-pro", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/text-embedding-9", "supportedGenerationMethods": ["embedContent"]}]}
        reading = {"planners": [{"year": 2027, "month": 5, "territory": TERR, "days": [{"day": 3, "route": "Old Market Junction"}]}]}
        calls = []

        def fake(method, path, key, body=None, timeout=240):
            calls.append(path)
            if method == "GET":
                return models
            if path.startswith("models/gemini-3.8-flash:"):
                raise self._http_error(429, "Quota exceeded for metric: generate_content_free_tier_requests, limit: 0")
            self.assertEqual(body["contents"][0]["parts"][0]["inline_data"]["mime_type"], "image/jpeg")
            return {"candidates": [{"content": {"parts": [{"text": json.dumps(reading)}]}}]}

        self.assertFalse(IP.add_files([img], reader="gemini")[0]["ok"])               # no Gemini key yet
        IP.save_key("AIzaSyTestKeyForGeminiOnly-1234567890", "gemini")
        try:
            with mock.patch.object(IP, "_gemini_call", side_effect=fake):
                self.assertEqual(IP.gemini_models("AIzaSyTestKeyForGeminiOnly-1234567890"),
                                 ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.5-flash-lite"])
                res = IP.add_files([img], reader="gemini")
            self.assertTrue(res[0]["ok"], res)
            self.assertIn("models/gemini-3.7-flash:generateContent", calls)          # 3.8 isn't free: next one
            p = IP.get_plan(res[0]["plan_ids"][0])
            self.assertEqual((p["reader"], p["month"]), ("gemini", 5))
            self.assertEqual(next(d for d in p["days"] if d["day"] == 3)["route_code"], "TR003")
        finally:
            IP.save_key("", "gemini")


@unittest.skipUnless(HAVE_PW, "Playwright not installed")
class SfaBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        setup_db()
        import fake_itinerary_sfa as F
        cls.sfa = F.FakeItinerarySFA(
            {"Test Distributor": {"territory": TERR, "reps": ["Test Rep"],
                                  "routes": [r["name"] for r in ROUTES if r["territory"] == TERR]},
             "Other Distributor": {"territory": "Other Territory", "reps": ["Other Rep"], "routes": ["Sample Town"]}},
            templates={"2027-1": {d: ("H" if date(2027, 1, d).weekday() == 6 else "WD") for d in range(1, 32)}})
        os.makedirs(sfa_config.CONFIG_DIR, exist_ok=True)
        with open(sfa_config.CONFIG_PATH, "w") as f:
            json.dump({"login_url": cls.sfa.url + "/login", "username": "tester", "password": "secret",
                       "browser": "chrome"}, f)
        u = cls.sfa.url
        AS.save_automation_settings({"side_by_side": "0", "headless": "1", "ou_itinerary_url": u + "/it/month-itinerary",
                                     "ip_template_url": u + "/it/month-template",
                                     "ip_template_create_url": u + "/it/month-template/create",
                                     "ip_create_url": u + "/it/month-itinerary/create",
                                     "ip_approval_url": u + "/it/Itinerary/Approval/index"})

    @classmethod
    def tearDownClass(cls):
        cls.sfa.stop()

    def setUp(self):
        fresh()

    def _plan(self, month, days):
        pid = IP.build_plan({"year": 2027, "month": month, "territory": TERR, "distributor": "Test Distributor",
                             "days": days}, f"sheet_{month}.xlsx", reader="excel")
        IP.update_plan(pid, {"distributor": "Test Distributor"})
        ok, msg = IP.approve(pid)
        self.assertTrue(ok, msg)
        return pid

    def test_1_dry_run_saves_nothing(self):
        pid = self._plan(1, [{"day": 4, "route": "Sample Town"}, {"day": 5, "route": "River Road to Hill Side"},
                             {"day": 6, "route": "", "note": "Holiday"}])
        res = IU.run(dry_run=True)
        self.assertTrue(res["ok"], (res, IU.log_text()))
        p = IP.get_plan(pid, days=False)
        self.assertEqual(p["status"], "dry_run", p["message"])
        self.assertEqual(p["rep"], "Test Rep")                                        # the only rep SFA offers
        self.assertEqual(self.sfa.saves, [])
        self.assertEqual(IP.get_template(2027, 1)["sfa_state"], "exists")             # January's was already there

    def test_2_for_real_template_itinerary_and_approval(self):
        pid = self._plan(2, [{"day": 1, "route": "Sample Town"}, {"day": 2, "route": "River Road to Hill Side"},
                             {"day": 3, "route": "Old Market Junction"}, {"day": 5, "route": "", "note": "Holiday"},
                             {"day": 12, "route": "Poya Day"}])
        res = IU.run(dry_run=False)
        self.assertTrue(res["ok"], (res, IU.log_text()))
        self.assertEqual(self.sfa.template_saves[-1]["month"], 2)                    # February's template made
        tpl = self.sfa.state["templates"]["2027-2"]
        self.assertEqual((tpl[12], tpl[7], tpl[1]), ("PD", "H", "WD"))
        it = self.sfa.saves[-1]
        self.assertEqual((it["distributor"], it["rep"], it["year"], it["month"]), ("Test Distributor", "Test Rep", 2027, 2))
        self.assertEqual(it["days"][1], ["WD", "Sample Town"])
        self.assertEqual(it["days"][2], ["WD", "River Road to Hill Side"])
        self.assertEqual(it["days"][3], ["WD", "Old Market Junction"])
        self.assertEqual(it["days"][5][0], "H")                                      # switched from the template's WD
        self.assertEqual(it["days"][12][0], "PD")
        self.assertEqual(it["days"][7][0], "H")
        self.assertEqual(it["status"], "APPROVED")
        p = IP.get_plan(pid, days=False)
        self.assertEqual((p["status"], p["sfa_approved"]), ("saved", 1), p["message"])

        # the same rep and month again: SFA already has it -> not added twice
        pid2 = self._plan(2, [{"day": 1, "route": "Sample Town"}, {"day": 4, "route": "Old Market Junction"}])
        n = len(self.sfa.saves)
        res = IU.run(dry_run=False)
        self.assertTrue(res["ok"], (res, IU.log_text()))
        self.assertEqual(len(self.sfa.saves), n)
        p2 = IP.get_plan(pid2, days=False)
        self.assertEqual(p2["status"], "exists", p2["message"])
        self.assertIn("already has February 2027", p2["message"])
        self.assertIn("day 4", p2["message"])                                         # empty in SFA, on the sheet
        self.assertTrue(any(x["day"] == 2 for x in p2["sfa_extra"]))                  # in SFA, not on the sheet


if __name__ == "__main__":
    unittest.main()
