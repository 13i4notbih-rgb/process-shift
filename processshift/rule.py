"""RECEIPT_FIRST/v1: the goods receipt has to be recorded before the invoice. Standard library only."""

from __future__ import annotations

import csv
import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

FIELDS = ("case_id", "event_id", "occurred_at", "activity", "scope")
ACTIVITIES = {"ORDER", "INVOICE", "RECEIPT", "CLEAR", "CANCEL", "OTHER"}
SCOPES = {"GOODS", "EXEMPT", "UNKNOWN"}
STATES = ("PASS", "BLOCK", "REVIEW", "EXCLUDED")
RULE = "RECEIPT_FIRST/v1"


@dataclass(frozen=True)
class Event:
    case_id: str
    event_id: str
    at: datetime
    activity: str
    scope: str


def parse(row: dict) -> Event:
    if set(row) != set(FIELDS) or any(
        not isinstance(x, str) or not x.strip() for x in row.values()
    ):
        raise ValueError("missing, empty or extra field")
    case, eid, raw, activity, scope = (row[k].strip() for k in FIELDS)
    if max(len(case), len(eid)) > 200 or any(not x.isprintable() for x in (case, eid)):
        raise ValueError("invalid identifier")
    if activity not in ACTIVITIES or scope not in SCOPES:
        raise ValueError("unknown activity or scope")
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", raw
    ) or raw.endswith("-00:00"):
        raise ValueError("use ISO 8601 with seconds and explicit offset or Z")
    stamp = datetime.fromisoformat(raw)
    if stamp.tzinfo is None or "T" not in raw:
        raise ValueError("use ISO 8601 with T and explicit offset or Z")
    return Event(case, eid, stamp.astimezone(UTC), activity, scope)


def judge(events: list[Event]) -> dict:
    """Requires one case in UTC order, unique IDs. Decisions concern registration only."""
    row = {"case_id": events[0].case_id, "delta_hours": None}

    def result(state, reason):
        return {**row, "state": state, "reason": reason}

    scopes = {e.scope for e in events}
    if scopes == {"EXEMPT"}:
        return result("EXCLUDED", "OUT_OF_SCOPE")
    if scopes != {"GOODS"}:
        return result("REVIEW", "SCOPE_UNCERTAIN")
    counts = Counter(e.activity for e in events)
    if counts["CANCEL"]:
        return result("REVIEW", "REVERSAL")
    if any(counts[a] > 1 for a in ("RECEIPT", "INVOICE", "ORDER")):
        return result("REVIEW", "MULTIPLE_DOCUMENTS")
    if any(counts[a] == 0 for a in ("RECEIPT", "INVOICE", "ORDER")):
        return result("REVIEW", "INCOMPLETE")
    docs = {e.activity: e for e in events if e.activity in ("ORDER", "RECEIPT", "INVOICE")}
    order, gr, inv = (docs[x] for x in ("ORDER", "RECEIPT", "INVOICE"))
    if len({order.at, gr.at, inv.at}) < 3:
        return result("REVIEW", "AMBIGUOUS_TIME")
    if order.at > min(gr.at, inv.at):
        return result("REVIEW", "ORDER_SEQUENCE")
    row.update(
        receipt=gr.event_id,
        invoice=inv.event_id,
        delta_hours=round((gr.at - inv.at).total_seconds() / 3600, 6),
    )
    if inv.at < gr.at:
        return result("BLOCK", "INVOICE_BEFORE_RECEIPT")
    return result("PASS", "RECEIPT_BEFORE_INVOICE")


def analyse(events, *, details=True):
    ids, cases = {}, defaultdict(list)
    duplicates = 0
    for e in events:
        if e.event_id in ids:
            if ids[e.event_id] != e:
                raise ValueError("conflicting duplicate event_id: " + e.event_id)
            duplicates += 1
            continue
        ids[e.event_id] = e
        cases[e.case_id].append(e)
    if not ids:
        raise ValueError("empty input")
    decisions, totals, variants, edges = [], Counter(), Counter(), Counter()
    ambiguous = 0
    for case in sorted(cases):
        seq = sorted(cases[case], key=lambda e: (e.at, e.event_id))
        actions = tuple(e.activity for e in seq)
        if len(set(e.at for e in seq)) == len(seq):
            variants[actions] += 1
            edges.update(zip(actions, actions[1:]))
        else:
            ambiguous += 1
        decision = judge(seq)
        totals[decision["state"]] += 1
        if details:
            decision["timeline"] = [
                {"id": e.event_id, "utc": e.at.isoformat(), "action": e.activity, "scope": e.scope}
                for e in seq
            ]
            decisions.append(decision)
    resolved = totals["BLOCK"] + totals["PASS"]
    return {
        "rule": RULE,
        "events": len(ids),
        "duplicates": duplicates,
        "cases": len(cases),
        "counts": {key: totals[key] for key in STATES},
        "decidable": resolved,
        "blocked_fraction": totals["BLOCK"] / resolved if resolved else None,
        "ties_skipped_in_dfg": ambiguous,
        "edges": [{"from": a, "to": b, "count": v} for (a, b), v in sorted(edges.items())],
        "variants": [
            {"path": list(a), "count": v}
            for a, v in sorted(variants.items(), key=lambda p: (-p[1], p[0]))
        ],
        "decisions": decisions,
    }


def from_csv(path: Path):
    import io

    content = path.read_bytes()
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
    if tuple(reader.fieldnames or ()) != FIELDS:
        raise ValueError("required header: " + ",".join(FIELDS))

    def rows():
        for row in reader:
            try:
                yield parse(row)
            except ValueError as exc:
                raise ValueError(f"line {reader.line_num}: {exc}") from exc

    return {**analyse(rows()), "sha256": hashlib.sha256(content).hexdigest()}
