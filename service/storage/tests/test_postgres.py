"""Destructive tests only against a cluster created here, never a configured DSN."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from unittest import TestCase
from uuid import uuid4

import psycopg
from psycopg import errors

from service.contracts.models import (
    DEMO_PATH,
    Decision,
    Fault,
    Result,
    RunCommand,
    Summary,
    Unavailable,
)
from service.storage.migrate import migrate
from service.storage.postgres import Jobs, Postgres, connections, transaction
from service.storage.tests.database import temporary_database
from starter.core import from_csv

ACCEPTANCE = Path(__file__).resolve().parents[3] / "acceptance/backend/acceptance.json"
DATA = json.loads(ACCEPTANCE.read_text())
CMD = RunCommand.model_validate(DATA["request"])
RESULT = Result(
    Summary.model_validate(DATA["summary"]),
    [Decision.model_validate(row) for row in from_csv(DEMO_PATH)["decisions"]],
)


class Storage(TestCase):
    @classmethod
    def setUpClass(cls):
        db = cls.enterClassContext(temporary_database())
        cls.dsn = db.dsn
        migrate(db.dsn("ps_migrate"))
        cls.owner = cls.enterClassContext(psycopg.connect(db.dsn("ps_migrate"), autocommit=True))
        cls.api = cls.enterClassContext(connections(db.dsn("ps_api")))
        cls.worker = cls.enterClassContext(connections(db.dsn("ps_worker")))
        cls.store = Postgres(cls.api)
        cls.jobs = Jobs(cls.worker)

    def setUp(self):
        self.owner.execute("TRUNCATE ps.runs, ps.jobs, ps.decisions, ps.audit")

    def create(self, tenant="A", key=None):
        return self.store.create(tenant, key or str(uuid4()), CMD, uuid4())[0]

    def claimed(self, owner=None, ttl=60):
        lease = self.jobs.claim(owner or uuid4(), ttl)
        if lease is None:
            self.fail("Expected a lease")
        return lease

    def count(self):
        return self.owner.execute("""
            SELECT (SELECT count(*) FROM ps.runs), (SELECT count(*) FROM ps.jobs),
                   (SELECT count(*) FROM ps.decisions), (SELECT count(*) FROM ps.audit)
        """).fetchone()

    def test_migrations_check_role_history_and_checksums(self):
        self.assertTrue(self.store.ready())
        migrate(self.dsn("ps_migrate"))
        with self.assertRaises(ValueError):
            migrate(self.dsn("ps_api"))
        try:
            self.owner.execute("UPDATE ps.migrations SET sha256='outdated'")
            self.assertFalse(self.store.ready())
            with self.assertRaises(ValueError):
                migrate(self.dsn("ps_migrate"))
        finally:
            for name, digest in self.store.expected:
                self.owner.execute(
                    "UPDATE ps.migrations SET sha256=%s WHERE version=%s", (digest, name)
                )
        self.owner.execute("ALTER TABLE ps.decisions DISABLE ROW LEVEL SECURITY")
        try:
            self.assertFalse(self.store.ready())
        finally:
            self.owner.execute("ALTER TABLE ps.decisions ENABLE ROW LEVEL SECURITY")

    def test_worker_grants_and_api_grants(self):
        for pool in (self.api, self.worker):
            with pool.connection() as conn:
                self.assertEqual(
                    conn.execute("""
                    SELECT rolsuper, rolbypassrls, pg_has_role(current_user,'ps_migrate','member'),
                           has_schema_privilege('ps', 'CREATE') FROM pg_roles WHERE rolname=current_user
                """).fetchone(),
                    (False, False, False, False),
                )
                allowed = conn.execute("""
                    SELECT proname FROM pg_proc WHERE pronamespace='ps'::regnamespace
                    AND has_function_privilege(oid,'EXECUTE') ORDER BY proname
                """).fetchall()
                self.assertEqual(
                    [x[0] for x in allowed],
                    ["claim", "fail", "publish", "renew"] if pool is self.worker else [],
                )
                for sql in (
                    "SELECT * FROM ps.jobs",
                    "UPDATE ps.runs SET state='RUNNING'",
                    "DELETE FROM ps.audit",
                    "INSERT INTO ps.decisions DEFAULT VALUES",
                ):
                    with self.assertRaises(errors.InsufficientPrivilege):
                        conn.execute(sql)
        with self.worker.connection() as conn:
            for table in ("ps.runs", "ps.decisions", "ps.audit"):
                with self.assertRaises(errors.InsufficientPrivilege):
                    conn.execute(f"SELECT * FROM {table}")

    def test_tenant_context_commit_rollback_and_missing_context(self):
        a, b = self.create("A", "same"), self.create("B", "same")
        self.assertNotEqual(a, b)
        for _ in range(2):
            self.assertTrue(self.jobs.publish(self.claimed(), RESULT))
        with connections(self.dsn("ps_api"), size=1) as pool:
            pids = set()
            for tenant in (None, "A", None, "B", None):
                with transaction(pool, tenant) as conn:
                    pids.add(conn.info.backend_pid)
                    for table in ("ps.runs", "ps.audit", "ps.decisions"):
                        rows = conn.execute(
                            f"SELECT DISTINCT tenant_id,run_id FROM {table}"
                        ).fetchall()
                        self.assertEqual(
                            rows, [] if not tenant else [(tenant, a if tenant == "A" else b)]
                        )
                    if tenant:
                        self.assertIsNone(
                            conn.execute(
                                "SELECT state FROM ps.runs WHERE run_id=%s",
                                (b if tenant == "A" else a,),
                            ).fetchone()
                        )
            with self.assertRaises(RuntimeError), transaction(pool, "B"):
                raise RuntimeError("roll back")
            with transaction(pool) as conn:
                pids.add(conn.info.backend_pid)
                self.assertEqual(conn.execute("SELECT count(*) FROM ps.runs").fetchone()[0], 0)
            self.assertEqual(len(pids), 1)
        with (
            self.api.connection() as conn,
            self.assertRaises(errors.InsufficientPrivilege),
            conn.transaction(),
        ):
            conn.execute("SELECT set_config('ps.tenant', 'A', true)")
            conn.execute("""
                INSERT INTO ps.runs (tenant_id,run_id,request_id,idem_key,fingerprint,command)
                VALUES ('B',gen_random_uuid(),gen_random_uuid(),'bad',repeat('a',64),'{}')
            """)
        with self.assertRaises(errors.ForeignKeyViolation):
            self.owner.execute("INSERT INTO ps.jobs (tenant_id,run_id) VALUES ('B',%s)", (a,))

    def test_creation_rolls_back_if_audit_write_fails(self):
        self.owner.execute(
            "ALTER TABLE ps.audit ADD CONSTRAINT stop_creation CHECK (event <> 'RUN_CREATED')"
        )
        try:
            with self.assertRaises(Unavailable):
                self.create()
            self.assertEqual(self.count(), (0, 0, 0, 0))
        finally:
            self.owner.execute("ALTER TABLE ps.audit DROP CONSTRAINT stop_creation")

    def test_concurrent_idempotency_and_conflict(self):
        barrier = Barrier(10, timeout=10)

        def submit(i):
            barrier.wait()
            cmd = (
                CMD
                if i % 2
                else RunCommand.model_validate(DATA["request"] | {"filters": {"case_id": "B"}})
            )
            try:
                return self.store.create("A", "race", cmd, uuid4())
            except Fault as exc:
                self.assertEqual(exc.status, 409)
                return None

        with ThreadPoolExecutor(max_workers=10) as pool:
            replies = list(pool.map(submit, range(10)))
        accepted = [item for item in replies if item]
        self.assertEqual(len(accepted), 5)
        self.assertEqual(len({run for run, _ in accepted}), 1)
        self.assertEqual(sum(fresh for _, fresh in accepted), 1)
        self.assertEqual(self.count(), (1, 1, 0, 1))

    def test_skip_locked_and_concurrent_claims(self):
        first, second = self.create(), self.create()
        with self.owner.transaction():
            self.owner.execute("SELECT * FROM ps.jobs WHERE run_id=%s FOR UPDATE", (first,))
            self.assertEqual(self.claimed().run_id, second)
            self.assertIsNone(self.jobs.claim(uuid4(), 60))
        barrier = Barrier(8, timeout=10)

        def reserve(_):
            barrier.wait()
            return self.jobs.claim(uuid4(), 60)

        with ThreadPoolExecutor(max_workers=8) as pool:
            claims = [lease for lease in pool.map(reserve, range(8)) if lease]
        self.assertEqual([lease.run_id for lease in claims], [first])

    def test_atomic_publication_and_rejection_of_wrong_owner_generation_tenant(self):
        run = self.create()
        lease = self.claimed()
        for stale in (
            replace(lease, owner=uuid4()),
            replace(lease, generation=2),
            replace(lease, tenant="B"),
        ):
            self.assertFalse(self.jobs.renew(stale, 60))
            self.assertFalse(self.jobs.fail(stale, "INVALID_SOURCE"))
            self.assertFalse(self.jobs.publish(stale, RESULT))
        for bad in (RESULT.decisions[:-1], RESULT.decisions + RESULT.decisions):
            with self.assertRaises(Unavailable):
                self.jobs.publish(lease, replace(RESULT, decisions=bad))
            self.assertEqual(self.count(), (1, 1, 0, 2))
            self.assertEqual(self.store.run("A", run).state, "RUNNING")
        self.owner.execute(
            "ALTER TABLE ps.audit ADD CONSTRAINT stop_success CHECK (event <> 'RUN_SUCCEEDED')"
        )
        try:
            with self.assertRaises(Unavailable):
                self.jobs.publish(lease, RESULT)
            self.assertEqual(self.count(), (1, 1, 0, 2))
            self.assertIsNone(self.store.run("A", run).summary)
        finally:
            self.owner.execute("ALTER TABLE ps.audit DROP CONSTRAINT stop_success")
        self.assertTrue(self.jobs.publish(lease, RESULT))
        self.assertFalse(self.jobs.publish(lease, RESULT))
        self.assertFalse(self.jobs.fail(lease, "PROCESSING_ERROR"))
        self.assertEqual(self.count(), (1, 1, 10, 3))

    def test_inconsistent_internal_summaries_do_not_publish(self):
        run = self.create()
        lease = self.claimed()
        for update in (
            {"events": 50},
            {"blocked_fraction": 0.0},
            {"decidable": 10},
            {"counts": RESULT.summary.counts.model_copy(update={"BLOCK": 5})},
            {"duplicates": -1},
        ):
            bad = replace(RESULT, summary=RESULT.summary.model_copy(update=update))
            with self.assertRaises(Unavailable):
                self.jobs.publish(lease, bad)
            self.assertEqual(self.count(), (1, 1, 0, 2))
            self.assertIsNone(self.store.run("A", run).summary)
        self.assertTrue(self.jobs.publish(lease, RESULT))

    def test_reclaimed_job_rejects_old_owner_and_concurrent_duplicate_publications(self):
        run = self.create()
        old = self.claimed()
        self.owner.execute("UPDATE ps.jobs SET available_at = clock_timestamp()")
        current = self.claimed()
        self.assertFalse(self.jobs.publish(old, RESULT))
        self.assertFalse(self.jobs.fail(old, "PROCESSING_ERROR"))
        self.assertFalse(self.jobs.renew(old, 60))
        self.assertEqual(self.store.run("A", run).state, "RUNNING")
        barrier = Barrier(6, timeout=10)

        def finish(_):
            barrier.wait()
            return self.jobs.publish(current, RESULT)

        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(finish, range(6))), 1)
        history = self.store.audit("A", run)
        self.assertEqual([e.generation for e in history if e.event == "RUN_SUCCEEDED"], [2])
        self.assertEqual(self.count(), (1, 1, 10, 6))

    def test_lease_expiring_during_final_audit_rolls_back_writes(self):
        self.owner.execute("""
            CREATE FUNCTION ps.slow_log() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN PERFORM pg_sleep(0.25); RETURN NEW; END $$;
            CREATE TRIGGER slow_log BEFORE INSERT ON ps.audit FOR EACH ROW
            WHEN (NEW.event IN ('RUN_SUCCEEDED','RUN_FAILED')) EXECUTE FUNCTION ps.slow_log()
        """)
        try:
            run = self.create()
            self.assertFalse(self.jobs.publish(self.claimed(ttl=0.15), RESULT))
            self.assertEqual(self.count(), (1, 1, 0, 2))
            self.assertFalse(self.jobs.fail(self.claimed(ttl=0.15), "INVALID_SOURCE"))
            self.assertEqual(self.store.run("A", run).state, "RUNNING")
            self.assertTrue(self.jobs.publish(self.claimed(), RESULT))
            history = self.store.audit("A", run)
            self.assertEqual([e.generation for e in history if e.event == "RUN_SUCCEEDED"], [3])
            self.assertNotIn("RUN_FAILED", [e.event for e in history])
        finally:
            self.owner.execute("DROP TRIGGER slow_log ON ps.audit; DROP FUNCTION ps.slow_log()")

    def test_expiry_uses_database_clock_and_exhausts_three_crashes(self):
        run = self.create()
        lease = self.claimed(ttl=0.1)
        with transaction(self.worker) as conn:
            conn.execute("SELECT pg_sleep(0.15)")
            self.assertFalse(
                conn.execute("SELECT ps.renew('A',%s,%s,1,60)", (run, lease.owner)).fetchone()[0]
            )
        self.assertFalse(self.jobs.publish(lease, RESULT))
        self.assertFalse(self.jobs.fail(lease, "INVALID_SOURCE"))
        for generation in (2, 3):
            current = self.claimed(lease.owner)
            self.assertEqual(current.generation, generation)
            self.assertFalse(self.jobs.fail(lease, "INVALID_SOURCE"))
            self.owner.execute("UPDATE ps.jobs SET available_at = clock_timestamp()")
        self.assertIsNone(self.jobs.claim(uuid4(), 60))
        self.assertIsNone(self.jobs.claim(uuid4(), 60))
        run_info = self.store.run("A", run)
        self.assertEqual((run_info.state, run_info.code), ("FAILED", "LEASE_EXPIRED"))
        events = [entry.event for entry in self.store.audit("A", run)]
        self.assertEqual(events.count("LEASE_EXPIRED"), 3)
        self.assertEqual(events.count("RUN_FAILED"), 1)
