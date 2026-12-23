"""ASGI contract tests without PostgreSQL or network sockets."""

import json
import secrets
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import create_autospec
from uuid import UUID, uuid4

import httpx

from service.api.app import build
from service.api.auth import Identities
from service.contracts.models import (
    ApiStore,
    Decision,
    Fault,
    Run,
    RunCommand,
    Unavailable,
)

ROOT = Path(__file__).resolve().parents[3]
BODY = json.loads((ROOT / "acceptance/backend/acceptance.json").read_text())["request"]


class Http(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = create_autospec(ApiStore, instance=True)
        self.tokens = [secrets.token_urlsafe() for _ in range(3)]
        self.identities = Identities(*self.tokens)
        self.app = build(self.store, self.identities)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://127.0.0.1"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.run_id = uuid4()
        self.path = f"/v1/runs/{self.run_id}"

    def auth(self, index=0):
        return {"Authorization": "Bearer " + self.tokens[index]}

    def check_error(self, response, status):
        self.assertEqual(response.status_code, status)
        self.assertEqual(set(response.json()), {"code", "request_id"})
        self.assertTrue(response.json()["code"])
        self.assertEqual(str(UUID(response.json()["request_id"])), response.headers["X-Request-ID"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    async def test_only_public_operator_assets_are_served(self):
        redirect = await self.client.get("/operator")
        self.assertEqual((redirect.status_code, redirect.headers["location"]), (307, "/operator/"))
        for name, kind in [
            ("", "html"),
            ("index.html", "html"),
            ("styles.css", "css"),
            ("app.js", "javascript"),
            ("history.js", "javascript"),
            ("history.css", "css"),
        ]:
            response = await self.client.get("/operator/" + name, headers=self.auth())
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.content,
                (
                    ROOT
                    / "ui"
                    / ("history" if "history" in name else "web")
                    / (name or "index.html")
                ).read_bytes(),
            )
            self.assertEqual((await self.client.get("/operator/" + name)).content, response.content)
            self.assertTrue(response.headers["content-type"].startswith(f"text/{kind}"))
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")
            self.assertEqual(response.headers["referrer-policy"], "no-referrer")
            self.assertIn("connect-src 'self'", response.headers["content-security-policy"])
            self.assertNotIn("set-cookie", response.headers)
            self.assertFalse(any(t in response.text for t in self.tokens))

        for name in [
            "tests/fixtures.cjs",
            "tests/operator.test.cjs",
            "tokens.env",
            "app.js.map",
            "%2e%2e/service/config.py",
            "README.md",
            "examples/demo.csv",
        ]:
            self.check_error(await self.client.get("/operator/" + name), 404)
        for path in ("/v1/datasets", self.path, "/openapi.json"):
            self.check_error(await self.client.get(path), 401)
        self.assertEqual(self.store.mock_calls, [])

    async def test_openapi_and_registry(self):
        schema = json.loads((ROOT / "service/contracts/openapi.json").read_text())
        response = await self.client.get("/openapi.json", headers=self.auth())
        self.assertEqual(response.json(), schema)
        dataset = (await self.client.get("/v1/datasets", headers=self.auth(2))).json()["items"][0]
        self.assertEqual(
            dataset, {k: BODY[k] for k in ("dataset_id", "source_sha256", "policy_version")}
        )

    async def test_health_and_unavailability(self):
        self.store.ready.return_value = True
        self.assertEqual((await self.client.get("/ready")).json(), {"mode": "demo"})
        self.store.ready.return_value = False
        self.check_error(await self.client.get("/ready"), 503)
        self.store.run.side_effect = Unavailable()
        self.check_error(await self.client.get(self.path, headers=self.auth()), 503)

    async def test_authentication(self):
        for headers in [
            {},
            {"Authorization": "Basic x"},
            {"Authorization": "Bearer " + secrets.token_urlsafe()},
            [*self.auth(0).items(), *self.auth(1).items()],
        ]:
            self.check_error(await self.client.get(self.path, headers=headers), 401)
        self.check_error(await self.client.post("/v1/runs", headers=self.auth(2), json=BODY), 403)
        self.check_error(
            await self.client.post(
                "/v1/runs", content="{", headers={"Content-Type": "application/json"}
            ),
            401,
        )
        self.store.create.assert_not_called()
        self.store.run.assert_not_called()
        for bad in ["", self.tokens[0], "two words"]:
            with self.assertRaises(ValueError):
                Identities(*self.tokens[:2], bad)

    async def test_reject_bad_commands_before_storage(self):
        for change in [
            {"tenant_id": "B"},
            {"confirmed": False},
            {"confirmed": 1},
            {"confirmed": "true"},
            {"filters": {"case_id": None, "tenant_id": "B"}},
            {"filters": {"case_id": "Z"}},
            {"filters": {}},
            {"source_sha256": "0" * 64},
            {"policy_version": "v2"},
            {"dataset_id": "demo-02"},
            {"path": "demo.csv"},
        ]:
            with self.subTest(field=next(iter(change))):
                reply = await self.client.post(
                    "/v1/runs", json=BODY | change, headers=self.auth() | {"Idempotency-Key": "x"}
                )
                self.check_error(reply, 422)
        for keys in [[], ["x", "y"], ["x y"], [""], ["a" * 129]]:
            headers = [*self.auth().items(), *(("Idempotency-Key", key) for key in keys)]
            self.check_error(await self.client.post("/v1/runs", json=BODY, headers=headers), 422)
        self.store.create.assert_not_called()

    async def test_ambiguous_and_invalid_json(self):
        body = json.dumps(BODY)
        headers = {"Content-Type": "application/json", "Idempotency-Key": "x"}
        for content in (
            b"\x80",
            b"{",
            body.replace('"confirmed": true', '"confirmed": false, "confirmed": true'),
            body.replace('"case_id": null', '"case_id": "B", "case_id": null'),
        ):
            for identity, status in (({}, 401), (self.auth(2), 403), (self.auth(), 422)):
                response = await self.client.post(
                    "/v1/runs", headers=headers | identity, content=content
                )
                self.check_error(response, status)
        self.store.create.assert_not_called()

    async def test_create_and_equivalent_retry(self):
        headers = self.auth(1) | {"Idempotency-Key": "same"}
        command = RunCommand.model_validate(BODY)
        for fresh, status, body in [
            (True, 202, BODY),
            (False, 200, dict(reversed(list(BODY.items())))),
        ]:
            self.store.create.return_value = (self.run_id, fresh)
            response = await self.client.post("/v1/runs", headers=headers, json=body)
            self.assertEqual(response.status_code, status)
            self.assertEqual(response.json(), {"run_id": str(self.run_id)})
            self.store.create.assert_called_with(
                "B", "same", command, UUID(response.headers["X-Request-ID"])
            )
            self.assertEqual(RunCommand.model_validate(body).fingerprint(), command.fingerprint())
        self.store.create.side_effect = Fault(409, "KEY_CONFLICT")
        self.check_error(await self.client.post("/v1/runs", headers=headers, json=BODY), 409)

    async def test_visibility_and_unpublished_states(self):
        for state in ("QUEUED", "RUNNING", "RETRY_WAIT", "FAILED"):
            self.store.run.return_value = Run(run_id=self.run_id, state=state)
            for suffix in ("/cases", "/cases/B"):
                self.check_error(
                    await self.client.get(self.path + suffix, headers=self.auth(2)), 409
                )
            self.store.run.assert_called_with("A", self.run_id)
        self.store.run.side_effect = Fault(404, "NOT_FOUND")
        self.check_error(
            await self.client.get(self.path + "/cases?cursor=unknown", headers=self.auth(1)), 404
        )
        self.store.decisions.assert_not_called()
        self.store.decision.assert_not_called()

    async def test_signed_pages(self):
        self.store.run.return_value = Run(run_id=self.run_id, state="SUCCEEDED")
        self.store.decisions.return_value = [
            Decision(
                case_id=i,
                state="BLOCK",
                reason="INVOICE_BEFORE_RECEIPT",
                delta_hours=d,
                timeline=[],
            )
            for i, d in (("B", 72), ("J", 2.5))
        ]
        url = self.path + "/cases"
        for query in ("limit=0", "limit=101", "status=unknown", "cursor=", "cursor=ñ"):
            self.check_error(await self.client.get(url + "?" + query, headers=self.auth()), 422)
        reply = await self.client.get(url + "?limit=1&status=BLOCK", headers=self.auth())
        self.assertEqual(len(reply.json()["items"]), 1)
        self.store.decisions.assert_called_once_with("A", self.run_id, "BLOCK", "", 2)
        token = reply.json()["next_cursor"]
        for path, user, status, cursor in [
            (url, 0, "REVIEW", token),
            (url, 1, "BLOCK", token),
            (f"/v1/runs/{uuid4()}/cases", 0, "BLOCK", token),
            (url, 0, "BLOCK", token + "a"),
        ]:
            reply = await self.client.get(
                path, headers=self.auth(user), params={"status": status, "cursor": cursor}
            )
            self.check_error(reply, 422)
        self.store.decisions.return_value = self.store.decisions.return_value[1:]
        reply = await self.client.get(url + "?status=BLOCK&cursor=" + token, headers=self.auth(2))
        self.store.decisions.assert_called_with("A", self.run_id, "BLOCK", "B", 51)
        self.assertIsNone(reply.json()["next_cursor"])
