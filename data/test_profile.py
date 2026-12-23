"""Small synthetic fixtures. No download and no data from the BPI archive."""

import contextlib
import gzip
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from data.profile_bpi import main, profile


def event(stamp):
    return (
        '<event><string key="concept:name" value="Check"/>'
        f'<date key="time:timestamp" value="{stamp}"/></event>'
    )


def sample():
    events = "".join(
        event(s)
        for s in (
            "2025-03-01T10:00:00+01:00",
            "2025-03-01T09:00:00Z",
            "2025-03-01T08:59:59.999+0000",
            "2025-03-01T10:00:00",
            "2025-03-01",
            "2025-02-31T12:00:00Z",
        )
    )
    return (
        '<log xmlns="http://www.xes-standard.org/">'
        '<global scope="event"><date key="time:timestamp" value="unused"/></global>'
        '<trace><string key="concept:name" value="A"/>'
        '<string key="Item Category" value="test"/>'
        f"{events}<event/></trace><trace/><trace>{event('2025-03-01T09:00:00Z')}"
        "</trace></log>"
    ).encode()


class ProfileTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.file = Path(temp.name) / "mini.xes"
        self.file.write_bytes(sample())

    def test_profile(self):
        result = profile(self.file)
        n = result["observed"]
        self.assertEqual((n["events"], n["traces"], n["empty_traces"]), (8, 3, 1))
        self.assertEqual((n["missing_trace_id"], n["missing_activity"]), (2, 1))
        self.assertEqual(result["activity_counts"], {"Check": 7})
        self.assertEqual(result["attribute_counts"]["event"]["time:timestamp"], 7)
        self.assertEqual(result["item_category_counts"]["test"], 1)
        self.assertEqual(result["xes_sha256"], hashlib.sha256(sample()).hexdigest())
        self.assertFalse(result["counts_match"])

    def test_ties_and_dates(self):
        report = profile(self.file)
        n = report["observed"]
        for key in (
            "traces_with_ties",
            "extra_events_at_same_instant",
            "reverse_steps",
            "missing_time",
            "invalid_time",
            "naive_time",
            "date_only",
        ):
            self.assertEqual(n[key], 1, key)
        self.assertEqual(n["usable_time"], 4)
        self.assertEqual(report["first_utc"], "2025-03-01T08:59:59.999000+00:00")
        self.assertEqual(report["last_utc"], "2025-03-01T09:00:00+00:00")

    def test_formats(self):
        raw = profile(self.file)
        for suffix in (".xes.gz", ".xes_.gz", ".zip"):
            f = self.file.with_suffix(suffix)
            if suffix == ".zip":
                with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
                    z.writestr("nested/one.xes", sample())
            else:
                f.write_bytes(gzip.compress(sample()))
            self.assertEqual(profile(f), raw)
            with self.assertRaises(ValueError):
                profile(f, byte_limit=5)

    def test_bad_zip(self):
        path = self.file.with_suffix(".zip")
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("one.xes", b"<log/>")
            z.writestr("two.xes", b"<log/>")
        with self.assertRaises(ValueError):
            profile(path)

    def test_no_dtd_bad_root_or_ambiguous_values(self):
        for xml in (
            "<!DOCTYPE log><log/>",
            "<not_xes/>",
            "<log><event/></log>",
            '<log><trace><event><date key="time:timestamp" value="1"/>'
            '<date key="time:timestamp" value="2"/></event></trace></log>',
        ):
            self.file.write_text(xml, encoding="utf-8")
            with self.assertRaises(ValueError):
                profile(self.file)

    def test_strict_cli(self):
        buf = io.StringIO()
        with (
            patch("sys.argv", ["profile_bpi", str(self.file), "--strict"]),
            contextlib.redirect_stdout(buf),
        ):
            self.assertEqual(main(), 2)
        self.assertFalse(json.loads(buf.getvalue())["counts_match"])


if __name__ == "__main__":
    unittest.main()
