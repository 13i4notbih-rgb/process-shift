"""Development-only checks. Running the suite never evaluates the control questions."""

import json
import re
import shutil
import subprocess
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ai import compare_intents
from ai.adapter import INTENTS
from processshift import demo, review

ROOT = Path(__file__).resolve().parents[1]


def model(page):
    return json.loads(re.search(r'id="model">(.*?)</script>', page, re.S).group(1))


class IntentTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_exact_development_index_and_no_service(self):
        with (
            patch("http.client.HTTPConnection", side_effect=AssertionError),
            patch("http.client.HTTPSConnection", side_effect=AssertionError),
        ):
            page = demo.render(demo.TRAINING, review.EXAMPLE)
        rows = model(page)["examples"]
        self.assertEqual(len(rows), 24)
        self.assertEqual(rows, demo.examples(demo.QUESTIONS))
        self.assertEqual(
            Counter((r["lang"], r["intent"]) for r in rows),
            {(lang, intent): 3 for lang in ("de", "en") for intent in INTENTS},
        )
        self.assertIn(compare_intents.MATCHER.read_text(encoding="utf-8"), page)
        for forbidden in (
            "openrouter.ai",
            "11434",
            "intent-eval.csv",
            "localStorage",
            "sessionStorage",
            "console.log(",
            "innerHTML",
            "sendBeacon",
        ):
            self.assertNotIn(forbidden, page)

    def test_escaped_example_and_missing_language(self):
        questions = self.root / "intents.csv"
        text = demo.QUESTIONS.read_text(encoding="utf-8")
        unsafe = "</script><img src=x>"
        questions.write_text(text.replace("Show our current process.", unsafe), encoding="utf-8")
        with patch.object(demo, "QUESTIONS", questions):
            page = demo.render(demo.TRAINING, review.EXAMPLE)
        self.assertNotIn(unsafe, page)
        self.assertIn(unsafe, [r["question"] for r in model(page)["examples"]])
        questions.write_text(text.replace("016,en,", "016,ru,"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "three development examples"):
            demo.examples(questions)

    def test_assistant_evidence_tracks_the_csv(self):
        path = self.root / "demo.csv"
        original = demo.TRAINING.read_text(encoding="utf-8")

        def evidence(text):
            path.write_text(text, encoding="utf-8")
            return model(demo.render(path, review.EXAMPLE))["evidence"]

        result = evidence(original.replace("2025-02-05", "2025-02-03"))
        self.assertIn("24 hours", result["example"])
        result = evidence(original.replace("2025-02-05", "2025-02-01"))
        self.assertEqual((result["blocked"], result["decidable"]), (1, 3))
        self.assertIn("Item J", result["example"])
        lines = original.splitlines()
        self.assertEqual(evidence("\n".join(lines[:5])), dict(blocked=0, decidable=1, filter="ALL"))
        self.assertEqual(evidence("\n".join(lines[:2])), dict(blocked=0, decidable=0, filter="ALL"))

    def test_manual_is_a_miss_and_matrices_include_it(self):
        predicted = ["RECEIPT_FIRST", "MANUAL", "CLARIFY", "RECEIPT_FIRST"]
        rows = [dict(expected=k, actual=v, ms=1) for k, v in zip(INTENTS, predicted, strict=True)]
        stats = compare_intents.summary(rows)
        self.assertEqual(stats["correct"], 2)
        self.assertEqual(stats["accuracy"], 0.5)
        self.assertEqual(stats["manual_rate"], 0.25)
        self.assertAlmostEqual(stats["macro_f1"], (2 / 3 + 1) / 4)
        self.assertEqual(stats["false_receipt_first"], 1)
        self.assertEqual(stats["confusion"]["SHOW_BASELINE"]["MANUAL"], 1)
        self.assertEqual(sum(sum(row.values()) for row in stats["confusion"].values()), 4)

    def test_hash_guard_precedes_control_evaluation(self):
        wrong = self.root / "wrong.csv"
        wrong.write_text("changed")
        with patch.object(compare_intents, "CONTROL", wrong):
            with self.assertRaisesRegex(ValueError, "control CSV hash"):
                compare_intents.compare()

    @unittest.skipUnless(shutil.which("node"), "Node required for the in-browser matcher")
    def test_development_calibration_excludes_each_query(self):
        # The control file need not even exist when choosing thresholds.
        with patch.object(compare_intents, "CONTROL", self.root / "absent.csv"):
            report = compare_intents.compare(calibrate=True)
        self.assertEqual(report["dataset"], "development-loo")
        self.assertNotIn("control", report["sha256"])
        settings = subprocess.check_output(
            ["node", "-p", "JSON.stringify(require('./processshift/intent.js').thresholds)"],
            cwd=ROOT,
            text=True,
        )
        self.assertEqual(
            json.loads(settings), {k: v["thresholds"] for k, v in report["methods"].items()}
        )
        for result in report["methods"].values():
            self.assertEqual(result["overall"]["n"], 24)
            self.assertEqual([s["n"] for s in result["languages"].values()], [12, 12])
            for trial in result["trials"]:
                self.assertNotEqual(trial["id"], trial.get("nearest"))
                self.assertNotIn("question", trial)
