"""Serves /p/{id}. A listing appears only after the gate has committed an approved version.

Run with: uv run python -m shilpsaathi.web.app
"""

import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from shilpsaathi.config import database_path
from shilpsaathi.gate.db import open_database
from shilpsaathi.gate.service import Gate

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = Jinja2Templates(directory=Path(__file__).with_name("templates"))
# SQLite cannot hold a larger ID.
MAX_ID = 2**63 - 1


def create_app(gate: Gate) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/p/{listing_id}", response_class=HTMLResponse)
    def listing_page(request: Request, listing_id: str):
        content = None
        if listing_id.isascii() and listing_id.isdigit() and int(listing_id) <= MAX_ID:
            content = gate.published_content(int(listing_id))
        if content is None:
            raise HTTPException(status_code=404, detail="No published listing here.")
        return TEMPLATES.TemplateResponse(request, "listing.html", {"listing": content})

    return app


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    engine = open_database(PROJECT_ROOT / database_path(os.environ))
    # The pages only read, so the approval time limit is never used here.
    app = create_app(Gate(engine, ttl_seconds=0))
    uvicorn.run(app, host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
