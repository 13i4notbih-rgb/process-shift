"""Validate the question set offline or measure a local model. Never calls OpenRouter."""

import argparse
import csv
import hashlib
import json
import math
import time
from collections import Counter
from pathlib import Path

from .adapter import INTENTS, LOCAL_MODELS, SYSTEM, propose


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
    latencies = sorted(r["ms"] for r in trials)
    return {
        "n": len(trials),
        "accuracy": sum(pairs[k, k] for k in INTENTS) / len(trials),
        "macro_f1": sum(f1.values()) / len(INTENTS),
        "f1": f1,
        "manual": sum(r["actual"] == "MANUAL" for r in trials),
        "false_receipt_first": sum(
            r["expected"] != "RECEIPT_FIRST" and r["actual"] == "RECEIPT_FIRST" for r in trials
        ),
        "p95_ms": latencies[math.ceil(0.95 * len(trials)) - 1],
    }


def run(rows, model):
    trials = []
    for row in rows:
        t = time.perf_counter()
        p = propose(row["question"], local_model=model)
        trials.append(
            {
                "id": row["id"],
                "lang": row["lang"],
                "expected": row["intent"],
                "actual": p.intent or "MANUAL",
                "reason": p.reason,
                "ms": round((time.perf_counter() - t) * 1000, 2),
            }
        )
        if p.reason == "unavailable":
            raise RuntimeError("local model unreachable; benchmark incomplete")
    return {
        "model": model,
        "metrics": metrics(trials),
        "per_language": {
            lang: metrics([r for r in trials if r["lang"] == lang])
            for lang in sorted({r["lang"] for r in trials})
        },
        "trials": trials,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--csv", type=Path, default=Path(__file__).with_name("intents.csv"))
    cli.add_argument("--local", choices=LOCAL_MODELS)
    args = cli.parse_args()
    examples = load(args.csv)
    report = {
        "dataset_sha256": hashlib.sha256(args.csv.read_bytes()).hexdigest(),
        "prompt_sha256": hashlib.sha256(SYSTEM.encode()).hexdigest(),
        "n": len(examples),
        "status": "dataset_only",
    }
    if args.local:
        try:
            report.update(run(examples, args.local), status="local_evaluation")
        except RuntimeError as error:
            cli.exit(1, f"{error}\n")
    print(json.dumps(report, indent=2))
