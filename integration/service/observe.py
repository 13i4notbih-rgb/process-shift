"""Optional three-minute observation of real renewals at the demo's default settings."""

import json
import time
from functools import partial
from uuid import uuid4

from integration.service.attempt import READER, wait_reaped
from integration.service.runtime import ROOT, eventually, local_demo
from service.storage.postgres import Jobs, connections
from service.worker.runner import DEFAULT_CHILD, Timing, process_once


class ObservedJobs(Jobs):
    def __init__(self, pool):
        super().__init__(pool)
        self.renewed: list[float] = []
        self.started = time.monotonic()

    def renew(self, lease, ttl):
        accepted = super().renew(lease, ttl)
        assert accepted
        self.renewed.append(round(time.monotonic() - self.started, 3))
        return accepted


def observe():
    fixture = json.loads((ROOT / "acceptance/backend/acceptance.json").read_text())
    owner = uuid4()
    print("Default timing", Timing(), flush=True)
    with local_demo() as demo, connections(demo.db.dsn("ps_worker"), size=1) as pool:
        headers = {"Authorization": "Bearer " + demo.tokens["PS_A_TOKEN"]}
        for mode in ("long", "pause"):
            reply = demo.client.post(
                "/v1/runs",
                headers=headers | {"Idempotency-Key": str(uuid4())},
                json=fixture["request"],
            )
            assert reply.status_code == 202
            path = "/v1/runs/" + reply.json()["run_id"]
            marker = demo.db.home / "reading"
            marker.unlink(missing_ok=True)
            jobs = ObservedJobs(pool)
            assert process_once(
                jobs, owner, child_args=(READER, str(marker), DEFAULT_CHILD[1], mode)
            )
            elapsed = time.monotonic() - jobs.started
            wait_reaped(marker)
            print(f"{mode} {elapsed:.3f}s, renewed at {jobs.renewed}", flush=True)
            events = ["RUN_CREATED", "JOB_CLAIMED"]
            if mode == "pause":
                assert 120 <= elapsed < 125
                assert demo.client.get(path, headers=headers).json()["state"] == "RETRY_WAIT"
                eventually(partial(process_once, jobs, owner))
                events.extend(["ATTEMPT_FAILED", "RETRY_SCHEDULED", "JOB_CLAIMED"])
            else:
                assert 65 <= elapsed < 120
            assert demo.client.get(path, headers=headers).json()["summary"] == fixture["summary"]
            history = demo.client.get(path + "/audit", headers=headers).json()["items"]
            assert [item["event"] for item in history] == events + ["RUN_SUCCEEDED"]
            assert len({item["actor"] for item in history[1:]}) == 1
            print(f"PASS {path} published once, generation {history[-1]['generation']}", flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O so validation remains enabled")
    observe()
