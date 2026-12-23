"""Run calculations outside transactions. PostgreSQL owns all lease deadlines."""

import json
import logging
import math
import subprocess
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID, uuid4

from service.config import HEARTBEAT_SECONDS, LEASE_SECONDS
from service.contracts.models import DEMO_PATH, Lease, Queue, Result, Unavailable
from service.worker.analysis import BadSource, result_from_snapshot
from service.worker.isolation import Calculations

logger = logging.getLogger(__name__)

DEFAULT_CHILD = (str(Path(__file__).resolve().with_name("child.py")), str(DEMO_PATH))
IDLE_INTERVAL = 0.15
BURST_INTERVAL = 0.01


@dataclass(frozen=True)
class Timing:
    ttl: float = LEASE_SECONDS
    interval: float = HEARTBEAT_SECONDS
    timeout: float = 120

    def __post_init__(self):
        if not 0 < self.interval < self.ttl <= LEASE_SECONDS:
            raise ValueError("Renew before lease expiry")
        if not 0 < self.timeout < math.inf:
            raise ValueError("Set a finite attempt timeout")


class AttemptTimeout(Exception):
    pass


def _attempt(
    queue: Queue,
    lease: Lease,
    timing: Timing,
    child_args: tuple[str, ...],
    batch: Calculations | None,
) -> Result | None:
    start = monotonic()
    deadline = start + timing.timeout
    renew_at = start + timing.interval
    child = batch or Calculations()
    success = False
    try:
        child.start(deadline, child_args, lease.command.model_dump_json().encode())
        reply = None
        while True:
            now = monotonic()
            if now >= deadline:
                raise AttemptTimeout
            if now >= renew_at:
                if not queue.renew(lease, timing.ttl):
                    return None
                renew_at = monotonic() + timing.interval
                continue
            if reply is None:
                # Check the deadline and any due renewal before using a reply,
                # including one that arrived exactly on the heartbeat boundary.
                reply = child.read(timeout=min(renew_at, deadline) - now)
                continue
            result = result_from_snapshot(json.loads(reply))
            if monotonic() >= deadline:
                raise AttemptTimeout
            success = True
            return result
    finally:
        # Keep the pristine launcher only between consecutive successful jobs.
        # A retry starts clean, even after a broken or truncated reply.
        if not success or batch is None:
            child.close()


def process_once(
    queue: Queue,
    owner: UUID,
    *,
    timing: Timing = Timing(),
    child_args: tuple[str, ...] = DEFAULT_CHILD,
    batch: Calculations | None = None,
) -> bool:
    """Return whether a job was picked up, including a failed or lost attempt."""
    lease = queue.claim(owner, timing.ttl)
    if lease is None:
        return False

    try:
        result = _attempt(queue, lease, timing, child_args, batch)
    except (Unavailable, subprocess.TimeoutExpired):
        # Never write after an uncertain renewal or an unconfirmed cleanup.
        raise
    except BadSource as exc:
        logger.warning("Analysis failed for %s (%s)", lease.run_id, exc.code)
        queue.fail(lease, exc.code)
    except AttemptTimeout:
        logger.warning("Analysis timed out for %s", lease.run_id)
        queue.fail(lease, "PROCESSING_ERROR")
    except Exception as exc:  # noqa: BLE001 - keep inputs, replies and error text private
        logger.warning("Analysis failed for %s (%s)", lease.run_id, type(exc).__name__)
        queue.fail(lease, "PROCESSING_ERROR")
    else:
        if result is not None:
            published = queue.publish(lease, result)
            if not published and batch is not None:
                batch.close()
    return True


def serve(queue: Queue):
    owner = uuid4()
    while True:
        try:
            with closing(Calculations()) as batch:
                delay = IDLE_INTERVAL
                while True:
                    if process_once(queue, owner, batch=batch):
                        delay = BURST_INTERVAL
                        continue
                    # Check briefly for follow-up work after a burst. Once idle,
                    # release the launcher and keep the original polling rate.
                    if delay >= IDLE_INTERVAL:
                        batch.close()
                    sleep(delay)
                    delay = min(IDLE_INTERVAL, delay * 2)
        except Unavailable:
            # Commit outcome may be unknown. Wait for DB recovery and let claim
            # reclaim an expired attempt or skip an already published result.
            sleep(0.5)
