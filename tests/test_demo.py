"""Offline demo acceptance checks with isolated inputs and outputs."""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from processshift import demo, repair, review
from starter.core import from_csv

ROOT = Path(__file__).resolve().parents[1]


class Demo(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        for folder in ("processshift", "lab", "starter"):
            shutil.copytree(
                ROOT / folder, self.root / folder, ignore=shutil.ignore_patterns("__pycache__")
            )
        (self.root / "question_search").mkdir()
        for name in ("__init__.py", "questions.py", "intents.csv"):
            shutil.copyfile(ROOT / "question_search" / name, self.root / "question_search" / name)
        examples = self.root / "examples"
        examples.mkdir()
        self.csv = examples / "demo.csv"
        self.run_file = examples / "repair-run.json"
        shutil.copyfile(demo.TRAINING, self.csv)
        shutil.copyfile(review.EXAMPLE, self.run_file)
        self.output = self.root / "out/demo/index.html"

    def build(self, failure=None):
        result = subprocess.run(
            [sys.executable, "-B", "-S", "-m", "processshift.demo"],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if failure:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(failure, result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn(str(self.output), result.stdout)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(self.output))
        return self.output.read_text(encoding="utf-8")

    def test_clean_build_repeat_and_isolation(self):
        first = self.build()
        out = self.root / "out"
        self.assertEqual([p for p in out.rglob("*") if p.is_file()], [self.output])
        review.run(out / "review")
        for filename in ("links.html", "links.json", "report.html"):
            (out / filename).write_text("another report")

        def inventory():
            return {
                p: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in out.rglob("*")
                if p.is_file() and p != self.output
            }

        before = inventory()
        self.assertEqual(first, self.build())
        self.assertEqual(before, inventory())

    def test_sources_and_evidence(self):
        page = self.build()
        self.assertIn('<html lang="en">', page)
        self.assertNotRegex(page, r"<(?:link|iframe)\b|\ssrc=|\bfetch\(|XMLHttpRequest|@import")
        self.assertIn("default-src 'none'", page)
        resources = re.findall(r"<(style|script)>(.*?)</\1>", page, re.S)
        self.assertEqual([tag for tag, _ in resources], ["style", "script"])
        for tag, content in resources:
            self.assertIn(f"'sha256-{demo.digest(content)}'", page, tag)
        for text in (
            "examples/demo.csv",
            "BPI Challenge 2019",
            "Historical risk estimate",
            "251,734",
            "186,136",
            "13,883",
            "7.46%",
            "https://doi.org/10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1",
            "examples/repair-run.json",
            "CSV item C and bill PS-C are unrelated",
            "4/5",
            "5/5",
            "Simulated approval",
            "1 draft",
            "0 duplicates on retry",
        ):
            self.assertIn(text, page)
        proof = review.read(self.run_file)
        for attempt in proof["attempts"]:
            self.assertIn(f"<b>{attempt['case']}</b> {attempt['bill']}", page)
        self.assertIn(proof["result"]["draft"], page)
        self.assertIn(str(proof["run"]), page)
        self.assertEqual(page.count("<time "), 31 + len(proof["result"]["audit"]))

    def test_items_and_time_difference(self):
        page = self.build()
        report = from_csv(self.csv)
        self.assertEqual(report["cases"], 10)
        self.assertIn("2 <span>of 4</span>", page)
        self.assertIn("50%", page)
        for state, count in report["counts"].items():
            self.assertEqual(page.count(f'data-state="{state}"'), count)
            self.assertIn(f'data-filter="{state}"', page)
        self.assertIn(
            "Invoice <code>b2</code> came <b>72 hours</b> before receipt <code>b3</code>", page
        )
        self.assertIn("payment delay", page)
        for case in report["decisions"]:
            for event in case["timeline"]:
                self.assertIn(f'datetime="{event["utc"]}"', page)

    def test_recalculate_after_csv_change(self):
        self.csv.write_text(self.csv.read_text().replace("2025-02-05", "2025-02-01"))
        page = self.build()
        self.assertNotIn("72 hours", page)
        self.assertIn("1 <span>of 3</span>", page)  # B is now tied with its order.
        self.assertEqual(page.count('data-state="REVIEW"'), 6)

    def test_no_decidable_items(self):
        self.csv.write_text("\n".join(self.csv.read_text().splitlines()[:2]))
        page = self.build()
        self.assertIn("No in-scope items", page)
        self.assertNotIn('class="ring"', page)
        self.assertIn('data-filter="ALL" aria-pressed="true"', page)

    def test_no_false_success_after_bad_csv(self):
        self.build()
        self.csv.write_text("bad,header\n")
        self.build(failure="demo.csv")
        page = self.output.read_text(encoding="utf-8")
        self.assertIn("Demo unavailable", page)
        self.assertNotIn("Approve", page)
        self.assertNotIn("5/5", page)

    def test_reject_broken_recording(self):
        proof = review.read(self.run_file)
        for field in ("inputs", "predictions", "attempts", "result"):
            with self.subTest(field=field):
                self.run_file.write_text(json.dumps({**proof, field: None}))
                self.build(failure="repair-run.json")
                self.assertFalse(self.output.exists())
        self.run_file.write_text('{"run": 1, "run": 2}')
        self.build(failure="Repeated JSON key")
        proof["attempts"][3]["actual"] = "DRAFT"
        self.run_file.write_text(json.dumps(proof))
        self.build(failure="Unexpected ERP outcome for C")
        self.assertFalse(self.output.exists())

    def test_reject_missing_approval_and_duplicates(self):
        for key in ("audit", "drafts", "insert_calls", "plan"):
            with self.subTest(key=key):
                proof = review.read(review.EXAMPLE)
                if key == "audit":
                    del proof["result"]["audit"][2]
                elif key == "plan":
                    proof["result"]["plan"]["id"] = "other"
                else:
                    proof["result"][key] = 2
                self.run_file.write_text(json.dumps(proof))
                self.build(failure="repair-run.json")
                self.assertFalse(self.output.exists())

    def test_rejected_invoice_cannot_claim_a_control_draft(self):
        self.build()
        proof = review.read(self.run_file)
        # Reusing an existing ID defeats a check that only counts distinct IDs.
        proof["attempts"][3]["invoice"] = proof["attempts"][0]["invoice"]
        self.run_file.write_text(json.dumps(proof))
        self.build(failure="Rejected attempt C")
        page = self.output.read_text(encoding="utf-8")
        self.assertIn("Demo unavailable", page)
        self.assertNotIn("5/5", page)
        self.assertNotIn("Approve", page)

    def test_result_fields_must_match_the_recorded_outcome(self):
        for i, key, value in (
            (1, "total_eur", 50),
            (0, "invoice", True),
            (0, "invoice", " "),
            (2, "reason", "PurchaseInvoice.pr_required"),
        ):
            with self.subTest(field=key, value=value):
                proof = review.read(review.EXAMPLE)
                proof["attempts"][i][key] = value
                self.run_file.write_text(json.dumps(proof))
                with self.assertRaisesRegex(ValueError, "repair-run.json"):
                    demo.render(self.csv, self.run_file)

    def test_bad_evidence_cannot_be_rendered_as_a_success(self):
        proof = review.read(self.run_file)
        for field, invalid in (("drafts", True), ("expected", "BLOCK"), ("input_link", 1)):
            with self.subTest(field=field):
                original = proof["attempts"][0][field]
                proof["attempts"][0][field] = invalid
                self.run_file.write_text(json.dumps(proof))
                with self.assertRaisesRegex(ValueError, "Inconsistent recorded attempt A"):
                    demo.render(self.csv, self.run_file)
                proof["attempts"][0][field] = original
        proof["result"]["audit"][0]["actor"] = ""
        self.run_file.write_text(json.dumps(proof))
        with self.assertRaisesRegex(ValueError, "actor"):
            demo.render(self.csv, self.run_file)

    def test_escape_text_and_embedded_json(self):
        unsafe = "</script><img src=x>&"
        self.csv.write_text(self.csv.read_text().replace("B,b2,", f"B,{unsafe},"))
        proof = review.read(self.run_file)
        plan = proof["result"]["plan"]
        plan["snapshot"]["terms"]["warehouse"] = unsafe
        proof["result"]["plan"] = repair.propose(plan["snapshot"], plan["site"])
        proof["result"]["audit"][0]["actor"] = unsafe
        self.run_file.write_text(json.dumps(proof))
        page = self.build()
        self.assertNotIn("<img", page)
        self.assertIn("&lt;/script&gt;&lt;img src=x&gt;&amp;", page)
        self.assertEqual(page.count("</script>"), 2)
        payload = re.search(r'id="model">(.*?)</script>', page, re.S).group(1)
        self.assertEqual(json.loads(payload)["after"]["terms"]["warehouse"], unsafe)
