"""Serve published listings, re-encoded photos and the public audit.

Run with: uv run python -m shilpsaathi.web.app
"""

import base64
import os
from datetime import UTC, datetime
from pathlib import Path

import qrcode
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from qrcode.image.svg import SvgPathFillImage

from shilpsaathi.config import DEFAULT_MEDIA_DIR, Config, database_path, media_path, public_url
from shilpsaathi.gate.db import open_database
from shilpsaathi.gate.service import Gate, Refusal
from shilpsaathi.web.photos import public_jpeg

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = Jinja2Templates(directory=Path(__file__).with_name("templates"))
STATIC = Path(__file__).with_name("static")
# SQLite cannot hold a larger ID.
MAX_ID = 2**63 - 1


def _number(value: str) -> int:
    digits = value.lstrip("0")
    if value.isascii() and value.isdigit() and 0 < len(digits) <= 19:
        number = int(digits)
        if number <= MAX_ID:
            return number
    raise HTTPException(status_code=404)


def _utc_time(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def create_app(
    gate: Gate,
    *,
    media_dir: Path = DEFAULT_MEDIA_DIR,
    public_base_url: str = Config.public_base_url,
    demo: bool = False,
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def published(listing_id: int):
        content = gate.published_content(listing_id)
        if content is None:
            raise HTTPException(status_code=404, detail="No published listing here.")
        return content

    @app.get("/p/{listing_id}", response_class=HTMLResponse)
    def listing_page(request: Request, listing_id: str):
        number = _number(listing_id)
        content = published(number)
        path = f"/p/{number}"
        qr = qrcode.make(f"{public_base_url.rstrip('/')}{path}", image_factory=SvgPathFillImage)
        return TEMPLATES.TemplateResponse(
            request,
            "listing.html",
            {"listing": content, "path": path, "demo": demo,
             "qr": base64.b64encode(qr.to_string()).decode("ascii")},
        )

    @app.get("/p/{listing_id}/photo/{n}")
    def photo(listing_id: str, n: str):
        content = published(_number(listing_id))
        index = _number(n) - 1
        jpeg = public_jpeg(media_dir, content.photos[index]) if index < len(content.photos) else None
        if jpeg is None:
            raise HTTPException(status_code=404, detail="No published photo here.")
        return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/p/{listing_id}/audit", response_class=HTMLResponse)
    def audit(request: Request, listing_id: str):
        number = _number(listing_id)
        published(number)
        events = []
        for event in gate.audit(number):
            if event.actor == "gate":
                actor = "Gate"
            elif event.action == f"refused:{Refusal.NOT_OWNER}":
                actor = "Other user"
            else:
                actor = "Artisan"
            events.append((event.version, event.action, actor, _utc_time(event.at)))
        return TEMPLATES.TemplateResponse(
            request,
            "audit.html",
            {"path": f"/p/{number}", "events": events,
             "versions": gate.audit_versions(number), "utc_time": _utc_time},
        )

    return app


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    engine = open_database(PROJECT_ROOT / database_path(os.environ))
    # The pages only read, so the approval time limit is never used here.
    app = create_app(
        Gate(engine, ttl_seconds=0),
        media_dir=PROJECT_ROOT / media_path(os.environ),
        public_base_url=public_url(os.environ),
    )
    uvicorn.run(app, host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
