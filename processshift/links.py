"""Evaluate pre-save invoice snapshots. This module has no ERP or network access."""

from dataclasses import dataclass

RULE = "RECEIPT_LINK/v1"
KEYS = ("name", "line", "company", "supplier", "item_code")
ORDER_REF = ("purchase_order", "po_detail")
RECEIPT_REF = ("purchase_receipt", "pr_detail")


@dataclass(frozen=True)
class Decision:
    state: str
    reason: str


def identifier(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 200
        and value == value.strip()
        and value.isprintable()
    )


def complete(doc, keys):
    return isinstance(doc, dict) and all(identifier(doc.get(k)) for k in keys)


def submitted(doc):
    return type(doc.get("docstatus")) is int and doc["docstatus"] == 1


def context(doc):
    return doc["company"], doc["supplier"], doc["item_code"]


def ref(doc, keys):
    return tuple(doc[k] for k in keys)


def presence_only(snapshot):
    """Deliberately weaker baseline. Does a submitted receipt already exist?"""
    required = snapshot.get("required")
    receipts = snapshot.get("receipts")
    if type(required) is not bool or not isinstance(receipts, list):
        return "REVIEW"
    if not required:
        return "READY"
    return "READY" if any(isinstance(r, dict) and submitted(r) for r in receipts) else "BLOCK"


def check(snapshot):
    """READY never authorizes a write. REVIEW covers unknown or unsupported data."""
    if snapshot.get("scope") != "standard_stock":
        return Decision("REVIEW", "UNSUPPORTED_SCOPE")
    if type(snapshot.get("required")) is not bool:
        return Decision("REVIEW", "UNKNOWN_POLICY")
    po, invoice, receipts = (snapshot.get(k) for k in ("order", "invoice", "receipts"))
    if not complete(po, KEYS) or not submitted(po):
        return Decision("REVIEW", "ORDER_UNVERIFIED")
    if not complete(invoice, ("bill", "company", "supplier", "item_code", *ORDER_REF)):
        return Decision("REVIEW", "INVOICE_INCOMPLETE")
    if context(invoice) != context(po) or ref(invoice, ORDER_REF) != ref(po, ("name", "line")):
        return Decision("REVIEW", "ORDER_MISMATCH")
    if not isinstance(receipts, list):
        return Decision("REVIEW", "RECEIPT_HISTORY_UNKNOWN")
    if len(receipts) > 1:
        return Decision("REVIEW", "MULTIPLE_RECEIPTS")
    if receipts:
        receipt = receipts[0]
        if not complete(receipt, (*KEYS, "purchase_order", "purchase_order_item")) or not submitted(
            receipt
        ):
            return Decision("REVIEW", "RECEIPT_UNVERIFIED")
        if context(receipt) != context(po) or ref(
            receipt, ("purchase_order", "purchase_order_item")
        ) != ref(po, ("name", "line")):
            return Decision("REVIEW", "RECEIPT_ORDER_MISMATCH")
    # Explicit nulls mean no link was sent. Missing keys mean the export cannot tell us.
    if not all(key in invoice for key in RECEIPT_REF):
        return Decision("REVIEW", "LINK_UNKNOWN")
    link = ref(invoice, RECEIPT_REF)
    if link == (None, None):
        if not snapshot["required"]:
            return Decision("READY", "RECEIPT_OPTIONAL")
        return Decision("BLOCK", "LINK_MISSING" if receipts else "RECEIPT_PENDING")
    if not all(identifier(value) for value in link):
        return Decision("REVIEW", "PARTIAL_LINK")
    if not receipts or link != ref(receipts[0], ("name", "line")):
        return Decision("REVIEW", "LINK_MISMATCH")
    return Decision("READY", "LINK_VERIFIED")


def evaluate(snapshots):
    if not isinstance(snapshots, list) or not snapshots:
        raise ValueError("Expected a non-empty list of invoice attempts")
    rows, seen = [], set()
    for entry in snapshots:
        if not isinstance(entry, dict) or not identifier(entry.get("attempt")):
            raise ValueError("Every attempt needs a non-empty string ID")
        attempt = entry["attempt"]
        if attempt in seen:
            raise ValueError(f"Duplicate attempt ID {attempt!r}")
        seen.add(attempt)
        result = check(entry)
        rows.append(
            dict(
                attempt=attempt,
                presence=presence_only(entry),
                state=result.state,
                reason=result.reason,
            )
        )
    return rows
