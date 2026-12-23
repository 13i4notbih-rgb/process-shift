"""Wire types and storage port of the v2 history contract."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from service.contracts.models import Counts, Model, Status, Tenant

HOUR_US = 3_600_000_000
WINDOWS = (0, 24, 72, 168)
CURVE = tuple(range(0, 337, 12))  # Two weeks in half-day steps
MAX_HOURS = 24 * 365 * 5
SourceKind = Literal["synthetic", "public-log", "custom"]


def public_id(case_no: int) -> str:
    return f"P{case_no:07d}"


class HistoryDataset(Model):
    dataset_id: str
    source_kind: SourceKind
    source_sha256: str
    rules_version: str
    events: int
    cases: int


class HistoryDatasets(Model):
    items: list[HistoryDataset]


class Window(Model):
    hours: int
    within_window: int
    would_escalate: int


class Reach(Model):
    """Items cleared before receipt that a check after this wait would still precede."""

    hours: int
    reached: int


class HistorySummary(HistoryDataset):
    decidable: int
    cleared_before_receipt: int
    exception_reach: list[Reach]
    counts: Counts
    thresholds: list[Window]


class Curve(Model):
    points: list[Window]


class Gap(Model):
    case_id: str
    gap_us: int


class GapPage(Model):
    items: list[Gap]
    next_cursor: str | None


class HistoryEvent(Model):
    activity: str
    utc: datetime | None


class HistoryCase(Model):
    case_id: str
    state: Status
    reason: str
    category: str
    gap_us: int | None
    cleared_before_receipt: bool
    invoice_utc: datetime | None
    receipt_utc: datetime | None
    timeline: list[HistoryEvent]


@dataclass(frozen=True)
class Stored:
    """A dataset row as the reader sees it. The version ties cursors to one import."""

    version: UUID
    dataset: HistoryDataset
    counts: Counts
    cleared_first: int


class HistoryStore(Protocol):
    def datasets(self, tenant: Tenant) -> list[HistoryDataset]: ...
    def dataset(self, tenant: Tenant, dataset_id: str) -> Stored: ...
    def windows(self, tenant: Tenant, dataset_id: str, hours: tuple[int, ...]) -> list[Window]: ...
    def reach(self, tenant: Tenant, dataset_id: str, hours: tuple[int, ...]) -> list[Reach]: ...
    def gaps(
        self,
        tenant: Tenant,
        dataset_id: str,
        above_us: int,
        up_to_us: int | None,
        after: tuple[int, int] | None,
        size: int,
        *,
        cleared_first: bool = False,
    ) -> list[tuple[int, int]]: ...
    def case(self, tenant: Tenant, dataset_id: str, case_no: int) -> HistoryCase: ...
