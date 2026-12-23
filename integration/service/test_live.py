"""Black-box HTTP and process tests plus privileged assertions on our disposable DB."""

import json
import signal
import socket
import time
from datetime import datetime, timedelta
from unittest import TestCase
from uuid import UUID, uuid4

import psutil
import psycopg

from integration.service.attempt import SHORT, wait_reaped
from integration.service.runtime import ROOT, eventually, local_demo
from service.contracts.models import DEMO_PATH, Lease, RunCommand
from service.storage.migrate import migrate
from service.storage.postgres import Jobs, connections
from service.worker.analysis import calculate

DATA = json.loads((ROOT / "acceptance/backend/acceptance.json").read_text())
BODY = DATA["request"]


class Live(TestCase):
    def start(self, **kwargs):
        self.demo = self.enterContext(local_demo(**kwargs))
        self.db = self.demo.db
        self.client = self.demo.client

    def call(self, path, status=200, *, user="A", body=None, key=None):
        headers = {"Authorization": "Bearer " + self.demo.tokens[f"PS_{user}_TOKEN"]}
        if key is not None:
            headers["Idempotency-Key"] = key
        response = self.client.request("POST" if body else "GET", path, headers=headers, json=body)
        self.assertEqual(response.status_code, status, path)
        data = response.json()
        if status >= 400:
            self.assertEqual(set(data), {"code", "request_id"})
            self.assertEqual(data["request_id"], response.headers["X-Request-ID"])
        return data

    def submit(self, case=None, *, user="A", key=None, expected=202):
        body = BODY | {"filters": {"case_id": case}}
        data = self.call("/v1/runs", expected, user=user, key=key or str(uuid4()), body=body)
        return "/v1/runs/" + data["run_id"]

    def audit(self, path, user="A"):
        entries = self.call(path + "/audit", user=user)["items"]
        for item in entries:
            self.assertTrue(item["actor"])
            self.assertIsNotNone(datetime.fromisoformat(item["at"]).tzinfo)
        self.assertEqual(len({UUID(item["request_id"]) for item in entries}), 1)
        return entries

    def finished(self, path, user="A"):
        def poll():
            data = self.call(path, user=user)
            self.assertNotEqual(data["state"], "FAILED")
            return data if data["state"] == "SUCCEEDED" else None

        return eventually(poll)

    def attempt(self, mode, path):
        return self.demo._spawn("integration.service.attempt", "ps_worker", mode, str(path))

    def persisted(self, path, generation, counts):
        run_id = UUID(path.split("/")[-1])
        with psycopg.connect(self.db.dsn("ps_migrate")) as db:
            row = db.execute(
                """
                SELECT j.generation, j.owner_id, j.available_at,
                    (SELECT count(summary) FROM ps.runs WHERE run_id=j.run_id),
                    (SELECT count(*) FROM ps.decisions WHERE run_id=j.run_id),
                    (SELECT count(*) FROM ps.audit WHERE run_id=j.run_id AND event='RUN_SUCCEEDED')
                FROM ps.jobs j WHERE j.run_id=%s
            """,
                (run_id,),
            ).fetchall()
            self.assertEqual(row, [(generation, None, None, *counts)])

    def test_hang_once_same_worker_retries_and_accepts_another_run(self):
        self.start()
        marker = self.db.home / "paused"
        worker = self.attempt("hang-first", marker)
        key = str(uuid4())
        path = self.submit(key=key)
        first = self.db.home / "paused-1"
        eventually(first.exists)
        started = time.monotonic()
        self.assertEqual(self.call(path)["state"], "RUNNING")
        self.assertEqual(self.finished(path)["summary"], DATA["summary"])
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, SHORT.timeout + 8)
        wait_reaped(first)
        self.assertEqual(self.submit(key=key, expected=200), path)
        history = self.audit(path, "VIEW")
        self.assertEqual(
            [(e["event"], e["generation"], e["code"]) for e in history],
            [
                ("RUN_CREATED", None, None),
                ("JOB_CLAIMED", 1, None),
                ("ATTEMPT_FAILED", 1, "PROCESSING_ERROR"),
                ("RETRY_SCHEDULED", 1, "PROCESSING_ERROR"),
                ("JOB_CLAIMED", 2, None),
                ("RUN_SUCCEEDED", 2, None),
            ],
        )
        self.persisted(path, 2, (1, 10, 1))
        following = self.submit()
        self.assertNotEqual(path, following)
        self.assertEqual(self.finished(following)["summary"], DATA["summary"])
        self.persisted(following, 1, (1, 10, 1))
        self.assertIsNone(worker.poll())
        self.assertEqual(len({e["actor"] for e in history[1:] + self.audit(following)[1:]}), 1)
        self.assertEqual(self.audit(path), history)
        log = (self.db.home / "service.log").read_text()
        self.assertEqual(log.count("Analysis timed out for " + path.split("/")[-1]), 1)
        self.assertFalse(
            any(value in log for value in [key, BODY["source_sha256"], *self.demo.tokens.values()])
        )
        print(
            f"PASS first attempt stopped, same worker recovered {path} in {elapsed:.2f}s after suspension, 1/10/1, next run served"
        )

    def test_three_hangs_close_the_job_without_any_publication(self):
        self.start()
        path = self.submit()
        marker = self.db.home / "paused"
        worker = self.attempt("hang-all", marker)
        eventually((self.db.home / "paused-1").exists)
        started = time.monotonic()
        eventually(lambda: self.call(path)["state"] == "FAILED", seconds=3 * SHORT.timeout + 8)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 3 * SHORT.timeout + 9)
        info = self.call(path)
        self.assertEqual(info["code"], "PROCESSING_ERROR")
        self.assertNotIn("summary", info)
        self.call(path + "/cases", 409)
        history = self.audit(path)
        expected = ["RUN_CREATED"]
        for i in range(1, 4):
            expected.extend(
                ["JOB_CLAIMED", "ATTEMPT_FAILED", "RETRY_SCHEDULED" if i < 3 else "RUN_FAILED"]
            )
            wait_reaped(self.db.home / f"paused-{i}")
        self.assertEqual([e["event"] for e in history], expected)
        for event in ("JOB_CLAIMED", "ATTEMPT_FAILED"):
            self.assertEqual([e["generation"] for e in history if e["event"] == event], [1, 2, 3])
        self.assertEqual(
            {e["code"] for e in history if e["event"] == "ATTEMPT_FAILED"}, {"PROCESSING_ERROR"}
        )
        self.assertEqual((self.db.home / "service.log").read_text().count("Analysis timed out"), 3)
        self.persisted(path, 3, (0, 0, 0))
        with connections(self.db.dsn("ps_worker")) as pool:
            self.assertIsNone(Jobs(pool).claim(uuid4(), SHORT.ttl))
        self.assertIsNone(worker.poll())
        self.assertEqual(self.audit(path), history)
        print(
            f"PASS three hung attempts stopped in {elapsed:.2f}s, two retries, FAILED, 0/0/0, nothing to claim"
        )

    def test_expired_lease_stops_active_read_before_takeover(self):
        self.start()
        path = self.submit()
        run_id = UUID(path.split("/")[-1])
        marker = self.db.home / "reading"
        first = self.attempt("pause", marker)
        eventually(marker.exists)
        with psycopg.connect(self.db.dsn("ps_migrate"), autocommit=True) as db:
            [(owner, generation)] = db.execute(
                """
                UPDATE ps.jobs SET available_at=clock_timestamp()
                WHERE run_id=%s RETURNING owner_id, generation
            """,
                (run_id,),
            ).fetchall()
        self.assertEqual(first.wait(timeout=4), 0)
        wait_reaped(marker)
        lease = Lease("A", run_id, owner, generation, RunCommand.model_validate(BODY))
        with connections(self.db.dsn("ps_worker")) as pool:
            queue = Jobs(pool)
            self.assertFalse(queue.publish(lease, calculate(lease.command)))
            self.assertFalse(queue.fail(lease, "PROCESSING_ERROR"))
            self.assertFalse(queue.renew(lease, 60))
        self.assertEqual([e["event"] for e in self.audit(path)], ["RUN_CREATED", "JOB_CLAIMED"])
        self.demo.worker()
        self.assertEqual(self.finished(path)["summary"], DATA["summary"])
        history = self.audit(path)
        self.assertEqual(
            [e["event"] for e in history[2:]],
            ["LEASE_EXPIRED", "RETRY_SCHEDULED", "JOB_CLAIMED", "RUN_SUCCEEDED"],
        )
        self.assertNotEqual(history[1]["actor"], history[-1]["actor"])
        self.persisted(path, 2, (1, 10, 1))
        print(
            "PASS lost lease stopped read, stale publish/fail/renew refused, new worker recovered"
        )

    def test_database_outage_during_hang_defers_recovery_to_lease_expiry(self):
        self.start()
        path = self.submit()
        marker = self.db.home / "reading"
        first = self.attempt("pause", marker)
        eventually(marker.exists)
        self.db.stop()
        self.assertEqual(first.wait(timeout=8), 0)
        wait_reaped(marker)
        self.db.start()
        self.demo.wait_ready()
        self.demo.worker()
        self.assertEqual(self.finished(path)["summary"], DATA["summary"])
        self.assertEqual(
            [e["event"] for e in self.audit(path)],
            [
                "RUN_CREATED",
                "JOB_CLAIMED",
                "LEASE_EXPIRED",
                "RETRY_SCHEDULED",
                "JOB_CLAIMED",
                "RUN_SUCCEEDED",
            ],
        )
        self.persisted(path, 2, (1, 10, 1))
        print("PASS PostgreSQL outage during read, expired attempt recovered without false failure")

    def test_healthy_read_spans_one_lease_with_real_renewals(self):
        self.start()
        path = self.submit()
        marker = self.db.home / "reading"
        worker = self.attempt("slow", marker)
        self.assertEqual(worker.wait(timeout=15), 0)
        wait_reaped(marker)
        self.assertEqual(self.call(path)["summary"], DATA["summary"])
        _, claimed, completed = self.audit(path)
        self.assertGreater(
            (
                datetime.fromisoformat(completed["at"]) - datetime.fromisoformat(claimed["at"])
            ).total_seconds(),
            1.2,
        )
        self.persisted(path, 1, (1, 10, 1))
        print("PASS 1.7s read exceeded 1.2s lease, first generation published once")

    def test_backlog_keeps_company_filters_separate_and_releases_idle_launcher(self):
        self.start()
        runs = []
        cases = "ABCDEFGHIJ"
        for case, other in zip(cases, reversed(cases), strict=True):
            key = "pair-" + case
            for company, item in (("A", case), ("B", other)):
                path = self.submit(item, user=company, key=key)
                runs.append((path, company, item))
        worker = self.demo.worker()
        for path, company, item in runs:
            self.assertEqual(self.finished(path, company)["summary"]["cases"], 1)
            rows = self.call(path + "/cases", user=company)["items"]
            self.assertEqual([row["case_id"] for row in rows], [item])
            self.call(path + "/cases", 404, user="A" if company == "B" else "B")
            self.persisted(path, 1, (1, 1, 1))
        parent = psutil.Process(worker.pid)
        eventually(lambda: not parent.children(recursive=True), seconds=3)
        self.assertIsNone(worker.poll())
        self.assertEqual(self.finished(self.submit())["summary"], DATA["summary"])
        eventually(lambda: not parent.children(recursive=True), seconds=3)
        print(
            "PASS 20 alternating tenant/filter jobs, idle worker has no children, next job served"
        )

    def test_oracle_and_persisted_cardinality(self):
        self.start()
        self.demo.worker()
        self.demo.worker()
        self.demo.oracle()
        with psycopg.connect(self.db.dsn("ps_migrate")) as owner:
            self.assertEqual(
                owner.execute("""
                SELECT tenant_id, count(*), count(summary) FROM ps.runs GROUP BY 1 ORDER BY 1
            """).fetchall(),
                [("A", 1, 1), ("B", 1, 1)],
            )
            self.assertEqual(
                owner.execute("SELECT count(DISTINCT idem_key) FROM ps.runs").fetchone(), (1,)
            )
            self.assertEqual(
                owner.execute("""
                SELECT tenant_id, generation, owner_id, available_at FROM ps.jobs ORDER BY 1
            """).fetchall(),
                [("A", 1, None, None), ("B", 1, None, None)],
            )
            self.assertEqual(
                owner.execute("""
                SELECT tenant_id, count(*) FROM ps.decisions GROUP BY 1 ORDER BY 1
            """).fetchall(),
                [("A", 10), ("B", 10)],
            )
            self.assertEqual(
                owner.execute("""
                SELECT tenant_id, array_agg(event ORDER BY seq) FROM ps.audit GROUP BY 1 ORDER BY 1
            """).fetchall(),
                [(t, ["RUN_CREATED", "JOB_CLAIMED", "RUN_SUCCEEDED"]) for t in "AB"],
            )
            self.assertEqual(owner.execute("SHOW listen_addresses").fetchone(), ("",))
            runs = dict(owner.execute("SELECT tenant_id,run_id FROM ps.runs").fetchall())
        self.assertNotEqual(runs["A"], runs["B"])
        print(f"PASS one job per company with the same key. A {runs['A']} / B {runs['B']}")
        base = f"/v1/runs/{runs['A']}"
        summary = self.call(base, user="VIEW")["summary"]
        rows = self.call(base + "/cases?status=BLOCK", user="VIEW")["items"]
        intervals = ", ".join(f"{r['case_id']} {r['delta_hours']:g}h" for r in rows)
        counts = summary["counts"]
        print(
            f"PASS invoices registered before receipt: {intervals}. "
            f"BLOCK {counts['BLOCK']}/{summary['decidable']} decidable, "
            f"REVIEW {counts['REVIEW']}, EXCLUDED {counts['EXCLUDED']}"
        )
        for log in self.db.home.glob("*.log"):
            for token in self.demo.tokens.values():
                self.assertFalse(token in log.read_text())

    def test_kill_takeover_and_stale_writes(self):
        self.start()
        path = self.submit()
        run_id = UUID(path.split("/")[-1])
        self.assertEqual(self.call(path)["state"], "QUEUED")
        self.call(path + "/cases/B", 409)
        marker = self.db.home / "reading"
        first = self.attempt("pause", marker)
        eventually(marker.exists)
        with psycopg.connect(self.db.dsn("ps_migrate"), autocommit=True) as db:
            [(owner, generation, expiry)] = db.execute(
                """
                SELECT owner_id,generation,available_at FROM ps.jobs WHERE run_id=%s
            """,
                (run_id,),
            ).fetchall()
            self.assertEqual(generation, 1)
            lease = Lease("A", run_id, owner, generation, RunCommand.model_validate(BODY))
            eventually(
                lambda: (
                    db.execute("SELECT available_at > %s FROM ps.jobs", (expiry,)).fetchone()
                    == (True,)
                )
            )
            self.assertEqual(self.call(path)["state"], "RUNNING")
            self.call(path + "/cases", 409)
            self.call(path + "/audit", 404, user="B")
            first.kill()
            self.assertEqual(first.wait(timeout=5), -signal.SIGKILL)
            wait_reaped(marker)
            self.demo.worker()
            self.assertEqual(self.finished(path, user="VIEW")["summary"], DATA["summary"])
            history = self.audit(path)
            self.assertEqual(
                [e["event"] for e in history],
                [
                    "RUN_CREATED",
                    "JOB_CLAIMED",
                    "LEASE_EXPIRED",
                    "RETRY_SCHEDULED",
                    "JOB_CLAIMED",
                    "RUN_SUCCEEDED",
                ],
            )
            claims = [e for e in history if e["event"] == "JOB_CLAIMED"]
            self.assertEqual([e["generation"] for e in claims], [1, 2])
            self.assertNotEqual(claims[0]["actor"], claims[1]["actor"])
            self.assertEqual(history[-1]["generation"], 2)
            # Replay the first process's actual credentials with a valid calculation.
            with connections(self.db.dsn("ps_worker")) as pool:
                queue = Jobs(pool)
                self.assertFalse(queue.publish(lease, calculate(lease.command)))
                self.assertFalse(queue.fail(lease, "INVALID_SOURCE"))
                self.assertFalse(queue.renew(lease, 60))
            self.assertEqual(self.audit(path), history)
            self.assertEqual(
                db.execute("""
                SELECT (SELECT count(summary) FROM ps.runs WHERE state='SUCCEEDED'),
                       (SELECT count(*) FROM ps.decisions),
                       (SELECT count(*) FROM ps.audit WHERE event='RUN_SUCCEEDED')
            """).fetchone(),
                (1, 10, 1),
            )
            self.assertEqual(len(self.call(path + "/cases")["items"]), 10)
        print(
            "PASS SIGKILL during CSV read, renewed lease, generation 1 -> 2, stale writes rejected, 1/10/1"
        )

    def test_transient_failure_then_success_keeps_the_request_identity(self):
        self.start()
        key = str(uuid4())
        reply = self.client.post(
            "/v1/runs",
            json=BODY,
            headers={
                "Authorization": "Bearer " + self.demo.tokens["PS_A_TOKEN"],
                "Idempotency-Key": key,
            },
        )
        self.assertEqual(reply.status_code, 202)
        original_request = reply.headers["X-Request-ID"]
        path = "/v1/runs/" + reply.json()["run_id"]
        self.assertEqual(self.attempt("copy", self.db.home / "missing.csv").wait(timeout=10), 0)
        self.assertEqual(self.call(path)["state"], "RETRY_WAIT")
        self.assertEqual(self.submit(key=key, expected=200), path)
        self.demo.worker()
        self.demo.worker()
        self.assertEqual(self.finished(path)["summary"], DATA["summary"])
        history = self.audit(path, "VIEW")
        self.assertEqual({e["request_id"] for e in history}, {original_request})
        self.assertEqual(
            [(e["event"], e["generation"]) for e in history],
            [
                ("RUN_CREATED", None),
                ("JOB_CLAIMED", 1),
                ("ATTEMPT_FAILED", 1),
                ("RETRY_SCHEDULED", 1),
                ("JOB_CLAIMED", 2),
                ("RUN_SUCCEEDED", 2),
            ],
        )
        self.assertEqual(self.submit(key=key, expected=200), path)
        self.assertEqual(self.audit(path), history)
        print("PASS successful retry kept the original run ID and audit request ID")

    def test_retry_limit_and_invalid_snapshots(self):
        self.start()
        path = self.submit(key="transient")
        missing = self.db.home / "missing.csv"
        for attempt in range(1, 4):
            self.assertEqual(self.attempt("copy", missing).wait(timeout=15), 0)
            info = self.call(path)
            self.assertEqual(info["state"], "RETRY_WAIT" if attempt < 3 else "FAILED")
            self.assertNotIn("summary", info)
            self.call(path + "/cases", 409)
        self.assertEqual(info["code"], "PROCESSING_ERROR")
        self.assertEqual(self.submit(key="transient", expected=200), path)
        history = self.audit(path)
        self.assertEqual(
            [e["generation"] for e in history if e["event"] == "JOB_CLAIMED"], [1, 2, 3]
        )
        self.assertEqual(
            [e["event"] for e in history],
            [
                "RUN_CREATED",
                "JOB_CLAIMED",
                "ATTEMPT_FAILED",
                "RETRY_SCHEDULED",
                "JOB_CLAIMED",
                "ATTEMPT_FAILED",
                "RETRY_SCHEDULED",
                "JOB_CLAIMED",
                "ATTEMPT_FAILED",
                "RUN_FAILED",
            ],
        )
        copy = self.db.home / "copy.csv"
        for source, code in (
            (DEMO_PATH.read_bytes() + b"\n", "SOURCE_CHANGED"),
            (b"incorrect,header\n", "INVALID_SOURCE"),
        ):
            path = self.submit()
            copy.write_bytes(source)
            self.assertEqual(self.attempt("copy", copy).wait(timeout=15), 0)
            info = self.call(path, user="VIEW")
            self.assertEqual((info["state"], info["code"]), ("FAILED", code))
            self.call(path + "/cases/B", 409)
            self.call(path, 404, user="B")
            self.assertEqual(
                [e["event"] for e in self.audit(path)],
                ["RUN_CREATED", "JOB_CLAIMED", "ATTEMPT_FAILED", "RUN_FAILED"],
            )
        with psycopg.connect(self.db.dsn("ps_migrate")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM ps.decisions").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(available_at) FROM ps.jobs").fetchone(), (0,))
        print("PASS transient failure stopped at 3 attempts, changed hash and bad CSV stopped at 1")

    def test_migrations_database_outage_restart_and_retry(self):
        self.start(migrated=False)
        self.assertEqual(self.call("/ready", 503)["code"], "UNAVAILABLE")
        migrate(self.db.dsn("ps_migrate"))
        self.assertEqual(self.demo.wait_ready().json(), {"mode": "demo"})
        original = self.submit(key="before-outage")
        self.db.stop()
        self.assertEqual(self.call("/ready", 503)["code"], "UNAVAILABLE")
        self.call(original, 503)
        self.call("/v1/runs", 503, body=BODY, key="offline")
        worker = self.demo.worker()
        self.call("/ready", 503)
        self.db.start()
        self.demo.wait_ready()
        self.assertIsNone(worker.poll())
        self.assertEqual(self.finished(original)["summary"], DATA["summary"])
        self.assertEqual(self.submit(key="before-outage", expected=200), original)
        self.assertEqual(len(self.audit(original)), 3)
        new = self.submit(key="offline")
        self.assertNotEqual(original, new)
        self.assertEqual(self.finished(new)["summary"], DATA["summary"])
        print("PASS missing migrations and stopped DB returned 503, recovered queued and new runs")

    def test_port_is_reusable_after_a_stop_but_never_shared(self):
        with local_demo() as demo:
            port = demo.port
            # The server closes first, so its side of the connection stays in TIME_WAIT.
            demo.client.get("/ready", headers={"Connection": "close"})
        with local_demo(port=port) as demo:
            self.assertEqual(demo.client.get("/ready").status_code, 200)
            with self.assertRaises(OSError), local_demo(port=port):
                self.fail("two stands on one port")
        # A server on all addresses also answers on the loopback address.
        with socket.create_server(("0.0.0.0", 0)) as other:
            port = other.getsockname()[1]
            with self.assertRaises(OSError), local_demo(port=port):
                self.fail("took the port of another server")

    def test_filters_timelines_and_pagination(self):
        self.start()
        self.demo.worker()
        for case in ("B", "E", "I"):
            path = self.submit(case)
            result = self.finished(path)
            summary = result["summary"]
            self.assertEqual(summary["cases"], 1)
            self.assertEqual(summary["duplicates"], int(case == "I"))
            item = self.call(path + "/cases/" + case, user="VIEW")
            self.assertEqual(self.call(path + "/cases")["items"], [item])
            self.call(path + "/cases/A", 404)
            if case == "B":
                self.assertEqual(summary["blocked_fraction"], 1.0)
                self.assertEqual([e["id"] for e in item["timeline"]], ["b1", "b2", "b3", "b4"])
                self.assertEqual(item["delta_hours"], 72)
            if case == "E":
                self.assertEqual((summary["decidable"], summary["blocked_fraction"]), (0, None))
                self.assertEqual((item["reason"], item["delta_hours"]), ("AMBIGUOUS_TIME", None))
            if case == "I":
                self.assertEqual(summary["blocked_fraction"], 0.0)
                self.assertEqual(summary["events"], 3)
        for case in ("unknown", "", 0):
            self.call("/v1/runs", 422, body=BODY | {"filters": {"case_id": case}}, key=str(uuid4()))
        path, other, foreign = self.submit(), self.submit(), self.submit(user="B")
        self.finished(path)
        self.finished(other)
        self.finished(foreign, "B")
        first = self.call(path + "/cases?limit=5")
        token = first["next_cursor"]
        second = self.call(path + "/cases?limit=5&cursor=" + token, user="VIEW")
        self.assertIsNone(second["next_cursor"])
        rows = first["items"] + second["items"]
        self.assertEqual([row["case_id"] for row in rows], list("ABCDEFGHIJ"))
        for row in rows:
            for event in row["timeline"]:
                self.assertEqual(datetime.fromisoformat(event["utc"]).utcoffset(), timedelta())
        self.assertEqual(rows[-1]["delta_hours"], 2.5)
        self.call(foreign + "/cases?cursor=" + token, 422, user="B")
        self.call(path + "/cases?cursor=" + token, 404, user="B")
        self.call(other + "/cases?cursor=" + token, 422)
        self.call(path + "/cases?status=BLOCK&cursor=" + token, 422)
        self.call(path + "/cases?cursor=" + token + "a", 422)
        self.call(path + "/cases/%00", 422)
        for suffix in ("", "/cases", "/cases/B", "/audit"):
            hidden = self.call(path + suffix, 404, user="B")
            absent = self.call("/v1/runs/" + str(uuid4()) + suffix, 404, user="B")
            self.assertEqual(hidden["code"], absent["code"])
        print("PASS B/E/I histories, UTC, two complete pages, tenant/run/filter cursor checks")
