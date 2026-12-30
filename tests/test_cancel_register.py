"""
Bill Cancellation › Cancelled invoices: every invoice Chimera handled is on record with each step it went
through; the screen's filters; only Chimera's own cancellations carry an exact cancel time; and the
"Cancelled invoices details report" (PDF / Excel). Made-up data only.

Run:  py -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "backend"))
_TMP_HOME = tempfile.mkdtemp()
os.environ["HOME"] = _TMP_HOME
os.environ["USERPROFILE"] = _TMP_HOME

import db  # noqa: E402
db.APP_DATA_DIR = os.path.join(_TMP_HOME, "Chimera", "data")
db.DB_PATH = os.path.join(db.APP_DATA_DIR, "chimera.db")
import bill_cancel_store as BS  # noqa: E402
import cancel_report as CR  # noqa: E402


def req(key, inv, terr, outlet, amount, day, time_, status="ready", **kw):
    rid = BS.add({"msg_key": key, "chat": "Test cancel group", "data_id": key, "msg_date": day, "msg_time": time_,
                  "sender": "Rep A", "invoice_no": inv, "territory_text": terr, "status": status})
    BS.update(rid, sfa_territory=terr, sfa_customer=outlet, sfa_amount=amount, **kw)
    return rid


class RegisterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        BS.init_schema()
        cls.a = req("k1", "INV/1000/1/1/1/000001", "Testville", "Sample Stores", "3,408.00", "2026-12-02", "09:30")
        BS.update(cls.a, status="dry_run")                                        # a dry run first…
        BS.update(cls.a, status="cancelled", cancelled_at="2026-12-02T10:41:00")  # …then the real one
        cls.b = req("k2", "SMMT/INV/1000/2/2/2/00002", "Testville", "Example Coop", "79,040.32", "2026-12-09", "11:05",
                    status="others", reacted_by="Ms. Admin")
        cls.c = req("k3", "INV/1000/3/3/3/000003", "Otherton", "Lake Road Grocery", "4,620.00", "2026-12-19", "16:40",
                    status="not_in_sfa")
        cls.d = req("k4", "INV/1000/4/4/4/000004", "Otherton", "Hill View Stores", "8,215.00", "2026-12-20", "09:12",
                    status="dry_run")
        cls.e = req("k5", "", "", "", "", "2026-12-21", "08:00", status="not_invoice")
        cls.f = req("k6", "INV/1000/6/6/6/000006", "Otherton", "Old Month Mart", "1,000.00", "2026-11-28", "10:00",
                    status="cancelled", cancelled_at="2026-11-28T10:30:00")

    def test_default_is_cancelled_and_already(self):
        rows = BS.register("2026-12-01", "2026-12-31")
        self.assertEqual({r["id"] for r in rows}, {self.a, self.b})
        a = next(r for r in rows if r["id"] == self.a)
        self.assertTrue(a["when_exact"])
        self.assertEqual(a["when"], "2026-12-02T10:41:00")
        self.assertEqual(a["amount"], 3408.0)
        b = next(r for r in rows if r["id"] == self.b)
        self.assertFalse(b["when_exact"])                       # not Chimera's: only when it found it
        self.assertEqual(b["status_text"], "Already cancelled (Ms. Admin)")

    def test_every_process_on_record(self):
        rows = BS.register("2026-12-01", "2026-12-31", groups=["cancelled", "already", "dry_run", "not_cancelled"])
        self.assertEqual({r["id"] for r in rows}, {self.a, self.b, self.c, self.d})      # not the non-invoice photo
        self.assertEqual([h["status"] for h in BS.history(self.a)], ["ready", "dry_run", "cancelled"])
        self.assertEqual(BS.history(self.a)[-1]["at"], "2026-12-02T10:41:00")

    def test_filters(self):
        self.assertEqual([r["id"] for r in BS.register("2026-11-01", "2026-11-30")], [self.f])
        self.assertEqual({r["id"] for r in BS.register("", "", territories=["otherton"], groups=["dry_run", "not_cancelled"])},
                         {self.c, self.d})
        self.assertEqual([r["id"] for r in BS.register("", "", search="example coop")], [self.b])
        self.assertEqual(BS.register_territories(), ["Otherton", "Testville"])
        s = BS.summarise(BS.register("2026-12-01", "2026-12-31"))
        self.assertEqual((s["n"], s["cancelled"], s["already"], s["amount"]), (2, 1, 1, 82448.32))

    def test_reports(self):
        rows = BS.register("2026-11-01", "2026-12-31", groups=["cancelled", "already", "dry_run"])
        out = tempfile.mkdtemp()
        for layout in ("territory", "date"):
            p = CR.build(rows, {"date_from": "2026-11-01", "date_to": "2026-12-31", "groups": ["cancelled", "already", "dry_run"],
                                "layout": layout, "format": "pdf", "columns": CR.DEFAULT_COLUMNS + ["rep", "whatsapp"]},
                         {"return_type": "Whole Invoice Based", "reason": "Wrong Billing"}, os.path.join(out, f"r_{layout}.pdf"))
            with open(p, "rb") as fh:
                self.assertEqual(fh.read(5), b"%PDF-")
        p = CR.build(rows, {"date_from": "2026-11-01", "date_to": "2026-12-31", "groups": ["cancelled", "already"],
                            "layout": "territory", "format": "xlsx"}, {}, os.path.join(out, "r.xlsx"))
        from openpyxl import load_workbook
        ws = load_workbook(p)["Cancelled invoices"]
        heads = [c.value for c in ws[5]]
        self.assertIn("Territory", heads)                         # Excel keeps the territory column to filter on
        self.assertEqual(sum(1 for r in ws.iter_rows(min_row=6) if r[0].value and str(r[0].value).startswith(("INV", "SMMT"))), 4)
        self.assertEqual(load_workbook(p)["By territory"]["A2"].value, "Otherton")
        self.assertTrue(CR.file_name({"date_from": "2026-12-01", "date_to": "2026-12-31"}, "pdf").endswith(".pdf"))


if __name__ == "__main__":
    unittest.main()
