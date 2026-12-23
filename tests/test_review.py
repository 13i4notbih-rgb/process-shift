import copy
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from lab.check_repair import verify_repair
from processshift.__main__ import SAMPLE
from processshift.links import check
from processshift.repair import scan
from processshift.review import EXAMPLE, recorded, run


class ReviewQueue(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = Path(d.name)
        self.output = self.folder / "result"
        self.ticket = self.folder / "decision.json"
        self.data = self.folder / "cases.json"
        self.rows = json.loads(SAMPLE.read_text())
        self.plan = scan(self.rows, "local")[0]

    def decide(self, decision, **extra):
        ticket = dict(id=self.plan["id"], decision=decision, actor="operator", **extra)
        self.ticket.write_text(json.dumps(ticket))

    def use(self, decision=None):
        self.data.write_text(json.dumps(self.rows))
        return run(self.output, source=self.data, site="local", decision=decision)

    def test_decision_round_trip(self):
        (row,) = self.use()
        self.assertEqual(row["state"], "PENDING")
        self.assertEqual(list(self.output.glob("corrected-*")), [])
        self.decide("approve")
        (row,) = self.use(self.ticket)
        self.assertEqual(row["state"], "APPROVED")
        (corrected,) = self.output.glob("corrected-*.json")
        self.assertEqual(check(json.loads(corrected.read_text())[0]).reason, "LINK_VERIFIED")
        with self.assertRaisesRegex(ValueError, "Already decided"):
            self.use(self.ticket)
        self.assertEqual(len(self.use()[0]["history"]), 3)

    def test_rejection(self):
        self.decide("reject")
        (row,) = self.use(self.ticket)
        self.assertEqual(row["state"], "REJECTED")
        self.assertFalse(any(self.output.glob("corrected-*")))

    def test_no_patches_in_tickets(self):
        self.decide("approve", changes={"bill": "changed"})
        with self.assertRaises(ValueError):
            self.use(self.ticket)

    def test_changed_source(self):
        self.decide("approve")
        self.rows[3]["receipts"][0]["line"] = "new-line"
        with self.assertRaisesRegex(ValueError, "stale"):
            self.use(self.ticket)

    def test_escaped_document_text(self):
        self.rows[3]["invoice"]["bill"] = "</script><img src=x>"
        (row,) = self.use()
        page = (self.output / row["page"]).read_text()
        self.assertNotIn("<img src=x>", page)
        self.assertIn("&lt;img src=x&gt;", page)

    def test_no_safe_repair(self):
        del self.rows[3]
        self.assertEqual(self.use(), [])

    def test_recorded_lab_evidence(self):
        proof = json.loads(EXAMPLE.read_text())
        plan = proof["result"]["plan"]
        self.assertEqual(run(self.output)[0]["id"], plan["id"])
        receipt = proof["inputs"][3]
        original = {k: v for k, v in receipt.items() if k != "terms"}

        def verify(result):
            return verify_repair(
                [
                    "PS_PROPOSAL " + json.dumps(plan),
                    "PS_REPAIR " + json.dumps(result),
                    "PS_COMPLETE",
                ],
                original,
            )

        self.assertEqual(verify(proof["result"])["drafts"], 1)
        for key in ("drafts", "insert_calls"):
            bad = copy.deepcopy(proof["result"])
            bad[key] = 2
            with self.assertRaises(ValueError):
                verify(bad)
        bad = copy.deepcopy(proof["result"])
        del bad["audit"][2]
        with self.assertRaises(ValueError):
            verify(bad)

    def test_recorded_rejection_is_required(self):
        proof = json.loads(EXAMPLE.read_text())
        proof["attempts"][3]["actual"] = "DRAFT"
        with self.assertRaises(ValueError):
            recorded(proof)

    def test_correction_cannot_reuse_another_invoice(self):
        proof = json.loads(EXAMPLE.read_text())
        duplicate = proof["attempts"][0]["invoice"]
        proof["result"]["draft"] = duplicate
        for event in proof["result"]["audit"][-2:]:
            event["draft"] = duplicate
        with self.assertRaisesRegex(ValueError, "control draft"):
            recorded(proof)
