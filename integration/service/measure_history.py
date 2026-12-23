"""Import a full log into a private cluster and time the read API over HTTP.

Run with the stand's Python: python -B -m integration.service.measure_history LOG
"""

import json
import math
import os
import platform
import resource
import subprocess
import sys
import time
from pathlib import Path

import psycopg

from integration.service.runtime import ROOT, isolated_env, local_demo

REQUESTS, WARMUP = 300, 20
ROUTES = {
    "summary": "summary",
    "curve": "curve",
    "list, first page": "escalations?hours=72&limit=20",
    "item": "cases/P0057488",
}


def percentile(values, q):
    return round(sorted(values)[math.ceil(len(values) * q / 100) - 1], 2)


def main(log: Path):
    with local_demo() as demo:
        started = time.monotonic()
        subprocess.run(
            [sys.executable, "-B", "-m", "service.history.importer", log, "--dataset", "bpi-2019"],
            cwd=ROOT,
            env=isolated_env() | {"PS_DSN": demo.db.dsn("ps_import")},
            check=True,
        )
        seconds = time.monotonic() - started
        # ru_maxrss is bytes on macOS and KiB on Linux. The importer is the largest child.
        peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        peak_mb = peak / (1e6 if sys.platform == "darwin" else 1e3)
        with psycopg.connect(demo.db.dsn("ps_migrate"), autocommit=True) as db:
            db.execute("ANALYZE ps.history_cases")
            [(size, version)] = db.execute(
                "SELECT pg_total_relation_size('ps.history_cases'), "
                "current_setting('server_version')"
            ).fetchall()
        headers = {"Authorization": f"Bearer {demo.tokens['PS_A_TOKEN']}"}
        latency = {}
        for name, route in ROUTES.items():
            samples = []
            for i in range(-WARMUP, REQUESTS):
                begin = time.perf_counter()
                demo.client.get("/v2/history/bpi-2019/" + route, headers=headers).raise_for_status()
                if i >= 0:
                    samples.append((time.perf_counter() - begin) * 1000)
            latency[name] = {"p50_ms": percentile(samples, 50), "p95_ms": percentile(samples, 95)}
        print(
            json.dumps(
                {
                    "platform": [platform.system(), platform.machine(), os.cpu_count()],
                    "python": platform.python_version(),
                    "postgres": version,
                    "import_seconds": round(seconds, 1),
                    "import_peak_memory_mb": round(peak_mb, 1),
                    "table_and_indexes_mb": round(size / 1e6, 1),
                    "requests_per_route": REQUESTS,
                    "clients": 1,
                    "http_latency": latency,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
