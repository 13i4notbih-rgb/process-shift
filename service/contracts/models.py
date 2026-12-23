"""Shared wire types, registered input and ports for the disposable backend."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator

DEMO_PATH = Path(__file__).resolve().parents[2] / "examples" / "demo.csv"
SourceHash = Literal["699ee06ce5c453b8c768fa92c07a20a7ab9c52b9cf58c43fc85c6c248c8efd18"]
(SHA256,) = get_args(SourceHash)
CaseID = Literal["A", "B", "C", "D", "E", "F", "G", "H", "I", "J"]
Status = Literal["PASS", "BLOCK", "REVIEW", "EXCLUDED"]
State = Literal["QUEUED", "RUNNING", "RETRY_WAIT", "SUCCEEDED", "FAILED"]
Failure = Literal["SOURCE_CHANGED", "INVALID_SOURCE", "PROCESSING_ERROR", "LEASE_EXPIRED"]
Tenant = Literal["A", "B"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Dataset(Model):
    dataset_id: Literal["demo-01"]
    source_sha256: SourceHash
    policy_version: Literal["RECEIPT_FIRST/v1"]


DEMO = Dataset(dataset_id="demo-01", source_sha256=SHA256, policy_version="RECEIPT_FIRST/v1")


class Filters(Model):
    case_id: CaseID | None


class RunCommand(Dataset):
    filters: Filters
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_confirmation(cls, value):
        if value is not True:  # Python also considers 1 == True.
            raise ValueError("explicit confirmation required")
        return value

    def fingerprint(self) -> str:
        data = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(data.encode()).hexdigest()


class Ready(Model):
    mode: Literal["demo"] = "demo"


class Datasets(Model):
    items: list[Dataset]


class Counts(Model):
    PASS: int
    BLOCK: int
    REVIEW: int
    EXCLUDED: int


class Summary(Model):
    events: int
    duplicates: int
    cases: int
    counts: Counts
    decidable: int
    blocked_fraction: float | None


class Event(Model):
    id: str
    utc: datetime
    action: str
    scope: str


class Decision(Model):
    case_id: CaseID
    state: Status
    reason: str
    delta_hours: float | None
    invoice: str | None = None
    receipt: str | None = None
    timeline: list[Event]


class Page(Model):
    items: list[Decision]
    next_cursor: str | None


class Created(Model):
    run_id: UUID


class Run(Created):
    state: State
    summary: Summary | None = None
    code: Failure | None = None


class AuditEntry(Model):
    event: Literal[
        "RUN_CREATED",
        "JOB_CLAIMED",
        "ATTEMPT_FAILED",
        "RETRY_SCHEDULED",
        "LEASE_EXPIRED",
        "RUN_SUCCEEDED",
        "RUN_FAILED",
    ]
    at: datetime
    actor: str
    request_id: UUID
    generation: int | None
    code: Failure | None


class Audit(Model):
    items: list[AuditEntry]


class Error(Model):
    code: str
    request_id: UUID


class Fault(Exception):
    """Client-safe failures. Never expose driver or validation error text."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


class Unavailable(Exception):
    """The database cannot complete a transaction."""


class ApiStore(Protocol):
    def ready(self) -> bool: ...
    def create(
        self, tenant: Tenant, key: str, command: RunCommand, request_id: UUID
    ) -> tuple[UUID, bool]: ...
    def run(self, tenant: Tenant, run_id: UUID) -> Run: ...
    def decisions(
        self, tenant: Tenant, run_id: UUID, status: Status | None, after: str, size: int
    ) -> list[Decision]: ...
    def decision(self, tenant: Tenant, run_id: UUID, case_id: str) -> Decision: ...
    def audit(self, tenant: Tenant, run_id: UUID) -> list[AuditEntry]: ...


@dataclass(frozen=True)
class Lease:
    tenant: Tenant
    run_id: UUID
    owner: UUID
    generation: int
    command: RunCommand


@dataclass(frozen=True)
class Result:
    summary: Summary
    decisions: list[Decision]


class Queue(Protocol):
    def claim(self, owner: UUID, ttl: float) -> Lease | None: ...
    def renew(self, lease: Lease, ttl: float) -> bool: ...
    def publish(self, lease: Lease, result: Result) -> bool: ...
    def fail(self, lease: Lease, code: Failure) -> bool: ...
