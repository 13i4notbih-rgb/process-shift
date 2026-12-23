"""HTTP boundary. Input validation, authentication and keyset pagination."""

import json
import logging
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from service.api.auth import Identities
from service.api.operator import router as operator
from service.contracts.models import (
    DEMO,
    ApiStore,
    Audit,
    Created,
    Datasets,
    Decision,
    Error,
    Fault,
    Page,
    Ready,
    Run,
    RunCommand,
    Status,
    Unavailable,
)
from service.history.api import build_history
from service.history.models import HistoryStore

logger = logging.getLogger(__name__)


def unambiguous(pairs):
    # A decoder that silently keeps the last value could turn two conflicting
    # confirmations into permission to run. Check nested objects as well.
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def errors(*statuses):
    return {status: {"model": Error} for status in statuses}


def error(request: Request, status: int, code: str) -> JSONResponse:
    return JSONResponse(
        {"code": code, "request_id": str(request.state.request_id)},
        status_code=status,
        headers={"WWW-Authenticate": "Bearer"} if status == 401 else {},
    )


def build(store: ApiStore, identities: Identities, history: HistoryStore | None = None) -> FastAPI:
    app = FastAPI(
        title="ProcessShift demo",
        version="1.0.0",
        redirect_slashes=False,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    app.include_router(operator)
    if history is not None:
        app.include_router(build_history(history, identities))
    protected = [Depends(identities)]
    reading = errors(401, 404, 422, 503)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request.state.request_id = uuid4()
        try:
            if request.method == "POST" and request.url.path == "/v1/runs":
                await identities(request)
                try:
                    json.loads((await request.body()).decode(), object_pairs_hook=unambiguous)
                except (ValueError, RecursionError) as exc:
                    raise Fault(422, "INVALID_REQUEST") from exc
            response = await call_next(request)
        except Fault as fault:
            response = error(request, fault.status, fault.code)
        except Exception as exc:  # noqa: BLE001 - sanitize unexpected failures at the HTTP boundary
            # Never include bodies, DSNs or authorization headers in diagnostics.
            logger.error("Request %s failed (%s)", request.state.request_id, type(exc).__name__)
            response = error(request, 500, "INTERNAL_ERROR")
        response.headers["X-Request-ID"] = str(request.state.request_id)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Fault)
    async def known(request, exc):
        return error(request, exc.status, exc.code)

    @app.exception_handler(Unavailable)
    async def unavailable(request, exc):
        return error(request, 503, "UNAVAILABLE")

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return error(request, 422, "INVALID_REQUEST")

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return error(
            request, exc.status_code, "NOT_FOUND" if exc.status_code == 404 else "HTTP_ERROR"
        )

    @app.get("/openapi.json", dependencies=protected, include_in_schema=False)
    def schema():
        return app.openapi()

    @app.get("/ready", responses=errors(503))
    def ready() -> Ready:
        if not store.ready():
            raise Unavailable()
        return Ready()

    @app.get("/v1/datasets", dependencies=protected, responses=errors(401))
    def datasets() -> Datasets:
        return Datasets(items=[DEMO])

    @app.post(
        "/v1/runs",
        dependencies=protected,
        status_code=202,
        responses={
            200: {"model": Created, "description": "Equivalent retry"},
            **errors(401, 403, 409, 422, 503),
        },
    )
    def create(
        request: Request,
        response: Response,
        command: RunCommand,
        key: Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[!-~]{1,128}$")],
    ) -> Created:
        if len(request.headers.getlist("idempotency-key")) != 1:
            raise Fault(422, "INVALID_REQUEST")
        run_id, fresh = store.create(
            request.state.user.tenant, key, command, request.state.request_id
        )
        response.status_code = 202 if fresh else 200
        return Created(run_id=run_id)

    @app.get(
        "/v1/runs/{run_id}",
        dependencies=protected,
        responses=reading,
        response_model_exclude_unset=True,
    )
    def run(request: Request, run_id: UUID) -> Run:
        return store.run(request.state.user.tenant, run_id)

    @app.get(
        "/v1/runs/{run_id}/cases",
        dependencies=protected,
        responses={**reading, **errors(409)},
        response_model_exclude_unset=True,
    )
    def cases(
        request: Request,
        run_id: UUID,
        status: Status | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=128)] = None,
    ) -> Page:
        tenant = request.state.user.tenant
        # Resolve visibility first, even for an invalid cursor. Published rows are immutable.
        if store.run(tenant, run_id).state != "SUCCEEDED":
            raise Fault(409, "NOT_PUBLISHED")
        after = "" if cursor is None else identities.after(tenant, run_id, status, cursor)
        rows = store.decisions(tenant, run_id, status, after, limit + 1)
        token = (
            identities.sign(tenant, run_id, status, rows[limit - 1].case_id)
            if len(rows) > limit
            else None
        )
        return Page(items=rows[:limit], next_cursor=token)

    @app.get(
        "/v1/runs/{run_id}/cases/{case_id}",
        dependencies=protected,
        responses={**reading, **errors(409)},
        response_model_exclude_unset=True,
    )
    def detail(request: Request, run_id: UUID, case_id: str) -> Decision:
        tenant = request.state.user.tenant
        if store.run(tenant, run_id).state != "SUCCEEDED":
            raise Fault(409, "NOT_PUBLISHED")
        if not case_id.isprintable():
            raise Fault(422, "INVALID_REQUEST")
        return store.decision(tenant, run_id, case_id)

    @app.get("/v1/runs/{run_id}/audit", dependencies=protected, responses=reading)
    def audit(request: Request, run_id: UUID) -> Audit:
        return Audit(items=store.audit(request.state.user.tenant, run_id))

    return app
