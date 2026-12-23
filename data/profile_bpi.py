"""Inspect a trusted local BPI 2019 XES log without importing data into an ERP."""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
import xml.parsers.expat as expat
import zipfile
import zlib
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

EXPECTED = {"events": 1_595_923, "traces": 251_734, "activities": 42}
MAX_BYTES = 1 << 30
MAX_PER_TRACE = 100_000
MAX_DISTINCT = 2048
ISO = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):?[0-5]\d)?"
)


@contextmanager
def source(path: Path):
    """No extraction, no URLs, no recursive archives."""
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("Expected a regular local file up to 1 GiB")
    name = path.name.lower()
    if name.endswith((".xes.gz", ".xes_.gz")):
        with gzip.open(path, "rb") as stream:
            yield stream
    elif name.endswith(".xes"):
        with path.open("rb") as stream:
            yield stream
    elif name.endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            members = [x for x in archive.infolist() if not x.is_dir()]
            if len(members) != 1 or not members[0].filename.lower().endswith(".xes"):
                raise ValueError("Expected exactly one XES file in ZIP")
            item = members[0]
            if item.file_size > MAX_BYTES or item.flag_bits & 1:
                raise ValueError("Oversized or encrypted ZIP member")
            with archive.open(item) as stream:
                yield stream
    else:
        raise ValueError("Expected .xes, .xes.gz, .xes_.gz or .zip")


def count(table: Counter, key: str):
    if len(key) > 256 or (key not in table and len(table) >= MAX_DISTINCT):
        raise ValueError("Too many distinct keys or labels, or a label longer than 256 characters")
    table[key] += 1


def forbid_xml(*_):
    raise ValueError("DTD and XML entities are disabled")


class Profile:
    def __init__(self):
        self.stack = []
        self.seen = set()
        self.prev = self.earliest = self.latest = None
        self.n = Counter(
            dict.fromkeys(
                (
                    "traces",
                    "events",
                    "empty_traces",
                    "missing_trace_id",
                    "missing_activity",
                    "missing_time",
                    "invalid_time",
                    "naive_time",
                    "date_only",
                    "usable_time",
                    "extra_events_at_same_instant",
                    "traces_with_ties",
                    "reverse_steps",
                ),
                0,
            )
        )
        self.actions = Counter()
        self.categories = Counter()
        self.fields = {"trace": Counter(), "event": Counter()}

    def start(self, tag, attrs):
        tag = tag.rsplit("}", 1)[-1]
        parent = self.stack[-1] if self.stack else None
        if not parent and tag != "log":
            raise ValueError("Expected XES <log>")
        if len(self.stack) >= 32 or len(attrs) > 64:
            raise ValueError("XML nesting or attribute limit exceeded")
        if tag == "trace":
            if parent != "log":
                raise ValueError("Expected trace under log")
            self.trace = {}
            self.seen.clear()
            self.prev = None
            self.tied = False
            self.size = 0
        elif tag == "event":
            if parent != "trace":
                raise ValueError("Expected event under trace")
            self.event = {}
            self.size += 1
            if self.size > MAX_PER_TRACE:
                raise ValueError("Too many events in a trace")
        elif parent in self.fields and "key" in attrs:
            key = attrs["key"]
            count(self.fields[parent], key)
            if key in ("concept:name", "time:timestamp", "Item Category"):
                record = self.trace if parent == "trace" else self.event
                if key in record:
                    raise ValueError("Duplicate core attribute within a record")
                record[key] = attrs.get("value", "").strip()
        self.stack.append(tag)

    def end(self, _tag):
        tag = self.stack.pop()
        if tag == "trace":
            self.n["traces"] += 1
            self.n["empty_traces"] += self.size == 0
            self.n["traces_with_ties"] += self.tied
            self.n["missing_trace_id"] += not self.trace.get("concept:name")
            count(self.categories, self.trace.get("Item Category") or "(missing)")
        elif tag == "event":
            self.n["events"] += 1
            if action := self.event.get("concept:name"):
                count(self.actions, action)
            else:
                self.n["missing_activity"] += 1
            self.timestamp(self.event.get("time:timestamp", ""))

    def timestamp(self, raw):
        if not raw:
            self.n["missing_time"] += 1
            return
        try:
            if len(raw) == 10:
                datetime.strptime(raw, "%Y-%m-%d")
                self.n["date_only"] += 1
                return
            if not ISO.fullmatch(raw) or raw.endswith(("-00:00", "-0000")):
                raise ValueError("Unsupported or unknown timezone")
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                self.n["naive_time"] += 1
                return
            dt = dt.astimezone(UTC)
        except (OverflowError, ValueError):
            self.n["invalid_time"] += 1
            return
        self.n["usable_time"] += 1
        if dt in self.seen:
            self.n["extra_events_at_same_instant"] += 1
            self.tied = True
        self.seen.add(dt)
        if self.prev and dt < self.prev:
            self.n["reverse_steps"] += 1
        self.prev = dt
        if self.earliest is None or dt < self.earliest:
            self.earliest = dt
        if self.latest is None or dt > self.latest:
            self.latest = dt

    def summary(self):
        observed = {**self.n, "activities": len(self.actions)}
        return {
            "observed": observed,
            "expected_bpi2019": EXPECTED,
            "counts_match": all(observed[k] == v for k, v in EXPECTED.items()),
            "first_utc": self.earliest.isoformat() if self.earliest else None,
            "last_utc": self.latest.isoformat() if self.latest else None,
            "attribute_counts": self.fields,
            "activity_counts": self.actions,
            "item_category_counts": self.categories,
        }


def profile(path: Path, *, byte_limit: int = MAX_BYTES, visitor=None) -> dict:
    counters = visitor if visitor is not None else Profile()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartElementHandler = counters.start
    parser.EndElementHandler = counters.end
    parser.StartDoctypeDeclHandler = forbid_xml
    parser.ExternalEntityRefHandler = forbid_xml
    parser.EntityDeclHandler = forbid_xml
    digest = sha256()
    size = 0
    with source(path) as stream:
        while chunk := stream.read(1024 * 128):
            size += len(chunk)
            if size > min(byte_limit, MAX_BYTES):
                raise ValueError("Decompressed size exceeds byte limit")
            digest.update(chunk)
            parser.Parse(chunk, False)
        parser.Parse(b"", True)
    return {**counters.summary(), "xes_bytes": size, "xes_sha256": digest.hexdigest()}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("file", type=Path)
    cli.add_argument("--strict", action="store_true", help="exit 2 on BPI 2019 count mismatch")
    args = cli.parse_args()
    try:
        report = profile(args.file)
    except (
        ValueError,
        OSError,
        EOFError,
        RuntimeError,
        zipfile.BadZipFile,
        expat.ExpatError,
        zlib.error,
    ) as error:
        print(f"Profile failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 2 if args.strict and not report["counts_match"] else 0


if __name__ == "__main__":
    sys.exit(main())
