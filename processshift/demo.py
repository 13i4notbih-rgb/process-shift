"""Build the standalone, English procurement walkthrough from the bundled evidence."""

import argparse
import csv
import hashlib
import json
from base64 import b64encode
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
from string import Template

from lab.verify import SCENARIOS, compare
from question_search.questions import INTENTS, load
from starter.core import from_csv

from . import review
from .links import RECEIPT_REF, identifier
from .repair import preview, scan

HERE = Path(__file__).resolve().parent
TRAINING = HERE.parent / "examples/demo.csv"
QUESTIONS = HERE.parent / "question_search/intents.csv"
OUTPUT = Path("out/demo/index.html")

# Each group has both an observation and a consequence under RECEIPT_FIRST/v1.
GROUPS = {
    "BLOCK": "Invoice first",
    "PASS": "Receipt first",
    "REVIEW": "Unclear",
    "EXCLUDED": "Exempt",
}
REASONS = {
    "OUT_OF_SCOPE": "This purchase is exempt from the receipt requirement.",
    "SCOPE_UNCERTAIN": "The events do not establish whether the rule applies.",
    "REVERSAL": "A cancellation makes the document history uncertain.",
    "MULTIPLE_DOCUMENTS": "Repeated documents make the match ambiguous.",
    "INCOMPLETE": "An order, receipt or invoice is missing.",
    "AMBIGUOUS_TIME": "Identical timestamps make the sequence ambiguous.",
    "ORDER_SEQUENCE": "The order was recorded after the receipt or invoice.",
}
AUDIT = {
    "PROPOSED": "Proposed the two receipt links",
    "WRITE_REFUSED": "Stopped the write pending approval",
    "APPROVED": "Simulated reviewer approved the change",
    "RESERVED": "Reserved the bill number",
    "DRAFT_VERIFIED": "Verified the draft in the database",
    "REPEAT_SKIPPED": "Reconnected and skipped a duplicate insert",
}


def event_row(event):
    stamp = datetime.fromisoformat(event["utc"])
    return (
        f'<li class="{event["action"]}"><span class="node" aria-hidden="true"></span>'
        f"<strong>{event['action'].title()} <code>{escape(event['id'])}</code></strong>"
        f'<time datetime="{stamp.isoformat()}">{stamp.date()}<br>{stamp.time()}</time>'
        f"<small>{event['scope'].title()}</small></li>"
    )


def time_gap(row):
    hours = abs(row["delta_hours"])
    return f"{hours:g} hour{'s' if hours != 1 else ''}"


def case_row(row, expanded):
    state = row["state"]
    if row["delta_hours"] is not None:
        first, last = ("invoice", "receipt") if state == "BLOCK" else ("receipt", "invoice")
        gap = time_gap(row)
        title = f"{first.title()} {gap} before {last}"
        consequence = (
            "The rule would block registration until receipt."
            if state == "BLOCK"
            else "The receipt meets the timing requirement."
        )
        reason = (
            f"{first.title()} <code>{escape(row[first])}</code> came <b>{gap}</b> "
            f"before {last} <code>{escape(row[last])}</code>. "
            f'<span class="strict">{consequence}</span> '
            "The observed interval does not measure payment delay."
        )
    else:
        title = row["reason"].replace("_", " ").capitalize()
        reason = REASONS[row["reason"]]
    events = "".join(event_row(e) for e in row["timeline"])
    return f"""<details class="case" data-state="{state}"{" open" if expanded else ""}>
      <summary><b>Item {escape(row["case_id"])}</b>
        <span class="tag {state}"><span class="strict">{state}</span>
        <span class="observed">{GROUPS[state]}</span></span><span>{title}</span></summary>
      <div class="trace"><ol>{events}</ol><p>{reason}</p></div>
    </details>"""


def training_view(path):
    report = from_csv(path)
    counts = report["counts"]
    first = next((r for r in report["decisions"] if r["state"] == "BLOCK"), report["decisions"][0])
    active = "BLOCK" if counts["BLOCK"] else "ALL"
    filters = []
    for state, name in {"ALL": "All", **GROUPS}.items():
        label = (
            "All"
            if state == "ALL"
            else f'<span class="strict">{state.title()}</span><span class="observed">{name}</span>'
        )
        count = report["cases"] if state == "ALL" else counts[state]
        filters.append(
            f'<button data-filter="{state}" aria-pressed="{str(active == state).lower()}"'
            f"{' disabled' if not count else ''}>{label} <b>{count}</b></button>"
        )
    decided = report["decidable"]
    if decided:
        headline = f"{counts['BLOCK']} <span>of {decided}</span>"
        percent = f"{report['blocked_fraction'] * 100:.1f}".removesuffix(".0")
        chart = f"""<svg class="ring" viewBox="0 0 100 100" aria-hidden="true">
            <circle cx="50" cy="50" r="43"/>
            <circle cx="50" cy="50" r="43" pathLength="100" stroke-dasharray="{percent} 100"
                    transform="rotate(-90 50 50)"/>
            <text x="50" y="57" text-anchor="middle">{percent}%</text></svg>"""
        explanation = (
            '<span class="strict">items with a clear sequence would fail the new registration check.</span>'
            '<span class="observed">items with a clear sequence had an invoice on record before delivery was logged.</span>'
        )
    else:
        headline, chart, explanation = "No result", "", "No in-scope items have a clear sequence."
    evidence = dict(blocked=counts["BLOCK"], decidable=decided, filter=active)
    if counts["BLOCK"]:
        evidence["example"] = (
            f"Item {first['case_id']} · Invoice {first['invoice']} came "
            f"{time_gap(first)} before receipt {first['receipt']}."
        )
    return dict(
        evidence=evidence,
        total=report["cases"],
        events=report["events"],
        rule=report["rule"],
        headline=headline,
        chart=chart,
        explanation=explanation,
        review_count=counts["REVIEW"],
        excluded_count=counts["EXCLUDED"],
        filters="".join(filters),
        cases="".join(case_row(row, row is first) for row in report["decisions"]),
    )


def comparison_row(row, attempt):
    case = row["case"]
    cells = []
    for key in ("presence", "predicted", "observed"):
        value = row[key]
        miss = ' <span class="miss">Miss</span>' if value != row["observed"] else ""
        cells.append(f'<td class="{value}">{value}{miss}</td>')
    highlight = ' class="exception"' if row["presence"] != row["observed"] else ""
    return f"""<tr{highlight}>
      <th scope="row"><b>{case}</b> {escape(attempt["bill"])}<small>{SCENARIOS[case][0]}</small></th>
      {"".join(cells)}</tr>"""


def audit_row(event):
    stamp = datetime.fromisoformat(event["utc"])
    if (
        not identifier(event["actor"])
        or stamp.utcoffset() is None
        or stamp.utcoffset().total_seconds()
    ):
        raise ValueError("Expected an actor and a UTC timestamp for each audit event")
    return (
        f'<li><time datetime="{stamp.isoformat()}">{stamp.time()}</time>'
        f"<span>{AUDIT[event['event']]}</span><code>{escape(event['actor'])}</code></li>"
    )


def experiment_view(path):
    proof = review.read(path)
    # recorded() returns an enriched snapshot for repair. Compare the original
    # inputs, before that enrichment, with the original pre-insert predictions.
    entries, site = review.recorded(proof)
    rows = compare(proof["inputs"], proof["predictions"], proof["attempts"])
    result = proof["result"]
    plans = scan(entries, site)
    if plans != [result["plan"]]:
        raise ValueError("Expected the single recorded receipt repair")
    plan = plans[0]
    after = preview(plan)
    source = plan["snapshot"]
    invoice = source["invoice"]
    if invoice["bill"] != "PS-C" or source["attempt"] != "C":
        raise ValueError("Unexpected invoice for the recorded repair")
    version = proof["versions"]["erpnext"]
    if (
        type(proof["run"]) is not int
        or proof["run"] <= 0
        or not identifier(version)
        or not identifier(result["draft"])
        or type(result["drafts"]) is not int
        or type(result["insert_calls"]) is not int
    ):
        raise ValueError("Invalid run, version or draft evidence")
    changes = "".join(
        f'<tr><th scope="row"><code>{field}</code></th>'
        f"<td><code>{escape(json.dumps(invoice[field]))}</code></td>"
        f"<td><code>{escape(after['invoice'][field])}</code></td></tr>"
        for field in RECEIPT_REF
    )
    return dict(
        run=proof["run"],
        version=escape(version),
        attempts=len(rows),
        presence=sum(r["presence"] == r["observed"] for r in rows),
        links=sum(r["predicted"] == r["observed"] for r in rows),
        comparison="".join(
            comparison_row(r, a) for r, a in zip(rows, proof["attempts"], strict=True)
        ),
        supplier=escape(invoice["supplier"]),
        item=escape(invoice["item_code"]),
        order=escape(invoice["purchase_order"]),
        order_line=escape(invoice["po_detail"]),
        amount=source["terms"]["total_eur"],
        changes=changes,
        proposal=plan["id"],
        draft=escape(result["draft"]),
        drafts=result["drafts"],
        inserts=result["insert_calls"],
        duplicates=result["drafts"] - 1,
        audit="".join(map(audit_row, result["audit"])),
        audit_date=datetime.fromisoformat(result["audit"][0]["utc"]).date(),
        model={"id": plan["id"], "after": after},
    )


def examples(path):
    """Keep control data, other languages and model adapters out of the page."""
    try:
        rows = [r for r in load(path) if r["lang"] in ("de", "en")]
    except (OSError, ValueError, csv.Error) as exc:
        raise ValueError(f"Cannot load development questions from {path.name} — {exc}") from exc
    counts = Counter((r["lang"], r["intent"]) for r in rows)
    if any(counts[lang, label] != 3 for lang in ("de", "en") for label in INTENTS):
        raise ValueError(
            f"Expected three development examples per language and intent in {path.name}"
        )
    return rows


def digest(text):
    return b64encode(hashlib.sha256(text.encode()).digest()).decode("ascii")


def render(training, experiment):
    values = {}
    for path, view in ((training, training_view), (experiment, experiment_view)):
        try:
            values.update(view(path))
        except KeyError as exc:
            raise ValueError(f"Missing field in {path.name} — {exc}") from exc
        except (TypeError, AttributeError, IndexError) as exc:
            raise ValueError(
                f"Malformed records in {path.name} — check the bundled example"
            ) from exc
        except (OSError, ValueError, OverflowError, RecursionError, csv.Error) as exc:
            raise ValueError(f"Cannot build demo from {path.name} — {exc}") from exc
    style = (HERE / "demo.css").read_text(encoding="utf-8")
    script = "\n".join(
        (HERE / name).read_text(encoding="utf-8") for name in ("intent.js", "demo.js")
    )
    model = values["model"]
    model.update(examples=examples(QUESTIONS), evidence=values.pop("evidence"))
    data = json.dumps(model, ensure_ascii=True, allow_nan=False)
    values["model"] = data.replace("<", "\\u003c").replace("&", "\\u0026")
    page = Template((HERE / "demo.html").read_text(encoding="utf-8"))
    return page.substitute(
        values, style=style, script=script, css_hash=digest(style), js_hash=digest(script)
    )


def build():
    try:
        page = render(TRAINING, review.EXAMPLE)
    except ValueError as exc:
        # A failed rebuild must not leave the previous success on display.
        if OUTPUT.is_file():
            review.save(
                OUTPUT,
                '<!doctype html><html lang="en"><meta charset="utf-8">'
                "<title>Demo unavailable</title><h1>Demo unavailable</h1>"
                f"<p>{escape(str(exc))}</p></html>",
            )
        raise
    review.save(OUTPUT, page)
    return OUTPUT.resolve()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.parse_args()
    try:
        print(build())
    except (OSError, ValueError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
