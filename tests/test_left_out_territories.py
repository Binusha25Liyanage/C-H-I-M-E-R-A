"""
Settings › Report Rules › Leave out of every report: territories on the list (test territories) are in no report —
Early Bills, SKU, Pivot, Hourly — not on their manager group's page, not under "Unassigned", not in totals and not
named in the notes printed on the images. Matched without case, spaces or dashes. Made-up data only.
Run:  py -m unittest tests.test_left_out_territories -v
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
import sfa_store  # noqa: E402
import daily_reports as DR  # noqa: E402

DAY = "2026-12-07"


def territories(report):
    if "groups" not in report:                          # Hourly: one flat list of rows, each with its group
        return {r["territory"] for r in report["rows"]}
    return {r["territory"] for g in report["groups"] for r in g["rows"]}


def groups(report):
    return {r["group"] for r in report["rows"]} if "groups" not in report else {g["group"] for g in report["groups"]}


class LeftOutTerritoriesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        sfa_store.init_schema()

    def setUp(self):
        conn = db.get_connection()
        for t in ("sfa_bills", "sfa_sku_lines", "sfa_unproductive", "territories", "sfa_datasets"):
            try:
                conn.execute(f"DELETE FROM {t}")
            except Exception:
                pass
        rows = [("INV1", "Sample Town", 12000, "08:30"), ("INV2", "Sample Town", 8000, "10:10"),
                ("INV3", "Lakmee TERRITORY", 1500, "08:40"), ("INV4", "Lakmee TERRITORY", 1430.11, "11:00"),
                ("INV5", "Test Hill", 900, "09:30")]
        for no, terr, amt, t in rows:
            h, m = t.split(":")
            conn.execute("INSERT INTO sfa_bills (bill_no, dataset, bill_date, kind, territory, rep, customer, amount, "
                         "created_time, minutes) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (no, "invoices", DAY, "INV", terr, "Rep", "Shop", amt, t, int(h) * 60 + int(m)))
            conn.execute("INSERT INTO sfa_sku_lines (dataset, line_date, model, territory, rep, outlet, bill_no, product_code, "
                         "product, units, value) VALUES ('sku_van',?,'van',?,'Rep','Shop',?,'TEA','Tea 200g',1,?)",
                         (DAY, terr, no, amt))
        conn.execute("INSERT INTO sfa_unproductive (unproductive_no, dataset, visit_date, territory, rep, customer, reason, "
                     "visit_time, minutes) VALUES ('U1','unproductive',?,'Lakmee TERRITORY','Rep','Shop','Closed','10:00',600)", (DAY,))
        for ds in ("invoices", "sales_orders", "unproductive", "sku_van", "sku_pre"):
            conn.execute("INSERT INTO sfa_datasets (dataset, data_date, rows, imported_at) VALUES (?,?,1,'x')", (ds, DAY))
        conn.commit()
        conn.close()
        for t in ("Sample Town", "Test Hill"):
            sfa_store.save_territory(t, "Manager A", "Van")

    def tearDown(self):
        sfa_store.save_settings({"excluded_territories": ""})

    def test_without_the_list_the_test_territory_is_unassigned(self):
        sku = DR.build_sku_report(DAY)
        self.assertIn("Lakmee TERRITORY", territories(sku))
        self.assertIn(DR.UNASSIGNED, groups(sku))

    def test_left_out_everywhere(self):
        ok, msg = sfa_store.save_settings({"excluded_territories": "lakmee territory\n  Test-Hill \nLakmee TERRITORY"})
        self.assertTrue(ok, msg)
        self.assertEqual(sfa_store.get_settings()["excluded_territories"], "lakmee territory\nTest-Hill")  # deduped
        for build in (DR.build_sku_report, DR.build_pivot_report, DR.build_hourly_report, DR.build_early_report):
            rep = build(DAY)
            names = territories(rep)
            self.assertNotIn("Lakmee TERRITORY", names, build.__name__)
            self.assertNotIn("Test Hill", names, build.__name__)                  # also gone from its manager's page
            self.assertIn("Sample Town", names, build.__name__)
            self.assertNotIn(DR.UNASSIGNED, groups(rep), build.__name__)
            self.assertFalse(any("Lakmee" in n for n in rep.get("notes", [])), build.__name__)
        sku = DR.build_sku_report(DAY)
        self.assertEqual(sum(g["totals"]["bills"] for g in sku["groups"]), 2)
        self.assertEqual(round(sum(g["totals"]["value"] for g in sku["groups"]), 2), 20000.0)


if __name__ == "__main__":
    unittest.main()
