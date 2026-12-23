"""Tenant-scoped reads. Every query is answered from an index, never from the XES file."""

from datetime import UTC, datetime, timedelta

from psycopg_pool import ConnectionPool

from service.contracts.models import Counts, Fault, Tenant
from service.history.models import (
    HOUR_US,
    HistoryCase,
    HistoryDataset,
    HistoryEvent,
    Reach,
    Stored,
    Window,
    public_id,
)
from service.storage.postgres import transaction

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
COLUMNS = "dataset_id, source_kind, source_sha256, rules_version, events, cases"


def to_utc(microseconds: int | None) -> datetime | None:
    # Integer arithmetic. datetime.fromtimestamp() would go through a float.
    return None if microseconds is None else EPOCH + timedelta(microseconds=microseconds)


def dataset_of(row) -> HistoryDataset:
    return HistoryDataset(
        **dict(zip(COLUMNS.split(", "), row, strict=True)),
    )


class PostgresHistory:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def datasets(self, tenant: Tenant) -> list[HistoryDataset]:
        with transaction(self.pool, tenant) as db:
            rows = db.execute(
                f"SELECT {COLUMNS} FROM ps.history_datasets WHERE tenant_id=%s "
                "ORDER BY cases DESC, dataset_id",
                (tenant,),
            ).fetchall()
        return [dataset_of(row) for row in rows]

    def dataset(self, tenant: Tenant, dataset_id: str) -> Stored:
        with transaction(self.pool, tenant) as db:
            row = db.execute(
                f"SELECT version, counts, cleared_first, {COLUMNS} FROM ps.history_datasets "
                "WHERE tenant_id=%s AND dataset_id=%s",
                (tenant, dataset_id),
            ).fetchone()
        if not row:
            raise Fault(404, "NOT_FOUND")
        return Stored(row[0], dataset_of(row[3:]), Counts.model_validate(row[1]), row[2])

    def windows(self, tenant: Tenant, dataset_id: str, hours: tuple[int, ...]) -> list[Window]:
        # One pass over the partial index for all windows. The strict comparison
        # matters: a receipt recorded exactly at the deadline is still in time.
        with transaction(self.pool, tenant) as db:
            rows = db.execute(
                """
                WITH early AS MATERIALIZED (
                    SELECT gap_us FROM ps.history_cases
                    WHERE tenant_id=%s AND dataset_id=%s AND gap_us IS NOT NULL)
                SELECT h, count(*) FILTER (WHERE gap_us <= h * %s),
                          count(*) FILTER (WHERE gap_us > h * %s)
                FROM unnest(%s::bigint[]) AS h LEFT JOIN early ON true
                GROUP BY h ORDER BY h
                """,
                (tenant, dataset_id, HOUR_US, HOUR_US, list(hours)),
            ).fetchall()
        return [Window(hours=h, within_window=w, would_escalate=e) for h, w, e in rows]

    def reach(self, tenant: Tenant, dataset_id: str, hours: tuple[int, ...]) -> list[Reach]:
        with transaction(self.pool, tenant) as db:
            rows = db.execute(
                """
                SELECT h, (SELECT count(*) FROM ps.history_cases
                           WHERE tenant_id=%s AND dataset_id=%s AND cleared_after_us > h * %s)
                FROM unnest(%s::bigint[]) AS h ORDER BY h
                """,
                (tenant, dataset_id, HOUR_US, list(hours)),
            ).fetchall()
        return [Reach(hours=h, reached=n) for h, n in rows]

    def gaps(self, tenant, dataset_id, above_us, up_to_us, after, size, *, cleared_first=False):
        clauses = ["tenant_id=%s", "dataset_id=%s", "gap_us > %s"]
        values: list = [tenant, dataset_id, above_us]
        if cleared_first:
            clauses.append("cleared_after_us IS NOT NULL")
        if up_to_us is not None:
            clauses.append("gap_us <= %s")
            values.append(up_to_us)
        if after is not None:
            # The redundant first bound lets PostgreSQL seek straight to the page.
            clauses.append("gap_us <= %s AND (gap_us < %s OR case_no > %s)")
            values += [after[0], after[0], after[1]]
        with transaction(self.pool, tenant) as db:
            return db.execute(
                "SELECT gap_us, case_no FROM ps.history_cases WHERE "
                + " AND ".join(clauses)
                + " ORDER BY gap_us DESC, case_no LIMIT %s",
                (*values, size),
            ).fetchall()

    def case(self, tenant: Tenant, dataset_id: str, case_no: int) -> HistoryCase:
        with transaction(self.pool, tenant) as db:
            row = db.execute(
                """
                SELECT state, reason, category, gap_us, cleared_after_us, timeline FROM ps.history_cases
                WHERE tenant_id=%s AND dataset_id=%s AND case_no=%s
                """,
                (tenant, dataset_id, case_no),
            ).fetchone()
        if not row:
            raise Fault(404, "NOT_FOUND")
        state, reason, category, gap, cleared_after, timeline = row
        events = [HistoryEvent(activity=name, utc=to_utc(at)) for name, at in timeline]

        def only(activity):
            # An early item has exactly one of each by definition of the rule.
            return next((e.utc for e in events if e.activity == activity), None)

        return HistoryCase(
            case_id=public_id(case_no),
            state=state,
            reason=reason,
            category=category,
            gap_us=gap,
            cleared_before_receipt=cleared_after is not None,
            invoice_utc=only("Record Invoice Receipt") if gap is not None else None,
            receipt_utc=only("Record Goods Receipt") if gap is not None else None,
            timeline=events,
        )
