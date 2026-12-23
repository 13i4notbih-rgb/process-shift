"""Contract tests for the pre-save boundary, independent of production systems."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

from processshift.__main__ import SAMPLE, run
from processshift.links import Decision, check, evaluate
from processshift.report import render


class ReceiptLinks(unittest.TestCase):
    def setUp(self):
        self.rows = json.loads(SAMPLE.read_text())
        self.first = self.rows[0]

    def test_examples(self):
        forecast = evaluate(self.rows)
        self.assertEqual(
            [r["state"] for r in forecast], ["READY", "BLOCK", "READY", "BLOCK", "READY"]
        )
        self.assertEqual(
            [r["reason"] for r in forecast],
            [
                "LINK_VERIFIED",
                "RECEIPT_PENDING",
                "LINK_VERIFIED",
                "LINK_MISSING",
                "RECEIPT_OPTIONAL",
            ],
        )
        self.assertEqual([r["attempt"] for r in forecast if r["presence"] != r["state"]], ["C"])

    def test_forecast_does_not_read_labels_or_attempt_ids(self):
        for row in self.rows:
            self.assertEqual(
                check(row), check({**row, "attempt": "X", "expected": "BLOCK", "actual": "DRAFT"})
            )

    def test_unknown_is_not_explicit_null(self):
        inv = self.rows[3]["invoice"]
        self.assertIsNone(inv.pop("pr_detail"))
        self.assertEqual(check(self.rows[3]), Decision("REVIEW", "LINK_UNKNOWN"))

    def test_empty_list_is_not_unknown_history(self):
        self.rows[1].pop("receipts")
        self.assertEqual(check(self.rows[1]), Decision("REVIEW", "RECEIPT_HISTORY_UNKNOWN"))

    def test_receipt_must_be_submitted(self):
        for value in (0, 2, True, "1", None):
            self.first["receipts"][0]["docstatus"] = value
            self.assertEqual(check(self.first).reason, "RECEIPT_UNVERIFIED")

    def test_unsubmitted_order(self):
        self.first["order"]["docstatus"] = 0
        self.assertEqual(check(self.first).reason, "ORDER_UNVERIFIED")

    def test_overlapping_ids_cannot_cross_companies_suppliers_or_items(self):
        for key in ("company", "supplier", "item_code"):
            for name in ("invoice", "receipts"):
                row = copy.deepcopy(self.first)
                (row["invoice"] if name == "invoice" else row["receipts"][0])[key] = "another"
                self.assertEqual(check(row).state, "REVIEW")

    def test_correct_header_wrong_line(self):
        for doc, key, reason in [
            (self.first["invoice"], "pr_detail", "LINK_MISMATCH"),
            (self.first["invoice"], "po_detail", "ORDER_MISMATCH"),
            (self.first["receipts"][0], "purchase_order_item", "RECEIPT_ORDER_MISMATCH"),
        ]:
            old, doc[key] = doc[key], "wrong-line"
            self.assertEqual(check(self.first).reason, reason)
            doc[key] = old

    def test_dangling_link_even_if_optional(self):
        self.first.update(required=False, receipts=[])
        self.assertEqual(check(self.first), Decision("REVIEW", "LINK_MISMATCH"))

    def test_partial_link(self):
        for missing in ("pr_detail", "purchase_receipt"):
            for value in ("", None, False, "   "):
                row = copy.deepcopy(self.first)
                row["invoice"][missing] = value
                self.assertEqual(check(row).reason, "PARTIAL_LINK")

    def test_no_guessing_if_multiple_receipts(self):
        self.first["receipts"].append(copy.deepcopy(self.first["receipts"][0]))
        self.assertEqual(check(self.first).reason, "MULTIPLE_RECEIPTS")

    def test_unknown_policy_and_scope(self):
        for policy in (0, 1, None, "No", "false"):
            self.assertEqual(check(dict(self.first, required=policy)).state, "REVIEW")
        self.assertEqual(check(dict(self.first, scope="service")).state, "REVIEW")

    def test_duplicate_attempt_but_retry_with_same_bill_is_valid(self):
        self.assertEqual(len(evaluate(self.rows[1:3])), 2)
        with self.assertRaises(ValueError):
            evaluate([self.first, self.first])

    def test_bad_envelope(self):
        for data in (None, {}, [], [1], [{"attempt": ""}]):
            with self.assertRaises(ValueError):
                evaluate(data)

    def test_invalid_export_does_not_clobber_input(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "links.json"
            target.write_text('[{"attempt":"x", "attempt":"y"}]')
            with self.assertRaisesRegex(ValueError, "overwrite"):
                run(target, Path(d))
            with self.assertRaisesRegex(ValueError, "Repeated"):
                run(target, Path(d) / "other")

    def test_offline_report_escapes_all_identifiers(self):
        self.first["attempt"] = "<b>unsafe</b>"
        self.first["invoice"]["bill"] = "<script>alert(1)</script>"
        html = render(self.rows, evaluate(self.rows))
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;b&gt;unsafe&lt;/b&gt;", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("github.com", html)
        self.assertIn("LINK_MISSING", html)
