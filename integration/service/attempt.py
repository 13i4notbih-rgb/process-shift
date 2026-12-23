"""Private test worker. Only the test controls the input, delay and attempt duration."""

import json
import signal
import sys
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import psutil

from integration.service.runtime import eventually
from service.config import database_url
from service.contracts.models import Unavailable
from service.storage.postgres import Jobs, connections
from service.worker.__main__ import stop
from service.worker.isolation import Calculations
from service.worker.runner import DEFAULT_CHILD, Timing, process_once

READER = str(Path(__file__).with_name("paused_read.py").resolve())
SHORT = Timing(ttl=1.2, interval=0.2, timeout=4)


def wait_reaped(marker: Path):
    pids = json.loads(marker.read_text())
    eventually(
        lambda: not any(psutil.pid_exists(pids[role]) for role in ("calculation", "guardian")),
        seconds=3,
    )


def main():
    mode, location = sys.argv[1:]
    if mode not in {"pause", "copy", "slow", "hang-first", "hang-all"}:
        raise ValueError("Invalid test mode")
    signal.signal(signal.SIGTERM, stop)
    continuous = mode in {"hang-first", "hang-all"}
    timing = SHORT if continuous else Timing(ttl=1.2, interval=0.2)
    with connections(database_url(), size=1) as pool, closing(Calculations()) as batch:
        jobs, owner = Jobs(pool), uuid4()
        deadline = time.monotonic() + 15
        picked = 0
        while True:
            if mode == "copy":
                args = (DEFAULT_CHILD[0], location)
            elif mode == "hang-first" and picked:
                args = DEFAULT_CHILD
            else:
                marker = f"{location}-{picked + 1}" if continuous else location
                args = (READER, marker, DEFAULT_CHILD[1], mode)
            try:
                claimed = process_once(jobs, owner, timing=timing, child_args=args, batch=batch)
            except Unavailable:
                batch.close()
                if not continuous:
                    return  # Reclaimed by a different test worker after the DB restarts.
                time.sleep(0.5)
                continue
            if claimed:
                if not continuous:
                    return
                picked += 1
            else:
                batch.close()
                if not continuous and time.monotonic() > deadline:
                    raise TimeoutError("Expected queued work")
                time.sleep(0.05)


if __name__ == "__main__":
    main()
