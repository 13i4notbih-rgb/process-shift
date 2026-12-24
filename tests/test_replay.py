import gzip
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from processshift.log import profile
from processshift.replay import AFTER, BEFORE, EXTRA, MAPPING, Replay, assess

NAMES = {
    "o": "Create Purchase Order Item",
    "r": "Record Goods Receipt",
    "i": "Record Invoice Receipt",
    "v": "Vendor creates invoice",
    "x": "Cancel Goods Receipt",
    "s": "Record Service Entry Sheet",
    "?": "unknown",
}
ITEM = {"Item Category": BEFORE, "Item Type": "Standard", EXTRA[1]: "true", EXTRA[2]: "false"}


def day(number, month=1):
    return datetime(2018, month, number, tzinfo=UTC)


def events(keys):
    """One event a day, in the order of the letters."""
    return [(NAMES[key], day(number)) for number, key in enumerate(keys, 1)]


def xes(*traces):
    xml = ['<log xmlns="http://www.xes-standard.org/">']
    for number, (attributes, history) in enumerate(traces):
        xml.append("<trace>")
        for key, value in {**attributes, "concept:name": str(number)}.items():
            xml.append(f'<string key="{key}" value="{value}"/>')
        for name, at in history:
            stamp = at.isoformat().replace("+00:00", "+0000")
            xml.append(
                f'<event><string key="concept:name" value="{name}"/>'
                f'<date key="time:timestamp" value="{stamp}"/></event>'
            )
        xml.append("</trace>")
    return gzip.compress("".join([*xml, "</log>"]).encode())


class ReplayTest(unittest.TestCase):
    def test_every_label_of_the_log_has_a_place(self):
        self.assertEqual(len(MAPPING), 42)

    def test_order_of_documents(self):
        for keys, state, reason in [
            ("oir", "BLOCK", "INVOICE_BEFORE_RECEIPT"),
            ("ori", "PASS", "RECEIPT_BEFORE_INVOICE"),
            ("ovr", "REVIEW", "INCOMPLETE"),
            ("orri", "REVIEW", "MULTIPLE_DOCUMENTS"),
            ("orix", "REVIEW", "REVERSAL"),
            ("orsi", "REVIEW", "SERVICE"),
            ("o?i", "REVIEW", "UNMAPPED"),
            ("", "REVIEW", "INVALID"),
        ]:
            with self.subTest(keys):
                self.assertEqual(assess(ITEM, events(keys))[:2], (state, reason))

    def test_items_that_the_rule_does_not_cover(self):
        for change, expected in [
            ({"Item Category": "2-way match"}, ("EXCLUDED", "OUT_OF_SCOPE")),
            ({EXTRA[2]: "true"}, ("REVIEW", "FLAGS")),
            ({"Item Type": "Service"}, ("REVIEW", "SERVICE")),
        ]:
            with self.subTest(change):
                self.assertEqual(assess({**ITEM, **change}, events("ori"))[:2], expected)

    def test_times_that_prove_nothing(self):
        order, invoice, _ = events("oir")
        for when in (day(2), day(1)):
            history = [order, invoice, (NAMES["r"], when)]
            self.assertEqual(assess(ITEM, history)[1], "AMBIGUOUS_TIME")
        old = [(NAMES["o"], datetime(1948, 1, 26, tzinfo=UTC)), *events("ori")[1:]]
        self.assertEqual(assess(ITEM, old)[1], "OLD_DATE")

    def test_whole_log(self):
        after = {**ITEM, "Item Category": AFTER, EXTRA[2]: "true"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "log.xes.gz"
            path.write_bytes(
                xes(
                    (ITEM, events("ovir")),
                    (ITEM, events("ori")),
                    (ITEM, events("oir")[::-1]),  # written down in the wrong order
                    (ITEM, events("orir")),
                    ({**ITEM, "Item Category": "2-way match"}, events("oi")),
                    (after, events("ori")),
                )
            )
            report = profile(path, visitor=Replay())
        self.assertEqual(report["counts"], {"PASS": 2, "BLOCK": 2, "REVIEW": 1, "EXCLUDED": 1})
        self.assertEqual(report["observed"]["traces"], 6)

    def test_the_same_item_twice(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "log.xes.gz"
            twice = gzip.decompress(xes((ITEM, events("ori")), (ITEM, events("oir"))))
            path.write_bytes(gzip.compress(twice.replace(b'value="1"', b'value="0"')))
            with self.assertRaisesRegex(ValueError, "unique item"):
                profile(path, visitor=Replay())
