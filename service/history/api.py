"""Read-only v2 routes. The v1 contract and its OpenAPI document stay untouched."""

import hmac
import re
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.openapi.utils import get_openapi

from service.api.auth import Identities
from service.contracts.models import Error, Fault
from service.history.models import (
    CURVE,
    HOUR_US,
    MAX_HOURS,
    WINDOWS,
    Curve,
    Gap,
    GapPage,
    HistoryCase,
    HistoryDatasets,
    HistoryStore,
    HistorySummary,
    public_id,
)

DatasetID = Annotated[str, Path(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")]
Hours = Annotated[int, Query(ge=0, le=MAX_HOURS)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]
CURSOR = re.compile(r"(\d{1,19})\.(\d{1,9})\.([0-9a-f]{64})")


def build_history(store: HistoryStore, identities: Identities) -> APIRouter:
    router = APIRouter(
        prefix="/v2",
        dependencies=[Depends(identities)],
        include_in_schema=False,
        responses={status: {"model": Error} for status in (401, 404, 422, 503)},
    )

    def seal(scope: tuple, gap_us: int, case_no: int) -> str:
        # A cursor is valid for one company, one import and one interval only.
        text = "/".join(map(str, ("history", *scope, gap_us, case_no)))
        return f"{gap_us}.{case_no}.{identities.mac(text)}"

    def unseal(scope: tuple, cursor: str) -> tuple[int, int]:
        match = CURSOR.fullmatch(cursor)
        if match is None:
            raise Fault(422, "INVALID_CURSOR")
        gap_us, case_no = int(match[1]), int(match[2])
        if not hmac.compare_digest(seal(scope, gap_us, case_no), cursor):
            raise Fault(422, "INVALID_CURSOR")
        return gap_us, case_no

    def page(
        tenant, dataset_id, limit, cursor, *, above=0, up_to=None, cleared_only=False
    ) -> GapPage:
        """Early items with above < gap <= up_to, longest gap first."""
        # Visibility first. A foreign dataset looks missing, even with a bad cursor.
        scope = (tenant, store.dataset(tenant, dataset_id).version, above, up_to, cleared_only)
        start = None if cursor is None else unseal(scope, cursor)
        rows = store.gaps(
            tenant,
            dataset_id,
            above * HOUR_US,
            None if up_to is None else up_to * HOUR_US,
            start,
            limit + 1,
            cleared_first=cleared_only,
        )
        return GapPage(
            items=[Gap(case_id=public_id(no), gap_us=gap) for gap, no in rows[:limit]],
            next_cursor=seal(scope, *rows[limit - 1]) if len(rows) > limit else None,
        )

    @router.get("/openapi.json")
    def schema():
        return get_openapi(
            title="ProcessShift history",
            version="2.0.0",
            routes=[r for r in documented.routes if r.path != "/v2/openapi.json"],
        )

    @router.get("/history")
    def datasets(request: Request) -> HistoryDatasets:
        return HistoryDatasets(items=store.datasets(request.state.user.tenant))

    @router.get("/history/{dataset_id}/summary")
    def summary(request: Request, dataset_id: DatasetID) -> HistorySummary:
        tenant = request.state.user.tenant
        stored = store.dataset(tenant, dataset_id)
        return HistorySummary(
            **stored.dataset.model_dump(),
            counts=stored.counts,
            cleared_before_receipt=stored.cleared_first,
            exception_reach=store.reach(tenant, dataset_id, WINDOWS),
            decidable=stored.counts.PASS + stored.counts.BLOCK,
            thresholds=store.windows(tenant, dataset_id, WINDOWS),
        )

    @router.get("/history/{dataset_id}/curve")
    def curve(request: Request, dataset_id: DatasetID) -> Curve:
        tenant = request.state.user.tenant
        store.dataset(tenant, dataset_id)
        return Curve(points=store.windows(tenant, dataset_id, CURVE))

    @router.get("/history/{dataset_id}/escalations")
    def escalations(
        request: Request,
        dataset_id: DatasetID,
        hours: Hours,
        limit: Limit = 50,
        cursor: Cursor = None,
    ) -> GapPage:
        """Items still without a receipt after waiting this many hours, longest first."""
        return page(request.state.user.tenant, dataset_id, limit, cursor, above=hours)

    @router.get("/history/{dataset_id}/received")
    def received(
        request: Request,
        dataset_id: DatasetID,
        after: Hours,
        hours: Hours,
        limit: Limit = 50,
        cursor: Cursor = None,
    ) -> GapPage:
        """Items whose receipt arrived in the interval (after, hours]."""
        if after >= hours:
            raise Fault(422, "INVALID_REQUEST")
        return page(request.state.user.tenant, dataset_id, limit, cursor, above=after, up_to=hours)

    @router.get("/history/{dataset_id}/cleared-first")
    def cleared_first(
        request: Request, dataset_id: DatasetID, limit: Limit = 50, cursor: Cursor = None
    ) -> GapPage:
        """Early invoices cleared before the goods receipt was recorded."""
        return page(request.state.user.tenant, dataset_id, limit, cursor, cleared_only=True)

    @router.get("/history/{dataset_id}/cases/{case_id}")
    def case(
        request: Request,
        dataset_id: DatasetID,
        case_id: Annotated[str, Path(pattern=r"^P\d{7,9}$")],
    ) -> HistoryCase:
        found = store.case(request.state.user.tenant, dataset_id, int(case_id[1:]))
        if found.case_id != case_id:  # One spelling per item, P00000001 is not P0000001
            raise Fault(404, "NOT_FOUND")
        return found

    documented = APIRouter()
    for route in router.routes:
        documented.add_api_route(
            route.path,
            route.endpoint,
            methods=route.methods,
            response_model=route.response_model,
            responses=route.responses,
        )
    return router
