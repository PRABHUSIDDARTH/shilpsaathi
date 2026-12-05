import csv
import subprocess
import sys
from pathlib import Path

import pytest

from shilpsaathi.gate.content import CompCitation
from shilpsaathi.pricing import cost_floor, load_comps, quote

ROOT = Path(__file__).resolve().parents[1]
COLUMNS = (
    "craft,material,size_cm,price_inr,source_url,observed_at,archived_url,"
    "collected_by,verified_by,verified_at"
)
# Synthetic comparables, used only in tests.
ROW = dict(zip(COLUMNS.split(","), (
    "Basketry", "Palm", "10.1", "100", "https://example.com/item", "2026-01-01",
    "https://example.com/archive", "Collector", "Verifier", "2026-01-02",
)))


def write_comps(tmp_path, rows):
    path = tmp_path / "comps.csv"
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=COLUMNS.split(","))
        writer.writeheader()
        # Each row gets its own listing URL unless the test sets one.
        writer.writerows(ROW | {"source_url": f"{ROW['source_url']}/{n}"} | row
                         for n, row in enumerate(rows))
    return path


def test_shipped_csv_contains_only_header():
    path = ROOT / "data" / "comps.csv"
    assert path.read_text(encoding="utf-8").splitlines() == [COLUMNS]
    assert load_comps(path).comps == load_comps(path).refused == ()


@pytest.mark.parametrize(("field", "value"), [
    ("verified_by", " "), ("verified_at", ""), ("archived_url", ""),
    ("source_url", ""), ("observed_at", ""), ("price_inr", "0"),
    ("price_inr", "-1"), ("price_inr", "1.5"), ("price_inr", "1_000"),
    ("size_cm", "0"), ("size_cm", "-1"), ("size_cm", "NaN"), ("size_cm", "inf"),
    ("source_url", "ftp://example.com"), ("archived_url", "https:///archive"),
    ("observed_at", "2026-02-30"), ("observed_at", "2026-01-01x09:00"),
    ("verified_at", "02/01/2026"),
])
def test_loader_refuses_invalid_rows(tmp_path, field, value):
    result = load_comps(write_comps(tmp_path, [{}, {field: value}]))
    assert len(result.comps) == len(result.refused) == 1
    assert result.refused[0].row_number == 3
    assert field in result.refused[0].reason


def test_cost_floor_rounds_up_without_float_drift():
    assert cost_floor(100, 1.25, 71, 10) == 199
    assert cost_floor(0.1, 0.2, 3, 0.3) == 1


@pytest.mark.parametrize("index", range(4))
def test_negative_cost_input_raises(index):
    inputs = [1] * 4
    inputs[index] = -0.01
    with pytest.raises(ValueError):
        cost_floor(*inputs)


def test_small_sample_matches_inclusive_bounds_and_ranks_citations(tmp_path):
    rows = [
        {"size_cm": "8.08", "price_inr": "80"},
        {"size_cm": "12.12", "price_inr": "120", "observed_at": "2026-01-03"},
        {"size_cm": "10.1", "price_inr": "101"},
        {"size_cm": "12.121"}, {"size_cm": "8.079"},
        {"material": "Wood"}, {"craft": "Pottery"},
    ]
    result = quote(load_comps(write_comps(tmp_path, rows)).comps, "BASKETRY", "palm", 10.1, 99)
    assert (result.confidence, result.matched) == ("low", 3)
    assert (result.floor_inr, result.low_inr, result.high_inr, result.recommended_inr) == (99, 99, 99, None)
    assert result.below_cost is False
    assert [c.price_inr for c in result.citations] == [101, 120, 80]
    assert result.citations[0] == CompCitation(
        101, f"{ROW['source_url']}/2", ROW["observed_at"], ROW["archived_url"]
    )


def test_full_sample_interpolates_and_preserves_market_band(tmp_path):
    rows = [{"price_inr": str(price)} for price in range(100, 173, 10)]
    comps = load_comps(write_comps(tmp_path, rows)).comps
    result = quote(comps, "Basketry", "Palm", 10.1, 180)
    assert (result.confidence, result.matched) == ("ok", 8)
    assert (result.low_inr, result.high_inr, result.recommended_inr) == (118, 152, 207)
    assert result.below_cost is True
    assert len(result.citations) == 3

    result = quote(comps, "Basketry", "Palm", 10.1, 152, min_margin=0.25)
    assert result.below_cost is False
    assert result.recommended_inr == 190
    assert quote(comps, "Basketry", "Palm", 10.1, 50).recommended_inr == 135


def test_citations_rank_iso_timestamps_by_instant(tmp_path):
    rows = [
        {"observed_at": "2026-01-03T00:30:00+02:00", "price_inr": "101"},
        {"observed_at": "2026-01-02T23:00:00Z", "price_inr": "102"},
    ]
    comps = load_comps(write_comps(tmp_path, rows)).comps
    assert [c.price_inr for c in quote(comps, "Basketry", "Palm", 10.1, 99).citations] == [102, 101]


def test_craft_and_material_match_ignoring_hyphens_punctuation_and_spaces(tmp_path):
    rows = [{"craft": "Palm-leaf  basketry", "material": "Palm, leaf"}]
    comps = load_comps(write_comps(tmp_path, rows)).comps

    for craft, material in [("palm leaf basketry", "palm leaf"), ("PALM LEAF-BASKETRY", "palm-leaf"),
                            (" palm  leaf basketry. ", "palm leaf")]:
        assert quote(comps, craft, material, 10.1, 99).matched == 1
    assert quote(comps, "palmleaf basketry", "palm leaf", 10.1, 99).matched == 0


def test_tamil_craft_names_keep_their_vowel_signs(tmp_path):
    comps = load_comps(write_comps(tmp_path, [{"craft": "கூடை", "material": "பனை ஓலை"}])).comps

    assert quote(comps, "கூடை", "பனை-ஓலை", 10.1, 99).matched == 1
    assert quote(comps, "கூட", "பனை ஓலை", 10.1, 99).matched == 0


def test_a_repeated_source_url_is_refused(tmp_path):
    same = {"source_url": "https://example.com/item/7"}
    result = load_comps(write_comps(tmp_path, [same, {}, same]))

    assert len(result.comps) == 2 and len(result.refused) == 1
    assert result.refused[0].row_number == 4
    assert "source_url" in result.refused[0].reason and "row 2" in result.refused[0].reason


def test_pricing_cli_reports_rows_and_status(tmp_path):
    path = write_comps(tmp_path, [{}, {"verified_by": ""}])
    command = [sys.executable, "-m", "shilpsaathi.pricing"]
    result = subprocess.run([*command, str(path)], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 1
    assert "1 accepted" in result.stdout and "1 refused" in result.stdout
    assert "row 3" in result.stdout and "verified_by" in result.stdout
    assert subprocess.run([*command, str(ROOT / "data" / "comps.csv")], cwd=ROOT).returncode == 0
