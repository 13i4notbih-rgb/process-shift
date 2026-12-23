"""Portable, light HTML report. All user-controlled text is escaped."""

from collections import Counter
from html import escape

from .links import RULE

TEXT = {
    "LINK_VERIFIED": (
        "Lines linked",
        "The order and receipt match the documents the invoice refers to.",
    ),
    "RECEIPT_PENDING": (
        "Goods not received",
        "Keep the invoice in the queue. After the receipt, check the bill number for duplicates and link the receipt line.",
    ),
    "LINK_MISSING": (
        "Received, not linked",
        "Find the receipt for the order line. Check the bill number, then fill in both receipt references before retrying.",
    ),
    "RECEIPT_OPTIONAL": (
        "Receipt optional",
        "The active setting allows an invoice before its receipt.",
    ),
    "ORDER_MISMATCH": (
        "Order mismatch",
        "Compare the company, supplier, item, order number and order line.",
    ),
    "RECEIPT_ORDER_MISMATCH": (
        "Receipt does not match order",
        "Compare the receipt details and its order line reference.",
    ),
    "LINK_MISMATCH": (
        "Link not confirmed",
        "Check the receipt number and its line ID in the source system.",
    ),
    "PARTIAL_LINK": (
        "Partial link",
        "Check both receipt identifiers. An empty string does not prove that the link is missing.",
    ),
    "LINK_UNKNOWN": (
        "Link field not exported",
        "Request purchase_receipt and pr_detail. A missing column does not prove an ERP error.",
    ),
    "RECEIPT_HISTORY_UNKNOWN": (
        "Receipt history unknown",
        "Request the receipts that existed when registration was attempted.",
    ),
    "MULTIPLE_RECEIPTS": ("Multiple receipts", "Check the quantity allocation manually."),
    "ORDER_UNVERIFIED": (
        "Order not verified",
        "Check the order details and whether it was submitted.",
    ),
    "RECEIPT_UNVERIFIED": (
        "Receipt not verified",
        "Check the receipt details and whether it was submitted.",
    ),
    "INVOICE_INCOMPLETE": (
        "Incomplete invoice",
        "Check the number, details and order line reference.",
    ),
    "UNKNOWN_POLICY": (
        "Setting unknown",
        "Find out whether the ERP required a receipt at that time.",
    ),
    "UNSUPPORTED_SCOPE": (
        "Special case",
        "The automatic check covers a single line of an ordinary stock item.",
    ),
}
STATUS = {"READY": "Ready", "BLOCK": "Blocked", "REVIEW": "Review", "DRAFT": "Draft"}


def field(doc, key):
    if not isinstance(doc, dict) or key not in doc:
        return "Unknown"
    return "None" if doc[key] is None else escape(str(doc[key]))


def pair(doc, one, two):
    return f"{field(doc, one)}<br><small>{field(doc, two)}</small>"


def pill(code):
    return f'<span class="pill {code}">{STATUS[code]}</span>'


def render(entries, rows, observed=None):
    counts = Counter(r["state"] for r in rows)
    changes = sum(r["presence"] == "READY" and r["state"] == "BLOCK" for r in rows)
    linked = observed is not None
    status = "Local prediction · nothing written to an ERP"
    extra = ""
    if linked:
        answers = {r["case"]: r["actual"] for r in observed["attempts"]}

        def good(row, key):
            return {"READY": "DRAFT", "BLOCK": "BLOCK"}.get(row[key]) == answers[row["attempt"]]

        before, after = [sum(good(row, key) for row in rows) for key in ("presence", "state")]
        status = f"ERPNext {escape(observed['versions']['erpnext'])} · synthetic experiment"
        extra = (
            f'<p class="note"><b>Compared with ERPNext</b> &nbsp; Checking only for a receipt predicted {before} of {len(rows)} outcomes. '
            f"Checking the document links predicted {after} of {len(rows)}. "
            f'<a href="https://github.com/13i4notbih-rgb/process-shift/actions/runs/{int(observed["run"])}">Run log ↗</a></p>'
        )
    panels = []
    for entry, row in zip(entries, rows, strict=True):
        inv, order, goods = (entry.get(k) for k in ("invoice", "order", "receipts"))
        rid = row["attempt"]
        title, action = TEXT[row["reason"]]
        toggle = row["presence"] == "READY" and row["state"] == "BLOCK"
        actual = f"<div><label>ERPNext</label>{pill(answers[rid])}</div>" if linked else ""
        policy = (
            "Yes"
            if entry.get("required") is True
            else ("None" if entry.get("required") is False else "Unknown")
        )
        receipt = (
            "None"
            if goods == []
            else (
                pair(goods[0], "name", "line")
                if isinstance(goods, list) and len(goods) == 1
                else ("Several" if isinstance(goods, list) else "Unknown")
            )
        )
        panels.append(f"""<details class="{"changed" if toggle else "normal"}" {"open" if toggle else ""}>
<summary><div class="title"><label>Attempt {escape(rid)} · {field(inv, "bill")}</label><b>{title}</b></div>
<div><label>Presence only</label>{pill(row["presence"])}</div><div><label>With links</label>{pill(row["state"])}</div>
{actual}<span class="plus" aria-hidden="true">+</span></summary>
<section><div class="docs">
<div><label>Order · line</label>{pair(order, "name", "line")}</div>
<div><label>Receipt · line</label>{receipt}</div>
<div><label>Invoice reference · line</label>{pair(inv, "purchase_receipt", "pr_detail")}</div>
<div><label>Receipt required</label>{policy}</div></div>
<p>{action}</p><small>{row["reason"]}</small></section></details>""")
    metrics = "".join(
        f"<div><label>{name}</label><strong>{count}</strong></div>"
        for name, count in [
            ("Attempts", len(rows)),
            ("Ready", counts["READY"]),
            ("Blocked", counts["BLOCK"]),
            ("Need review", counts["REVIEW"]),
        ]
    )
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ProcessShift · Invoice check</title><style>{STYLE}</style><main>
<header><b>ProcessShift</b><span>{status}</span></header>
<h1>Check invoices before import</h1>
<p>Can each draft be saved? The check uses the ERP setting, the documents and the links between their lines.</p>
<article>{metrics}</article>{extra}
<h2>Registration attempts</h2><p>Received but not linked in the invoice: {changes} of {len(rows)}. Expand a row to compare the documents.</p>
{"".join(panels)}
<footer>{RULE} · “Ready” refers to the receipt rule only. This report creates no documents and does not assess payment.</footer></main></html>"""


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f6f7f6;color:#142f38;font:16px/1.5 system-ui,sans-serif}
main{width:min(1060px,93%);margin:32px auto 60px}header{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;border-bottom:1px solid #d5dfe0;padding-bottom:18px}
header b{font-size:22px;letter-spacing:-.7px}header span,small,footer,label,p{color:#516770}
h1{font-size:clamp(28px,4vw,44px);line-height:1.16;letter-spacing:-1.3px;margin:36px 0 12px}
h2{font-size:23px;margin:32px 0 6px}p{margin:0 0 20px}a{color:#07574c}article,.docs{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
article div,details{background:#fff;border:1px solid #dde4e3;border-radius:14px;padding:18px}
strong{font-size:34px;font-variant-numeric:tabular-nums}label{font-size:13px;display:block;margin-bottom:6px}.note{margin:18px 0;background:#e4f2ee;color:#154e48;border-radius:12px;padding:15px 20px}
details{margin:10px 0;padding:0;overflow-wrap:anywhere}summary{cursor:pointer;list-style:none;padding:17px 20px;display:flex;gap:15px;align-items:center}
summary::-webkit-details-marker{display:none}summary>div{flex:1;min-width:0}.title{flex:2.1}summary:focus-visible{outline:2px solid teal;outline-offset:-3px}
.plus{font-size:21px;line-height:1}.pill{display:inline-block;font-size:14px;font-weight:600;background:#eff2f4;border-radius:6px;padding:3px 9px}
.BLOCK{background:#ffebe5;color:#993514}.READY,.DRAFT{background:#e2f5ee;color:#08614b}.changed{border-color:#d39753}
details[open] .plus{transform:rotate(45deg)}section{padding:18px 20px;background:#fcfcfa;border-top:1px solid #e6e9e9;border-radius:0 0 14px 14px}
section p{margin:16px 0 5px;color:#23464e}footer{margin-top:24px;font-size:13px}
@media(max-width:750px){article,.docs{grid-template-columns:repeat(2,1fr)}summary{display:grid;grid-template-columns:repeat(3,1fr);position:relative;gap:10px;padding:14px}
.title{grid-column:1/-1;padding-right:25px}.plus{position:absolute;top:17px;right:15px}.pill,label{font-size:12px}.pill{padding:3px 5px}article div{padding:12px}}
"""
