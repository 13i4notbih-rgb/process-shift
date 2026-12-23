"""psycopg adapters. A transaction never outlives a store call."""

from contextlib import contextmanager
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolClosed, PoolTimeout

from service.contracts.models import (
    AuditEntry,
    Decision,
    Failure,
    Fault,
    Lease,
    Result,
    Run,
    RunCommand,
    Status,
    Tenant,
    Unavailable,
)
from service.storage.migrate import manifest


def connections(dsn: str, *, size: int = 10) -> ConnectionPool:
    return ConnectionPool(
        dsn,
        min_size=0,
        max_size=size,
        timeout=1.5,
        open=False,
        kwargs={"autocommit": True, "connect_timeout": 2, "options": "-c statement_timeout=5000"},
    )


@contextmanager
def transaction(pool: ConnectionPool, tenant: Tenant | None = None):
    try:
        with pool.connection() as conn, conn.transaction():
            if tenant is not None:
                conn.execute("SELECT set_config('ps.tenant', %s, true)", (tenant,))
            yield conn
    except (psycopg.Error, PoolTimeout, PoolClosed) as exc:
        raise Unavailable() from exc


class Postgres:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool
        self.expected = manifest()

    def ready(self) -> bool:
        with transaction(self.pool) as db:
            if db.execute("""
                SELECT current_user = 'ps_api'
                    AND NOT pg_has_role(current_user, 'ps_migrate', 'member')
                    AND row_security_active('ps.runs'::regclass)
                    AND row_security_active('ps.audit'::regclass)
                    AND row_security_active('ps.decisions'::regclass)
                    AND row_security_active('ps.history_datasets'::regclass)
                    AND row_security_active('ps.history_cases'::regclass)
            """).fetchone() != (True,):
                return False
            versions = db.execute("SELECT version, sha256 FROM ps.migrations ORDER BY version")
            return bool(self.expected) and versions.fetchall() == self.expected

    def create(
        self, tenant: Tenant, key: str, command: RunCommand, request_id: UUID
    ) -> tuple[UUID, bool]:
        digest = command.fingerprint()
        with transaction(self.pool, tenant) as db:
            row = db.execute(
                """
                INSERT INTO ps.runs (tenant_id, run_id, request_id, idem_key, fingerprint, command)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, idem_key) DO NOTHING RETURNING run_id
            """,
                (tenant, uuid4(), request_id, key, digest, Jsonb(command.model_dump())),
            ).fetchone()
            if row:
                return row[0], True
            # At READ COMMITTED a new statement sees the winner of a concurrent insert.
            run_id, previous = db.execute(
                """
                SELECT run_id, fingerprint FROM ps.runs WHERE tenant_id=%s AND idem_key=%s
            """,
                (tenant, key),
            ).fetchone()
            if previous != digest:
                raise Fault(409, "KEY_CONFLICT")
            return run_id, False

    def run(self, tenant: Tenant, run_id: UUID) -> Run:
        with transaction(self.pool, tenant) as db:
            row = db.execute(
                """
                SELECT state, summary, failure_code FROM ps.runs WHERE tenant_id=%s AND run_id=%s
            """,
                (tenant, run_id),
            ).fetchone()
        if not row:
            raise Fault(404, "NOT_FOUND")
        state, summary, code = row
        extra = {"summary": summary} if summary is not None else {"code": code} if code else {}
        return Run(run_id=run_id, state=state, **extra)

    def decisions(
        self, tenant: Tenant, run_id: UUID, status: Status | None, after: str, size: int
    ) -> list[Decision]:
        with transaction(self.pool, tenant) as db:
            rows = db.execute(
                """
                SELECT body FROM ps.decisions
                WHERE tenant_id=%s AND run_id=%s AND case_id > %s
                    AND (%s::text IS NULL OR body->>'state' = %s)
                ORDER BY case_id LIMIT %s
            """,
                (tenant, run_id, after, status, status, size),
            ).fetchall()
        return [Decision.model_validate(row[0]) for row in rows]

    def decision(self, tenant: Tenant, run_id: UUID, case_id: str) -> Decision:
        with transaction(self.pool, tenant) as db:
            row = db.execute(
                """
                SELECT body FROM ps.decisions WHERE tenant_id=%s AND run_id=%s AND case_id=%s
            """,
                (tenant, run_id, case_id),
            ).fetchone()
        if not row:
            raise Fault(404, "NOT_FOUND")
        return Decision.model_validate(row[0])

    def audit(self, tenant: Tenant, run_id: UUID) -> list[AuditEntry]:
        with transaction(self.pool, tenant) as db:
            rows = db.execute(
                """
                SELECT event, at, actor, request_id, generation, code FROM ps.audit
                WHERE tenant_id=%s AND run_id=%s ORDER BY seq
            """,
                (tenant, run_id),
            ).fetchall()
        if not rows:
            raise Fault(404, "NOT_FOUND")
        return [
            AuditEntry(event=e, at=t, actor=a, request_id=r, generation=g, code=c)
            for e, t, a, r, g, c in rows
        ]


class Jobs:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def claim(self, owner: UUID, ttl: float) -> Lease | None:
        with transaction(self.pool) as db:
            row = db.execute("SELECT * FROM ps.claim(%s, %s)", (owner, ttl)).fetchone()
            if row:
                tenant, run_id, generation, body = row
                return Lease(tenant, run_id, owner, generation, RunCommand.model_validate(body))
        return None

    def _apply(self, lease: Lease, query: str, *args) -> bool:
        identity = (lease.tenant, lease.run_id, lease.owner, lease.generation)
        with transaction(self.pool) as db:
            return db.execute(query, (*identity, *args)).fetchone()[0]

    def renew(self, lease: Lease, ttl: float) -> bool:
        return self._apply(lease, "SELECT ps.renew(%s,%s,%s,%s,%s)", ttl)

    def publish(self, lease: Lease, result: Result) -> bool:
        summary = Jsonb(result.summary.model_dump())
        rows = Jsonb([d.model_dump(mode="json", exclude_unset=True) for d in result.decisions])
        return self._apply(lease, "SELECT ps.publish(%s,%s,%s,%s,%s,%s)", summary, rows)

    def fail(self, lease: Lease, code: Failure) -> bool:
        return self._apply(lease, "SELECT ps.fail(%s,%s,%s,%s,%s)", code)
