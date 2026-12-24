"""Acceptance checks for a disposable ProcessShift backend. Default mode is offline."""

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from uuid import uuid4

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from processshift.rule import from_csv  # noqa: E402

FIXTURE = json.loads((HERE / "acceptance.json").read_text(encoding="utf-8"))


def require(condition, why):
    if not condition:
        raise ValueError(why)


def verify(summary, rows):
    for key, expected in FIXTURE["summary"].items():
        value = summary[key]
        require(value == expected and type(value) is type(expected), "Wrong summary field " + key)
    require(all(type(v) is int for v in summary["counts"].values()), "Counts must be integers")
    for row, expected in zip(rows, FIXTURE["blocked"], strict=True):
        require(all(row[k] == v for k, v in expected.items()), "Wrong case " + expected["case_id"])


def offline():
    data = from_csv(ROOT / "examples/demo.csv")
    require(data["sha256"] == FIXTURE["request"]["source_sha256"], "Unexpected CSV revision")
    require(data["rule"] == FIXTURE["request"]["policy_version"], "Unexpected policy")
    verify(data, [r for r in data["decisions"] if r["state"] == "BLOCK"])
    print("PASS offline fixture: 31 events, 10 cases, BLOCK B and J, 2/4 assessable")


def live(port):
    """Only call with a new, isolated local demo API and synthetic accounts."""

    def call(path, expected, token=None, key=None, body=None):
        headers = {}
        if token:
            headers["Authorization"] = "Bearer " + token
        if key:
            headers["Idempotency-Key"] = key
        if body is not None:
            headers["Content-Type"] = "application/json"
        method = "POST" if body is not None else "GET"
        conn = HTTPConnection("127.0.0.1", port, timeout=8)
        try:
            conn.request(method, path, None if body is None else json.dumps(body), headers)
            response = conn.getresponse()
            allowed = (expected,) if isinstance(expected, int) else expected
            require(
                response.status in allowed,
                f"{method} {path}: {response.status}, expected {allowed}",
            )
            raw = response.read(1_000_001)
            require(len(raw) <= 1_000_000, "Demo response too large")
            data = json.loads(raw)
            require(isinstance(data, dict), "Expected a JSON object")
            if response.status >= 400:
                require(data.get("code") and data.get("request_id"), "Unstructured API error")
            return response.status, data
        finally:
            conn.close()

    require(call("/ready", 200)[1].get("mode") == "demo", "Refusing a non-demo service")
    a, b, viewer = (os.environ[n] for n in ("PS_A_TOKEN", "PS_B_TOKEN", "PS_VIEW_TOKEN"))
    require(len({a, b, viewer}) == 3 and all((a, b, viewer)), "Need three distinct demo identities")
    req = FIXTURE["request"]
    key = str(uuid4())
    runs = "/v1/runs"
    call(runs, 401, None, key, req)
    call(runs, 403, viewer, key, req)
    call(runs, 422, a, key, dict(req, confirmed=False))
    call(runs, 422, a, key, dict(req, tenant_id="B"))

    def send(_):
        return call(runs, (200, 202), a, key, req)

    with ThreadPoolExecutor(max_workers=10) as pool:
        replies = list(pool.map(send, range(10)))
    ids = {data["run_id"] for _, data in replies}
    require(len(ids) == 1 and sum(status == 202 for status, _ in replies) == 1, "Duplicate run")
    run_id = ids.pop()
    require(isinstance(run_id, str) and run_id, "Expected nonempty run_id")
    path = runs + "/" + run_id
    reordered = dict(reversed(list(req.items())))
    require(call(runs, 200, a, key, reordered)[1]["run_id"] == run_id, "Unstable request identity")
    call(runs, 409, a, key, dict(req, filters={"case_id": "B"}))
    call(path, 404, b)
    call(path + "/cases", 404, b)
    call(path + "/cases/B", 404, b)
    call(path + "/audit", 404, b)
    other = call(runs, 202, b, key, req)[1]["run_id"]
    require(other != run_id, "Key leaked across companies")
    call(runs + "/" + other, 404, a)
    print("PASS access, 10 concurrent requests, stable retry, conflict, tenant isolation")

    for base, token in ((path, viewer), (runs + "/" + other, b)):
        deadline = time.monotonic() + 60
        while True:
            result = call(base, 200, token)[1]
            require(result["run_id"] == base.rsplit("/", 1)[1], "Wrong result identity")
            if result["state"] == "SUCCEEDED":
                break
            require(result["state"] in ("QUEUED", "RUNNING", "RETRY_WAIT"), "Unexpected state")
            require(time.monotonic() < deadline, "Worker timeout")
            time.sleep(0.25)
        page = call(base + "/cases?status=BLOCK&limit=2", 200, token)[1]
        verify(result["summary"], page["items"])
        require(page.get("next_cursor") is None, "Unexpected extra blocked case")
        detail = call(base + "/cases/B", 200, token)[1]
        require(detail["case_id"] == "B" and detail["delta_hours"] == 72, "Wrong B trace")
        require([e["id"] for e in detail["timeline"]] == ["b1", "b2", "b3", "b4"], "Missing events")
        events = [row["event"] for row in call(base + "/audit", 200, token)[1]["items"]]
        for event in ("RUN_CREATED", "RUN_SUCCEEDED"):
            require(events.count(event) == 1, "Missing or duplicate " + event)
        require(events.index("RUN_CREATED") < events.index("RUN_SUCCEEDED"), "Wrong audit order")
    print("PASS both company results and audit histories")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, help="Run the live checks on a disposable local demo")
    args = cli.parse_args()
    offline()
    if args.port is None:
        print("HTTP and PostgreSQL NOT RUN. Pass --port for the integrated test.")
    else:
        require(0 < args.port < 65536, "Invalid port")
        live(args.port)
