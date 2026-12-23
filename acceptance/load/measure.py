"""Small repeatable workload on an ephemeral ProcessShift demo. No external URL or DSN."""

import json
import math
import os
import platform
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

if not __debug__:
    raise SystemExit("Run without -O so validation remains enabled")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402

from integration.service.runtime import local_demo  # noqa: E402

FIXTURE = json.loads((ROOT / "acceptance/backend/acceptance.json").read_text(encoding="utf-8"))
TOTAL = 100
CLIENTS = 10
POLL = 0.05


def stats(values):
    ordered = sorted(values)
    return {f"p{q}": round(ordered[math.ceil(q / 100 * len(ordered)) - 1], 2) for q in (50, 95)}


def measure(workers):
    with local_demo() as demo:
        processes = [demo.worker() for _ in range(workers)]

        def submit(i):
            company = "AB"[i % 2]
            headers = {"Authorization": "Bearer " + demo.tokens[f"PS_{company}_TOKEN"]}
            key = f"sample-{i:03d}" if i >= 0 else f"warmup-{abs(i)}"
            start = time.perf_counter()
            response = demo.client.post(
                "/v1/runs", headers={**headers, "Idempotency-Key": key}, json=FIXTURE["request"]
            )
            accepted = time.perf_counter()
            assert response.status_code == 202, (i, response.status_code)
            uid = UUID(response.json()["run_id"])
            while time.perf_counter() - start < 15:
                result = demo.client.get(f"/v1/runs/{uid}", headers=headers)
                assert result.status_code == 200, (i, result.status_code)
                run = result.json()
                assert run["state"] != "FAILED", i
                if run["state"] == "SUCCEEDED":
                    seen = time.perf_counter()
                    assert run["summary"] == FIXTURE["summary"], i
                    return (company, uid, key, (accepted - start) * 1000, (seen - start) * 1000)
                time.sleep(POLL)
            raise TimeoutError(f"Run {i} did not finish in time")

        with ThreadPoolExecutor(max_workers=CLIENTS) as pool:
            list(pool.map(submit, range(-CLIENTS, 0)))  # Exclude startup and warm-up.
            start = time.perf_counter()
            samples = list(pool.map(submit, range(TOTAL)))
            elapsed = time.perf_counter() - start
        assert all(p.poll() is None for p in processes)
        expected = {(c, uid, key) for c, uid, key, *_ in samples}
        assert len({uid for _, uid, _ in expected}) == TOTAL
        assert Counter(c for c, _, _ in expected) == {"A": 50, "B": 50}
        # Only read the disposable DB after timing. No API credentials leave this process.
        with psycopg.connect(demo.db.dsn("ps_migrate")) as connection:
            rows = connection.execute("""
                SELECT r.tenant_id, r.run_id, r.idem_key,
                       (SELECT count(*) FROM ps.decisions d
                         WHERE d.tenant_id=r.tenant_id AND d.run_id=r.run_id),
                       array_agg(a.event ORDER BY a.seq),
                       max(a.actor) FILTER (WHERE a.event='JOB_CLAIMED'),
                       min(a.at) FILTER (WHERE a.event='RUN_CREATED'),
                       min(a.at) FILTER (WHERE a.event='JOB_CLAIMED'),
                       max(a.at) FILTER (WHERE a.event='RUN_SUCCEEDED')
                  FROM ps.runs r JOIN ps.audit a USING (tenant_id,run_id)
                 WHERE r.idem_key LIKE 'sample-%' AND r.state='SUCCEEDED'
                 GROUP BY r.tenant_id, r.run_id, r.idem_key
            """).fetchall()
            pg = connection.execute("SHOW server_version").fetchone()[0]
        assert len(rows) == TOTAL and {row[:3] for row in rows} == expected
        assert all(row[3] == 10 for row in rows)
        assert all(row[4] == ["RUN_CREATED", "JOB_CLAIMED", "RUN_SUCCEEDED"] for row in rows)
        split = sorted(Counter(row[5] for row in rows).values())
        assert len(split) == workers, "Each requested worker must have processed a measured job"
        queue_ms = [(r[7] - r[6]).total_seconds() * 1000 for r in rows]
        service_ms = [(r[8] - r[6]).total_seconds() * 1000 for r in rows]
        print(
            "MEASURE "
            + json.dumps(
                {
                    "workers": workers,
                    "jobs_by_worker": split,
                    "jobs": len(rows),
                    "decisions": sum(row[3] for row in rows),
                    "clients": CLIENTS,
                    "poll_ms": POLL * 1000,
                    "elapsed_s": round(elapsed, 3),
                    "jobs_per_s": round(TOTAL / elapsed, 2),
                    "post_ms": stats([r[3] for r in samples]),
                    "observed_ms": stats([r[4] for r in samples]),
                    "queue_ms": stats(queue_ms),
                    "created_to_success_ms": stats(service_ms),
                    "postgres": pg,
                },
                sort_keys=True,
            ),
            flush=True,
        )


if __name__ == "__main__":
    print(
        f"HOST {platform.machine()}, Python {platform.python_version()}, CPUs visible {os.cpu_count()}"
    )
    for count in (1, 2):
        measure(count)
