"""Run an offline receipt preflight without writing anything to the ERP."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from .links import RULE, evaluate
from .report import render

SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "invoices.json"


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Repeated JSON key")
    return obj


def run(source, out, *, reference=None):
    paths = [out / "links.json", out / "links.html"]
    if source.resolve() in {p.resolve() for p in paths}:
        raise ValueError("Refusing to overwrite the input")
    raw = source.read_bytes()
    snapshots = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    rows = evaluate(snapshots)
    counts = Counter(r["state"] for r in rows)
    result = dict(rule=RULE, counts={k: counts[k] for k in ("READY", "BLOCK", "REVIEW")}, rows=rows)
    observed = None
    if reference is not None:
        from lab.verify import compare

        observed = json.loads(reference.read_text(encoding="utf-8"), object_pairs_hook=unique)
        if observed["inputs_sha256"] != sha256(raw).hexdigest():
            raise ValueError("Reference is for a different input file")
        comparisons = compare(snapshots, rows, observed["attempts"])
        result.update(comparison=comparisons, run=observed["run"])
    page = render(snapshots, rows, observed)
    out.mkdir(exist_ok=True, parents=True)
    for path, body in zip(paths, [json.dumps(result, indent=2, ensure_ascii=False) + "\n", page]):
        path.write_text(body, encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input", type=Path, help="Local snapshots. Omit for the recorded lab comparison."
    )
    parser.add_argument("--out", type=Path, default=Path("out"))
    args = parser.parse_args()
    try:
        result = run(
            args.input or SAMPLE,
            args.out,
            reference=SAMPLE.with_name("erpnext.json") if args.input is None else None,
        )
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
    print(RULE, result["counts"])
    print((args.out / "links.html").resolve())


if __name__ == "__main__":
    main()
