"""Only the server maps identities to demo companies. No user-supplied scope."""

import hashlib
import hmac
from dataclasses import dataclass
from uuid import UUID

from fastapi.security import HTTPBearer
from starlette.requests import HTTPConnection

from service.contracts.models import Fault, Status, Tenant


@dataclass(frozen=True)
class Principal:
    tenant: Tenant
    analyst: bool


class Identities(HTTPBearer):
    def __init__(self, a: str, b: str, viewer: str):
        super().__init__(auto_error=False, scheme_name="HTTPBearer")
        tokens = (a, b, viewer)
        if len(set(tokens)) != 3 or not all(
            t and t.isascii() and t.isprintable() and " " not in t for t in tokens
        ):
            raise ValueError("Three distinct demo tokens required")
        self._tokens = tuple(t.encode() for t in tokens)
        self._key = hashlib.sha256(b"cursor-v1\0" + b"\0".join(self._tokens)).digest()

    async def __call__(self, request: HTTPConnection):
        if hasattr(request.state, "user"):
            return  # The command guard authenticates before JSON decoding.
        auth = await super().__call__(request)
        if auth is None or len(request.headers.getlist("authorization")) != 1:
            raise Fault(401, "UNAUTHORIZED")
        matches = [hmac.compare_digest(t, auth.credentials.encode()) for t in self._tokens]
        if not any(matches):
            raise Fault(401, "UNAUTHORIZED")
        request.state.user = Principal("B" if matches[1] else "A", not matches[2])
        if request.scope.get("method") == "POST" and not request.state.user.analyst:
            raise Fault(403, "FORBIDDEN")

    def mac(self, text: str) -> str:
        return hmac.digest(self._key, text.encode(), "sha256").hex()

    def sign(self, tenant: Tenant, run_id: UUID, status: Status | None, last: str) -> str:
        data = f"{tenant}/{run_id}/{status}/{last}".encode()
        return last + "." + hmac.digest(self._key, data, "sha256").hex()

    def after(self, tenant: Tenant, run_id: UUID, status: Status | None, cursor: str) -> str:
        last = cursor.partition(".")[0]
        if not cursor.isascii() or not hmac.compare_digest(
            self.sign(tenant, run_id, status, last), cursor
        ):
            raise Fault(422, "INVALID_CURSOR")
        return last
