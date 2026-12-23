"""Reproduce the offline example search benchmark. No models or service calls."""

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from pathlib import Path

from processshift.demo import QUESTIONS, examples

from .adapter import INTENTS
from .evaluate import load, metrics

ROOT = Path(__file__).resolve().parents[1]
CONTROL = ROOT / "acceptance/intent-eval.csv"
CONTROL_SHA256 = "b525abb71e0a477d86ba0251d71e7c445f486571c0d8799e571c3662aa11e474"
MATCHER = ROOT / "processshift/intent.js"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def summary(trials):
    stats = metrics(trials)
    del stats["p95_ms"]  # Keep the quality report deterministic.
    pairs = Counter((r["expected"], r["actual"]) for r in trials)
    stats["correct"] = sum(pairs[label, label] for label in INTENTS)
    stats["manual_rate"] = stats["manual"] / len(trials)
    stats["confusion"] = {
        label: {result: pairs[label, result] for result in (*INTENTS, "MANUAL")}
        for label in INTENTS
    }
    return stats


def evaluate(rows, batch):
    trials = [
        dict(t, id=r["id"], lang=r["lang"], expected=r["intent"])
        for r, t in zip(rows, batch["trials"], strict=True)
    ]
    by_lang = {lang: summary([t for t in trials if t["lang"] == lang]) for lang in ("de", "en")}
    result = dict(
        thresholds=batch["limit"], overall=summary(trials), languages=by_lang, trials=trials
    )
    for t in trials:
        del t["ms"]
    return result


def selection_key(result):
    stats, limits = result["overall"], result["thresholds"]
    return (
        stats["macro_f1"],
        stats["correct"],
        -stats["false_receipt_first"],
        limits["score"],
        limits["margin"],
    )


def compare(*, calibrate=False):
    index = examples(QUESTIONS)
    hashes = {"development": sha(QUESTIONS), "matcher": sha(MATCHER)}
    if calibrate:
        rows = index
    else:
        hashes["control"] = sha(CONTROL)
        if hashes["control"] != CONTROL_SHA256:
            raise ValueError("Unexpected control CSV hash")
        rows = load(CONTROL)
        counts = Counter((r["lang"], r["intent"]) for r in rows)
        if len(rows) != 32 or any(
            counts[lang, label] != 4 for lang in ("de", "en") for label in INTENTS
        ):
            raise ValueError("Expected a balanced DE/EN control set")
        if {r["question"].casefold() for r in rows} & {r["question"].casefold() for r in index}:
            raise ValueError("Control question in development examples")
    queries = [dict(lang=r["lang"], question=r["question"]) for r in rows]
    request = json.dumps(dict(examples=index, queries=queries, calibrate=calibrate))
    output = subprocess.run(
        ["node", str(Path(__file__).with_name("intent_batch.cjs"))],
        input=request,
        capture_output=True,
        text=True,
        timeout=90,
        check=True,
    )
    data = json.loads(output.stdout)
    results = {}
    for method, batches in data["methods"].items():
        if calibrate:
            results[method] = max((evaluate(rows, b) for b in batches), key=selection_key)
        else:
            (batch,) = batches
            results[method] = evaluate(rows, batch)
    return dict(
        dataset="development-loo" if calibrate else "control",
        version=data["version"],
        sha256=hashes,
        index_size=len(index),
        methods=results,
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--calibrate", action="store_true", help="Leave one out on DE/EN development only"
    )
    mode.add_argument(
        "--control", action="store_true", help="Evaluate frozen methods on all 32 controls"
    )
    args = cli.parse_args()
    print(json.dumps(compare(calibrate=args.calibrate), indent=2))
