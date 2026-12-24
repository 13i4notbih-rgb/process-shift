"""Apply the rule to the BPI Challenge 2019 log, one purchase item at a time.

van Dongen, B.F. (2019), Dataset BPI Challenge 2019, 4TU.ResearchData,
https://doi.org/10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1
"""

from collections import Counter

from processshift.log import Profile
from processshift.rule import RULE, STATES, Event, judge

VERSION = "bpi-2019-01"
REFERENCE_SHA = "af63bc687fc4152f2123b05c3af7772b37ef3fce2d3f67f812666c9e356baae7"
BEFORE = "3-way match, invoice before GR"
AFTER = "3-way match, invoice after GR"
EXEMPT = {"2-way match", "Consignment"}
CATEGORIES = (BEFORE, AFTER, "2-way match", "Consignment")
# Every label of the log has a place. A context event never stands in for a receipt or an invoice.
KEYS = {
    "Create Purchase Order Item": "ORDER",
    "Record Goods Receipt": "RECEIPT",
    "Record Invoice Receipt": "INVOICE",
    "Clear Invoice": "CLEAR",
}
REVERSALS = {
    "Cancel Goods Receipt",
    "Cancel Invoice Receipt",
    "Cancel Subsequent Invoice",
    "Delete Purchase Order Item",
    "Reactivate Purchase Order Item",
    "Record Subsequent Invoice",
    "Vendor creates debit memo",
    "SRM: Deleted",
}
SERVICES = {"Record Service Entry Sheet"}
CONTEXT = {
    "Block Purchase Order Item",
    "Change Approval for Purchase Order",
    "Change Currency",
    "Change Delivery Indicator",
    "Change Final Invoice Indicator",
    "Change Price",
    "Change Quantity",
    "Change Rejection Indicator",
    "Change Storage Location",
    "Change payment term",
    "Create Purchase Requisition Item",
    "Receive Order Confirmation",
    "Release Purchase Order",
    "Release Purchase Requisition",
    "Remove Payment Block",
    "SRM: Awaiting Approval",
    "SRM: Change was Transmitted",
    "SRM: Complete",
    "SRM: Created",
    "SRM: Document Completed",
    "SRM: Held",
    "SRM: In Transfer to Execution Syst.",
    "SRM: Incomplete",
    "SRM: Ordered",
    "SRM: Transaction Completed",
    "SRM: Transfer Failed (E.Sys.)",
    "Set Payment Block",
    "Update Order Confirmation",
    "Vendor creates invoice",
}
MAPPING = {
    **KEYS,
    **dict.fromkeys(REVERSALS, "CORRECTION"),
    **dict.fromkeys(SERVICES, "SERVICE"),
    **dict.fromkeys(CONTEXT, "CONTEXT"),
}
EXTRA = ("Item Type", "Goods Receipt", "GR-Based Inv. Verif.")


def flag(s):
    v = s.strip().casefold()
    if v in ("true", "1", "yes", "x"):
        return True
    if v in ("false", "0", "no"):
        return False
    return None


def assess(trace, seq):
    """Classify a purchase item. Decision scope = historical chronology only."""
    category = trace.get("Item Category", "")
    if not seq or any(not name or at is None for name, at in seq):
        return "REVIEW", "INVALID", None
    types = {MAPPING.get(name) for name, _ in seq}
    if None in types:
        return "REVIEW", "UNMAPPED", None
    if category in EXEMPT:
        return "EXCLUDED", "OUT_OF_SCOPE", None
    if category not in (BEFORE, AFTER):
        return "REVIEW", "SCOPE_UNCERTAIN", None
    item = trace.get("Item Type", "").strip().casefold()
    if item == "service" or "SERVICE" in types:
        return "REVIEW", "SERVICE", None
    if item != "standard":
        return "REVIEW", "NOT_STANDARD", None
    if flag(trace.get(EXTRA[1], "")) is not True or flag(trace.get(EXTRA[2], "")) is not (
        category == AFTER
    ):
        return "REVIEW", "FLAGS", None
    if "CORRECTION" in types:
        return "REVIEW", "REVERSAL", None
    docs = [
        Event("item", str(i), at, KEYS[name], "GOODS")
        for i, (name, at) in enumerate(seq)
        if name in KEYS and KEYS[name] != "CLEAR"
    ]
    if not docs:
        return "REVIEW", "INCOMPLETE", None
    if any(e.at.year < 2000 for e in docs):
        return "REVIEW", "OLD_DATE", None
    decision = judge(sorted(docs, key=lambda e: e.at))
    return decision["state"], decision["reason"], decision["delta_hours"]


class Replay(Profile):
    """Count the decisions. A subclass can keep each of them."""

    def __init__(self):
        super().__init__()
        self.ids = set()
        self.states = Counter(dict.fromkeys(STATES, 0))
        self.reasons = Counter()

    def start(self, tag, attrs):
        super().start(tag, attrs)
        if self.stack[-1] == "trace":
            self.seq = []
        elif len(self.stack) > 1 and self.stack[-2] == "trace" and attrs.get("key") in EXTRA:
            key = attrs["key"]
            if key in self.trace:
                raise ValueError("Duplicate attribute " + key)
            self.trace[key] = attrs.get("value", "").strip()

    def timestamp(self, raw):
        # The base class accepts both +01:00 and +0100, and normalises to UTC.
        previous = self.n["usable_time"]
        super().timestamp(raw)
        at = self.prev if self.n["usable_time"] > previous else None
        self.seq.append((self.event.get("concept:name", ""), at))

    def end(self, tag):
        if self.stack[-1] == "trace":
            self.finish_item()
        super().end(tag)

    def finish_item(self):
        item = self.trace.get("concept:name")
        if not item or item in self.ids:
            raise ValueError(f"No unique item ID in trace {self.n['traces'] + 1}")
        self.ids.add(item)
        if all(name and at is not None for name, at in self.seq):
            self.seq.sort(key=lambda pair: pair[1])
        state, reason, _ = assess(self.trace, self.seq)
        self.states[state] += 1
        self.reasons[reason] += 1
        self.decided(state, reason)

    def decided(self, state, reason):
        """Extension point. self.trace and self.seq hold the item just classified."""

    def summary(self):
        if self.states.total() != self.n["traces"]:
            raise ValueError("Control totals do not match")
        return {
            **super().summary(),
            "version": VERSION,
            "rule": RULE,
            "counts": self.states,
            "reasons": self.reasons,
        }
