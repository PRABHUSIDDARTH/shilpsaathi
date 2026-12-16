"""Run an offline demo with a fictional maker and real approval records."""

import argparse
from dataclasses import asdict, dataclass
from pathlib import Path
from secrets import randbits
from threading import Lock

import uvicorn
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from shilpsaathi.agents import build_story
from shilpsaathi.gate.content import ARTISAN_STATED, Claim, ListingContent
from shilpsaathi.gate.db import open_database
from shilpsaathi.gate.service import Gate, Outcome, State
from shilpsaathi.guard import Evidence
from shilpsaathi.media import store_media
from shilpsaathi.pricing import cost_floor, quote
from shilpsaathi.web.app import PROJECT_ROOT, STATIC, TEMPLATES, create_app

@dataclass(frozen=True)
class Product:
    maker: str
    title: str
    craft: str
    material: str
    size_cm: int
    material_inr: int
    hours: int
    first_claim: str
    second_claim: str
    image: str
    audio: str

    @property
    def claims(self):
        return tuple(
            Claim(text, ARTISAN_STATED, text.rstrip("."))
            for text in (self.first_claim, self.second_claim)
        )

    @property
    def transcript(self):
        return (f"Hello, I'm {self.maker}. {build_story(self.claims)} "
                f"It took {self.hours} hours and the {self.material} cost {self.material_inr} rupees.")

    @property
    def corrected_hours(self):
        return self.hours + 1

    @property
    def correction(self):
        return f"Correction: it took {self.corrected_hours} hours to make this item."


PRODUCTS = {
    "basket": Product(
        "Meena", "Palm-leaf basket", "basket", "leaves", 30, 120, 6,
        "I weave baskets from palm leaves.", "This basket is 30 cm wide.",
        "sample-basket.jpg", "sample-note.mp3",
    ),
    "saree": Product(
        "Kavitha", "Handloom cotton saree", "saree", "cotton", 115, 380, 12,
        "I weave cotton sarees on a handloom.", "This saree is dyed indigo.",
        "sample-saree.jpg", "sample-saree.mp3",
    ),
    "pots": Product(
        "Lakshmi", "Terracotta planter", "planter", "clay", 18, 90, 3,
        "I shape pots from red clay.", "This planter has a drainage hole.",
        "sample-pots.jpg", "sample-pots.mp3",
    ),
}
HOURLY_INR = 60
COOKIE = "shilpsaathi_demo_maker"
TTL_MINUTES = 20


class Decision(BaseModel):
    token: str = Field(min_length=22, max_length=22)


def create_demo_app(data_dir: Path, public_base_url: str):
    media_dir = data_dir / "media"
    photos = {
        product.title: store_media(media_dir, (STATIC / product.image).read_bytes(), "jpg")
        for product in PRODUCTS.values()
    }
    products_by_title = {product.title: product for product in PRODUCTS.values()}

    def select_product(key: str) -> Product:
        if key not in PRODUCTS:
            raise HTTPException(404, "This sample product does not exist.")
        return PRODUCTS[key]
    gate = Gate(open_database(data_dir / "demo.db"), ttl_seconds=TTL_MINUTES * 60)
    app = create_app(gate, media_dir=media_dir, public_base_url=public_base_url, demo=True)
    # Keep a tap and its edit or publish operation ordered within the demo process.
    decision_lock = Lock()

    def review(maker_id: int, product: Product, listing_id: int | None = None):
        edited = listing_id is not None
        hours = product.corrected_hours if edited else product.hours
        transcript = product.transcript
        if edited:
            transcript = f"{transcript}\n{product.correction}"
        floor = cost_floor(product.material_inr, hours, HOURLY_INR, overhead_inr=0)
        priced = quote((), product.craft, product.material, product.size_cm, floor)
        claims = product.claims
        content = ListingContent(
            maker_name=product.maker, title=product.title, story=build_story(claims),
            price_low_inr=priced.low_inr, price_high_inr=priced.high_inr,
            claims=claims, photos=(photos[product.title].sha256,), price_confidence=priced.confidence,
        )
        evidence = Evidence(transcript)
        version = (
            gate.draft(maker_id, content, evidence) if listing_id is None
            else gate.edit(listing_id, maker_id, content, evidence)
        )
        if gate.check(version.version_id) == State.BLOCKED:
            raise HTTPException(422, "The evidence check blocked this draft.")
        buttons = gate.send_for_approval(version.version_id)
        return {
            "outcome": "pending", "version": version.version,
            "path": f"/p/{version.listing_id}", "buttons": asdict(buttons),
            "hours": hours, "price": priced.low_inr, "claims": [asdict(claim) for claim in claims],
        }

    def maker(request: Request) -> int:
        value = request.cookies.get(COOKIE, "")
        if value.isascii() and value.isdigit() and len(value) <= 19:
            number = int(value)
            if 0 < number < 2**63:
                return number
        raise HTTPException(403, "Open the demo page again to start a new session.")

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, product: str = "basket"):
        response = TEMPLATES.TemplateResponse(
            request, "demo.html",
            {"product": select_product(product), "products": PRODUCTS, "selected": product,
             "hourly": HOURLY_INR, "ttl": TTL_MINUTES},
            headers={"Cache-Control": "no-store"},
        )
        try:
            maker(request)
        except HTTPException:
            response.set_cookie(
                COOKIE, str(randbits(62) + 2**62), httponly=True, samesite="strict",
                secure=request.url.scheme == "https",
            )
        return response

    @app.post("/demo/draft")
    def draft(request: Request, product: str = "basket"):
        return review(maker(request), select_product(product))

    @app.post("/demo/decision")
    def decide(request: Request, decision: Decision):
        maker_id = maker(request)
        with decision_lock:
            result = gate.tap(decision.token, maker_id)
            if result.outcome == Outcome.REFUSED:
                reason = result.refusal.replace("_", " ")
                raise HTTPException(409, f"The approval gate declined this action ({reason}).")
            if result.outcome == Outcome.EDIT_REQUESTED:
                return review(maker_id, products_by_title[result.previous_title], result.listing_id)
            if result.outcome == Outcome.REJECTED:
                return {"outcome": "rejected", "path": f"/p/{result.listing_id}"}
            listing_id = gate.commit(result.version_id, result.approval_id)
            return {"outcome": "published", "path": f"/p/{listing_id}"}

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--public-base-url", help="Base URL encoded in the listing's QR code")
    options = parser.parse_args()
    base_url = options.public_base_url or f"http://127.0.0.1:{options.port}"
    app = create_demo_app(PROJECT_ROOT / "var" / "demo", base_url)
    uvicorn.run(app, host="127.0.0.1", port=options.port)


if __name__ == "__main__":
    main()
