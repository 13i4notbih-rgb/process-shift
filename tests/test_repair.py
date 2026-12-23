import copy
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from lab.repair_trial import trial
from processshift.__main__ import SAMPLE
from processshift.links import check
from processshift.repair import Ledger, preview, propose, scan


class FakeERP:
    site = "lab"

    def __init__(self, source):
        self.source = source
        self.calls = 0
        self.rows = []
        self.timeout = False

    def snapshot(self):
        return copy.deepcopy(self.source)

    def find(self, corrected):
        if any(record != corrected for record in self.rows):
            raise ValueError("Existing invoice differs")
        return self.ids()

    def ids(self):
        return [f"D-{n}" for n, _ in enumerate(self.rows)]

    def insert(self, corrected):
        self.calls += 1
        self.rows.append(copy.deepcopy(corrected))
        if self.timeout:
            raise TimeoutError("Response lost")

    def flush(self):
        pass


class RepairTest(unittest.TestCase):
    def setUp(self):
        self.entries = json.loads(SAMPLE.read_text())
        self.entry = self.entries[3]
        self.erp = FakeERP(self.entry)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "repair.sqlite"
        self.store = Ledger(self.path)
        self.addCleanup(self.store.close)
        self.plan = propose(self.entry, self.erp.site)
        self.pid = self.plan["id"]
        self.store.register(self.plan)

    def approve(self):
        self.store.decide(self.pid, "approve", "reviewer")

    def test_only_c_is_eligible(self):
        self.assertEqual(scan(self.entries, "lab"), [self.plan])
        self.assertEqual(len(self.plan["changes"]), 2)
        original = copy.deepcopy(self.entry)
        out = preview(self.plan)
        self.assertEqual(self.entry, original)
        self.assertEqual(check(out).reason, "LINK_VERIFIED")
        original["invoice"].update(self.plan["changes"])
        self.assertEqual(out, original)

    def test_no_guessing(self):
        for key in [
            "supplier",
            "company",
            "purchase_order",
            "item_code",
            "purchase_order_item",
            "docstatus",
        ]:
            row = self.erp.snapshot()
            row["receipts"][0][key] = "wrong"
            self.assertIsNone(propose(row, "lab"))
        row = self.erp.snapshot()
        row["receipts"] *= 2
        self.assertIsNone(propose(row, "lab"))

    def test_empty_missing_and_partial_are_different(self):
        for value in ("", "some-other-id"):
            self.entry["invoice"]["pr_detail"] = value
            self.assertIsNone(propose(self.entry, "lab"))
        del self.entry["invoice"]["pr_detail"]
        self.assertIsNone(propose(self.entry, "lab"))

    def test_modified_patch_cannot_be_registered(self):
        self.plan["changes"]["supplier"] = "different"
        with self.assertRaises(ValueError):
            self.store.register(self.plan)

    def test_pending_or_declined_cannot_write(self):
        self.assertEqual(self.store.apply(self.pid, self.erp), "PENDING")
        self.store.decide(self.pid, "reject", "operator")
        self.assertEqual(self.store.apply(self.pid, self.erp), "REJECTED")
        self.assertEqual(self.store.register(self.plan)["state"], "REJECTED")
        with self.assertRaises(ValueError):
            self.approve()
        self.assertEqual(self.erp.calls, 0)

    def test_review_is_explicit(self):
        for decision, actor in [("approve", ""), ("yes", "op"), ("auto", "system")]:
            with self.assertRaises(ValueError):
                self.store.decide(self.pid, decision, actor)
        with self.assertRaises(ValueError):
            self.store.decide("wrong", "approve", "op")
        self.assertEqual(len(self.store.history(self.pid)), 1)

    def test_freshness_includes_additional_terms(self):
        self.approve()
        self.erp.source["terms"] = {"qty": 2}
        self.assertEqual(self.store.apply(self.pid, self.erp), "STALE")
        self.assertEqual(self.erp.calls, 0)

    def test_wrong_site(self):
        self.approve()
        self.erp.site = "another"
        with self.assertRaises(ValueError):
            self.store.apply(self.pid, self.erp)
        self.assertEqual(self.erp.calls, 0)

    def test_restart_and_replay(self):
        self.approve()
        self.assertEqual(self.store.apply(self.pid, self.erp), "APPLIED")
        other = Ledger(self.path)
        self.addCleanup(other.close)
        self.assertEqual(other.apply(self.pid, self.erp), "APPLIED")
        self.assertEqual(other.history(self.pid)[-1]["event"], "REPEAT_SKIPPED")
        self.assertEqual(other.get(self.pid)["draft"], "D-0")
        self.assertEqual(self.erp.calls, 1)

    def test_second_proposal_same_bill(self):
        self.approve()
        self.store.apply(self.pid, self.erp)
        self.erp.source["attempt"] = "another"
        second = propose(self.erp.source, "lab")
        self.store.register(second)
        self.store.decide(second["id"], "approve", "op")
        self.assertEqual(self.store.apply(second["id"], self.erp), "REVIEW")
        self.assertEqual(self.erp.calls, 1)

    def test_commit_then_network_timeout(self):
        self.approve()
        self.erp.timeout = True
        with self.assertRaises(TimeoutError):
            self.store.apply(self.pid, self.erp)
        self.assertEqual(self.store.apply(self.pid, self.erp), "UNKNOWN")
        self.assertEqual(self.store.reconcile(self.pid, self.erp), "APPLIED")
        self.assertEqual(self.erp.calls, 1)

    def test_missing_after_timeout_cannot_trigger_retry(self):
        self.approve()

        def unavailable(_):
            raise TimeoutError("Response lost")

        self.erp.insert = unavailable
        with self.assertRaises(TimeoutError):
            self.store.apply(self.pid, self.erp)
        self.assertEqual(self.store.reconcile(self.pid, self.erp), "UNKNOWN")
        self.assertEqual(self.store.apply(self.pid, self.erp), "UNKNOWN")

    def test_existing_matching_draft(self):
        self.approve()
        self.erp.rows = [preview(self.plan)]
        self.assertEqual(self.store.apply(self.pid, self.erp), "APPLIED")
        self.assertEqual(self.erp.calls, 0)

    def test_second_worker_during_insert(self):
        self.approve()
        original = self.erp.insert
        states = []

        def while_in_flight(corrected):
            # Deterministic interleaving. The second connection must see the
            # committed reservation before the first ERP write has completed.
            with closing(Ledger(self.path)) as second:
                states.append(second.apply(self.pid, self.erp))
            original(corrected)

        self.erp.insert = while_in_flight
        self.assertEqual(self.store.apply(self.pid, self.erp), "APPLIED")
        self.assertEqual(states, ["SUBMITTING"])
        self.assertEqual(self.erp.calls, 1)

    def test_loss_of_worker_after_commit(self):
        self.approve()
        original = self.erp.insert

        def lost_worker(corrected):
            original(corrected)
            raise SystemExit("Stopped before confirmation")

        self.erp.insert = lost_worker
        with self.assertRaises(SystemExit):
            self.store.apply(self.pid, self.erp)
        self.store.close()
        with closing(Ledger(self.path)) as restarted:
            self.assertEqual(restarted.apply(self.pid, self.erp), "SUBMITTING")
            self.assertEqual(restarted.reconcile(self.pid, self.erp), "APPLIED")
            self.assertEqual(restarted.get(self.pid)["draft"], "D-0")
        self.assertEqual(self.erp.calls, 1)

    def test_existing_duplicate(self):
        self.approve()
        self.erp.rows = [preview(self.plan)] * 2
        self.assertEqual(self.store.apply(self.pid, self.erp), "REVIEW")
        self.assertEqual(self.erp.calls, 0)

    def test_offline_export_is_guarded(self):
        with self.assertRaises(ValueError):
            self.store.reviewed_copy(self.pid, self.entry, "lab")
        self.approve()
        self.assertEqual(
            check(self.store.reviewed_copy(self.pid, self.entry, "lab")).state, "READY"
        )
        self.entry["required"] = False
        with self.assertRaises(ValueError):
            self.store.reviewed_copy(self.pid, self.entry, "lab")
        self.assertEqual(self.store.get(self.pid)["state"], "STALE")

    def test_trial_rejection(self):
        result = trial(self.erp, self.path, "human", lambda _: "reject")
        self.assertEqual((result["state"], result["insert_calls"]), ("REJECTED", 0))

    def test_trial_approval(self):
        result = trial(self.erp, self.path, "test-fixture", lambda _: "approve")
        self.assertEqual(result["drafts"], 1)
        self.assertEqual(result["insert_calls"], 1)
        self.assertEqual(len(result["audit"]), 6)
