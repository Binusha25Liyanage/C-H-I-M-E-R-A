"""
Every invoice type reaches the reports (Van selling, SMMT / modern trade…), whatever its number looks like:
the starter Invoices download no longer asks SFA for 'Van selling Invoice' only (a filter you changed yourself
is kept), and a number like SMMT/INV/… is an invoice. Made-up data only.

Run:  py -m unittest discover -s tests -v
"""
import json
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
import automation_store as AS  # noqa: E402
import sfa_exports as X  # noqa: E402


class InvoiceTypesTest(unittest.TestCase):
    def setUp(self):
        db.init_db()
        conn = db.get_connection()
        conn.execute("DROP TABLE IF EXISTS sfa_profiles")
        conn.execute("DROP TABLE IF EXISTS automation_settings")
        conn.commit()
        conn.close()

    def _old_profiles(self, invoice_type):
        """A PC set up before this change: the starter profile asked for one invoice type."""
        AS.init_schema()
        conn = db.get_connection()
        conn.execute("DELETE FROM automation_settings WHERE key='invoices_all_types_done'")
        fs = [{"label": "Invoice Type", "type": "dropdown", "value": invoice_type, "date_mode": "", "required": True},
              {"label": "Date From", "type": "date", "value": "", "date_mode": "report_date", "required": True}]
        conn.execute("UPDATE sfa_profiles SET name='Invoices - Van Selling', filters=? WHERE feeds_into='invoices'",
                     (json.dumps(fs),))
        conn.commit()
        conn.close()
        AS.init_schema()                        # Chimera starts again with this update
        return [p for p in AS.list_profiles() if p["feeds_into"] == "invoices"][0]

    def test_new_pc_downloads_every_invoice_type(self):
        AS.init_schema()
        p = [p for p in AS.list_profiles() if p["feeds_into"] == "invoices"][0]
        it = [f for f in p["filters"] if f["label"] == "Invoice Type"][0]
        self.assertEqual(it["value"], "")
        self.assertEqual([x for x in p["problems"] if "Filter" in x], [])

    def test_starter_filter_is_opened_up_once(self):
        p = self._old_profiles("Van selling Invoice")
        self.assertEqual([f for f in p["filters"] if f["label"] == "Invoice Type"][0]["value"], "")
        self.assertEqual(p["name"], "Invoices - all types")
        self.assertEqual([x for x in p["problems"] if "Filter" in x], [])

    def test_a_filter_you_chose_is_kept(self):
        p = self._old_profiles("SMMT Invoice")
        self.assertEqual([f for f in p["filters"] if f["label"] == "Invoice Type"][0]["value"], "SMMT Invoice")

    def test_smmt_numbers_are_invoices(self):
        rec = lambda no: {"INV NUMBER": no, "SO NUMBER": "-", "CREATED DATE": "2026-12-29", "CREATED TIME": "10:05 AM",
                          "FINAL NET AMOUNT": "8905.60", "TERRITORY": "Testville", "CUSTOMER": "X", "DELIVERY": ""}
        for ds in ("invoices", "legacy_inv_pre"):
            rows, _w = X.normalise_bills({"dataset": ds, "data_date": "2026-12-29",
                                          "records": [rec("SMMT/INV/1000/1/2/3/00003"), rec("INV/1000/1/2/3/000779")]})
            self.assertEqual([r["kind"] for r in rows], ["INV", "INV"], ds)


if __name__ == "__main__":
    unittest.main()
