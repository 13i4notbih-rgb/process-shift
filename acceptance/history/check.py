"""Offline XES reference and optional read-only acceptance test against the local stand."""

import argparse
import gzip
import json
import os
import sys
import tempfile
from datetime import timedelta
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

from fixture import mini_xml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from bpi_replay import Replay, assess  # noqa: E402
from data.profile_bpi import profile  # noqa: E402

HOURS = (0, 24, 72, 168)
EXPECTED = json.loads((HERE / "expected.json").read_text(encoding="utf-8"))


def require(ok, label):
    if not ok:
        raise ValueError(f"Mismatch: {label}")


class Oracle(Replay):
    """Use the original decisions but compare unrounded registration times."""

    def __init__(self):
        super().__init__(verbose=False)
        self.within = dict.fromkeys(HOURS, 0)
        self.invoice_first_count = 0

    def finish_item(self):
        super().finish_item()
        state, _, _ = assess(self.trace, self.seq)
        if state != "BLOCK":
            return
        (invoice,) = [t for label, t in self.seq if label == "Record Invoice Receipt"]
        (receipt,) = [t for label, t in self.seq if label == "Record Goods Receipt"]
        gap = receipt - invoice
        require(gap > timedelta(), "positive gap")
        self.invoice_first_count += 1
        for hours in HOURS:
            self.within[hours] += int(gap <= timedelta(hours=hours))


def reference(path, dataset):
    oracle = Oracle()
    report = profile(path, visitor=oracle)
    early = oracle.invoice_first_count
    require(early == report["counts"]["BLOCK"], "early count")
    result = {
        "dataset_id": dataset,
        "source_sha256": report["xes_sha256"],
        "cases": report["observed"]["traces"],
        "events": report["observed"]["events"],
        "decidable": report["decidable"],
        "counts": dict(report["counts"]),
        "thresholds": [
            {"hours": h, "within_window": count, "would_escalate": early - count}
            for h, count in oracle.within.items()
        ],
    }
    for key, value in EXPECTED[dataset].items():
        require(result[key] == value, f"{dataset} {key}")
    return result


def compare(port, expected, tokens):
    base = "/v2/history/" + expected["dataset_id"]

    def get(path, role, status=200):
        headers = {} if role is None else {"Authorization": "Bearer " + tokens[role]}
        conn = HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request("GET", base + path, headers=headers)
            response = conn.getresponse()
            raw = response.read(512_001)
            require(response.status == status, f"HTTP {status}, received {response.status}")
            require(len(raw) <= 512_000, "bounded response")
            body = raw.decode("utf-8")
            for marker in list(tokens.values()) + ["private-order-", "do-not-export"]:
                require(marker not in body, "private data in response")
            return json.loads(body)
        finally:
            conn.close()

    get("/summary", None, 401)
    get("/summary", "B", 404)
    for role in ("A", "VIEW"):
        result = get("/summary", role)
        for key, value in expected.items():
            require(result.get(key) == value, f"{role} {key}")
    if expected["dataset_id"] == "mini-01":
        for row in expected["thresholds"]:
            params = {"hours": row["hours"], "limit": 2}
            seen = set()
            while True:
                endpoint = "/escalations?" + urlencode(params)
                page = get(endpoint, "A")
                require(0 < len(page["items"]) <= 2, "non-empty bounded page")
                for item in page["items"]:
                    key = item["case_id"]
                    require(isinstance(key, str) and key and key not in seen, "unique case")
                    seen.add(key)
                    require(item["gap_us"] > row["hours"] * 3_600_000_000, "threshold")
                require(len(seen) <= row["would_escalate"], "pagination bound")
                cursor = page["next_cursor"]
                if cursor is None:
                    break
                require(isinstance(cursor, str) and 0 < len(cursor) <= 512, "cursor")
                params["cursor"] = cursor
            require(len(seen) == row["would_escalate"], "complete pages")
    print("PASS local history endpoints", expected["dataset_id"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bpi", type=Path, help="Local copy of the original BPI 2019 log")
    parser.add_argument("--write-mini", type=Path, help="New .xes.gz file, never overwrites")
    parser.add_argument("--port", type=int, help="Optional trusted local test stand")
    args = parser.parse_args()
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("Choose a local port in 1..65535")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "mini.xes.gz"
        path.write_bytes(gzip.compress(mini_xml(), mtime=0))
        reports = [reference(path, "mini-01")]
        if args.write_mini:
            if not args.write_mini.name.endswith(".xes.gz"):
                parser.error("--write-mini requires a new .xes.gz path")
            with args.write_mini.open("xb") as target:
                target.write(path.read_bytes())
        if args.bpi:
            reports.append(reference(args.bpi, "bpi-2019"))
    print(json.dumps(reports, indent=2))
    if args.port is not None:
        tokens = {name: os.environ[f"PS_{name}_TOKEN"] for name in ("A", "B", "VIEW")}
        require(all(tokens.values()) and len(set(tokens.values())) == 3, "three test tokens")
        for report in reports:
            compare(args.port, report, tokens)


if __name__ == "__main__":
    main()
