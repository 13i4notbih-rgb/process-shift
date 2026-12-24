"""A second implementation of the receipt-first count, written to disagree if the first is wrong.

It shares no code with the product: its own XML reading, its own rule, plain counting.
It expects the exact spelling of the public log and sends any other spelling to REVIEW.
Standard library only.
"""

import gzip
from collections import Counter
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree

WINDOWS = (0, 24, 72, 168)
ORDER, INVOICE, RECEIPT = (
    "Create Purchase Order Item",
    "Record Invoice Receipt",
    "Record Goods Receipt",
)
# A correction makes the history unclear, whatever its position.
CORRECTIONS = """Cancel Goods Receipt|Cancel Invoice Receipt|Cancel Subsequent Invoice
Delete Purchase Order Item|Reactivate Purchase Order Item|Record Subsequent Invoice
Vendor creates debit memo|SRM: Deleted""".replace("\n", "|").split("|")
SERVICE = "Record Service Entry Sheet"
# Known labels that do not affect the rule. Any other label makes an item unclear.
NEUTRAL = """Clear Invoice|Block Purchase Order Item|Change Approval for Purchase Order
Change Currency|Change Delivery Indicator|Change Final Invoice Indicator|Change Price
Change Quantity|Change Rejection Indicator|Change Storage Location|Change payment term
Create Purchase Requisition Item|Receive Order Confirmation|Release Purchase Order
Release Purchase Requisition|Remove Payment Block|SRM: Awaiting Approval
SRM: Change was Transmitted|SRM: Complete|SRM: Created|SRM: Document Completed|SRM: Held
SRM: In Transfer to Execution Syst.|SRM: Incomplete|SRM: Ordered|SRM: Transaction Completed
SRM: Transfer Failed (E.Sys.)|Set Payment Block|Update Order Confirmation
Vendor creates invoice""".replace("\n", "|").split("|")
KNOWN = {ORDER, INVOICE, RECEIPT, SERVICE, *CORRECTIONS, *NEUTRAL}


class Hashed:
    """Hash the uncompressed bytes while the parser reads them."""

    def __init__(self, stream):
        self.stream, self.sha = stream, sha256()

    def read(self, size=-1):
        chunk = self.stream.read(size)
        self.sha.update(chunk)
        return chunk


def moment(text):
    try:
        at = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else None


def kind(node):
    """The public log has bare tags, other XES files use a namespace."""
    return node.tag.rpartition("}")[2]


def items(stream):
    """Yield the attributes and the dated activities of one purchase item at a time."""
    parser = ElementTree.iterparse(stream, events=("start", "end"))
    _, log = next(parser)
    for step, node in parser:
        if step == "end" and kind(node) == "trace":
            fields, history = {}, []
            for child in node:
                if kind(child) == "event":
                    values = {part.get("key"): part.get("value") for part in child}
                    history.append(
                        (values.get("concept:name"), moment(values.get("time:timestamp")))
                    )
                else:
                    fields[child.get("key")] = child.get("value")
            yield fields, history
            log.clear()


def decide(fields, history):
    """Return the state and, for an early invoice, the wait and the time until clearing."""
    names = [name for name, _ in history]
    if not history or any(at is None for _, at in history) or not KNOWN.issuperset(names):
        return "REVIEW", None, None
    category = fields.get("Item Category")
    if category in ("2-way match", "Consignment"):
        return "EXCLUDED", None, None
    # The flag that demands a receipt before the invoice must agree with the category.
    demanded = {
        "3-way match, invoice before GR": "false",
        "3-way match, invoice after GR": "true",
    }.get(category)
    if (
        fields.get("Item Type") != "Standard"
        or fields.get("Goods Receipt") != "true"
        or demanded is None
        or fields.get("GR-Based Inv. Verif.") != demanded
        or SERVICE in names
        or not set(CORRECTIONS).isdisjoint(names)
        or any(names.count(key) != 1 for key in (ORDER, INVOICE, RECEIPT))
    ):
        return "REVIEW", None, None
    when = dict(history)
    ordered, invoiced, received = when[ORDER], when[INVOICE], when[RECEIPT]
    if (
        min(ordered, invoiced, received).year < 2000
        or invoiced == received
        or ordered >= min(invoiced, received)
    ):
        return "REVIEW", None, None
    if received < invoiced:
        return "PASS", None, None
    cleared = min((at for name, at in history if name == "Clear Invoice"), default=received)
    return "BLOCK", received - invoiced, cleared - invoiced if cleared < received else None


def count(path: Path, dataset: str) -> dict:
    states = Counter(dict.fromkeys(("PASS", "BLOCK", "REVIEW", "EXCLUDED"), 0))
    events, waits, clearings = 0, [], []
    unpack = gzip.open if path.name.endswith("gz") else open
    with unpack(path, "rb") as unpacked:
        stream = Hashed(unpacked)
        for fields, history in items(stream):
            state, wait, clearing = decide(fields, history)
            states[state] += 1
            events += len(history)
            if wait is not None:
                waits.append(wait)
            if clearing is not None:
                clearings.append(clearing)
    limits = {hours: timedelta(hours=hours) for hours in WINDOWS}
    return {
        "dataset_id": dataset,
        "source_sha256": stream.sha.hexdigest(),
        "cases": states.total(),
        "events": events,
        "decidable": states["PASS"] + states["BLOCK"],
        "counts": dict(states),
        "cleared_before_receipt": len(clearings),
        "thresholds": [
            {
                "hours": hours,
                "within_window": sum(wait <= limit for wait in waits),
                "would_escalate": sum(wait > limit for wait in waits),
            }
            for hours, limit in limits.items()
        ],
        "exception_reach": [
            {"hours": hours, "reached": sum(after > limit for after in clearings)}
            for hours, limit in limits.items()
        ],
    }
