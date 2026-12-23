"""Adapter for the unchanged RECEIPT_FIRST/v1 oracle."""

from pathlib import Path

from service.contracts.models import DEMO_PATH, Decision, Result, RunCommand, Summary
from service.worker.child import BadSource, snapshot


def result_from_snapshot(data: dict) -> Result:
    if data == {"code": "SOURCE_CHANGED"} or data == {"code": "INVALID_SOURCE"}:
        raise BadSource(data["code"])
    summary = Summary.model_validate({k: data[k] for k in Summary.model_fields})
    decisions = [Decision.model_validate(row) for row in data["decisions"]]
    if len(decisions) != summary.cases:
        raise ValueError("Incomplete calculation reply")
    return Result(summary, decisions)


def calculate(command: RunCommand, *, path: Path = DEMO_PATH) -> Result:
    return result_from_snapshot(snapshot(command.model_dump(), path))
