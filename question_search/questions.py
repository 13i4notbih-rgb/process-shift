"""Load a labelled question set and score proposals against it."""

import argparse
import csv
from collections import Counter
from pathlib import Path

INTENTS = ("RECEIPT_FIRST", "SHOW_BASELINE", "CLARIFY", "UNSUPPORTED")


def load(path):
    with path.open(encoding="utf-8-sig", newline="") as src:
        reader = csv.DictReader(src)
        if reader.fieldnames != ["id", "lang", "intent", "question"]:
            raise ValueError("invalid CSV header")
        rows = list(reader)
    ids, questions = set(), set()
    for i, row in enumerate(rows, 1):
        q = (row["question"] or "").strip().casefold()
        if (
            None in row
            or not row["id"]
            or row["id"] in ids
            or not q
            or q in questions
            or len(row["question"]) > 400
            or row["lang"] not in ("de", "en", "ru")
            or row["intent"] not in INTENTS
        ):
            raise ValueError(f"invalid or duplicate observation {i}")
        ids.add(row["id"])
        questions.add(q)
    if {r["intent"] for r in rows} != set(INTENTS):
        raise ValueError("need examples of all four labels")
    return rows


def metrics(trials):
    """MANUAL counts as a miss, never as a successful CLARIFY."""
    pairs = Counter((r["expected"], r["actual"]) for r in trials)
    f1 = {}
    for label in INTENTS:
        expected = sum(n for (a, b), n in pairs.items() if a == label)
        predicted = sum(n for (a, b), n in pairs.items() if b == label)
        f1[label] = 2 * pairs[label, label] / max(1, expected + predicted)
    return {
        "n": len(trials),
        "accuracy": sum(pairs[k, k] for k in INTENTS) / len(trials),
        "macro_f1": sum(f1.values()) / len(INTENTS),
        "f1": f1,
        "manual": sum(r["actual"] == "MANUAL" for r in trials),
        "false_receipt_first": sum(
            r["expected"] != "RECEIPT_FIRST" and r["actual"] == "RECEIPT_FIRST" for r in trials
        ),
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Check the format of a question set")
    cli.add_argument("csv", type=Path)
    print(len(load(cli.parse_args().csv)), "valid questions")
