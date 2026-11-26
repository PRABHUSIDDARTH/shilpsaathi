"""The public listing page shows only what the artisan approved and the gate committed."""

import pytest
from fastapi.testclient import TestClient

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
