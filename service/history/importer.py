"""Stream one XES log into PostgreSQL. All or nothing, safe to repeat, no HTTP upload.

PS_DSN=... python -m service.history.importer log.xes.gz --dataset bpi-2019
"""

import argparse
import json
import re
import sys
import time
import zlib
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from xml.parsers.expat import ExpatError
from zipfile import BadZipFile

import psycopg
from psycopg.types.json import Jsonb

from processshift.log import MAX_BYTES, profile, source
from processshift.replay import REFERENCE_SHA, VERSION
from service.config import database_url
from service.history.classify import Classifier, Row

BATCH = 2000
# These names carry published control totals, so their content is fixed.
KNOWN = {
    "bpi-2019": ("public-log", REFERENCE_SHA),
    "mini-01": (
        "synthetic",
        "4d32ae8bb92090ac2d589770c776f1b8d306a65fbe312db719b4c37627d026ae",
    ),
}
BROKEN_INPUT = (ValueError, OSError, EOFError, RuntimeError, ExpatError, BadZipFile, zlib.error)


class ImportRefused(Exception):
    """A message that is safe to show. It never contains log content or credentials."""


@dataclass(frozen=True)
class Imported:
    fresh: bool
    cases: int
    events: int


def digest(path: Path) -> str:
    """Hash of the uncompressed XML, so recompression does not create a new dataset."""
    result, size = sha256(), 0
    with source(path) as stream:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_BYTES:
                raise ValueError("Decompressed size exceeds byte limit")
            result.update(chunk)
    return result.hexdigest()


class Loader(Classifier):
    """Keep one batch in memory."""

    def __init__(self, write, batch: int):
        super().__init__(self.add)
        self.write = write
        self.batch = batch
        self.rows = []
        self.cleared_first = 0

    def add(self, row: Row):
        self.cleared_first += row.cleared_after_us is not None
        self.rows.append((*row[:-1], json.dumps(row.timeline, separators=(",", ":"))))
        if len(self.rows) >= self.batch:
            self.flush()

    def flush(self):
        if self.rows:
            self.write(self.rows)
            self.rows = []


def import_log(
    dsn: str, path: Path, dataset_id: str, *, tenant: str = "A", batch: int = BATCH
) -> Imported:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", dataset_id):
        raise ImportRefused("Use a dataset name of lowercase letters, digits and hyphens")
    try:
        checksum = digest(path)
    except BROKEN_INPUT as exc:
        raise ImportRefused(f"Cannot read the log ({type(exc).__name__})") from exc
    kind, expected = KNOWN.get(dataset_id, ("custom", checksum))
    if checksum != expected:
        raise ImportRefused(f"This file is not the reference log for {dataset_id}")

    with psycopg.connect(dsn) as db:  # Commits on success, rolls back on any exception
        db.execute("SELECT set_config('ps.tenant', %s, true)", (tenant,))
        # A concurrent import of the same dataset waits here and then finds it published.
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"history/{tenant}/{dataset_id}",),
        )
        previous = db.execute(
            "SELECT source_sha256, rules_version, cases, events FROM ps.history_datasets "
            "WHERE tenant_id=%s AND dataset_id=%s",
            (tenant, dataset_id),
        ).fetchone()
        if previous:
            if previous[:2] != (checksum, VERSION):
                raise ImportRefused(f"{dataset_id} is already published from a different source")
            return Imported(False, *previous[2:])

        def write(rows):
            db.execute(
                """
                INSERT INTO ps.history_cases
                    (tenant_id, dataset_id, case_no, state, reason, category, gap_us,
                     cleared_after_us, timeline)
                SELECT %s, %s, * FROM unnest(%s::int[], %s::text[], %s::text[], %s::text[],
                                             %s::bigint[], %s::bigint[], %s::jsonb[])
                """,
                (tenant, dataset_id, *map(list, zip(*rows, strict=True))),
            )

        loader = Loader(write, batch)
        try:
            report = profile(path, visitor=loader)
        except BROKEN_INPUT as exc:
            raise ImportRefused(
                f"Import stopped, nothing published ({type(exc).__name__})"
            ) from exc
        loader.flush()
        if report["xes_sha256"] != checksum:
            raise ImportRefused("The file changed during import, nothing published")

        # Compare what the database holds with what the classifier counted.
        stored = db.execute(
            "SELECT state, count(*), sum(jsonb_array_length(timeline)), "
            "count(*) FILTER (WHERE cleared_after_us IS NOT NULL) FROM ps.history_cases "
            "WHERE tenant_id=%s AND dataset_id=%s GROUP BY state",
            (tenant, dataset_id),
        ).fetchall()
        counts = dict.fromkeys(("PASS", "BLOCK", "REVIEW", "EXCLUDED"), 0)
        counts |= {state: n for state, n, *_ in stored}
        cases, events = report["observed"]["traces"], report["observed"]["events"]
        if (
            counts != dict(report["counts"])
            or sum(counts.values()) != cases
            or sum(row[2] for row in stored) != events
            or sum(row[3] for row in stored) != loader.cleared_first
        ):
            raise ImportRefused("Stored rows do not match the log, nothing published")
        db.execute(
            """
            INSERT INTO ps.history_datasets (tenant_id, dataset_id, version, source_kind,
                source_sha256, rules_version, events, cases, counts, cleared_first)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                tenant,
                dataset_id,
                uuid4(),
                kind,
                checksum,
                VERSION,
                events,
                cases,
                Jsonb(counts),
                loader.cleared_first,
            ),
        )
        return Imported(True, cases, events)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--tenant", choices=("A", "B"), default="A")
    args = parser.parse_args()
    started = time.monotonic()
    try:
        result = import_log(database_url(), args.path, args.dataset, tenant=args.tenant)
    except ImportRefused as exc:
        sys.exit(str(exc))
    except psycopg.Error as exc:
        sys.exit(f"Database error, nothing published ({type(exc).__name__})")
    print(
        f"{'Imported' if result.fresh else 'Already published'} {args.dataset}: "
        f"{result.cases:,} purchase items, {result.events:,} events "
        f"in {time.monotonic() - started:.1f}s"
    )


if __name__ == "__main__":
    main()
