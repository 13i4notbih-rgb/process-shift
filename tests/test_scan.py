import gzip
import json
import tempfile
import unittest
from pathlib import Path

from starter.scan_xes import scan
from starter.synthetic import generate

M = Path(__file__).resolve().parents[1] / "examples" / "mapping.json"


class StreamTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "small.xes.gz"
        generate(self.file, 10)

    def test_independent(self):
        result = scan(self.file, M)
        self.assertEqual(result["counts"], dict(PASS=8, BLOCK=2, REVIEW=0, EXCLUDED=0))
        self.assertEqual(result["observed"]["events"], 40)
        self.assertEqual(result["observed"]["reverse_steps"], 2)
        self.assertEqual(sum(r["count"] for r in result["edges"]), 30)

    def test_unknown(self):
        names = json.loads(M.read_text())
        names["activities"].pop("Record Invoice Receipt")
        tmp = self.file.with_suffix(".json")
        tmp.write_text(json.dumps(names))
        result = scan(self.file, tmp)
        self.assertEqual(result["counts"]["REVIEW"], 10)
        self.assertEqual(result["unknown_activities"], ["Record Invoice Receipt"])

    def test_duplicate_trace(self):
        alt = self.file.with_suffix("")
        alt.write_bytes(gzip.decompress(self.file.read_bytes()).replace(b"S0000002", b"S0000001"))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            scan(alt, M)

    def test_no_overwrite(self):
        with self.assertRaises(FileExistsError):
            generate(self.file, 1)
