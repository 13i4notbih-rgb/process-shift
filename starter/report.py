"""Small self-contained local report. No external resources or event uploads."""

from html import escape

TEXT = {
    "PASS": "Receipt before invoice",
    "BLOCK": "Invoice before receipt",
    "REVIEW": "Needs review",
    "EXCLUDED": "Out of scope",
    "OUT_OF_SCOPE": "Explicit exemption",
    "SCOPE_UNCERTAIN": "Purchase type is ambiguous",
    "REVERSAL": "Contains a reversal",
    "MULTIPLE_DOCUMENTS": "Several documents of one kind",
    "INCOMPLETE": "Incomplete chain",
    "AMBIGUOUS_TIME": "Simultaneous events",
    "ORDER_SEQUENCE": "Order registered late",
    "INVOICE_BEFORE_RECEIPT": "Invoice arrived before receipt",
    "RECEIPT_BEFORE_INVOICE": "Receipt existed when the invoice was registered",
    "ORDER": "Order",
    "INVOICE": "Invoice",
    "RECEIPT": "Receipt",
    "CLEAR": "Clearing",
    "CANCEL": "Cancellation",
    "OTHER": "Other",
}
STYLE = """
*{box-sizing:border-box}body{margin:0 auto;padding:32px 5%;max-width:1120px;font:16px/1.5 system-ui;color:#172d39;background:#f5f6f3}
h1{font-size:clamp(28px,5vw,46px);line-height:1.12;letter-spacing:-.04em;margin:20px 0 10px}
h2{font-size:21px;margin:26px 0 10px}p{max-width:76ch}small,footer{color:#546976;overflow-wrap:anywhere}
header{display:flex;justify-content:space-between;align-items:center;font-size:.86em;font-weight:650}
b{color:#07595a}header b{font-size:1.3em}section{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px}
button,details,.routes{border:1px solid #d5dedc;border-radius:12px;background:white;padding:13px 16px}
button{color:inherit;text-align:left;cursor:pointer;font:inherit;font-size:.86em}button[aria-pressed=true]{outline:2px solid #206e70}
strong{font-size:1.9em;display:block}details{margin:8px 0}summary{cursor:pointer;overflow-wrap:anywhere}
i{font-style:normal;display:inline-block;font-size:12px;font-weight:bold;min-width:84px;letter-spacing:.03em}
.PASS{color:#006956}.BLOCK{color:#bb4721}.REVIEW{color:#805b02}.EXCLUDED{color:#516580}
summary b{margin-right:13px}li{margin:5px 0;overflow-wrap:anywhere}time{font-variant-numeric:tabular-nums;color:#526373}
.route{padding:7px 0;display:flex;gap:12px;align-items:center;border-bottom:1px solid #e8eded}
.route:last-child{border:0}.route b{min-width:24px}footer{margin-top:24px;font-size:13px}
@media print{body{padding:0}details{break-inside:avoid}button{border:1px solid #ddd}}
"""
SCRIPT = """
document.querySelectorAll('button').forEach(b=>b.onclick=()=>{
 const next=b.getAttribute('aria-pressed')==='true'?'':b.dataset.kind;
 document.querySelectorAll('button').forEach(k=>k.setAttribute('aria-pressed',String(k.dataset.kind===next)));
 document.querySelectorAll('details').forEach(t=>{t.hidden=!!next&&next!==t.dataset.kind;});
});
"""


def render(data):
    cards = "".join(
        f'<button data-kind="{s}" aria-pressed="false"><i class="{s}">{s}</i><strong>{n}</strong>{TEXT[s]}</button>'
        for s, n in data["counts"].items()
    )
    routes = "".join(
        f'<div class="route"><b>{v["count"]}×</b>{" → ".join(TEXT[s] for s in v["path"])}</div>'
        for v in data["variants"][:8]
    )
    rows = []
    for c in sorted(
        data["decisions"], key=lambda c: ("BLOCK", "REVIEW", "PASS", "EXCLUDED").index(c["state"])
    ):
        s = c["state"]
        gap = f" · {c['delta_hours']:g} h before receipt" if s == "BLOCK" else ""
        trace = "".join(
            f"<li><time>{e['utc'][:19].replace('T', ' ')}</time> · {TEXT[e['action']]} <small>{escape(e['id'])} / {e['scope']}</small></li>"
            for e in c["timeline"]
        )
        rows.append(
            f'<details data-kind="{s}"><summary><i class="{s}">{s}</i><b>{escape(c["case_id"])}</b>{TEXT[c["reason"]]}{gap}</summary><ol>{trace}</ol><small>UTC · {c["reason"]}</small></details>'
        )
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>ProcessShift • Purchase chain check</title><style>{STYLE}</style>
<header><b>ProcessShift</b> OFFLINE &nbsp; / &nbsp; {data["rule"]}</header>
<h1>What changes if a receipt must come first?</h1>
<p>Checks the order in which documents were registered. The source is the input CSV. Python computes each decision. No data is sent to an ERP or a model.</p>
<section>{cards}</section>
<p>Assessable items: <b>{data["decidable"]} of {data["cases"]}</b>. The rule would have held <b>{data["counts"]["BLOCK"]}</b> of them at registration. The interval before receipt measures neither payment delay nor savings.</p>
<h2>Common routes · up to eight</h2><div class="routes">{routes or "No unambiguous routes"}</div>
<small>All purchase types are shown. Items with events at the same time are left out of the route counts ({data["ties_skipped_in_dfg"]}).</small>
<h2>Check the result</h2><p>Select a status card to filter. Select it again to show all items. Expand a row to see its source events.</p>
{"".join(rows)}
<footer>Unique events {data["events"]} · Duplicates removed {data["duplicates"]} · SHA-256 of the source CSV<br>{data["sha256"]}</footer><script>{SCRIPT}</script></html>"""
