"""A small synthetic XES with known ordering, clock, scope and boundary cases."""

from datetime import UTC, datetime, timedelta, timezone
from xml.etree import ElementTree as ET

BASE = datetime(2019, 1, 2, tzinfo=UTC)
HOUR = 3_600_000_000  # microseconds
LABELS = {
    "O": "Create Purchase Order Item",
    "I": "Record Invoice Receipt",
    "R": "Record Goods Receipt",
    "X": "Cancel Goods Receipt",
    "C": "Clear Invoice",
    "V": "Vendor creates invoice",
    "?": "Synthetic unmapped event",
}
BEFORE = "3-way match, invoice before GR"
AFTER = "3-way match, invoice after GR"


def mini_xml():
    log = ET.Element("log", {"xmlns": "http://www.xes-standard.org/"})

    def add(key, events, *, category=BEFORE, item="Standard", verified="false"):
        trace = ET.SubElement(log, "trace")
        for field, value in [
            ("concept:name", "private-order-" + key),
            ("Item Type", item),
            ("Item Category", category),
            ("Goods Receipt", "true"),
            ("GR-Based Inv. Verif.", verified),
            ("Vendor", "fixture-supplier-do-not-export"),
        ]:
            ET.SubElement(trace, "string", key=field, value=value)
        for label, offset in events:
            event = ET.SubElement(trace, "event")
            ET.SubElement(event, "string", key="concept:name", value=LABELS[label])
            if offset is not None:
                # The invoice and receipt use different offsets even when simultaneous.
                stamp = BASE + timedelta(microseconds=offset)
                if label == "I":
                    stamp = stamp.astimezone(timezone(timedelta(hours=2)))
                ET.SubElement(event, "date", key="time:timestamp", value=stamp.isoformat())
            ET.SubElement(event, "string", key="org:resource", value="fixture-user-do-not-export")

    order, invoice, receipt = ("O", -48 * HOUR), ("I", 0), ("R", -HOUR)
    for i, gap in enumerate(
        (HOUR // 2, 24 * HOUR, 24 * HOUR + 1, 72 * HOUR, 72 * HOUR + 1, 168 * HOUR, 169 * HOUR), 1
    ):
        # No input-order shortcut. First trace also has an irrelevant contextual event.
        sequence = [("R", gap), order, invoice]
        if i == 1:
            sequence += [("V", -HOUR), ("C", 2 * HOUR)]
        add(f"early-{i}", sequence)
    add("after", [order, receipt, invoice], category=AFTER, verified="true")
    add("after2", [order, receipt, invoice])
    add("tie", [order, invoice, ("R", 0)])
    add("missing", [order, invoice])
    add("multiple", [order, invoice, receipt, ("R", 2 * HOUR)])
    add("reversed", [order, receipt, invoice, ("X", HOUR)])
    add("unknown", [order, receipt, invoice, ("?", HOUR)])
    add("service", [order, receipt, invoice], item="Service")
    add("invalid", [order, receipt, ("I", None)])
    add("flags", [order, receipt, invoice], verified="true")
    add("exempt", [order, invoice], category="2-way match")
    add("consignment", [order, invoice], category="Consignment")
    return ET.tostring(log, encoding="utf-8", xml_declaration=True)
