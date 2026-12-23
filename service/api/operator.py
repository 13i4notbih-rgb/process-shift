"""Serve only a fixed list of local, token-free assets outside the v1 contract."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, RedirectResponse

ROOT = Path(__file__).resolve().parents[2] / "ui/web"
HISTORY = ROOT.parent / "history"
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
router = APIRouter(include_in_schema=False)


@router.get("/operator")
async def directory():
    return RedirectResponse("/operator/")


@router.get("/operator/")
@router.get("/operator/index.html")
async def index():
    return FileResponse(ROOT / "index.html", media_type="text/html", headers=HEADERS)


@router.get("/operator/app.js")
async def script():
    return FileResponse(ROOT / "app.js", media_type="text/javascript", headers=HEADERS)


@router.get("/operator/styles.css")
async def stylesheet():
    return FileResponse(ROOT / "styles.css", media_type="text/css", headers=HEADERS)


@router.get("/operator/history.js")
async def history_script():
    return FileResponse(HISTORY / "history.js", media_type="text/javascript", headers=HEADERS)


@router.get("/operator/history.css")
async def history_stylesheet():
    return FileResponse(HISTORY / "history.css", media_type="text/css", headers=HEADERS)
