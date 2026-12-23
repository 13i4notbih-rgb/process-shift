"""Create deterministic, independent XES traces in a new local gzip file."""

import argparse
import gzip
from pathlib import Path


def event(action, d):
    return (
        f'<event><string key="concept:name" value="{action}"/>'
        f'<date key="time:timestamp" value="2025-02-{d:02d}T12:00:00Z"/></event>'
    ).encode()


def generate(path: Path, n: int):
    if not 1 <= n <= 500000 or not path.name.endswith(".xes.gz"):
        raise ValueError("Use 1..500000 cases at a new path ending in .xes.gz")
    path.parent.mkdir(parents=True, exist_ok=True)
    snippets = []
    for early in (False, True):
        snippets.append(
            b'<string key="Item Category" value="3-way match, invoice before GR"/>'
            + event("Create Purchase Order Item", 1)
            + event("Record Goods Receipt", 3 if early else 2)
            + event("Record Invoice Receipt", 2 if early else 3)
            + event("Clear Invoice", 4)
            + b"</trace>\n"
        )
    with (
        path.open("xb") as f,
        gzip.GzipFile(filename="", mode="wb", fileobj=f, compresslevel=1, mtime=0) as out,
    ):
        out.write(b'<?xml version="1.0" encoding="UTF-8"?><log>\n')
        for i in range(1, n + 1):
            out.write(
                f'<trace><string key="concept:name" value="S{i:07}"/>'.encode()
                + snippets[int(i % 5 == 0)]
            )
        out.write(b"</log>")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("file", type=Path)
    cli.add_argument("--cases", type=int, default=10)
    args = cli.parse_args()
    try:
        generate(args.file, args.cases)
    except (OSError, ValueError) as exc:
        cli.exit(1, f"{exc}\n")
    print(
        f"Synthetic only. Expected PASS {args.cases - args.cases // 5}, BLOCK {args.cases // 5}, events {args.cases * 4}"
    )
