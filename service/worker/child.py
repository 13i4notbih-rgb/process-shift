"""One stdlib-only calculation. The worker validates the result before publishing."""

import csv
import hashlib
import io
import json
import sys
from pathlib import Path
from typing import Literal

from processshift import rule


class BadSource(Exception):
    def __init__(self, code: Literal["SOURCE_CHANGED", "INVALID_SOURCE"]):
        super().__init__(code)
        self.code = code


def snapshot(command: dict, path: Path) -> dict:
    try:
        # from_csv hashes exactly the bytes that were parsed.
        data = rule.from_csv(path)
        if data["sha256"] != command["source_sha256"]:
            raise BadSource("SOURCE_CHANGED")
        if data["rule"] != command["policy_version"]:
            raise BadSource("INVALID_SOURCE")
        selected = command["filters"]["case_id"]
        if selected is not None:
            # Include duplicates from the original rows in the selected case.
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != command["source_sha256"]:
                raise BadSource("SOURCE_CHANGED")
            rows = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
            data = rule.analyse(rule.parse(r) for r in rows if r["case_id"].strip() == selected)
        return data
    except (ValueError, csv.Error, OverflowError) as exc:
        raise BadSource("INVALID_SOURCE") from exc


def main(path: Path):
    command = json.load(sys.stdin.buffer)
    try:
        reply = snapshot(command, path)
    except BadSource as exc:
        reply = {"code": exc.code}
    json.dump(reply, sys.stdout, allow_nan=False, separators=(",", ":"))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
