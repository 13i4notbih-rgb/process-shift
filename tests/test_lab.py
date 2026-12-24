import copy
import json
import unittest
from hashlib import sha256

from erpnext_lab.check_repair import verify_repair
from erpnext_lab.links import evaluate
from erpnext_lab.verify import RECORDED, compare, summary

INVOICES = RECORDED / "invoices.json"


class LabEvidence(unittest.TestCase):
    def setUp(self):
        self.ins = json.loads(INVOICES.read_text())
        self.ref = json.loads((RECORDED / "outcomes.json").read_text())
        self.predicted = evaluate(self.ins)

    def transcript(self):
        lines = ["PS_VERSION " + json.dumps(self.ref["versions"])]
        for inp, forecast, out in zip(self.ins, self.predicted, self.ref["attempts"], strict=True):
            for key, obj in (("INPUT", inp), ("PREDICT", forecast), ("CASE", out)):
                lines.append(f"PS_{key} " + json.dumps(obj))
        return lines + ["PS_COMPLETE"]

    def test_recorded_run(self):
        self.assertEqual(self.predicted, self.ref["predictions"])
        ok, report = summary(self.transcript(), [])
        self.assertTrue(ok)
        self.assertIn("presence alone matched 4/5", report)
        self.assertIn("Checking links matched 5/5", report)
        self.assertIn("| C | Receipt exists, link missing | DRAFT | BLOCK | BLOCK |", report)

    def test_prediction_cannot_be_replaced_after_outcome(self):
        self.predicted[3]["state"] = "READY"
        with self.assertRaisesRegex(ValueError, "Pre-insert"):
            summary(self.transcript(), [])

    def test_error_or_duplicate_is_not_a_valid_rejection(self):
        for field, value in (("reason", "network_error"), ("drafts", 1), ("actual", "DRAFT")):
            case = self.ref["attempts"][1]
            original = case[field]
            case[field] = value
            with self.assertRaises(ValueError):
                summary(self.transcript(), [])
            case[field] = original

    def test_fail_closed_on_unfinished_or_out_of_order_evidence(self):
        logs = self.transcript()
        for bad in [
            logs[:-1],
            logs + [logs[-1]],
            logs[:1] + logs[2:],
            logs[:1] + [logs[2], logs[1]] + logs[3:],
        ]:
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                summary(bad, [])

    def test_replay_preserves_retry_identity(self):
        self.ins[2]["invoice"]["bill"] = self.ref["attempts"][2]["bill"] = "DIFFERENT"
        with self.assertRaisesRegex(ValueError, "retry"):
            summary(self.transcript(), [])

    def test_outcomes_belong_to_these_invoices(self):
        self.assertEqual(self.ref["inputs_sha256"], sha256(INVOICES.read_bytes()).hexdigest())


class RecordedRepair(unittest.TestCase):
    def setUp(self):
        self.run = json.loads((RECORDED / "repair.json").read_text())
        self.result = self.run["result"]

    def verify(self):
        lines = [
            "PS_PROPOSAL " + json.dumps(self.result["plan"]),
            "PS_REPAIR " + json.dumps(self.result),
            "PS_COMPLETE",
        ]
        return verify_repair(lines, self.run["inputs"][3])

    def test_one_draft_after_a_rejection_and_a_retry(self):
        rows = compare(self.run["inputs"], self.run["predictions"], self.run["attempts"])
        self.assertEqual(
            [r["observed"] for r in rows], ["DRAFT", "BLOCK", "DRAFT", "BLOCK", "DRAFT"]
        )
        self.assertEqual(self.verify()["drafts"], 1)
        self.assertNotIn(self.result["draft"], [r.get("invoice") for r in self.run["attempts"]])

    def test_altered_evidence_is_refused(self):
        original = copy.deepcopy(self.result)
        for change in (
            lambda r: r.update(drafts=2),
            lambda r: r.update(insert_calls=2),
            lambda r: r["audit"].pop(2),
        ):
            self.result = copy.deepcopy(original)
            change(self.result)
            with self.assertRaises(ValueError):
                self.verify()
