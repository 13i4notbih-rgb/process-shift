import tempfile
import unittest
from pathlib import Path

from starter.core import from_csv

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "demo.csv"


class StarterTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "fixture.csv"

    def test_user_change(self):
        src = EXAMPLE.read_text(encoding="utf-8")
        for date, expected in [
            ("2025-02-01T18:00:00Z", [3, 1, 5, 1]),
            ("2025-02-02T10:00:00Z", [2, 1, 6, 1]),
        ]:
            self.path.write_text(src.replace("2025-02-05T10:00:00Z", date), encoding="utf-8")
            self.assertEqual(list(from_csv(self.path)["counts"].values()), expected)

    def test_wrong_header(self):
        self.path.write_text("a,b,c\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "header"):
            from_csv(self.path)

    def test_no_timezone(self):
        self.path.write_text(EXAMPLE.read_text().replace("10:00:00Z", "10:00:00-00:00", 1))
        with self.assertRaisesRegex(ValueError, "line 2"):
            from_csv(self.path)

    def test_reproducibility(self):
        self.assertEqual(from_csv(EXAMPLE), from_csv(EXAMPLE))
