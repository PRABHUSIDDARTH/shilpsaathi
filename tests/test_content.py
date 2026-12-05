from dataclasses import replace

import pytest
from gate_helpers import CONTENT, changed

from shilpsaathi.gate.content import (
    ARTISAN_STATED,
    IMAGE_OBSERVED,
    Claim,
    CompCitation,
    ListingContent,
    content_hash,
)

# Synthetic values, for tests only.
CLAIM = Claim("I weave at home.", ARTISAN_STATED, "weave at home")
COMP = CompCitation(
    450, "https://example.com/item", "2026-01-02", "https://example.com/archived"
)
PHOTO = "0123456789abcdef" * 4
FULL = changed(
    claims=(CLAIM, Claim("It is round.", IMAGE_OBSERVED, "round")),
    comps=(COMP,),
    photos=(PHOTO,),
    price_confidence="ok",
)


def test_round_trip_keeps_nested_tuples():
    loaded = ListingContent.from_canonical(FULL.canonical())
    assert loaded == FULL
    assert type(loaded.claims) is tuple and type(loaded.claims[0]) is Claim
    assert type(loaded.comps) is tuple and type(loaded.comps[0]) is CompCitation
    assert type(loaded.photos) is tuple
    assert loaded.canonical() == FULL.canonical()


def test_old_snapshot_loads_with_defaults():
    old = (
        '{"maker_name":"Test Maker","price_high_inr":550,"price_low_inr":400,'
        '"story":"I weave these at home.","title":"Palm-leaf basket"}'
    )
    loaded = ListingContent.from_canonical(old)
    assert loaded == CONTENT
    assert (loaded.claims, loaded.comps, loaded.photos) == ((), (), ())
    assert loaded.price_confidence == "demo"


@pytest.mark.parametrize(
    "fields",
    [
        {"claims": (replace(CLAIM, text="I weave."), FULL.claims[1])},
        {"claims": (replace(CLAIM, source=IMAGE_OBSERVED), FULL.claims[1])},
        {"claims": (replace(CLAIM, evidence="weave"), FULL.claims[1])},
        {"comps": (replace(COMP, price_inr=451),)},
        {"comps": (replace(COMP, source_url="https://example.com/other"),)},
        {"comps": (replace(COMP, observed_at="2026-01-03"),)},
        {"comps": (replace(COMP, archived_url="https://example.com/other"),)},
        {"photos": ("f" * 64,)},
    ],
)
def test_any_nested_edit_changes_the_hash(fields):
    assert content_hash(replace(FULL, **fields).canonical()) != content_hash(FULL.canonical())


@pytest.mark.parametrize(
    "fields",
    [
        {"price_confidence": "high"},
        {"photos": ("a" * 63,)},
        {"photos": ("A" * 64,)},
        {"photos": ("g" * 64,)},
        {"photos": ("a" * 64 + "\n",)},
        {"photos": (None,)},
        {"photos": [PHOTO]},
        {"claims": [CLAIM]},
        {"claims": ("not a claim",)},
        {"comps": [COMP]},
        {"comps": (CLAIM,)},
    ],
)
def test_bad_listing_fields_are_refused(fields):
    with pytest.raises(ValueError):
        changed(**fields)


@pytest.mark.parametrize(
    "fields",
    [{"text": " "}, {"text": None}, {"source": "MODEL_GUESSED"}, {"evidence": None}],
)
def test_bad_claims_are_refused(fields):
    with pytest.raises(ValueError):
        replace(CLAIM, **fields)


def test_blank_evidence_is_left_for_the_guard_to_report():
    assert replace(CLAIM, evidence="").evidence == ""


@pytest.mark.parametrize(
    "fields",
    [
        {"price_inr": 0},
        {"price_inr": -1},
        {"price_inr": True},
        {"price_inr": 450.0},
        {"source_url": ""},
        {"observed_at": None},
        {"archived_url": " "},
    ],
)
def test_bad_citations_are_refused(fields):
    with pytest.raises(ValueError):
        replace(COMP, **fields)


def test_equal_low_and_high_price_is_allowed():
    assert changed(price_low_inr=400, price_high_inr=400).price_high_inr == 400
