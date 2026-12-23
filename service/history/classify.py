"""Turn each trace of an XES log into one row. Shared by the importer and the demo export."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from bpi_replay import CATEGORIES, MAPPING, Replay

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MICROSECOND = timedelta(microseconds=1)


class Row(NamedTuple):
    case_no: int
    state: str
    reason: str
    category: str
    gap_us: int | None
    cleared_after_us: int | None
    timeline: list[tuple[str, int | None]]


class Classifier(Replay):
    """Emit rows one at a time. Only labels from the fixed vocabulary pass through."""

    def __init__(self, emit: Callable[[Row], None]):
        super().__init__(verbose=False)
        self.emit = emit
        self.case_no = 0

    def decided(self, state, reason):
        self.case_no += 1
        gap = cleared_after = None
        if state == "BLOCK":
            at = dict(self.seq)  # Exactly one invoice and one receipt in this state
            invoice, receipt = at["Record Invoice Receipt"], at["Record Goods Receipt"]
            gap = (receipt - invoice) // MICROSECOND
            cleared = min((t for name, t in self.seq if name == "Clear Invoice"), default=None)
            if cleared is not None and cleared < receipt:
                cleared_after = (cleared - invoice) // MICROSECOND
        category = self.trace.get("Item Category", "")
        self.emit(
            Row(
                self.case_no,
                state,
                reason,
                category if category in CATEGORIES else "Unrecognised category",
                gap,
                cleared_after,
                [
                    (
                        name if name in MAPPING else "Unrecognised activity",
                        None if at is None else (at - EPOCH) // MICROSECOND,
                    )
                    for name, at in self.seq
                ],
            )
        )
