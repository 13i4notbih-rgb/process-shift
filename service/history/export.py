"""Write the dataset behind the public demo page. The committed result needs no rebuild.

python3 -B -m service.history.export BPI_Challenge_2019.xes site/data/bpi-2019.json
"""

import argparse
import json
from pathlib import Path

from processshift.log import profile
from processshift.replay import REFERENCE_SHA, VERSION
from service.history.classify import Classifier

MINUTE = 60_000_000


def export(path: Path) -> dict:
    """Early items only. Times in this log have whole minutes, which keeps the file small."""
    names: dict[str, int] = {}
    cases = []

    def keep(row):
        if row.gap_us is None:
            return
        start = row.timeline[0][1]
        times = [(names.setdefault(name, len(names)), at - start) for name, at in row.timeline]
        if start % MINUTE or any(delta % MINUTE for _, delta in times):
            raise ValueError("A timestamp is more precise than one minute")
        flat = [value for name, delta in times for value in (name, delta // MINUTE)]
        cases.append([row.case_no, start // MINUTE, *flat])

    report = profile(path, visitor=Classifier(keep))
    if report["xes_sha256"] != REFERENCE_SHA:
        raise ValueError("This is not the reference log")
    return {
        "attribution": "Derived from B. F. van Dongen, BPI Challenge 2019, 4TU.ResearchData, "
        "https://doi.org/10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1, CC BY 4.0. "
        "Classified, filtered to early invoices and pseudonymised by ProcessShift.",
        "dataset": {
            "dataset_id": "bpi-2019",
            "source_kind": "public-log",
            "source_sha256": report["xes_sha256"],
            "rules_version": VERSION,
            "events": report["observed"]["events"],
            "cases": report["observed"]["traces"],
        },
        "counts": dict(report["counts"]),
        "activities": list(names),
        "early": cases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    data = export(args.log)
    lines = ",\n".join(json.dumps(row, separators=(",", ":")) for row in data.pop("early"))
    head = json.dumps(data, indent=1)
    args.target.write_text(head[:-2] + ',\n "early": [\n' + lines + "\n]}\n")
    print(f"{args.target}: {args.target.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
