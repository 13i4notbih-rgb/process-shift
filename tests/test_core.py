import random
import unittest
from pathlib import Path

from starter.core import analyse, from_csv, parse
from starter.report import render

DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo.csv"


def item(n, action, day, scope="GOODS", case="T"):
    return parse(
        dict(
            case_id=case,
            event_id=str(n),
            occurred_at=f"2026-01-{day:02d}T12:00:00Z",
            activity=action,
            scope=scope,
        )
    )


def seq(kinds):
    return [item(i, k, i) for i, k in enumerate(kinds.split(), 1)]


class ProcessTest(unittest.TestCase):
    def test_examples(self):
        r = from_csv(DEMO)
        self.assertEqual((r["events"], r["duplicates"], r["cases"], r["decidable"]), (31, 1, 10, 4))
        self.assertEqual(r["counts"], dict(PASS=2, BLOCK=2, REVIEW=5, EXCLUDED=1))
        self.assertEqual(r["blocked_fraction"], 0.5)
        self.assertEqual(
            [x["state"] for x in r["decisions"]],
            [
                "PASS",
                "BLOCK",
                "REVIEW",
                "EXCLUDED",
                "REVIEW",
                "REVIEW",
                "REVIEW",
                "REVIEW",
                "PASS",
                "BLOCK",
            ],
        )
        self.assertEqual(
            [x["delta_hours"] for x in r["decisions"] if x["state"] == "BLOCK"], [72, 2.5]
        )
        self.assertEqual(r["ties_skipped_in_dfg"], 1)
        self.assertEqual(sum(v["count"] for v in r["variants"]), 9)
        self.assertEqual(sum(v["count"] for v in r["edges"]), 19)

    def test_order_invariant(self):
        sample = seq("ORDER INVOICE RECEIPT CLEAR")
        ref = analyse(sample)
        for i in range(25):
            random.Random(i).shuffle(sample)
            self.assertEqual(analyse(sample), ref)

    def test_exceptions(self):
        for names, reason in [
            ("ORDER INVOICE", "INCOMPLETE"),
            ("ORDER RECEIPT INVOICE CANCEL", "REVERSAL"),
            ("RECEIPT ORDER INVOICE", "ORDER_SEQUENCE"),
            ("ORDER RECEIPT INVOICE INVOICE", "MULTIPLE_DOCUMENTS"),
        ]:
            with self.subTest(names=names):
                result = analyse(seq(names))
                self.assertEqual(result["decisions"][0]["reason"], reason)
                self.assertIsNone(result["blocked_fraction"])

    def test_uncertain_scope(self):
        self.assertEqual(analyse([item(1, "ORDER", 1, "UNKNOWN")])["counts"]["REVIEW"], 1)

    def test_same_time(self):
        r = analyse([item(1, "ORDER", 1), item(2, "RECEIPT", 2), item(3, "INVOICE", 2)])
        self.assertEqual(r["decisions"][0]["reason"], "AMBIGUOUS_TIME")
        self.assertEqual(r["edges"], [])

    def test_duplicate_collision(self):
        with self.assertRaises(ValueError):
            analyse([item(1, "ORDER", 1), item(1, "INVOICE", 1)])

    def test_no_cross_case_edges(self):
        r = analyse([item(1, "ORDER", 1), item(2, "INVOICE", 2, case="V")])
        self.assertEqual(r["edges"], [])

    def test_invalid_values(self):
        base = dict(
            case_id="t",
            event_id="a",
            activity="ORDER",
            occurred_at="2025-01-01T00:00:00Z",
            scope="GOODS",
        )
        for key, bad in [
            ("activity", "OTHER123"),
            ("case_id", ""),
            ("scope", "foo"),
            ("occurred_at", "2025-01-01T00:00:00"),
            ("occurred_at", "2025-11-31T12:00:00Z"),
        ]:
            with self.assertRaises(ValueError):
                parse({**base, key: bad})

    def test_empty(self):
        with self.assertRaises(ValueError):
            analyse([])

    def test_escape(self):
        result = analyse([item(1, "ORDER", 1, case="<em>txt</em>")])
        html = render(dict(**result, sha256="test"))
        self.assertNotIn("<em>txt</em>", html)
        self.assertIn("&lt;em&gt;", html)
