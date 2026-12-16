"""The public listing page shows only what the artisan approved and the gate committed."""

import base64
from io import BytesIO
from unittest.mock import patch
from xml.etree import ElementTree

import pytest
import qrcode
from fastapi.testclient import TestClient
from PIL import Image
from PIL.ExifTags import Base, GPS

from shilpsaathi.gate.content import ARTISAN_STATED, IMAGE_OBSERVED, Claim, CompCitation
from shilpsaathi.guard import Evidence
from shilpsaathi.media import store_media
from shilpsaathi.web.app import create_app

from gate_helpers import ARTISAN, CONTENT, TTL_SECONDS, Clock, changed, make_gate, pending, resend


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def gate(tmp_path, clock):
    return make_gate(tmp_path / "web.db", clock)


@pytest.fixture
def client(gate):
    return TestClient(create_app(gate))


def test_a_listing_is_404_at_every_step_before_commit(gate, client):
    version = gate.draft(ARTISAN, CONTENT)
    url = f"/p/{version.listing_id}"
    assert client.get(url).status_code == 404
    gate.check(version.version_id)
    assert client.get(url).status_code == 404
    buttons = gate.send_for_approval(version.version_id)
    assert client.get(url).status_code == 404
    tap = gate.tap(buttons.approve, ARTISAN)
    assert client.get(url).status_code == 404

    gate.commit(version.version_id, tap.approval_id)

    assert client.get(url).status_code == 200


@pytest.mark.parametrize("ending", ["rejected", "expired"])
def test_a_rejected_or_expired_listing_is_404(gate, client, clock, ending):
    version, buttons = pending(gate)
    if ending == "expired":
        clock.now += TTL_SECONDS
        gate.tap(buttons.approve, ARTISAN)
    else:
        gate.tap(buttons.reject, ARTISAN)

    assert client.get(f"/p/{version.listing_id}").status_code == 404


def test_the_page_shows_the_maker_story_price_and_demo_label(gate, client):
    version, buttons = pending(gate)
    gate.commit(version.version_id, gate.tap(buttons.approve, ARTISAN).approval_id)

    page = client.get(f"/p/{version.listing_id}").text

    for expected in ("Test Maker", "Palm-leaf basket", "I weave these at home.", "₹400", "₹550"):
        assert expected in page
    assert "Demo data" in page
    assert page.index("Test Maker") < page.index("<h2")  # the maker's name comes first
    assert str(ARTISAN) not in page


def test_the_page_never_shows_an_unapproved_edit(gate, client):
    version, buttons = pending(gate)
    gate.commit(version.version_id, gate.tap(buttons.approve, ARTISAN).approval_id)

    resend(gate, version.listing_id, changed(story="Not approved yet."))

    page = client.get(f"/p/{version.listing_id}").text
    assert "I weave these at home." in page and "Not approved yet." not in page


def test_listing_text_cannot_inject_markup(gate, client):
    version, buttons = pending(gate, changed(story="<script>alert(1)</script>"))
    gate.commit(version.version_id, gate.tap(buttons.approve, ARTISAN).approval_id)

    page = client.get(f"/p/{version.listing_id}").text

    assert "<script>" not in page and "&lt;script&gt;" in page


@pytest.mark.parametrize(
    "path", ["/p/999", "/p/0", "/p/-1", "/p/abc", "/p/" + "9" * 30, "/", "/docs", "/openapi.json"]
)
def test_other_addresses_are_404(client, path):
    assert client.get(path).status_code == 404


def test_the_site_is_read_only(client):
    assert client.post("/p/1").status_code == 405


@pytest.mark.parametrize("confidence", ["low", "ok"])
def test_prototype_page_shows_price_claim_trace_citations_and_public_qr(gate, confidence):
    # Synthetic claims and comparables for rendering only.
    content = changed(
        price_high_inr=400 if confidence == "low" else 550,
        price_confidence=confidence,
        story="I weave these at home. The basket is round.",
        claims=(
            Claim("I weave these at home.", ARTISAN_STATED, "weave these at home"),
            Claim("The basket is round.", IMAGE_OBSERVED, "round"),
        ),
        comps=(CompCitation(725, "https://example.test/source", "2026-12-01",
                           "https://example.test/archive"),),
    )
    version = gate.draft(ARTISAN, content, Evidence("I weave these at home.", ("round",)))
    gate.check(version.version_id)
    buttons = gate.send_for_approval(version.version_id)
    gate.commit(version.version_id, gate.tap(buttons.approve, ARTISAN).approval_id)

    client = TestClient(create_app(gate, public_base_url="https://public.example.test/"))
    path = f"/p/{version.listing_id}"
    with patch("qrcode.make", wraps=qrcode.make) as make:
        page = client.get(path).text

    assert make.call_args.args == (f"https://public.example.test{path}",)
    qr = page.split("data:image/svg+xml;base64,", 1)[1].split('"', 1)[0]
    assert ElementTree.fromstring(base64.b64decode(qr)).tag == "{http://www.w3.org/2000/svg}svg"
    assert "Prototype: test persona" in page and "Demo data" not in page
    assert 'href="' + path + '/audit"' in page
    for expected in (
        "Why this listing is trustworthy", "Artisan stated", "Image observed",
        "weave these at home", "round", "₹725", "2026-12-01",
        'href="https://example.test/source"', 'href="https://example.test/archive"',
    ):
        assert expected in page
    if confidence == "low":
        assert page.count("₹400") == 1
        assert "₹400 (cost floor, low confidence: not enough verified comparables)" in page
    else:
        assert "₹400 to ₹550" in page


def test_citation_urls_cannot_run_script(gate, client):
    content = changed(comps=(CompCitation(725, "javascript:alert(1)", "2026-12-01",
                                        "javascript:alert(2)"),))
    version, buttons = pending(gate, content)
    gate.commit(version.version_id, gate.tap(buttons.approve, ARTISAN).approval_id)

    page = client.get(f"/p/{version.listing_id}").text

    assert "₹725" in page
    assert 'href="javascript:' not in page


def test_only_approved_photos_are_served_as_oriented_metadata_free_jpegs(gate, tmp_path):
    # Synthetic JPEG with orientation and GPS metadata.
    original = BytesIO()
    image = Image.new("RGB", (2000, 1000), "red")
    image.paste("blue", (0, 500, 2000, 1000))
    exif = image.getexif()
    exif[Base.Orientation] = 6
    exif[Base.GPSInfo] = {
        GPS.GPSLatitudeRef: "N",
        GPS.GPSLatitude: (12, 10, 0),
        GPS.GPSLongitudeRef: "E",
        GPS.GPSLongitude: (79, 45, 0),
    }
    image.save(original, "JPEG", exif=exif)
    assert Image.open(original).getexif().get_ifd(Base.GPSInfo)
    media_dir = tmp_path / "media"
    approved_photo = store_media(media_dir, original.getvalue(), "jpg")
    unapproved_photo = store_media(media_dir, b"synthetic undecodable replacement", "jpg")
    version, buttons = pending(gate, changed(photos=(approved_photo.sha256,)))
    client = TestClient(create_app(gate, media_dir=media_dir))
    path = f"/p/{version.listing_id}"

    assert client.get(f"{path}/photo/1").status_code == 404
    gate.commit(version.version_id, gate.tap(buttons.approve, ARTISAN).approval_id)
    resend(gate, version.listing_id, changed(photos=(unapproved_photo.sha256, approved_photo.sha256)))

    assert f'src="{path}/photo/1"' in client.get(path).text
    response = client.get(f"{path}/photo/1")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    with Image.open(BytesIO(response.content)) as published:
        assert published.format == "JPEG"
        assert published.size == (800, 1600)
        assert not published.getexif()
        assert published.getpixel((100, 100))[2] > 240
        assert published.getpixel((700, 100))[0] > 240
    assert approved_photo.path.read_bytes() == original.getvalue()
    for index in ("0", "2", "-1", "invalid", "9" * 5000):
        assert client.get(f"{path}/photo/{index}").status_code == 404


@pytest.mark.parametrize(("mode", "fmt", "ext"), [
    ("RGBA", "PNG", "png"), ("LA", "PNG", "png"), ("P", "PNG", "png"), ("RGBA", "WEBP", "webp"),
])
def test_transparent_photos_are_flattened_onto_white(gate, tmp_path, mode, fmt, ext):
    # Synthetic image: left half fully transparent black, right half opaque black.
    image = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
    image.paste((0, 0, 0, 255), (20, 0, 40, 20))
    if mode == "LA":
        image = image.convert("LA")
    elif mode == "P":
        image = image.convert("P")
        image.info["transparency"] = image.getpixel((0, 0))
    original = BytesIO()
    image.save(original, fmt, lossless=True) if fmt == "WEBP" else image.save(original, fmt)
    stored = store_media(tmp_path, original.getvalue(), ext)
    version, buttons = pending(gate, changed(photos=(stored.sha256,)))
    gate.commit(version.version_id, gate.tap(buttons.approve, ARTISAN).approval_id)
    client = TestClient(create_app(gate, media_dir=tmp_path))

    response = client.get(f"/p/{version.listing_id}/photo/1")

    with Image.open(BytesIO(response.content)) as published:
        assert min(published.convert("RGB").getpixel((5, 10))) > 240
        assert max(published.convert("RGB").getpixel((35, 10))) < 15


def test_missing_or_undecodable_approved_photos_are_404(gate, tmp_path):
    corrupt = store_media(tmp_path, b"\xff\xd8\xffsynthetic corrupt JPEG", "jpg")
    version, buttons = pending(gate, changed(photos=(corrupt.sha256, "a" * 64)))
    gate.commit(version.version_id, gate.tap(buttons.approve, ARTISAN).approval_id)
    client = TestClient(create_app(gate, media_dir=tmp_path))

    for index in (1, 2):
        assert client.get(f"/p/{version.listing_id}/photo/{index}").status_code == 404


def test_heic_is_served_as_jpeg_and_must_match_its_approved_digest(gate, tmp_path):
    # Synthetic HEIC created locally with the registered Pillow plugin.
    original = BytesIO()
    Image.new("RGB", (48, 24), "green").save(original, "HEIF")
    stored = store_media(tmp_path, original.getvalue(), "heic")
    version, buttons = pending(gate, changed(photos=(stored.sha256,)))
    gate.commit(version.version_id, gate.tap(buttons.approve, ARTISAN).approval_id)
    client = TestClient(create_app(gate, media_dir=tmp_path))
    path = f"/p/{version.listing_id}/photo/1"

    response = client.get(path)

    assert response.status_code == 200
    with Image.open(BytesIO(response.content)) as published:
        assert published.format == "JPEG"
        assert published.size == (48, 24)
    replacement = BytesIO()
    Image.new("RGB", (48, 24), "yellow").save(replacement, "JPEG")
    stored.path.write_bytes(replacement.getvalue())
    assert client.get(path).status_code == 404


def test_audit_shows_events_and_all_published_approvals_without_actor_ids(gate, client, clock):
    # Long synthetic IDs avoid accidental matches against times in the page.
    maker, stranger = 867530900001, 867530900002
    first, buttons = pending(gate, artisan=maker)
    path = f"/p/{first.listing_id}/audit"

    assert client.get(path).status_code == 404
    gate.tap(buttons.approve, stranger)
    decision = gate.tap(buttons.approve, maker)
    assert client.get(path).status_code == 404
    clock.now += 60
    gate.commit(first.version_id, decision.approval_id)
    second, buttons = resend(gate, first.listing_id, changed(title="Second"), artisan=maker)
    clock.now += 60
    decision = gate.tap(buttons.approve, maker)
    clock.now += 60
    gate.commit(second.version_id, decision.approval_id)
    third, _ = resend(gate, first.listing_id, changed(title="Unpublished text"), artisan=maker)

    response = client.get(path)

    assert response.status_code == 200
    for expected in (
        "Version 1", "Version 2", "Version 3", "Approval time", "Content hash",
        "1970-01-12T13:46:40", "1970-01-12T13:48:40",
        first.content_hash, second.content_hash, "refused:not_owner", "committed",
        "Other user", "Artisan", "Gate",
    ):
        assert expected in response.text
    for private in (str(maker), str(stranger), third.content_hash, "Unpublished text"):
        assert private not in response.text
