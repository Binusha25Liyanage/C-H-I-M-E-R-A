"""
Bill Cancellation (WhatsApp cancel requests -> SFA invoice delivery returns -> a reaction on the photo):
  * reading: invoice numbers, cancel words / odd spellings, WhatsApp's copy headers and date chips (day / month order),
    the sender of a group bubble without a name, a photo's caption + the sender's next message, what a read photo
    becomes (ready / approval / unreadable / not an invoice / the same invoice twice);
  * in a real browser against stand-ins built like the real pages (tests/fake_wa_groups.py, tests/fake_invoice_sfa.py):
      - dry run: today's photos found, read (the reader is mocked — no network), filled in SFA, nothing saved, no
        reaction, no reply;
      - for real: the invoice with "cancal" is cancelled (Whole Invoice Based / Wrong Billing), checked on View
        Invoices (Whole Return) and the photo gets 👍; the one SFA doesn't have gets the "please sync" reply once and
        is tagged; the one a trusted colleague reacted to is left alone; the odd wording waits for approval; the
        unreadable number waits for typing; yesterday's photo isn't touched by the automatic (today only) run;
      - approving + typing a number, then a manual run of just those, cancels them and reacts;
      - Find requests for yesterday (one group) lists yesterday's photo only.
Made-up groups, people, invoices and territories only.
Run:  py -m unittest tests.test_bill_cancel -v
"""

import base64
import hashlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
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
import sfa_config  # noqa: E402
import sfa_store  # noqa: E402
import whatsapp_sender as W  # noqa: E402
import bill_cancel_store as BS  # noqa: E402
import bill_cancel_wa as BW  # noqa: E402
import bill_cancel as BC  # noqa: E402

try:
    import playwright.async_api  # noqa: F401
    HAVE_PW = True
except Exception:
    HAVE_PW = False

TODAY = date.today()
YDAY = TODAY - timedelta(days=1)
GROUP = "Sales Test Group"


def setup_db():
    db.init_db()
    AS.init_schema()
    W.init_schema()
    sfa_store.init_schema() if hasattr(sfa_store, "init_schema") else None
    BS.init_schema()


def fresh():
    conn = db.get_connection()
    for t in ("bc_requests", "bc_messages", "bc_runs", "bc_settings"):
        conn.execute(f"DELETE FROM {t}")
    conn.commit()
    conn.close()


class ReadingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        setup_db()

    def setUp(self):
        fresh()

    def test_invoice_numbers(self):
        self.assertEqual(BS.norm_invoice(" inv/1000/496/80/495/001238 "), "INV/1000/496/80/495/001238")
        self.assertEqual(BS.norm_invoice("INV / 1000 / 4 / 8 / 9 / 12"), "INV/1000/4/8/9/12")
        self.assertEqual(BS.norm_invoice("INV/1000/4?6/80/495/001238"), "")
        self.assertEqual(BS.norm_invoice("SO/1000/1/2/3/4"), "")
        # every invoice type, whatever its number looks like (e.g. SMMT / modern trade)
        self.assertEqual(BS.norm_invoice("smmt/inv/1000/506/38/505/00003"), "SMMT/INV/1000/506/38/505/00003")
        import screen_text as SCR
        self.assertEqual(SCR.invoice_in("SMMT / INV / 1000/506/38/505/0OOO2")[0], "SMMT/INV/1000/506/38/505/00002")
        self.assertEqual(SCR.invoice_in("Invoice No: INV/1000/164/20/77/005009")[0], "INV/1000/164/20/77/005009")

    def test_cancel_words(self):
        words = BS.DEFAULTS["cancel_words"]
        self.assertEqual(BS.cancel_word_in("Plz cancal this bill Testville", words), "cancal")
        self.assertEqual(BS.cancel_word_in("Please CANCEL this", words), "cancel")
        self.assertEqual(BS.cancel_word_in("cancelled already?", words), "cancel")
        self.assertEqual(BS.cancel_word_in("pls remov this", words), "")
        self.assertEqual(BS.cancel_word_in("මේ බිල කැන්සල් කරන්න", words), "කැන්සල්")
        self.assertIn("cansl", BS.odd_words("pls cansl this", words))

    def test_whatsapp_dates(self):
        t = date(2026, 12, 25)
        self.assertEqual(BW.parse_pre("[13:01, 25/12/2026] Mr. Silva: ", t), ("13:01", t, "Mr. Silva"))
        self.assertEqual(BW.parse_pre("[1:05 pm, 12/25/2026] A: ", t)[:2], ("13:05", t))
        self.assertEqual(BW.parse_date_text("03/12/2026", t), date(2026, 12, 3))     # Dec 3 (Mar 12 is also past: latest)
        self.assertEqual(BW.parse_date_text("12/03/2026", t), date(2026, 12, 3))     # Mar 12 or Dec 3 -> the latest past
        self.assertEqual(BW.parse_date_text("December 20, 2026", t), date(2026, 12, 20))
        self.assertEqual(BW.chip_date("YESTERDAY", t), date(2026, 12, 24))
        self.assertEqual(BW.chip_date("MONDAY", t), date(2026, 12, 21))             # 25 Dec 2026 is a Friday

    def test_group_bubbles_and_captions(self):
        rows = [{"kind": "chip", "text": "TODAY"},
                {"kind": "msg", "id": "false_g_A1_94771111111@c.us", "member": "94771111111@c.us", "name": "Mr. Silva",
                 "phone": "+94 77 111 1111", "pre": "", "text": "", "img": "i1", "time": "13:00"},
                {"kind": "msg", "id": "false_g_A2_94771111111@c.us", "member": "94771111111@c.us", "name": "", "phone": "",
                 "pre": "[13:01, 25/12/2026] Mr. Silva: ", "text": "Plz cancal this bill Testville", "img": "", "time": "13:01"},
                {"kind": "msg", "id": "false_g_B1_94772222222@c.us", "member": "94772222222@c.us", "name": "", "phone": "",
                 "pre": "", "text": "", "img": "i2", "time": "13:02"}]
        msgs = BW.assign_dates(rows, date(2026, 12, 25))
        self.assertEqual([m["day"] for m in msgs], ["2026-12-25"] * 3)
        self.assertEqual(msgs[1]["sender"], "Mr. Silva")
        self.assertEqual(msgs[2]["sender"], "+94772222222")                # no name shown: the member's number
        caps = BC._pair_captions(msgs)
        self.assertEqual(caps["false_g_A1_94771111111@c.us"], "Plz cancal this bill Testville")
        self.assertEqual(caps["false_g_B1_94772222222@c.us"], "")

    def test_what_a_read_photo_becomes(self):
        bs = {**BS.settings(), "every_photo": False}
        terr = ["Testville", "Sample Town"]
        r = {"id": 0, "caption": "Plz cancal this bill Testville"}
        out = BC.classify(r, {"is_invoice": True, "invoice_no": "INV/1/2/3/4/5", "sure": True, "net_amount": "100.00"}, bs, terr)
        self.assertEqual((out["status"], out["territory_text"], out["cancel_word"]), ("ready", "Testville", "cancal"))
        out = BC.classify({"id": 0, "caption": "pls remov this"}, {"is_invoice": True, "invoice_no": "INV/1/2/3/4/6", "sure": True}, bs, terr)
        self.assertEqual(out["status"], "approval")
        self.assertIn("remov", out["reason"])
        out = BC.classify(r, {"is_invoice": True, "invoice_no": "INV/1/2/3/4/?", "sure": False}, bs, terr)
        self.assertEqual((out["status"], out["invoice_read"]), ("unreadable", "INV/1/2/3/4/?"))
        out = BC.classify(r, {"is_invoice": False}, bs, terr)
        self.assertEqual(out["status"], "not_invoice")
        rid = BS.add({"msg_key": "x|1", "invoice_no": "INV/1/2/3/4/5", "status": "cancelled", "sender": "A", "msg_date": "2026-12-25"})
        out = BC.classify({"id": rid + 1, "caption": "cancel"}, {"is_invoice": True, "invoice_no": "INV/1/2/3/4/5", "sure": True}, bs, terr)
        self.assertEqual(out["status"], "already")

    def test_every_photo_is_a_request(self):
        """The default: groups only used for cancellations -> any readable invoice photo is ready, word or not."""
        bs = BS.settings()
        self.assertTrue(bs["every_photo"])
        out = BC.classify({"id": 0, "caption": ""}, {"is_invoice": True, "invoice_no": "INV/1000/164/20/77/005009", "sure": True}, bs, [])
        self.assertEqual(out["status"], "ready")
        out = BC.classify({"id": 0, "caption": "pls remov"}, {"is_invoice": True, "invoice_no": "INV/1000/164/20/77/005010", "sure": True}, bs, [])
        self.assertEqual(out["status"], "ready")
        out = BC.classify({"id": 0, "caption": ""}, {"is_invoice": True, "invoice_no": "INV/1000/164/20/??", "sure": False}, bs, [])
        self.assertEqual(out["status"], "unreadable")
        BS.save_settings({"every_photo": False})
        self.assertFalse(BS.settings()["every_photo"])
        BS.save_settings({"every_photo": True})

    def test_number_from_a_cropped_area(self):
        """✂ Read: what text recognition reads -> the invoice number, with the usual mix-ups fixed."""
        import screen_text as SCR
        cases = {"INVOICE NO   INV/1000/517/9/511/000039   ROUTE": "INV/1000/517/9/511/000039",
                 "INV/1000/5l5/28/514/OOO259": "INV/1000/515/28/514/000259",
                 "Invoice No: INV/1000/164/20/77/005009\nGross Amount: 3,408.00": "INV/1000/164/20/77/005009",
                 "INV / 1000 / 503 / 23 / 502 / 000860": "INV/1000/503/23/502/000860",
                 "1NV\\1000\\500\\64\\499\\001088": "INV/1000/500/64/499/001088",
                 "1000/517/9/511/000034": "INV/1000/517/9/511/000034"}
        for text, want in cases.items():
            self.assertEqual(SCR.invoice_in(text)[0], want, text)
        self.assertEqual(SCR.invoice_in("INVOICE DATE 2026-12-28"), ("", "INVOICE DATE 2026-12-28"))
        self.assertEqual(SCR.invoice_in(""), ("", ""))

    def test_windows_text_recognition_calls(self):
        """The Windows reader, with stand-ins for Windows' text recognition (this test machine isn't Windows)."""
        import asyncio
        import types
        import screen_text as SCR
        seen = {}

        class Op:                                   # a Windows async operation
            def __init__(self, v):
                self.v = v

            def __await__(self):
                yield from ()
                return self.v

        class Stream:
            def write_async(self, data):
                seen["bytes"] = len(data)
                return Op(len(data))

            def seek(self, n):
                seen["seek"] = n

        class Decoder:
            @staticmethod
            def create_async(stream):
                return Op(Decoder())

            def get_software_bitmap_async(self):
                return Op("bitmap")

        class Engine:
            @staticmethod
            def try_create_from_user_profile_languages():
                return Engine()

            def recognize_async(self, bmp):
                seen["bmp"] = bmp
                return Op(types.SimpleNamespace(lines=[types.SimpleNamespace(text="INVOICE NO"),
                                                       types.SimpleNamespace(text="INV/1000/517/9/511/000039")]))
        fake = (Engine, Decoder, types.SimpleNamespace(convert=lambda b, f: b + "-bgra"), types.SimpleNamespace(BGRA8=87),
                Stream, object, None)
        with mock.patch.object(SCR, "_winrt", return_value=fake), mock.patch.object(SCR.sys, "platform", "win32"):
            self.assertEqual(SCR.available(), (True, ""))
            text = asyncio.run(SCR.windows_ocr(_png((255, 255, 255), "x")))
        self.assertEqual(text, "INVOICE NO\nINV/1000/517/9/511/000039")
        self.assertEqual((seen["seek"], seen["bmp"]), (0, "bitmap-bgra"))
        # without the winrt packages, Windows PowerShell reads it (the user's PC where pip couldn't install them)
        ran = {}

        def fake_run(cmd, **kw):
            ran["cmd"] = cmd
            img = cmd[cmd.index("-Path") + 1]
            ran["png"] = open(img, "rb").read()[:4]
            return types.SimpleNamespace(returncode=0, stdout="INVOICE NO\r\nINV/1000/164/20/77/005059\r\n".encode(), stderr=b"")
        with mock.patch.object(SCR, "_winrt", return_value=None), mock.patch.object(SCR.sys, "platform", "win32"), \
             mock.patch.object(SCR, "_powershell", return_value="powershell.exe"), mock.patch.object(SCR.subprocess, "run", fake_run):
            self.assertEqual(SCR.available(), (True, ""))
            text = asyncio.run(SCR.windows_ocr(_png((255, 255, 255), "x")))
        self.assertEqual(text, "INVOICE NO\nINV/1000/164/20/77/005059")
        self.assertEqual(SCR.invoice_in(text)[0], "INV/1000/164/20/77/005059")
        self.assertEqual(ran["png"], b"\x89PNG")
        self.assertIn("-File", ran["cmd"])
        with mock.patch.object(SCR, "_winrt", return_value=None), mock.patch.object(SCR.sys, "platform", "win32"), \
             mock.patch.object(SCR, "_powershell", return_value=""):
            self.assertIn("can't be reached", SCR.available()[1])
        # a sideways photo: Windows reads nothing the first way round, the number once it's turned
        seen = []

        async def once(data):
            from PIL import Image
            seen.append(Image.open(io.BytesIO(data)).size)
            return "INV/1000/503/23/502/000918" if len(seen) == 2 else ""
        from PIL import Image
        tall = io.BytesIO(); Image.new("RGB", (40, 400), (255, 255, 255)).save(tall, "PNG")
        with mock.patch.object(SCR, "available", return_value=(True, "")), mock.patch.object(SCR, "_ocr_once", once):
            text = asyncio.run(SCR.windows_ocr(tall.getvalue()))
        self.assertEqual(SCR.invoice_in(text)[0], "INV/1000/503/23/502/000918")
        self.assertGreater(seen[0][0], seen[0][1])              # a tall box is tried turned on its side first

    def test_photo_without_date_takes_the_next_day(self):
        """A photo bubble with no copy header before any date chip gets the day of the message after it."""
        rows = [{"kind": "msg", "pre": None, "text": "", "img": "a"},
                {"kind": "msg", "pre": "[10:21, 28/12/2026] A: ", "text": "cancel"}]
        self.assertEqual([m["day"] for m in BW.assign_dates(rows, date(2026, 12, 28))], ["2026-12-28", "2026-12-28"])

    def test_typed_numbers_and_decisions(self):
        rid = BS.add({"msg_key": "g|1", "chat": GROUP, "data_id": "1", "msg_date": TODAY.isoformat(), "status": "unreadable",
                      "invoice_read": "INV/1/2/?/4/5"})
        ok, msg = BS.decide(rid, "approve", "INV/1/2")
        self.assertFalse(ok)
        ok, msg = BS.decide(rid, "approve", "INV/1/2/3/4/5")
        self.assertTrue(ok, msg)
        self.assertEqual(BS.get(rid)["status"], "approved")
        ok, msg, _ = BS.add_typed("INV/1/2/3/4/5", TODAY.isoformat())
        self.assertFalse(ok)                                               # already on the list
        ok, msg, nid = BS.add_typed("INV/9/9/9/9/9", TODAY.isoformat(), "Testville")
        self.assertTrue(ok)
        self.assertEqual([r["id"] for r in BS.to_cancel()], [rid, nid])

    def test_settings_validation(self):
        ok, _ = BS.save_settings({"chats": ["A", "a", " B "], "tag_days": "4", "dry_run": "0", "emoji": "✅"})
        self.assertTrue(ok)
        s = BS.settings()
        self.assertEqual((s["chats"], s["tag_days"], s["dry_run"], s["emoji"]), (["A", "B"], 4, False, "✅"))
        self.assertFalse(BS.save_settings({"reply_text": "  "})[0])
        self.assertFalse(BS.save_settings({"invoice_url": "lakmee"})[0])


def _png(color, label):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (800, 1000), color)
    ImageDraw.Draw(im).text((40, 40), label, fill=(0, 0, 0))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


@unittest.skipUnless(HAVE_PW, "Playwright not installed")
class BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        setup_db()
        import fake_invoice_sfa as FS
        import fake_wa_groups as FW
        t, y = TODAY.isoformat(), YDAY.isoformat()
        tdm, ydm = TODAY.strftime("%d/%m/%Y"), YDAY.strftime("%d/%m/%Y")
        cls.photos, cls.reads = {}, {}

        def photo(key, color, reply):
            b = _png(color, key)
            cls.reads[hashlib.sha256(b).hexdigest()] = reply
            return "data:image/png;base64," + base64.b64encode(b).decode()
        silva, perera, boss = ("Mr. Silva", "+94 77 111 1111", "94771111111@c.us"), \
            ("Mr. Perera", "+94 71 222 2222", "94712222222@c.us"), ("Ms. Admin", "+94 70 333 3333", "94703333333@c.us")
        M = FW.make_msg
        g = "120363000000000001@g.us"
        cls.msgs = [
            M("Y1", g, y, "YESTERDAY", ydm, "16:05", *silva, img=photo("old", (240, 240, 250),
              {"is_invoice": True, "invoice_no": "INV/1000/1/1/1/000900", "sure": True, "net_amount": "900.00"})),
            M("Y2", g, y, "YESTERDAY", ydm, "16:06", *silva, text="cancel this one Testville"),
            M("T0", g, t, "TODAY", tdm, "09:00", *perera, text="Good morning team"),
            M("T1", g, t, "TODAY", tdm, "10:20", *silva, img=photo("ok", (250, 250, 250),
              {"is_invoice": True, "invoice_no": "INV/1000/1/1/1/001238", "sure": True, "net_amount": "7,646.00"})),
            M("T2", g, t, "TODAY", tdm, "10:21", *silva, text="Plz cancal this bill Testville"),
            M("T3", g, t, "TODAY", tdm, "11:02", *perera, img=photo("nosync", (250, 245, 240),
              {"is_invoice": True, "invoice_no": "INV/1000/2/2/2/002113", "sure": True, "net_amount": "2,325.00"}),
              text="cancel pls Sample Town"),
            M("T4", g, t, "TODAY", tdm, "11:40", *perera, img=photo("trusted", (245, 250, 240),
              {"is_invoice": True, "invoice_no": "INV/1000/2/2/2/000552", "sure": True}),
              text="cancel", reactions=[{"e": "👍", "who": "Ms. Admin"}]),
            M("T5", g, t, "TODAY", tdm, "12:15", *silva, img=photo("odd", (240, 250, 250),
              {"is_invoice": True, "invoice_no": "INV/1000/1/1/1/000874", "sure": True, "net_amount": "3,120.00"}),
              text="pls remov this Testville"),
            M("T6", g, t, "TODAY", tdm, "13:30", *perera, img=photo("blurry", (250, 240, 250),
              {"is_invoice": True, "invoice_no": "INV/1000/2/2/?/0012??", "sure": False}), text="cancel Sample Town"),
            M("T7", g, t, "TODAY", tdm, "13:45", *perera, img=photo("route", (200, 220, 200), {"is_invoice": False})),
        ]
        cls.wa = FW.FakeWAGroups({GROUP: cls.msgs, "Other Group": [M("O1", "x@g.us", t, "TODAY", tdm, "08:00", *perera, text="hi")]})
        inv = lambda i, no, d, terr, net: {"id": i, "inv": no, "date": d, "territory": terr, "customer": f"Outlet {i}",
                                           "net": net, "rep": "Test Rep", "dist": "Test Distributor", "route": "R1"}
        cls.sfa = FS.FakeInvoiceSFA([inv(1, "INV/1000/1/1/1/001238", t, "Testville", "7,646.00"),
                                     inv(2, "INV/1000/1/1/1/000874", t, "Testville", "3,120.00"),
                                     inv(3, "INV/1000/2/2/2/001299", t, "Sample Town", "1,105.00"),
                                     inv(4, "INV/1000/1/1/1/000900", y, "Testville", "900.00"),
                                     inv(5, "INV/1000/9/9/9/000001", t, "Testville", "50.00")])
        os.makedirs(sfa_config.CONFIG_DIR, exist_ok=True)
        with open(sfa_config.CONFIG_PATH, "w") as f:
            json.dump({"login_url": cls.sfa.url + "/login", "username": "tester", "password": "secret", "browser": "chrome"}, f)
        AS.save_automation_settings({"side_by_side": "1", "headless": "1", "wa_show_browser": "0", "wa_attempts": "1"})
        cls.patches = [mock.patch.object(W, "WA_URL", cls.wa.url),
                       mock.patch.object(BC, "read_photo", side_effect=cls._read),
                       mock.patch.object(BC.IP, "known_territories", return_value=["Testville", "Sample Town"])]
        for p in cls.patches:
            p.start()

    @classmethod
    def _read(cls, path, st):
        with open(path, "rb") as f:
            return cls.reads[hashlib.sha256(f.read()).hexdigest()]

    @classmethod
    def tearDownClass(cls):
        for p in cls.patches:
            p.stop()
        cls.wa.stop()
        cls.sfa.stop()

    def _settings(self, **kw):
        BS.save_settings({"chats": [GROUP], "trusted": [{"name": "Ms. Admin", "phone": ""}], "every_photo": False,
                          "invoice_url": self.sfa.url + "/it/invoice", **kw})

    def _status(self):
        return {r["invoice_no"] or r["invoice_read"] or r["msg_time"]: r["status"] for r in BS.query("1=1")}

    def test_1_dry_run_then_for_real(self):
        fresh()
        self._settings(dry_run=True)
        res = BC.run(mode="auto")
        self.assertTrue(res["ok"], (res, BC.log_text()))
        st = self._status()
        self.assertEqual(st["INV/1000/1/1/1/001238"], "dry_run", BC.log_text())
        self.assertEqual(st["INV/1000/1/1/1/000874"], "approval")
        self.assertEqual(st["INV/1000/2/2/?/0012??"], "unreadable")
        self.assertEqual(st["INV/1000/2/2/2/002113"], "not_in_sfa")
        self.assertEqual(st["11:40"], "others")                             # Ms. Admin had reacted
        self.assertEqual(st["13:45"], "not_invoice")
        self.assertNotIn("INV/1000/1/1/1/000900", st)                       # yesterday: not today's run
        self.assertEqual(self.sfa.returns, [])
        self.assertEqual(self.wa.reactions, [])
        self.assertEqual(self.wa.replies, [])
        msgs = BS.messages(GROUP, TODAY.isoformat())
        self.assertEqual(len(msgs), 8)                                      # the day's transcript, for the Find pop-up

        BS.save_settings({"dry_run": False})
        reads = BC.read_photo.call_count
        res = BC.run(mode="auto")
        self.assertTrue(res["ok"], (res, BC.log_text()))
        self.assertEqual(BC.read_photo.call_count, reads)                   # each photo is read once
        st = self._status()
        self.assertEqual(st["INV/1000/1/1/1/001238"], "cancelled", BC.log_text())
        self.assertEqual(self.sfa.returns, [{"id": 1, "type": "Whole Invoice Based", "reason": "Wrong Billing"}])
        r = next(x for x in BS.query("1=1") if x["invoice_no"] == "INV/1000/1/1/1/001238")
        self.assertEqual(r["sfa_return"], "Whole Return")
        self.assertEqual([(x["id"], x["emoji"]) for x in self.wa.reactions], [("T1", "👍")])
        self.assertEqual([x["to"] for x in self.wa.replies], ["T3"])
        self.assertIn("Please Sync your Device", self.wa.replies[0]["text"])
        n = next(x for x in BS.query("1=1") if x["invoice_no"] == "INV/1000/2/2/2/002113")
        self.assertEqual((n["tagged"], n["status"]), (1, "not_in_sfa"))

        res = BC.run(mode="auto")                                           # again: the reply isn't sent twice
        self.assertTrue(res["ok"], (res, BC.log_text()))
        self.assertEqual(len(self.wa.replies), 1)
        self.assertEqual(len(self.wa.reactions), 1)

        # you approve the odd wording and type the unreadable number; a manual run of just those
        odd = next(x for x in BS.query("1=1") if x["invoice_no"] == "INV/1000/1/1/1/000874")
        blur = next(x for x in BS.query("1=1") if x["invoice_read"] == "INV/1000/2/2/?/0012??")
        self.assertTrue(BS.decide(odd["id"], "approve")[0])
        self.assertTrue(BS.decide(blur["id"], "approve", "INV/1000/2/2/2/001299")[0])
        res = BC.run(mode="process", ids=[odd["id"], blur["id"]])
        self.assertTrue(res["ok"], (res, BC.log_text()))
        self.assertEqual(BS.get(odd["id"])["status"], "cancelled", BC.log_text())
        self.assertEqual(BS.get(blur["id"])["status"], "cancelled")
        self.assertEqual(sorted(x["id"] for x in self.wa.reactions), ["T1", "T5", "T6"])

    def test_2_find_requests_for_yesterday(self):
        fresh()
        self._settings(dry_run=True)
        before = len(self.sfa.returns)
        res = BC.run(mode="scan", day=YDAY.isoformat(), chats=[GROUP])
        self.assertTrue(res["ok"], (res, BC.log_text()))
        rows = BS.for_day(YDAY.isoformat(), [GROUP])
        self.assertEqual([(r["invoice_no"], r["status"]) for r in rows], [("INV/1000/1/1/1/000900", "ready")])
        self.assertEqual(rows[0]["caption"], "cancel this one Testville")
        self.assertEqual(len(self.sfa.returns), before)                     # scanning never touches SFA

    def test_4_return_button_variants(self):
        for style in ("newtab", "button"):
            fresh()
            self.sfa.ret_style = style
            self._settings()
            res = BC.run(mode="options")
            self.assertTrue(res["ok"], (style, res, BC.log_text()))
            self.assertEqual(BS.settings()["options"]["return_types"], ["Whole Invoice Based", "Item Based"], style)
        self.sfa.ret_style = "link"

    def test_5_look_myself_in_whatsapp(self):
        """Chimera opens the group at the day and waits; you type numbers in its box (one linked to a photo) and press
        Done; the numbers become requests ready to cancel (the linked one with its photo, for the reaction)."""
        import asyncio
        fresh()
        from playwright.async_api import async_playwright

        async def go():
            async with async_playwright() as p:
                b = await p.chromium.launch(channel="chrome", headless=True)
                page = await b.new_page(viewport={"width": 1400, "height": 900})
                await page.goto(self.wa.url)
                await page.wait_for_selector("#pane-side")
                stop = {"v": False}

                async def you():
                    await page.wait_for_selector("#chimera-panel [data-inv='0']", timeout=60000)
                    await page.fill("#chimera-panel [data-inv='0']", "INV/1000/1/1/1/000874")
                    await page.fill("#chimera-panel [data-terr='0']", "Testville")
                    await page.click("#chimera-panel [data-pick='0']")
                    await page.click("[data-id*='_T5_'] img")               # the photo of that request
                    await page.wait_for_selector("#chimera-panel :text('Photo ✓')")
                    await page.click("#chimera-panel [data-add]")
                    await page.fill("#chimera-panel [data-inv='1']", "INV/1000")  # not whole -> Done counts 1
                    assert "Send 1" in await page.inner_text("#chimera-panel [data-done]")
                    await page.fill("#chimera-panel [data-inv='1']", "inv/1000/2/2/2/001299")
                    assert "Send 2" in await page.inner_text("#chimera-panel [data-done]")
                    await page.click("#chimera-panel [data-done]")
                res, _ = await asyncio.gather(BW.browse(page, TODAY.isoformat(), [GROUP], lambda *a: None, lambda: stop["v"]), you())
                await b.close()
                return res
        res = asyncio.run(go())
        self.assertTrue(res["done"])
        self.assertEqual([(e["inv"], e.get("data_id", "")[:8]) for e in res["entries"]],
                         [("INV/1000/1/1/1/000874", "false_12"), ("inv/1000/2/2/2/001299", "")])
        self.assertIn("_T5_", res["entries"][0]["data_id"])
        self.assertEqual(res["entries"][0]["chat"], GROUP)
        ids, problems = BS.add_browsed(res["entries"], TODAY.isoformat())
        self.assertEqual(problems, [])
        rows = [BS.get(i) for i in ids]
        self.assertEqual([(r["invoice_no"], r["status"], r["chat"], r["territory_text"]) for r in rows],
                         [("INV/1000/1/1/1/000874", "approved", GROUP, "Testville"), ("INV/1000/2/2/2/001299", "approved", "", "")])
        self.assertIn("_T5_", rows[0]["data_id"])
        self.assertEqual(sorted(r["invoice_no"] for r in BS.to_cancel()), ["INV/1000/1/1/1/000874", "INV/1000/2/2/2/001299"])

    def test_6_check_unclear_photos_in_whatsapp(self):
        """WhatsApp goes to each unclear photo (its group, outlined, opened); you type the number in the box, Next, skip
        one, Done -> the typed one is approved with its photo, the skipped one is skipped."""
        import asyncio
        fresh()
        self._settings()
        # two unclear photos (the fake chat's T5 and T6 messages), as a scan would have left them
        mid = {m["id"]: m for m in self.msgs}
        rids = [BS.add({"msg_key": f"{GROUP}|{k}", "chat": GROUP, "data_id": f"false_{mid[k]['group']}_{k}_{mid[k]['member']}",
                        "msg_date": TODAY.isoformat(), "msg_time": mid[k]["time"], "sender": mid[k]["name"], "source": "scan",
                        "invoice_read": "INV/1000/?", "status": "unreadable"}) for k in ("T5", "T6")]
        items = [{"id": r["id"], "chat": r["chat"], "data_id": r["data_id"], "day": r["msg_date"], "time": r["msg_time"],
                  "sender": r["sender"], "read": r["invoice_read"], "guess": "", "terr": r["territory_text"]}
                 for r in map(BS.get, rids)]
        from playwright.async_api import async_playwright

        async def go():
            async with async_playwright() as p:
                b = await p.chromium.launch(channel="chrome", headless=True)
                page = await b.new_page(viewport={"width": 1400, "height": 900})
                await page.goto(self.wa.url)
                await page.wait_for_selector("#pane-side")

                async def you():
                    await page.wait_for_selector("#chimera-review :text('photo 1 of 2')", timeout=60000)
                    assert await page.evaluate("() => !!document.querySelector('[data-chimera-focus]')")
                    await page.fill("#chimera-review [data-inv]", "INV/1000/1/1/1/000874")
                    await page.click("#chimera-review [data-next]")
                    await page.wait_for_selector("#chimera-review :text('photo 2 of 2')")
                    await page.check("#chimera-review [data-skip]")
                    await page.wait_for_selector("#chimera-review :text('Send 2 to')")
                    await page.click("#chimera-review [data-done]")
                res, _ = await asyncio.gather(BW.review(page, items, lambda *a: None, lambda: False), you())
                await b.close()
                return res
        res = asyncio.run(go())
        self.assertTrue(res["done"])
        with mock.patch.object(BC, "_wa", side_effect=lambda fn, h: res):
            st, msg, now = BC._review()
        self.assertEqual(now, [])                         # Send to Chimera's list: nothing cancelled yet
        self.assertIn("1 photo(s) now have their number", msg)
        a, sk = BS.get(items[0]["id"]), BS.get(items[1]["id"])
        self.assertEqual((a["status"], a["invoice_no"]), ("approved", "INV/1000/1/1/1/000874"))
        self.assertEqual(sk["status"], "skipped")

    def test_6b_cancel_now_from_the_box(self):
        """"Cancel … in SFA now" in the box inside WhatsApp: the first click asks again, the second sends the numbers
        straight to SFA — the run goes on to cancel just those (no trip back to Chimera's list)."""
        import asyncio
        fresh()
        from playwright.async_api import async_playwright

        async def go():
            async with async_playwright() as p:
                b = await p.chromium.launch(channel="chrome", headless=True)
                page = await b.new_page(viewport={"width": 1400, "height": 900})
                await page.goto(self.wa.url)
                await page.wait_for_selector("#pane-side")
                seen = {}

                async def you():
                    await page.wait_for_selector("#chimera-panel [data-inv='0']", timeout=60000)
                    seen["off"] = await page.is_disabled("#chimera-panel [data-now]")       # nothing typed yet
                    await page.fill("#chimera-panel [data-inv='0']", "INV/1000/1/1/1/000874")
                    seen["label"] = await page.inner_text("#chimera-panel [data-now]")
                    await page.click("#chimera-panel [data-now]")
                    seen["again"] = await page.inner_text("#chimera-panel [data-now]")
                    await page.click("#chimera-panel [data-now]")
                res, _ = await asyncio.gather(BW.browse(page, TODAY.isoformat(), [GROUP], lambda *a: None, lambda: False, dry=True), you())
                await b.close()
                return res, seen
        res, seen = asyncio.run(go())
        self.assertTrue(seen["off"])
        self.assertIn("Cancel 1 selected invoice in SFA now (dry run)", seen["label"])
        self.assertIn("Click again", seen["again"])
        self.assertTrue(res["done"] and res["now"])
        # the run: straight on to SFA with that one, then the reactions
        sent = {}
        with mock.patch.object(BC, "_wa", side_effect=lambda fn, h: res), \
             mock.patch.object(BC, "sfa_part", side_effect=lambda reqs, *a: sent.setdefault("reqs", [r["invoice_no"] for r in reqs]) and {"cancelled": 1}), \
             mock.patch.object(BC, "act", side_effect=lambda st, h, ids=None: sent.setdefault("act", ids) and {}):
            out = BC.run(mode="browse", chats=[GROUP], dry_run=False)
        self.assertTrue(out["ok"], out)
        self.assertEqual(sent["reqs"], ["INV/1000/1/1/1/000874"])
        self.assertEqual(len(sent["act"]), 1)
        self.assertFalse(AS.lock_holder(BC.LOCK_LANE))                                  # the SFA lock is freed again

    def test_7_box_keeps_the_cursor_while_a_photo_is_open(self):
        """WhatsApp's photo viewer pulls focus back to itself; Chimera's box must still take a click and typing."""
        import asyncio
        from playwright.async_api import async_playwright

        async def go():
            async with async_playwright() as p:
                b = await p.chromium.launch(channel="chrome", headless=True)
                page = await b.new_page(viewport={"width": 1400, "height": 900})
                await page.goto(self.wa.url)
                await page.wait_for_selector("#pane-side")
                got = {}

                async def you():
                    await page.wait_for_selector("#chimera-panel [data-inv='0']", timeout=60000)
                    await page.click("[data-id*='_T1_'] img")
                    await page.wait_for_selector("#viewer")
                    await page.click("#chimera-panel [data-add]")
                    got["focus"] = await page.evaluate("document.activeElement.getAttribute('data-inv')")
                    await page.click("#chimera-panel [data-terr='1']")
                    await page.keyboard.type("Kandy")
                    await page.click("#chimera-panel [data-inv='1']")
                    await page.keyboard.type("INV/1000/1/1/1/000001")
                    got["inv"] = await page.input_value("#chimera-panel [data-inv='1']")
                    got["terr"] = await page.input_value("#chimera-panel [data-terr='1']")
                    await page.click("#chimera-panel [data-cancel]")
                await asyncio.gather(BW.browse(page, TODAY.isoformat(), [GROUP], lambda *a: None, lambda: False), you())
                await b.close()
                return got
        self.assertEqual(asyncio.run(go()), {"focus": "1", "inv": "INV/1000/1/1/1/000001", "terr": "Kandy"})

    def test_8_read_the_number_from_the_photo(self):
        """✂ Read: you drag a box over the open photo; Chimera takes a picture of just that area, reads it and puts the
        invoice number in the box (the photo stays open). Same in the Check them in WhatsApp box."""
        import asyncio
        from playwright.async_api import async_playwright
        shots = []

        async def reader(png):
            shots.append(png)
            return "INVOICE NO INV/1000/1/1/1/OOO874", "Windows"

        async def drag(page):
            await page.wait_for_selector("#chimera-crop")
            await page.mouse.move(300, 300)
            await page.mouse.down()
            await page.mouse.move(420, 340, steps=4)
            await page.mouse.up()

        async def go():
            async with async_playwright() as p:
                b = await p.chromium.launch(channel="chrome", headless=True)
                page = await b.new_page(viewport={"width": 1400, "height": 900})
                await page.goto(self.wa.url)
                await page.wait_for_selector("#pane-side")
                got = {}

                async def you():
                    await page.wait_for_selector("#chimera-panel [data-crop='0']", timeout=60000)
                    await page.click("[data-id*='_T1_'] img")
                    await page.wait_for_selector("#viewer")
                    await page.click("#chimera-panel [data-crop='0']")
                    await drag(page)
                    await page.wait_for_function("document.querySelector(\"#chimera-panel [data-inv='0']\").value.startsWith('INV')", timeout=20000)
                    got["inv"] = await page.input_value("#chimera-panel [data-inv='0']")
                    got["note"] = "Read by Windows" in await page.inner_text("#chimera-panel")
                    got["viewer"] = await page.locator("#viewer").count()
                    # Esc while marking cancels it and leaves the photo open
                    await page.click("#chimera-panel [data-crop='0']")
                    await page.wait_for_selector("#chimera-crop")
                    await page.keyboard.press("Escape")
                    got["esc"] = (await page.locator("#chimera-crop").count(), await page.locator("#viewer").count(),
                                  await page.inner_text("#chimera-panel [data-crop='0']"))
                    await page.click("#chimera-panel [data-done]")
                res, _ = await asyncio.gather(BW.browse(page, TODAY.isoformat(), [GROUP], lambda *a: None, lambda: False,
                                                        reader=reader), you())
                # the Check them in WhatsApp box
                items = [{"id": 991, "chat": GROUP, "data_id": [m for m in self.msgs if m["id"] == "T6"][0]["id"], "day": TODAY.isoformat(),
                          "time": "13:30", "sender": "Mr. Perera", "read": "", "guess": "", "terr": ""}]
                items[0]["data_id"] = await page.evaluate("document.querySelector(\"[data-id*='_T6_']\") ? document.querySelector(\"[data-id*='_T6_']\").getAttribute('data-id') : ''")

                async def you2():
                    await page.wait_for_selector("#chimera-review [data-crop]", timeout=60000)
                    await page.click("#chimera-review [data-crop]")
                    await drag(page)
                    await page.wait_for_selector("#chimera-review :text('Send 1 to')", timeout=20000)
                    await page.click("#chimera-review [data-done]")
                res2, _ = await asyncio.gather(BW.review(page, items, lambda *a: None, lambda: False, reader=reader), you2())
                await b.close()
                return got, res, res2
        got, res, res2 = asyncio.run(go())
        self.assertEqual(got, {"inv": "INV/1000/1/1/1/000874", "note": True, "viewer": 1, "esc": (0, 1, "✂ Read")})
        self.assertEqual(res["entries"][0]["inv"], "INV/1000/1/1/1/000874")
        self.assertEqual(res2["values"]["991"]["inv"], "INV/1000/1/1/1/000874")
        from PIL import Image
        im = Image.open(io.BytesIO(shots[0]))
        self.assertTrue(110 <= im.width <= 130 * 2 and 35 <= im.height <= 45 * 2, im.size)   # just the marked area

    def test_9_outlet_not_approved(self):
        """SFA answers SAVE with "Outlet is not approved" (a new outlet): Chimera opens Outlet Activation Approval (this
        month, PENDING), shows 1000 entries, ticks the first box (SFA ticks them all), Bulk Approve, scrolls the long
        pop-up and presses OK, then cancels the invoice again. Both kinds of pop-up and both kinds of Show box."""
        last_month = (TODAY.replace(day=1) - timedelta(days=1)).isoformat()
        for k, (alert, show) in enumerate((("popup", "select"), ("native", "ng"))):
            fresh()
            self._settings(dry_run=False, skip_locked=False, approval_url=self.sfa.url + "/it/Outlet/Approval/index")
            no = f"INV/1000/7/7/7/00010{k}"
            self.sfa.alert_style, self.sfa.show_style = alert, show
            self.sfa.invoices.append({"id": 60 + k, "inv": no, "date": TODAY.isoformat(), "territory": "Testville",
                                      "customer": f"New Shop {k}", "net": "500.00", "rep": "Test Rep", "dist": "Test Distributor",
                                      "route": "R1", "returned": "", "ret_amount": "0.00", "final": "500.00", "outlet": f"New Shop {k}"})
            self.sfa.outlets = ([{"id": 100 + i, "name": f"New Shop {k}" if i == 0 else f"Made-up Outlet {i}", "territory": "Testville",
                                  "date": TODAY.isoformat(), "status": "PENDING"} for i in range(12)]
                                + [{"id": 99, "name": "Last Month Shop", "territory": "Testville", "date": last_month, "status": "PENDING"}])
            ids, _p = BS.add_browsed([{"inv": no, "terr": ""}], TODAY.isoformat())
            res = BC.run(mode="process", ids=ids, dry_run=False)
            self.assertTrue(res["ok"], (alert, res, BC.log_text()))
            self.assertEqual(BS.get(ids[0])["status"], "cancelled", (alert, show, BC.log_text()))
            self.assertEqual(len(self.sfa.approved[-1]), 12, (alert, show))        # all 12 of this month, past the first 10
            self.assertEqual(next(o for o in self.sfa.outlets if o["id"] == 99)["status"], "PENDING")   # not last month's
            self.assertIn("Approved 12 outlet(s)", BC.log_text())
        # switched off: that invoice fails with what to do
        fresh()
        self._settings(dry_run=False, skip_locked=False, approve_outlets=False)
        self.sfa.alert_style = "popup"
        self.sfa.invoices.append({"id": 70, "inv": "INV/1000/7/7/7/000200", "date": TODAY.isoformat(), "territory": "Testville",
                                  "customer": "Shop X", "net": "10.00", "rep": "Test Rep", "dist": "Test Distributor", "route": "R1",
                                  "returned": "", "ret_amount": "0.00", "final": "10.00", "outlet": "Shop X"})
        self.sfa.outlets.append({"id": 200, "name": "Shop X", "territory": "Testville", "date": TODAY.isoformat(), "status": "PENDING"})
        ids, _p = BS.add_browsed([{"inv": "INV/1000/7/7/7/000200", "terr": ""}], TODAY.isoformat())
        n = len(self.sfa.approved)
        BC.run(mode="process", ids=ids, dry_run=False)
        r = BS.get(ids[0])
        self.assertEqual(r["status"], "failed")
        self.assertIn("Outlet is not approved", r["reason"])
        self.assertIn("approve the outlet in SFA", r["reason"])
        self.assertEqual(len(self.sfa.approved), n)                                 # nothing approved

    def test_3_reads_options_from_sfa(self):
        fresh()
        self._settings()
        res = BC.run(mode="options")
        self.assertTrue(res["ok"], (res, BC.log_text()))
        o = BS.settings()["options"]
        self.assertEqual(o["return_types"], ["Whole Invoice Based", "Item Based"])
        self.assertEqual(o["reasons"], ["Wrong Billing", "Customer Refused", "Damaged Goods"])


if __name__ == "__main__":
    unittest.main()
