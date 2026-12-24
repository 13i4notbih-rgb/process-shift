"""Compare pre-insert predictions against independently read ERPNext results."""

import json
import os
from pathlib import Path

from erpnext_lab.links import evaluate, identifier

RECORDED = Path(__file__).with_name("recorded")
SCENARIOS = {
    "A": ("Receipt linked", "DRAFT"),
    "B1": ("Invoice before receipt", "BLOCK"),
    "B2": ("Retry with receipt", "DRAFT"),
    "C": ("Receipt exists, link missing", "BLOCK"),
    "D": ("Receipt optional", "DRAFT"),
}
PREDICTION = {"READY": "DRAFT", "BLOCK": "BLOCK", "REVIEW": "REVIEW"}


def parse(lines):
    """Enforce paired observations in order, never silently skip a failed attempt."""
    packets = []
    for line in lines:
        kind, _, payload = line.strip().partition(" ")
        if kind in {"PS_VERSION", "PS_INPUT", "PS_PREDICT", "PS_CASE", "PS_COMPLETE"}:
            packets.append((kind, json.loads(payload) if payload else None))
    order = (
        ["PS_VERSION"] + ["PS_INPUT", "PS_PREDICT", "PS_CASE"] * len(SCENARIOS) + ["PS_COMPLETE"]
    )
    if [k for k, _ in packets] != order:
        raise ValueError("Incomplete, reordered or duplicate ERP records")
    data = [v for _, v in packets]
    return data[0], data[1:-1:3], data[2:-1:3], data[3:-1:3]


def compare(inputs, predictions, results):
    if predictions != evaluate(inputs):
        raise ValueError("Pre-insert predictions differ from offline replay")
    if len(inputs) != len(SCENARIOS) or len(results) != len(SCENARIOS):
        raise ValueError("Expected five attempts")
    rows = []
    for key, entry, forecast, outcome in zip(SCENARIOS, inputs, predictions, results, strict=True):
        expected = SCENARIOS[key][1]
        receipt = entry["receipts"][0]["name"] if entry["receipts"] else None
        if not (
            key == outcome["case"] == entry["attempt"]
            and entry["invoice"]["bill"] == outcome["bill"]
            and entry["order"]["name"] == outcome["order"]
            and receipt == outcome["receipt"]
            and outcome["input_link"] == (entry["invoice"]["purchase_receipt"] is not None)
            and outcome["required"] == ("Yes" if entry["required"] else "No")
            and entry["required"] == (key != "D")
            and bool(receipt) == (key in {"A", "B2", "C"})
            and outcome["input_link"] == (key in {"A", "B2"})
        ):
            raise ValueError("Input and ERP evidence disagree for " + key)
        if expected != outcome["actual"] or outcome["drafts"] != int(expected == "DRAFT"):
            raise ValueError("Unexpected ERP outcome for " + key)
        if (
            type(outcome["drafts"]) is not int
            or type(outcome["input_link"]) is not bool
            or outcome.get("expected") != expected
        ):
            raise ValueError("Inconsistent recorded attempt " + key)
        # Match the two mutually exclusive records emitted by erpnext_lab.experiment.
        # A rejected bill must never borrow a draft ID from another attempt.
        if expected == "BLOCK":
            if outcome.get("reason") != "PurchaseInvoice.pr_required":
                raise ValueError("Unrelated ERP rejection")
            if "invoice" in outcome or "total_eur" in outcome:
                raise ValueError(f"Rejected attempt {key} contains draft fields")
        elif (
            "reason" in outcome
            or not identifier(outcome.get("invoice"))
            or outcome.get("total_eur") != 50
        ):
            raise ValueError("Missing or incorrect draft for " + key)
        rows.append(
            dict(
                case=key,
                presence=PREDICTION[forecast["presence"]],
                predicted=PREDICTION[forecast["state"]],
                observed=outcome["actual"],
                reason=forecast["reason"],
            )
        )
    if (
        inputs[1]["order"] != inputs[2]["order"]
        or results[1]["bill"] != results[2]["bill"]
        or len({r["order"] for r in results}) != 4
        or len({r["invoice"] for r in results if r.get("invoice")}) != 3
    ):
        raise ValueError("Inconsistent order, retry or draft identity")
    return rows


def summary(lines, images, *, require_repair=False):
    versions, entries, predictions, results = parse(lines)
    rows = compare(entries, predictions, results)
    matches = sum(r["predicted"] == r["observed"] for r in rows)
    baseline = sum(r["presence"] == r["observed"] for r in rows)
    passed = matches == len(rows)
    status = "PASS" if passed else "MISMATCH"
    evidence = dict(
        versions=versions, images=images, inputs=entries, predictions=predictions, attempts=results
    )
    body = [
        f"### {status} · {matches}/{len(rows)} · ERPNext {versions['erpnext']}",
        "",
        f"Receipt presence alone matched {baseline}/{len(rows)} attempts. Checking links matched {matches}/{len(rows)}.",
        "",
        "| Case | Scenario | Presence only | With links | ERPNext | Reason |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        body.append(
            "| {case} | {scenario} | {presence} | {predicted} | {observed} | {reason} |".format(
                **row, scenario=SCENARIOS[row["case"]][0]
            )
        )
    body.extend(
        [
            "",
            "Each prediction was recorded before attempting to save the invoice.",
            "These synthetic checks exercise one configuration. They cannot establish accuracy on historical data.",
            "",
            "<details><summary>JSON evidence</summary>",
            "",
            "```json",
            json.dumps(evidence, indent=2),
            "```",
            "",
            "</details>",
        ]
    )
    if require_repair:
        from erpnext_lab.check_repair import verify_repair

        result = verify_repair(lines, entries[3])
        body.extend(
            [
                "",
                "### Receipt correction · verified",
                "",
                f"Bill PS-C initially failed. The test reviewer approved both links. ERPNext saved draft `{result['draft']}`.",
                "One insert and one draft after replay. No invoice posting or payment.",
                "The approval was simulated by the CI fixture. A local reviewer can approve or reject manually.",
                "",
                "| Step | State | Actor |",
                "| --- | --- | --- |",
            ]
        )
        for row in result["audit"]:
            body.append(f"| {row['event']} | {row['state']} | {row['actor']} |")
        body.extend(
            [
                "",
                "<details><summary>Correction history</summary>",
                "",
                "```json",
                json.dumps(result, indent=2),
                "```",
                "",
                "</details>",
            ]
        )
    return passed, "\n".join(body)


if __name__ == "__main__":
    root = Path(os.environ["RUNNER_TEMP"])
    try:
        ok, report = summary(
            (root / "ps.log").read_text().splitlines(),
            (root / "ps-images.txt").read_text().splitlines(),
            require_repair=True,
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        ok, report = False, "### INCOMPLETE · Check the first failed step\n\n" + str(exc)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        print(report, file=out)
    print(report.split("<details>")[0])
    raise SystemExit(0 if ok else 1)
