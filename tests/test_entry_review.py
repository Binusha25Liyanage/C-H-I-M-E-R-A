"""
Review SFA entries before building (entry_review.py): unusual entries are flagged, unticked entries are left
out of that day's reports (and remembered for the day, nothing deleted), a bill takes its SKU lines with it,
the setting decides when to ask, and an automatic run waits — but not forever. Made-up data only.

Run:  py -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import threading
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
import entry_review as ER  # noqa: E402
import daily_reports as DR  # noqa: E402

DAY = "2026-11-19"


class EntryReviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        sfa_store.init_schema()

    def setUp(self):
        conn = db.get_connection()
        for t in ("sfa_bills", "sfa_sku_lines", "sfa_unproductive", "report_exclusions", "entry_review_requests"):
            conn.execute(f"DELETE FROM {t}")
        bills = [("INV1", 12000, "08:10"), ("INV2", 15000, "09:20"), ("INV3", 11000, "10:05"), ("INV4", 14000, "11:00"),
                 ("INV5", 4850000, "12:00"),            # a wrong huge amount
                 ("INV6", 0, "13:00"),                  # zero
                 ("INV7", 9000, "02:14")]               # at night
        for no, amt, t in bills:
            h, m = t.split(":")
            conn.execute("INSERT INTO sfa_bills (bill_no, dataset, bill_date, kind, territory, rep, customer, amount, "
                         "created_time, minutes) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (no, "invoices", DAY, "INV", "Galle", "Nuwan", "Sunrise Stores", amt, t, int(h) * 60 + int(m)))
        conn.execute("INSERT INTO sfa_bills (bill_no, dataset, bill_date, kind, territory, rep, customer, amount, "
                     "created_time, minutes) VALUES ('SO1','sales_orders',?,'SO','TEST TERRITORY','Test Rep','X',500,'10:00',600)", (DAY,))
        for no, prod, val in (("INV1", "Tea 200g", 6000), ("INV1", "Biscuit", 6000), ("INV5", "Tea 200g", 4850000)):
            conn.execute("INSERT INTO sfa_sku_lines (dataset, line_date, model, territory, rep, outlet, bill_no, product_code, "
                         "product, units, value) VALUES ('sku_van',?,'van','Galle','Nuwan','Sunrise Stores',?,?,?,1,?)",
                         (DAY, no, prod[:3], prod, val))
        conn.execute("INSERT INTO sfa_unproductive (unproductive_no, dataset, visit_date, territory, rep, customer, reason, "
                     "visit_time, minutes) VALUES ('U1','unproductive',?,'Galle','Nuwan','Lanka Mart','Shop closed','10:00',600)", (DAY,))
        conn.commit()
        conn.close()
        sfa_store.save_settings({"entry_review": "off"})

    def rows(self, kinds=("pivot", "sku", "hourly")):
        return {r["key"]: r for t in ER.entries(DAY, list(kinds))["tabs"] for r in t["rows"]}

    def test_unusual_entries_are_flagged(self):
        r = self.rows()
        self.assertIn("far above", r["INV5"]["why"])
        self.assertIn("Zero", r["INV6"]["why"])
        self.assertIn("outside working hours", r["INV7"]["why"])
        self.assertIn("Test", r["SO1"]["why"])
        self.assertEqual(r["INV1"]["why"], "")
        self.assertIn("Its bill looks unusual", r[ER.sku_key("INV5", "Tea", "Tea 200g")]["why"])

    def test_left_out_entries_are_kept_out_of_the_reports_and_not_deleted(self):
        ER.save(DAY, [{"kind": "bill", "key": "INV5", "on": False, "why": "huge"},
                      {"kind": "unp", "key": "U1", "on": False, "why": ""}])
        bills, notes = DR.get_bills(DAY)
        self.assertNotIn("INV5", {b["bill_no"] for b in bills})
        self.assertTrue(any("left out" in n for n in notes))
        conn = db.get_connection()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sfa_bills WHERE bill_no='INV5'").fetchone()[0], 1)  # still there
        conn.close()
        # its SKU line goes with it (same bill no), the others stay
        DR.build_sku_report(DAY)                                       # builds fine without the left-out lines
        r = self.rows()
        self.assertFalse(r[ER.sku_key("INV5", "Tea", "Tea 200g")]["on"])
        self.assertTrue(r[ER.sku_key("INV1", "Tea", "Tea 200g")]["on"])
        self.assertEqual(ER.excluded(DAY)["unp"], {"U1"})

    def test_remembered_for_the_rest_of_the_day_and_can_be_put_back(self):
        ER.save(DAY, [{"kind": "bill", "key": "INV7", "on": False, "why": "night"}])
        r = self.rows()["INV7"]
        self.assertFalse(r["on"])
        self.assertTrue(r["earlier"])                                 # "Left out earlier today"
        ER.save(DAY, [{"kind": "bill", "key": "INV7", "on": True, "why": "night"}])
        self.assertNotIn("INV7", ER.excluded(DAY)["bill"])
        self.assertEqual(ER.excluded("2026-11-20")["bill"], set())   # next day starts clean

    def test_when_to_ask(self):
        self.assertFalse(ER.needs_review(DAY, ["pivot"])[0])                         # off
        sfa_store.save_settings({"entry_review": "always"})
        self.assertTrue(ER.needs_review(DAY, ["pivot"])[0])
        sfa_store.save_settings({"entry_review": "unusual"})
        self.assertTrue(ER.needs_review(DAY, ["pivot"])[0])
        ER.save(DAY, [{"kind": r["kind"], "key": r["key"], "on": True, "why": r["why"]} for r in self.rows(["pivot"]).values()])
        self.assertFalse(ER.needs_review(DAY, ["pivot"])[0])                         # all looked at already
        sfa_store.save_settings({"entry_review": "first"})
        self.assertTrue(ER.needs_review(DAY, ["pivot"])[0])
        ER.mark_done_for_day(DAY, ["pivot"])
        self.assertFalse(ER.needs_review(DAY, ["pivot"])[0])
        self.assertFalse(sfa_store.save_settings({"entry_review": "sometimes"})[0])

    def _sku_rows(self):
        out = []
        for g in DR.build_sku_report(DAY)["groups"]:
            out += [r for r in g["rows"] if r["territory"] == "Pannala"]
        return out[0]

    def test_whole_returns_are_not_bills_and_the_sku_value_stays_right(self):
        import sfa_exports as X
        conn = db.get_connection()
        # INVW: sold 69,156 then returned in full on delivery (final net 0); SFA's SKU export lists the sale under
        # the invoice and the return under a separate return note (negative)
        for no, amt, st in (("INVP1", 540, "Delivered"), ("INVW", 0, X.WHOLE_RETURN)):
            conn.execute("INSERT INTO sfa_bills (bill_no, dataset, bill_date, kind, territory, rep, customer, amount, "
                         "created_time, minutes, status) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (no, "invoices", DAY, "INV", "Pannala", "Chinthaka", "Darshana Super", amt, "11:00", 660, st))
        for no, val in (("INVP1", 540), ("INVW", 69156), ("RN-1", -69156)):
            conn.execute("INSERT INTO sfa_sku_lines (dataset, line_date, model, territory, rep, outlet, bill_no, product_code, "
                         "product, units, value) VALUES ('sku_van',?,'van','Pannala','Chinthaka','X',?,'P','Prod',1,?)",
                         (DAY, no, val))
        conn.commit()
        conn.close()
        self.assertNotIn("INVW", {b["bill_no"] for b in DR.get_bills(DAY)[0]})          # Pivot / Hourly / Early
        row = self._sku_rows()
        self.assertEqual((row["bills"], row["value"]), (1, 540))                         # 1 real bill, net value
        r = self.rows(["pivot", "sku"])
        self.assertEqual(r["INVW"]["pair"], "RN-1")                                      # its return note, matched
        self.assertIn("Whole return", r["INVW"]["note"])
        # unticking the whole return takes its sale AND its return note out — the value can't go negative
        ER.save(DAY, [{"kind": "bill", "key": "INVW", "on": False, "why": ""}])
        row = self._sku_rows()
        self.assertEqual((row["bills"], row["value"]), (1, 540))
        rn = [x for x in self.rows(["sku"]).values() if x["no"] == "RN-1"][0]
        self.assertFalse(rn["on"])
        self.assertEqual(rn["pair_of"], "INVW")

    def test_unmatched_return_note_keeps_the_value_safe(self):
        import sfa_exports as X
        conn = db.get_connection()
        conn.execute("INSERT INTO sfa_bills (bill_no, dataset, bill_date, kind, territory, rep, customer, amount, "
                     "created_time, minutes, status) VALUES ('INVW','invoices',?,'INV','Pannala','C','X',0,'11:00',660,?)",
                     (DAY, X.WHOLE_RETURN))
        for no, val in (("INVP1", 540), ("INVW", 69156), ("RN-9", -1000)):   # return note doesn't match the sale
            conn.execute("INSERT INTO sfa_sku_lines (dataset, line_date, model, territory, rep, outlet, bill_no, product_code, "
                         "product, units, value) VALUES ('sku_van',?,'van','Pannala','C','X',?,'P','Prod',1,?)", (DAY, no, val))
        conn.commit()
        conn.close()
        before = self._sku_rows()["value"]
        ER.save(DAY, [{"kind": "bill", "key": "INVW", "on": False, "why": ""}])
        self.assertEqual(self._sku_rows()["value"], before)                              # not made negative
        self.assertIn("couldn't be matched", self.rows(["pivot"])["INVW"]["note"])

    def test_import_marks_whole_returns(self):
        import sfa_exports as X
        rows, _ = X.normalise_bills({"dataset": "invoices", "data_date": DAY, "records": [
            {"INV NUMBER": "INVW", "TERRITORY": "Pannala", "CUSTOMER": "X", "FINAL NET AMOUNT": 0, "RETURN NOTE AMOUNT": 69156,
             "CREATED DATE": DAY, "CREATED TIME": "11:04 AM", "DELIVERY": "Delivered", "ON DELIVERY RETURN": "Whole Return"},
            {"INV NUMBER": "INV2", "TERRITORY": "Pannala", "CUSTOMER": "Y", "FINAL NET AMOUNT": 540, "RETURN NOTE AMOUNT": 0,
             "CREATED DATE": DAY, "CREATED TIME": "12:40 PM", "DELIVERY": "Delivered", "ON DELIVERY RETURN": ""}]})
        self.assertEqual([r["status"] for r in rows], [X.WHOLE_RETURN, "Delivered"])

    def test_an_automatic_run_waits_for_the_answer(self):
        rid = ER.request(DAY, ["pivot"], "manual")
        threading.Timer(0.3, lambda: ER.finish_request(rid, "done")).start()
        self.assertEqual(ER.wait_for(rid, "manual", poll_s=0.05), "done")

    def test_a_scheduled_run_does_not_wait_forever(self):
        rid = ER.request(DAY, ["pivot"], "scheduled")
        old = ER.WAIT_SCHEDULED_S
        ER.WAIT_SCHEDULED_S = 0.2
        try:
            self.assertEqual(ER.wait_for(rid, "scheduled", poll_s=0.05), "timeout")
        finally:
            ER.WAIT_SCHEDULED_S = old
        self.assertEqual(ER.waiting(), [])

    def test_left_out_per_territory(self):
        """Rebuild & preview's picker: what's left out, territory by territory; totals use the rest."""
        self.assertEqual(ER.left_out_by_territory(DAY), {"bills": 0, "amount": 0, "territories": []})
        before = sum(b["amount"] or 0 for b in DR.get_bills(DAY)[0])
        ER.save(DAY, [{"kind": "bill", "key": "INV2", "on": False, "why": ""},
                      {"kind": "bill", "key": "INV3", "on": False, "why": ""},
                      {"kind": "bill", "key": "SO1", "on": False, "why": "test"}])
        lo = ER.left_out_by_territory(DAY)
        self.assertEqual(lo["bills"], 3)
        self.assertEqual(lo["territories"][0], {"territory": "Galle", "bills": 2, "amount": 26000})
        self.assertEqual(lo["territories"][1]["territory"], "TEST TERRITORY")
        after = DR.get_bills(DAY)[0]
        self.assertNotIn("INV2", {b["bill_no"] for b in after})
        self.assertAlmostEqual(before - sum(b["amount"] or 0 for b in after), 26000 + 500)

    def test_rebuild_can_ask_whatever_the_setting(self):
        """'Choose invoices to leave out first' on a fresh download: the run waits for you even with the review off."""
        import sfa_automation as SA
        seen = {}
        real = ER.wait_for

        def answer(rid, trigger, cancelled=lambda: False, poll_s=2.0):
            seen["live"] = SA.LIVE.snapshot().get("entry_review")
            ER.finish_request(rid, "done")
            return real(rid, trigger, cancelled, 0.01)
        ER.wait_for = answer
        try:
            self.assertIsNone(SA._review_entries(DAY, ["pivot"], "manual"))         # setting off: doesn't ask
            self.assertNotIn("live", seen)
            self.assertIsNone(SA._review_entries(DAY, ["pivot"], "manual", force=True))
            self.assertTrue(seen["live"]["by_territory"])
        finally:
            ER.wait_for = real


if __name__ == "__main__":
    unittest.main()
