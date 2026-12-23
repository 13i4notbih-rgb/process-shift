"""Deterministic heartbeat tests and real CSV analysis with a fake queue."""

import json
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, create_autospec, patch
from uuid import uuid4

from service.contracts.models import DEMO_PATH, Lease, Queue, RunCommand, Unavailable
from service.worker.analysis import BadSource, calculate
from service.worker.child import snapshot
from service.worker.runner import DEFAULT_CHILD, Timing, process_once, serve

DATA = json.loads(
    (Path(__file__).resolve().parents[3] / "acceptance/backend/acceptance.json").read_text()
)
CMD = RunCommand.model_validate(DATA["request"])


def select(case):
    return RunCommand.model_validate(DATA["request"] | {"filters": {"case_id": case}})


class Clock:
    def __init__(self, complete_at, reply=None):
        self.now = 0
        self.complete_at = complete_at
        if reply is None:
            reply = snapshot(CMD.model_dump(), DEMO_PATH)
        self.reply = json.dumps(reply).encode()

    def read(self, *, timeout):
        self.now = min(self.now + timeout, self.complete_at)
        if self.now < self.complete_at:
            return None
        return self.reply

    @contextmanager
    def installed(self):
        child = Mock()
        child.read.side_effect = self.read
        with (
            patch("service.worker.runner.monotonic", lambda: self.now),
            patch("service.worker.runner.Calculations", return_value=child),
        ):
            yield


class Worker(TestCase):
    def setUp(self):
        self.owner = uuid4()
        self.lease = Lease("A", uuid4(), self.owner, 2, CMD)
        self.queue = create_autospec(Queue, instance=True)
        self.queue.claim.return_value = self.lease

    def test_idle_without_work(self):
        self.queue.claim.return_value = None
        with patch("service.worker.runner.Calculations") as spawn:
            self.assertFalse(process_once(self.queue, self.owner))
        spawn.assert_not_called()
        self.assertEqual(self.queue.mock_calls, [call.claim(self.owner, 60)])

    def test_controlled_heartbeat_through_more_than_one_lease(self):
        clock = Clock(68)
        renewals = []

        def renew(lease, ttl):
            self.assertEqual((lease, ttl), (self.lease, 60))
            renewals.append(clock.now)
            return True

        self.queue.renew.side_effect = renew
        with clock.installed():
            self.assertTrue(process_once(self.queue, self.owner))
        self.assertEqual(renewals, [15, 30, 45, 60])
        self.queue.publish.assert_called_once_with(self.lease, calculate(CMD))
        self.queue.fail.assert_not_called()
        for ttl, interval in ((60, 60), (20, 0), (61, 10)):
            with self.assertRaises(ValueError):
                Timing(ttl, interval)
        for seconds in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                Timing(timeout=seconds)

    def test_idle_polling_returns_to_default_after_a_short_burst(self):
        class StopLoop(Exception):
            pass

        self.queue.claim.side_effect = [None, self.lease, *([None] * 6), StopLoop]
        with (
            Clock(1).installed(),
            patch("service.worker.runner.sleep") as delay,
            self.assertRaises(StopLoop),
        ):
            serve(self.queue)
        self.assertEqual(
            delay.call_args_list,
            [call(wait) for wait in (0.15, 0.01, 0.02, 0.04, 0.08, 0.15, 0.15)],
        )
        self.queue.publish.assert_called_once_with(self.lease, calculate(CMD))
        self.queue.fail.assert_not_called()

    def test_renewal_refused_exactly_as_success_or_error_arrives(self):
        self.queue.renew.return_value = False
        for reply in (None, {"code": "INVALID_SOURCE"}):
            with Clock(15, reply).installed():
                process_once(self.queue, self.owner)
        self.assertEqual(self.queue.renew.call_count, 2)
        self.queue.publish.assert_not_called()
        self.queue.fail.assert_not_called()

    def test_deadline_is_absolute_and_excludes_completions_at_the_limit(self):
        self.assertEqual(Timing(), Timing(60, 15, 120))
        for end in (119.999, 120, 120.001):
            self.queue.reset_mock()
            clock = Clock(end)
            with self.subTest(end=end), clock.installed():
                if end < 120:
                    process_once(self.queue, self.owner)
                    self.queue.publish.assert_called_once_with(self.lease, calculate(CMD))
                    self.queue.fail.assert_not_called()
                else:
                    with self.assertLogs(level="WARNING") as logs:
                        process_once(self.queue, self.owner)
                    self.assertIn("timed out", logs.output[0])
                    self.queue.fail.assert_called_once_with(self.lease, "PROCESSING_ERROR")
                    self.queue.publish.assert_not_called()
                self.assertEqual(self.queue.renew.call_count, 7)
                self.assertEqual(clock.now, min(120, end))

    def test_validation_must_also_finish_before_the_deadline(self):
        clock = Clock(119.99)

        def validate(_data):
            clock.now = 120
            return calculate(CMD)

        with (
            clock.installed(),
            patch("service.worker.runner.result_from_snapshot", side_effect=validate),
            self.assertLogs(level="WARNING"),
        ):
            process_once(self.queue, self.owner)
        self.queue.fail.assert_called_once_with(self.lease, "PROCESSING_ERROR")
        self.queue.publish.assert_not_called()

    def test_lost_lease_suppresses_results_and_errors(self):
        self.queue.renew.return_value = False
        for reply in (None, {"code": "INVALID_SOURCE"}):
            with Clock(20, reply).installed():
                process_once(self.queue, self.owner)
        self.assertEqual(self.queue.renew.call_count, 2)
        self.queue.publish.assert_not_called()
        self.queue.fail.assert_not_called()

    def test_uncertain_publication_never_attempts_failure(self):
        self.queue.publish.side_effect = Unavailable()
        with self.assertRaises(Unavailable):
            process_once(self.queue, self.owner)
        self.queue.publish.assert_called_once_with(self.lease, calculate(CMD))
        self.queue.fail.assert_not_called()

    def test_transient_io_failure(self):
        with TemporaryDirectory() as tmp, self.assertLogs(level="WARNING") as logs:
            args = (DEFAULT_CHILD[0], str(Path(tmp, "missing.csv")))
            process_once(self.queue, self.owner, child_args=args)
        self.assertIn("Analysis failed", logs.output[0])
        self.assertNotIn(tmp, logs.output[0])
        self.queue.fail.assert_called_once_with(self.lease, "PROCESSING_ERROR")
        self.queue.publish.assert_not_called()

    def test_actual_hash_and_malformed_sources(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp, "copy.csv")
            for content, code in (
                (DEMO_PATH.read_bytes() + b"\n", "SOURCE_CHANGED"),
                (b"\xff", "INVALID_SOURCE"),
                (b"wrong,header\n", "INVALID_SOURCE"),
            ):
                path.write_bytes(content)
                with self.assertLogs(level="WARNING") as logs:
                    process_once(self.queue, self.owner, child_args=(DEFAULT_CHILD[0], str(path)))
                self.assertIn("Analysis failed", logs.output[0])
                self.assertNotIn(str(path), logs.output[0])
                self.queue.fail.assert_called_once_with(self.lease, code)
                self.queue.fail.reset_mock()
        self.queue.publish.assert_not_called()

    def test_source_change_between_full_and_filtered_read(self):
        path = Mock()
        path.read_bytes.side_effect = [DEMO_PATH.read_bytes(), b"different"]
        with self.assertRaisesRegex(BadSource, "SOURCE_CHANGED"):
            calculate(select("B"), path=path)

    def test_whole_and_filtered_snapshots(self):
        full = calculate(CMD)
        self.assertEqual(full.summary.model_dump(), DATA["summary"])
        self.assertEqual([d.case_id for d in full.decisions if d.state == "BLOCK"], ["B", "J"])
        for decision in full.decisions:
            result = calculate(select(decision.case_id))
            self.assertEqual(result.decisions, [decision])
            self.assertEqual(result.summary.cases, 1)
            self.assertEqual(result.summary.events, len(decision.timeline))
            self.assertEqual(result.summary.duplicates, int(decision.case_id == "I"))
            fraction = {"PASS": 0.0, "BLOCK": 1.0}.get(decision.state)
            self.assertEqual(result.summary.blocked_fraction, fraction)
            for event in decision.timeline:
                self.assertEqual(event.utc.utcoffset(), timedelta())
