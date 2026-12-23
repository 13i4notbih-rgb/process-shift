"""One narrow repair: bind one missing pair of receipt references after review."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from typing import Protocol

from .links import RECEIPT_REF, check, evaluate, identifier

RULE = "ATTACH_RECEIPT/v1"


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def propose(entry, site):
    """No guessing. A unique submitted row must already match the invoice and PO."""
    if not identifier(site) or not identifier(entry.get("attempt")):
        raise ValueError("Missing site or attempt")
    if check(entry).reason != "LINK_MISSING":
        return None
    pr = entry["receipts"][0]
    changes = dict(purchase_receipt=pr["name"], pr_detail=pr["line"])
    plan = dict(rule=RULE, site=site, snapshot=deepcopy(entry), changes=changes)
    return dict(id=fingerprint(plan), **plan)


def scan(entries, site):
    # Reject duplicate attempts and invalid envelopes even when nothing is repairable.
    evaluate(entries)
    return [p for entry in entries if (p := propose(entry, site))]


def preview(plan):
    """Recompute the diff before producing a copy. No side effects."""
    entry = plan["snapshot"]
    if propose(entry, plan["site"]) != plan or set(plan["changes"]) != set(RECEIPT_REF):
        raise ValueError("Invalid proposal or altered patch")
    result = deepcopy(entry)
    result["invoice"].update(plan["changes"])
    if check(result).reason != "LINK_VERIFIED":
        raise ValueError("Repair did not pass link verification")
    return result


class Gateway(Protocol):
    site: str

    def snapshot(self) -> dict:
        """Read a fresh copy from the original source."""
        ...

    def find(self, corrected: dict) -> list[str]:
        """Return fully verified matching draft IDs. Raise on conflicting records."""
        ...

    def insert(self, corrected: dict) -> None:
        """Insert a draft once. Never submit or pay it."""
        ...


class Ledger:
    """Single trusted operator store. No transaction stays open across an ERP write."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS proposals(
                id TEXT PRIMARY KEY, body TEXT NOT NULL, state TEXT NOT NULL, draft TEXT
            );
            CREATE TABLE IF NOT EXISTS claims(
                bill_key TEXT PRIMARY KEY, proposal TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS audit(
                seq INTEGER PRIMARY KEY, proposal TEXT NOT NULL, utc TEXT NOT NULL,
                actor TEXT NOT NULL, event TEXT NOT NULL, state TEXT NOT NULL, draft TEXT
            );
        """)

    def close(self):
        self.db.close()

    @contextmanager
    def _transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def get(self, pid):
        row = self.db.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
        if row is None:
            raise ValueError("Unknown proposal")
        plan = json.loads(row["body"])
        if plan["id"] != pid:
            raise ValueError("Mismatched proposal ID")
        preview(plan)
        return dict(plan=plan, state=row["state"], draft=row["draft"])

    def history(self, pid):
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT seq,utc,actor,event,state,draft FROM audit WHERE proposal=? ORDER BY seq",
                (pid,),
            )
        ]

    def _record(self, pid, event, state, actor="processshift", draft=None):
        self.db.execute("UPDATE proposals SET state=?, draft=? WHERE id=?", (state, draft, pid))
        self.db.execute(
            "INSERT INTO audit(proposal,utc,actor,event,state,draft) VALUES(?,?,?,?,?,?)",
            (pid, datetime.now(UTC).isoformat(), actor, event, state, draft),
        )
        return state

    def register(self, plan):
        preview(plan)
        with self._transaction():
            row = self.db.execute(
                "INSERT OR IGNORE INTO proposals(id,body,state) VALUES(?,?,'PENDING')",
                (plan["id"], canonical(plan)),
            )
            if row.rowcount:
                self._record(plan["id"], "PROPOSED", "PENDING")
            return self.get(plan["id"])

    def decide(self, pid, decision, actor):
        if not identifier(actor) or decision not in ("approve", "reject"):
            raise ValueError("Explicit decision and reviewer required")
        with self._transaction():
            if self.get(pid)["state"] != "PENDING":
                raise ValueError("Already decided")
            state = "APPROVED" if decision == "approve" else "REJECTED"
            return self._record(pid, state, state, actor)

    def reviewed_copy(self, pid, fresh, site):
        """For offline export only. Approval is bound to the exact source and site."""
        with self._transaction():
            job = self.get(pid)
            if job["state"] != "APPROVED":
                raise ValueError("No approval for export")
            if propose(fresh, site) == job["plan"]:
                result = preview(job["plan"])
                self._record(pid, "PREVIEW_EXPORTED", "APPROVED")
                return result
            self._record(pid, "SOURCE_CHANGED", "STALE")
        raise ValueError("Source changed, request a new review")

    def apply(self, pid, gateway: Gateway):
        """Reserve the business key durably before calling the external system."""
        with self._transaction():
            job = self.get(pid)
            state, plan = job["state"], job["plan"]
            if plan["site"] != gateway.site:
                raise ValueError("Wrong site")
            if state == "APPLIED":
                return self._record(pid, "REPEAT_SKIPPED", state, draft=job["draft"])
            if state != "APPROVED":
                return self._record(pid, "WRITE_REFUSED", state)
            if plan != propose(gateway.snapshot(), gateway.site):
                return self._record(pid, "SOURCE_CHANGED", "STALE")
            corrected = preview(plan)
            inv = corrected["invoice"]
            key = fingerprint([gateway.site, inv["company"], inv["supplier"], inv["bill"]])
            if not self.db.execute("INSERT OR IGNORE INTO claims VALUES(?,?)", (key, pid)).rowcount:
                return self._record(pid, "BILL_RESERVED", "REVIEW")
            self._record(pid, "RESERVED", "SUBMITTING")
        try:
            existing = gateway.find(corrected)
            if existing:
                return self._finish(pid, existing, "EXISTING_VERIFIED")
            gateway.insert(corrected)
            return self._finish(pid, gateway.find(corrected), "DRAFT_VERIFIED")
        except Exception:
            with self._transaction():
                if self.get(pid)["state"] == "SUBMITTING":
                    self._record(pid, "OUTCOME_UNCERTAIN", "UNKNOWN")
            raise

    def _finish(self, pid, ids, event):
        with self._transaction():
            row = self.get(pid)
            if row["state"] not in ("SUBMITTING", "UNKNOWN"):
                return row["state"]
            if not ids:
                return self._record(pid, "NO_DRAFT_CONFIRMED", "UNKNOWN")
            if len(ids) != 1 or not identifier(ids[0]):
                return self._record(pid, "AMBIGUOUS_DRAFT", "REVIEW")
            return self._record(pid, event, "APPLIED", draft=ids[0])

    def reconcile(self, pid, gateway: Gateway):
        """Read only, even after a crash between ERP commit and local confirmation."""
        job = self.get(pid)
        if job["state"] not in ("SUBMITTING", "UNKNOWN") or job["plan"]["site"] != gateway.site:
            raise ValueError("Not eligible for reconciliation")
        return self._finish(pid, gateway.find(preview(job["plan"])), "RECONCILED")
