"""Validate the correction against the original rejected input, not just a success flag."""

import json
from datetime import datetime

from processshift.repair import preview, propose

EVENTS = [
    ("PROPOSED", "PENDING"),
    ("WRITE_REFUSED", "PENDING"),
    ("APPROVED", "APPROVED"),
    ("RESERVED", "SUBMITTING"),
    ("DRAFT_VERIFIED", "APPLIED"),
    ("REPEAT_SKIPPED", "APPLIED"),
]


def verify_repair(lines, original):
    kinds = ("PS_PROPOSAL", "PS_REPAIR", "PS_COMPLETE")
    records = [line.partition(" ") for line in lines if line.partition(" ")[0] in kinds]
    if [k for k, _, _ in records] != list(kinds):
        raise ValueError("Incomplete or reordered repair evidence")
    plan = json.loads(records[0][2])
    result = json.loads(records[1][2])
    snapshot = plan["snapshot"].copy()
    terms = snapshot.pop("terms")
    if (
        snapshot != original
        or terms["total_eur"] != 50
        or terms["qty"] != 10
        or terms["unit_eur"] != 5
        or plan["site"] != "ps-test.localhost"
    ):
        raise ValueError("Proposal differs from the original C attempt")
    if propose(plan["snapshot"], plan["site"]) != plan or plan != result["plan"]:
        raise ValueError("Proposal changed")
    preview(plan)
    log = result["audit"]
    if [(r["event"], r["state"]) for r in log] != EVENTS or log[2]["actor"] != "ci:test-reviewer":
        raise ValueError("Approval or retry evidence missing")
    times = [datetime.fromisoformat(r["utc"]) for r in log]
    if times != sorted(times) or [r["seq"] for r in log] != list(range(1, len(log) + 1)):
        raise ValueError("Audit ordering error")
    draft = result["draft"]
    if (
        not draft
        or result["state"] != "APPLIED"
        or result["drafts"] != 1
        or result["insert_calls"] != 1
        or any(r["draft"] for r in log[:-2])
        or draft != log[-1]["draft"]
        or draft != log[-2]["draft"]
    ):
        raise ValueError("Draft or duplicate check failed")
    return result
