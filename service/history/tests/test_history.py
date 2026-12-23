"""History import and API against a private PostgreSQL cluster created here."""

import gzip
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET

import httpx
import psycopg
from fastapi.testclient import TestClient
from psycopg import errors

from bpi_replay import Replay
from data.profile_bpi import profile
from service.api.app import build
from service.api.auth import Identities
from service.history import importer
from service.history.importer import ImportRefused, import_log
from service.history.models import HOUR_US, WINDOWS
from service.history.store import PostgresHistory
from service.storage.migrate import migrate
from service.storage.postgres import Postgres, connections, transaction
from service.storage.tests.database import temporary_database

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = next(ROOT.glob("acceptance/history/fixture.py")).parent
sys.path.insert(0, str(FIXTURE))
from fixture import BEFORE, mini_xml  # noqa: E402

EXPECTED = json.loads((FIXTURE / "expected.json").read_text())["mini-01"]
TOKENS = ("token-a", "token-b", "token-viewer")
ORDER, INVOICE = "Create Purchase Order Item", "Record Invoice Receipt"
RECEIPT, CLEAR = "Record Goods Receipt", "Clear Invoice"
START = datetime(2020, 3, 1, tzinfo=UTC)


def xes(*traces):
    """Each trace is a list of (activity, datetime or None)."""
    log = ET.Element("log")
    for number, events in enumerate(traces):
        trace = ET.SubElement(log, "trace")
        for key, value in {
            "concept:name": f"secret-order-{number}",
            "Item Type": "Standard",
            "Item Category": BEFORE,
            "Goods Receipt": "true",
            "GR-Based Inv. Verif.": "false",
            "Vendor": "secret-vendor",
        }.items():
            ET.SubElement(trace, "string", key=key, value=value)
        for activity, at in events:
            event = ET.SubElement(trace, "event")
            ET.SubElement(event, "string", key="concept:name", value=activity)
            if at is not None:
                ET.SubElement(event, "date", key="time:timestamp", value=at.isoformat())
    return ET.tostring(log)


def early(gap, *extra):
    return [(ORDER, START - timedelta(days=1)), (INVOICE, START), (RECEIPT, START + gap), *extra]


class History(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = cls.enterClassContext(temporary_database())
        migrate(cls.db.dsn("ps_migrate"))
        cls.owner = cls.enterClassContext(
            psycopg.connect(cls.db.dsn("ps_migrate"), autocommit=True)
        )
        cls.pool = cls.enterClassContext(connections(cls.db.dsn("ps_api")))
        cls.store = PostgresHistory(cls.pool)
        cls.home = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.client = cls.enterClassContext(
            TestClient(build(Postgres(cls.pool), Identities(*TOKENS), cls.store))
        )
        cls.dsn = cls.db.dsn("ps_import")

    def setUp(self):
        self.owner.execute("TRUNCATE ps.history_datasets, ps.history_cases")

    def file(self, content, name="log.xes.gz"):
        path = self.home / name
        path.write_bytes(gzip.compress(content, mtime=0))
        return path

    def mini(self, tenant="A"):
        return import_log(self.dsn, self.file(mini_xml()), "mini-01", tenant=tenant)

    def custom(self, *traces, **options):
        return import_log(self.dsn, self.file(xes(*traces)), "custom", **options)

    def get(self, path, token=TOKENS[0], status=200, **params) -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        reply = self.client.get("/v2/history" + path, headers=headers, params=params)
        self.assertEqual(reply.status_code, status, reply.text)
        if status != 200:
            self.assertEqual(set(reply.json()), {"code", "request_id"})
        return reply

    def rows(self):
        return self.owner.execute(
            "SELECT (SELECT count(*) FROM ps.history_datasets), "
            "(SELECT count(*) FROM ps.history_cases)"
        ).fetchone()

    def collect(self, path, **params):
        seen = []
        while True:
            page = self.get(path, **params).json()
            seen += [(item["gap_us"], item["case_id"]) for item in page["items"]]
            if page["next_cursor"] is None:
                return seen
            params["cursor"] = page["next_cursor"]

    # Import

    def test_reference_totals_and_equivalent_repeat(self):
        self.assertTrue(self.mini().fresh)
        summary = self.get("/mini-01/summary").json()
        for key, value in EXPECTED.items():
            self.assertEqual(summary[key], value, key)
        before = self.owner.execute("SELECT version FROM ps.history_datasets").fetchall()
        self.assertFalse(self.mini().fresh)
        after = self.owner.execute("SELECT version FROM ps.history_datasets").fetchall()
        self.assertEqual(before, after)
        self.assertEqual(self.rows(), (1, 19))

    def test_batch_size_does_not_change_the_result(self):
        stored = []
        for batch in (1, 7, 2000):
            self.setUp()
            import_log(self.dsn, self.file(mini_xml()), "mini-01", batch=batch)
            stored.append(
                self.owner.execute("SELECT * FROM ps.history_cases ORDER BY case_no").fetchall()
            )
        self.assertEqual(stored[0], stored[1])
        self.assertEqual(stored[1], stored[2])

    def test_simultaneous_imports_publish_once(self):
        path = self.file(mini_xml())
        barrier = threading.Barrier(4)

        def attempt(_):
            barrier.wait()
            return import_log(self.dsn, path, "mini-01").fresh

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sorted(pool.map(attempt, range(4))), [False, False, False, True])
        self.assertEqual(self.rows(), (1, 19))

    def test_wrong_hash_truncated_and_malformed_files_publish_nothing(self):
        good = self.file(mini_xml())
        with self.assertRaisesRegex(ImportRefused, "not the reference log"):
            import_log(self.dsn, good, "bpi-2019")
        cut = self.home / "cut.xes.gz"
        cut.write_bytes(good.read_bytes()[:-40])
        with self.assertRaisesRegex(ImportRefused, "Cannot read"):
            import_log(self.dsn, cut, "mini-01")
        with self.assertRaisesRegex(ImportRefused, "nothing published"):
            import_log(self.dsn, self.file(xes(early(timedelta(1)))[:-20]), "custom", batch=1)
        for name in ("../x", "UPPER", "", "a" * 41):
            with self.assertRaises(ImportRefused):
                import_log(self.dsn, good, name)
        self.assertEqual(self.rows(), (0, 0))

    def test_interrupted_import_is_invisible_and_can_be_repeated(self):
        written = []

        class Dies(importer.Loader):
            def flush(loader):
                super().flush()
                written.append(loader.case_no)
                if loader.case_no >= 10:
                    # Rows are in the open transaction. No reader may see them.
                    self.assertEqual(self.get("").json(), {"items": []})
                    self.get("/mini-01/summary", status=404)
                    raise KeyboardInterrupt

        with patch.object(importer, "Loader", Dies), self.assertRaises(KeyboardInterrupt):
            import_log(self.dsn, self.file(mini_xml()), "mini-01", batch=2)
        self.assertGreaterEqual(len(written), 5)
        self.assertEqual(self.rows(), (0, 0))
        self.assertTrue(self.mini().fresh)

    def test_file_replaced_between_hash_and_parse(self):
        path = self.file(xes(early(timedelta(1))))
        with (
            patch.object(importer, "digest", return_value="0" * 64),
            self.assertRaisesRegex(ImportRefused, "changed during import"),
        ):
            import_log(self.dsn, path, "custom")
        self.assertEqual(self.rows(), (0, 0))

    def test_published_name_cannot_be_reused_for_other_content(self):
        self.custom(early(timedelta(hours=1)))
        with self.assertRaisesRegex(ImportRefused, "different source"):
            self.custom(early(timedelta(hours=2)))
        self.assertEqual(self.rows(), (1, 1))

    def test_importer_can_only_add_to_its_own_company(self):
        self.mini("B")
        with psycopg.connect(self.dsn) as db:
            db.execute("SELECT set_config('ps.tenant', 'A', false)")
            self.assertEqual(db.execute("SELECT * FROM ps.history_cases").fetchall(), [])
            db.commit()
            for sql in (
                "SELECT * FROM ps.runs",
                "SELECT * FROM ps.audit",
                "UPDATE ps.history_cases SET reason='x'",
                "DELETE FROM ps.history_datasets",
                "INSERT INTO ps.history_cases VALUES "
                "('B','mini-01',99,'PASS','x','x',NULL,NULL,'[]')",
            ):
                with self.subTest(sql=sql), self.assertRaises(errors.InsufficientPrivilege):
                    db.execute("SELECT set_config('ps.tenant', 'A', false)")
                    db.execute(sql)
                db.rollback()

    def test_nothing_can_be_added_to_a_published_dataset(self):
        extra = "INSERT INTO ps.history_cases VALUES ('A',%s,99,'PASS','x','x',NULL,NULL,'[]')"
        self.mini()
        before = self.rows()
        with psycopg.connect(self.dsn) as db:
            for level, message in (
                ("READ COMMITTED", "already published"),
                ("REPEATABLE READ", "needs READ COMMITTED"),
            ):
                with (
                    self.subTest(level=level),
                    self.assertRaisesRegex(errors.InsufficientPrivilege, message),
                ):
                    db.execute("SET TRANSACTION ISOLATION LEVEL " + level)
                    db.execute("SELECT set_config('ps.tenant', 'A', true)")
                    db.execute(extra, ("mini-01",))
                db.rollback()
            # The caller can switch company between the policy check and the trigger.
            for switch in (
                extra + " RETURNING set_config('ps.tenant', 'B', true)",
                f"WITH added AS ({extra} RETURNING set_config('ps.tenant', 'B', true)) "
                "SELECT * FROM added",
            ):
                with (
                    self.subTest(switch=switch),
                    self.assertRaisesRegex(errors.InsufficientPrivilege, "already published"),
                ):
                    db.execute("SELECT set_config('ps.tenant', 'A', true)")
                    db.execute(switch, ("mini-01",))
                    db.commit()
                db.rollback()
            # Items without a dataset row never become visible either.
            with self.assertRaises(errors.ForeignKeyViolation):
                db.execute("SELECT set_config('ps.tenant', 'A', true)")
                db.execute(extra, ("orphan",))
                db.commit()
        self.assertEqual(self.rows(), before)

    def test_nobody_can_publish_while_items_are_being_added(self):
        publish = (
            "INSERT INTO ps.history_datasets (tenant_id, dataset_id, version, source_kind, "
            "source_sha256, rules_version, events, cases, counts, cleared_first) "
            "VALUES ('A', 'race', gen_random_uuid(), 'custom', repeat('0', 64), 'x', 0, 0, '{}', 0)"
        )
        item = "INSERT INTO ps.history_cases VALUES ('A','race',1,'PASS','x','x',NULL,NULL,'[]')"
        for first, second in ((item, publish), (publish, item)):
            with (
                self.subTest(first=first),
                psycopg.connect(self.dsn) as one,
                psycopg.connect(self.dsn) as two,
            ):
                for db in (one, two):
                    db.execute("SELECT set_config('ps.tenant', 'A', true)")
                    db.execute("SET LOCAL lock_timeout = '200ms'")
                one.execute(first)
                with self.assertRaises(errors.LockNotAvailable):
                    two.execute(second)
                one.rollback()
                two.rollback()

    def test_only_the_fixed_vocabulary_is_stored(self):
        self.custom(
            [*early(timedelta(1)), ("secret note from Ms Example", START)],
            early(timedelta(1)),
        )
        dump = str(self.owner.execute("SELECT * FROM ps.history_cases").fetchall())
        dump += str(self.owner.execute("SELECT * FROM ps.history_datasets").fetchall())
        self.assertNotIn("secret", dump)
        self.assertIn("Unrecognised activity", dump)

    def test_importer_agrees_with_the_standalone_replay(self):
        path = self.file(mini_xml())
        report = profile(path, visitor=Replay(verbose=False))
        self.mini()
        stored = self.owner.execute(
            "SELECT state, count(*) FROM ps.history_cases GROUP BY state"
        ).fetchall()
        self.assertEqual(dict(stored), dict(report["counts"]))

    # Rule boundaries

    def test_one_microsecond_decides_and_offsets_do_not(self):
        day, tick = timedelta(hours=24), timedelta(microseconds=1)
        vienna = timezone(timedelta(hours=1))
        shifted = [(name, at.astimezone(vienna)) for name, at in early(day)]
        self.custom(early(day - tick), early(day), early(day + tick), shifted)
        self.assertEqual(
            self.collect("/custom/escalations", hours=24), [(24 * HOUR_US + 1, "P0000003")]
        )
        self.assertEqual(
            self.collect("/custom/received", after=0, hours=24),
            [
                (24 * HOUR_US, "P0000002"),
                (24 * HOUR_US, "P0000004"),
                (24 * HOUR_US - 1, "P0000001"),
            ],
        )

    def test_uncertain_items_stay_out_of_the_queue(self):
        hour = timedelta(hours=1)
        self.custom(
            early(timedelta(0)),
            early(hour, ("Something new", START)),
            early(hour, (RECEIPT, START + 2 * hour)),
            early(hour, ("Cancel Goods Receipt", START + 2 * hour)),
            [(ORDER, START), (INVOICE, None), (RECEIPT, START)],
            [(ORDER, START - hour), (INVOICE, START)],
        )
        summary = self.get("/custom/summary").json()
        self.assertEqual(summary["counts"], {"PASS": 0, "BLOCK": 0, "REVIEW": 6, "EXCLUDED": 0})
        self.assertEqual(summary["decidable"], 0)
        self.assertEqual(
            [(w["within_window"], w["would_escalate"]) for w in summary["thresholds"]], [(0, 0)] * 4
        )
        self.assertEqual(self.collect("/custom/escalations", hours=0), [])
        reasons = [self.get(f"/custom/cases/P000000{n}").json()["reason"] for n in range(1, 7)]
        self.assertEqual(
            reasons,
            [
                "AMBIGUOUS_TIME",
                "UNMAPPED",
                "MULTIPLE_DOCUMENTS",
                "REVERSAL",
                "INVALID",
                "INCOMPLETE",
            ],
        )

    def test_cleared_before_receipt(self):
        hour = timedelta(hours=1)
        self.custom(
            early(3 * hour, (CLEAR, START + hour)),
            early(3 * hour, (CLEAR, START + 3 * hour)),
            early(3 * hour, (CLEAR, START + 4 * hour)),
            early(3 * hour),
            early(100 * hour, (CLEAR, START + 72 * hour)),
            early(100 * hour, (CLEAR, START + 72 * hour + timedelta(microseconds=1))),
        )
        summary = self.get("/custom/summary").json()
        self.assertEqual(summary["cleared_before_receipt"], 3)
        self.assertEqual(
            [(r["hours"], r["reached"]) for r in summary["exception_reach"]],
            [(0, 3), (24, 2), (72, 1), (168, 0)],
        )
        self.assertEqual(
            self.collect("/custom/cleared-first"),
            [(100 * HOUR_US, "P0000005"), (100 * HOUR_US, "P0000006"), (3 * HOUR_US, "P0000001")],
        )
        flags = [
            self.get(f"/custom/cases/P000000{n}").json()["cleared_before_receipt"] for n in (1, 2)
        ]
        self.assertEqual(flags, [True, False])

    def test_curve_and_windows_partition_every_early_item(self):
        self.mini()
        points = self.get("/mini-01/curve").json()["points"]
        self.assertEqual(points[0], {"hours": 0, "within_window": 0, "would_escalate": 7})
        self.assertTrue(all(p["within_window"] + p["would_escalate"] == 7 for p in points))
        queue = [p["would_escalate"] for p in points]
        self.assertEqual(queue, sorted(queue, reverse=True))
        everything = set(self.collect("/mini-01/escalations", hours=0))
        parts = [set(self.collect("/mini-01/escalations", hours=168))]
        for low, high in zip(WINDOWS, WINDOWS[1:], strict=False):
            parts.append(set(self.collect("/mini-01/received", after=low, hours=high)))
        self.assertEqual(sum(map(len, parts)), 7)
        self.assertEqual(set().union(*parts), everything)

    # HTTP boundary

    def test_pages_are_stable_with_equal_gaps(self):
        gaps = [timedelta(hours=h) for h in (5, 9, 5, 5, 2, 9, 5)]
        self.custom(*map(early, gaps))
        whole = self.collect("/custom/escalations", hours=0, limit=100)
        self.assertEqual(whole, sorted(whole, key=lambda x: (-x[0], x[1])))
        for size in (1, 2, 3):
            self.assertEqual(self.collect("/custom/escalations", hours=0, limit=size), whole)

    def test_cursor_is_bound_to_company_import_and_interval(self):
        self.mini("A")
        self.mini("B")
        path = "/mini-01/escalations"
        cursor = self.get(path, hours=24, limit=1).json()["next_cursor"]
        self.get(path, hours=24, cursor=cursor)
        self.get(path, TOKENS[2], hours=24, cursor=cursor)  # Viewer of the same company
        self.get(path, status=422, hours=72, cursor=cursor)
        self.get(path, TOKENS[1], status=422, hours=24, cursor=cursor)
        self.get("/mini-01/received", status=422, after=24, hours=72, cursor=cursor)
        self.get("/mini-01/cleared-first", status=422, cursor=cursor)
        gap, number, mac = cursor.split(".")
        for bad in ("", "x", f"{int(gap) + 1}.{number}.{mac}", cursor[:-1], cursor + "0"):
            self.get(path, status=422, hours=24, cursor=bad)
        self.setUp()
        self.mini("A")  # Same content, new import version
        self.get(path, status=422, hours=24, cursor=cursor)

    def test_access(self):
        self.mini()
        paths = {
            "/mini-01/summary": {},
            "/mini-01/curve": {},
            "/mini-01/escalations": {"hours": 24, "cursor": "forged"},
            "/mini-01/received": {"after": 0, "hours": 24},
            "/mini-01/cleared-first": {},
            "/mini-01/cases/P0000001": {},
        }
        for path, params in paths.items():
            with self.subTest(path=path):
                self.get(path, None, 401, **params)
                self.get(path, "wrong", 401, **params)
                foreign = self.get(path, TOKENS[1], 404, **params).json()
                missing = self.get(path.replace("mini", "none"), status=404, **params).json()
                self.assertEqual(foreign["code"], missing["code"])
        self.get("", None, 401)
        self.assertEqual(self.get("", TOKENS[1]).json(), {"items": []})
        self.assertEqual(len(self.get("", TOKENS[2]).json()["items"]), 1)
        for method in ("POST", "PUT", "DELETE"):
            reply = self.client.request(
                method, "/v2/history", headers={"Authorization": f"Bearer {TOKENS[0]}"}
            )
            self.assertEqual(reply.status_code, 405)

    def test_input_limits(self):
        self.mini()
        for params in (
            {},
            {"hours": -1},
            {"hours": 43801},
            {"hours": 1.5},
            {"hours": 1, "limit": 0},
            {"hours": 1, "limit": 101},
        ):
            self.get("/mini-01/escalations", status=422, **params)
        for after, hours in ((24, 24), (72, 24)):
            self.get("/mini-01/received", status=422, after=after, hours=hours)
        self.get("/mini-01/cases/P0000020", status=404)
        self.get("/mini-01/cases/P00000001", status=404)
        for bad in ("1", "P1", "p0000001", "P0000001'--"):
            self.get("/mini-01/cases/" + bad, status=422)
        self.get("/Mini/summary", status=422)

    def test_case_evidence(self):
        self.mini()
        case = self.get("/mini-01/cases/P0000003").json()
        self.assertEqual(case["gap_us"], 24 * HOUR_US + 1)
        self.assertEqual(case["invoice_utc"], "2019-01-02T00:00:00Z")
        self.assertEqual(case["receipt_utc"], "2019-01-03T00:00:00.000001Z")
        self.assertEqual([e["activity"] for e in case["timeline"]], [ORDER, INVOICE, RECEIPT])
        passed = self.get("/mini-01/cases/P0000008").json()
        self.assertEqual(
            (passed["state"], passed["gap_us"], passed["invoice_utc"]), ("PASS", None, None)
        )

    def test_row_security_without_and_across_company(self):
        self.mini("A")
        for tenant, count in ((None, 0), ("B", 0), ("A", 19)):
            with transaction(self.pool, tenant) as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM ps.history_cases").fetchone(), (count,)
                )

    def test_schemas(self):
        headers = {"Authorization": f"Bearer {TOKENS[0]}"}
        self.assertEqual(self.client.get("/v2/openapi.json").status_code, 401)
        paths = self.client.get("/v2/openapi.json", headers=headers).json()["paths"]
        self.assertEqual(len(paths), 7)
        self.assertNotIn("/v1/runs", paths)
        self.assertFalse(
            [
                p
                for p in self.client.get("/openapi.json", headers=headers).json()["paths"]
                if "v2" in p
            ]
        )
