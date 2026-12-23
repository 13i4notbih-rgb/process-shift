import copy
import json
import tempfile
import unittest
from pathlib import Path

from lab.verify import summary
from processshift.__main__ import SAMPLE, run
from processshift.links import evaluate

OBS = SAMPLE.with_name("erpnext.json")


class LabEvidence(unittest.TestCase):
    def setUp(self):
        self.ins = json.loads(SAMPLE.read_text())
        self.ref = json.loads(OBS.read_text())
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

    def test_no_observed_labels_in_custom_reports(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            result = run(SAMPLE, folder, reference=OBS)
            self.assertEqual(len(result["comparison"]), 5)
            self.assertIn(str(self.ref["run"]), (folder / "links.html").read_text())
            custom = folder / "custom.json"
            changed = copy.deepcopy(self.ins)
            changed[0]["invoice"]["pr_detail"] = None
            custom.write_text(json.dumps(changed))
            with self.assertRaisesRegex(ValueError, "different input"):
                run(custom, folder, reference=OBS)
            result = run(custom, folder)
            self.assertNotIn("comparison", result)
            self.assertNotIn("github.com", (folder / "links.html").read_text())
