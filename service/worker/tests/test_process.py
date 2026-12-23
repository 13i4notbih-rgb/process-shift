"""Wall-clock regressions using real, stoppable calculations and a fake queue."""

import json
import os
import signal
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, create_autospec, patch
from uuid import uuid4

from service.contracts.models import DEMO_PATH, Lease, Queue, RunCommand, Unavailable
from service.worker.analysis import calculate
from service.worker.isolation import Calculations
from service.worker.runner import Timing, process_once

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = Path(__file__).with_name("calculation.py").resolve()
DATA = json.loads((ROOT / "acceptance/backend/acceptance.json").read_text())
CMD = RunCommand.model_validate(DATA["request"])


def gone(pid, seconds=0):
    until = time.monotonic() + seconds
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        if time.monotonic() >= until:
            return False
        time.sleep(0.01)


class Processes(TestCase):
    def setUp(self):
        self.owner = uuid4()
        self.lease = Lease("A", uuid4(), self.owner, 1, CMD)
        self.queue = create_autospec(Queue, instance=True)
        self.queue.claim.return_value = self.lease
        self.queue.renew.return_value = True
        self.marker = Path(self.enterContext(TemporaryDirectory()), "pids")

    def args(self, mode):
        return str(FIXTURE), mode, str(self.marker), str(DEMO_PATH)

    def execute(self, mode, *, timeout=10):
        before = time.monotonic()
        result = process_once(
            self.queue, self.owner, timing=Timing(0.2, 0.05, timeout), child_args=self.args(mode)
        )
        self.assertTrue(result)
        return time.monotonic() - before

    def assert_reaped(self, seconds=0):
        info = json.loads(self.marker.read_text())
        for process in ("calculation", "guardian"):
            self.assertTrue(gone(info[process], seconds), process)
        return info

    def assert_cancelled(self):
        # Interpreter startup can be slow on a busy host. Once the child has
        # signalled readiness, lease loss or a crash must still stop it promptly.
        info = self.assert_reaped(seconds=2)
        self.assertLess(time.monotonic() - info["started"], 2)

    def test_hang_times_out_and_same_worker_can_retry_and_claim_again(self):
        retry = replace(self.lease, generation=2)
        another = replace(self.lease, run_id=uuid4())
        self.queue.claim.side_effect = [self.lease, retry, another, None]
        with self.assertLogs(level="WARNING") as logs:
            elapsed = self.execute("stopped", timeout=4)
        self.assertGreaterEqual(elapsed, 3.99)
        self.assertLess(elapsed, 6)
        self.assert_reaped()
        self.assertIn("timed out", logs.output[0])
        self.assertNotIn(CMD.source_sha256, logs.output[0])
        self.assertGreaterEqual(self.queue.renew.call_count, 2)
        self.queue.fail.assert_called_once_with(self.lease, "PROCESSING_ERROR")
        self.queue.publish.assert_not_called()
        self.assertTrue(process_once(self.queue, self.owner))
        self.assertTrue(process_once(self.queue, self.owner))
        self.assertFalse(process_once(self.queue, self.owner))
        result = calculate(CMD)
        self.assertEqual(
            self.queue.publish.call_args_list, [call(retry, result), call(another, result)]
        )
        self.assertEqual(self.queue.fail.call_count, 1)

    def test_lost_lease_stops_even_after_partial_reply_and_closed_stdout(self):
        self.queue.renew.side_effect = lambda *_: not self.marker.exists()
        self.assertLess(self.execute("closed"), 8)
        self.assert_cancelled()
        self.queue.publish.assert_not_called()
        self.queue.fail.assert_not_called()

    def test_guardian_enforces_deadline_even_during_blocked_renewal(self):
        stopped = []

        def renew(*_):
            if not self.marker.exists():
                return True
            pid = json.loads(self.marker.read_text())["calculation"]
            stopped.append(gone(pid, seconds=5))
            return False

        self.queue.renew.side_effect = renew
        elapsed = self.execute("stopped", timeout=4)
        self.assertEqual(stopped, [True])
        self.assertLess(elapsed, 6)
        self.assert_reaped()
        self.queue.publish.assert_not_called()
        self.queue.fail.assert_not_called()

    def test_unavailable_renewal_abandons_attempt_without_writing(self):
        def renew(*_):
            if self.marker.exists():
                raise Unavailable()
            return True

        self.queue.renew.side_effect = renew
        before = time.monotonic()
        with self.assertRaises(Unavailable):
            self.execute("stopped")
        self.assertLess(time.monotonic() - before, 8)
        self.assert_cancelled()
        self.queue.publish.assert_not_called()
        self.queue.fail.assert_not_called()

    def test_healthy_real_computation_can_span_a_lease(self):
        elapsed = self.execute("slow")
        self.assertGreater(elapsed, 0.2)
        self.assertGreaterEqual(self.queue.renew.call_count, 4)
        self.assert_reaped()
        self.queue.fail.assert_not_called()
        self.queue.publish.assert_called_once_with(self.lease, calculate(CMD))

    def test_isolated_child_has_no_worker_environment_or_extra_fds(self):
        env = {"PS_DSN": "dummy", "PS_A_TOKEN": "dummy", "PS_OTHER": "dummy"}
        with patch.dict(os.environ, env), DEMO_PATH.open("rb") as inherited:
            os.set_inheritable(inherited.fileno(), True)
            self.execute("isolation")
        info = self.assert_reaped()
        self.assertEqual(info["inherited"], [])
        self.assertEqual(info["fds"], [])
        self.assertEqual(info["imports"], [])
        self.queue.publish.assert_called_once_with(self.lease, calculate(CMD))

    def test_batch_isolates_each_calculation_and_reaps_it_before_publication(self):
        processes = set()
        supervisors = set()

        def verify(lease, result):
            info = json.loads(self.marker.read_text())
            supervisors.add(info["guardian"])
            self.assertTrue(gone(info["calculation"]))
            self.assertNotIn(info["calculation"], processes)
            processes.add(info["calculation"])
            self.assertFalse(info["inherited"] or info["fds"] or info["imports"])
            self.assertEqual(result, calculate(lease.command))
            return True

        self.queue.publish.side_effect = verify
        with patch.dict(os.environ, {"PS_DSN": "dummy"}), closing(Calculations()) as batch:
            for idx, case in enumerate(("B", "J", None, "I", "E", None)):
                command = RunCommand.model_validate(
                    DATA["request"] | {"filters": {"case_id": case}}
                )
                self.queue.claim.return_value = replace(
                    self.lease, tenant="AB"[idx % 2], run_id=uuid4(), command=command
                )
                self.assertTrue(
                    process_once(
                        self.queue, self.owner, child_args=self.args("isolation"), batch=batch
                    )
                )
        self.assertEqual(self.queue.publish.call_count, 6)
        self.queue.fail.assert_not_called()
        self.assertEqual(len(processes), 6)
        self.assertEqual(len(supervisors), 1)
        self.assert_reaped()

    def test_timeout_breaks_a_warm_batch_and_retry_uses_a_clean_process(self):
        with closing(Calculations()) as batch:

            def execute():
                return process_once(
                    self.queue,
                    self.owner,
                    timing=Timing(0.3, 0.05, 2),
                    batch=batch,
                    child_args=self.args("stop_second"),
                )

            self.assertTrue(execute())
            first = json.loads(self.marker.read_text())
            self.assertTrue(gone(first["calculation"]))
            self.assertFalse(gone(first["guardian"]))
            self.queue.claim.return_value = replace(self.lease, run_id=uuid4())
            before = time.monotonic()
            with self.assertLogs(level="WARNING"):
                self.assertTrue(execute())
            self.assertLess(time.monotonic() - before, 4)
            second = self.assert_reaped()
            self.assertEqual(first["guardian"], second["guardian"])
            self.assertNotEqual(first["calculation"], second["calculation"])
            self.queue.fail.assert_called_once_with(
                self.queue.claim.return_value, "PROCESSING_ERROR"
            )
            self.assertIsNone(batch.process)
            self.marker.unlink()
            self.queue.claim.return_value = replace(self.queue.claim.return_value, generation=2)
            self.assertTrue(execute())
            self.assertEqual(self.queue.publish.call_count, 2)
        self.assertNotEqual(self.assert_reaped()["guardian"], second["guardian"])

    def test_partial_oversized_or_uncommitted_replies_are_retryable(self):
        for mode in ("truncated", "incomplete", "oversized", "crash"):
            with self.subTest(mode=mode), self.assertLogs(level="WARNING") as logs:
                self.queue.reset_mock()
                self.assertLess(self.execute(mode), 8)
                self.assert_reaped()
                self.queue.publish.assert_not_called()
                self.queue.fail.assert_called_once_with(self.lease, "PROCESSING_ERROR")
                self.assertIn("Analysis failed", logs.output[0])
                self.assertNotIn("INVALID_SOUR", logs.output[0])

    def test_worker_cleans_its_process_group_after_guardian_crash(self):
        with self.assertLogs(level="WARNING"):
            self.assertLess(self.execute("guardian_death"), 8)
        self.assert_cancelled()
        self.queue.publish.assert_not_called()
        self.queue.fail.assert_called_once_with(self.lease, "PROCESSING_ERROR")

    def test_shutdown_and_sigkill_reap_stopped_calculation(self):
        script = """
import signal, sys, time
from service.worker.__main__ import stop
from contextlib import closing
from service.worker.isolation import Calculations
signal.signal(signal.SIGTERM, stop)
with closing(Calculations()) as batch:
    batch.start(time.monotonic() + 8, tuple(sys.argv[1:]), b'{}')
    batch.read(timeout=9)
"""
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(signal=sig):
                self.marker.unlink(missing_ok=True)
                process = subprocess.Popen(
                    [sys.executable, "-B", "-c", script, *self.args("stopped")], cwd=ROOT, env={}
                )
                try:
                    deadline = time.monotonic() + 12
                    while not self.marker.exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(self.marker.exists())
                    process.send_signal(sig)
                    expected = 0 if sig == signal.SIGTERM else -sig
                    self.assertEqual(process.wait(timeout=2), expected)
                finally:
                    process.kill()
                    process.wait(timeout=2)
                self.assert_reaped(seconds=2)
