"""python -m starter [--input file.csv] [--out out]"""

import argparse
import csv
import json
from pathlib import Path

from .core import from_csv
from .report import render


def main():
    parser = argparse.ArgumentParser(description="ProcessShift | offline CSV reference")
    parser.add_argument(
        "--input", type=Path, default=Path(__file__).resolve().parents[1] / "examples" / "demo.csv"
    )
    parser.add_argument("--out", type=Path, default=Path("out"))
    args = parser.parse_args()
    try:
        if args.input.resolve() in {
            (args.out / f).resolve() for f in ("result.json", "report.html")
        }:
            raise ValueError("input would be overwritten")
        result = from_csv(args.input)
        html = render(result)
        args.out.mkdir(exist_ok=True, parents=True)
        (args.out / "result.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        (args.out / "report.html").write_text(html, encoding="utf-8")
    except (OSError, ValueError, OverflowError, csv.Error) as exc:
        parser.error(str(exc))
    print(result["rule"], result["counts"])
    print("Offline preview:", (args.out / "report.html").resolve())


if __name__ == "__main__":
    main()
