"""Validate verified comparables and calculate price bands."""

import csv
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from math import ceil
from pathlib import Path
from urllib.parse import urlsplit

from shilpsaathi.gate.content import CompCitation

_COLUMNS = (
    "craft", "material", "size_cm", "price_inr", "source_url", "observed_at",
    "archived_url", "collected_by", "verified_by", "verified_at",
)
_REQUIRED = ("verified_by", "verified_at", "archived_url", "source_url", "observed_at")


@dataclass(frozen=True)
class Comp:
    craft: str
    material: str
    size_cm: Decimal
    price_inr: int
    source_url: str
    observed_at: str
    archived_url: str
    collected_by: str
    verified_by: str
    verified_at: str


@dataclass(frozen=True)
class RefusedRow:
    row_number: int
    reason: str


@dataclass(frozen=True)
class LoadResult:
    comps: tuple[Comp, ...]
    refused: tuple[RefusedRow, ...]


@dataclass(frozen=True)
class Quote:
    floor_inr: int
    low_inr: int
    high_inr: int
    recommended_inr: int | None
    confidence: str
    matched: int
    citations: tuple[CompCitation, ...]
    below_cost: bool = False


def _http_url(value: str) -> bool:
    try:
        parts = urlsplit(value)
        # Reading port also checks its format and range.
        return (
            parts.scheme in ("http", "https")
            and bool(parts.hostname)
            and not any(char.isspace() or ord(char) < 32 for char in value)
            and (parts.port is None or parts.port > 0)
        )
    except ValueError:
        return False


def _match_form(text: str) -> str:
    """Case, hyphens, punctuation and extra spaces do not matter. Vowel signs (marks) stay."""
    text = unicodedata.normalize("NFKC", text).casefold()
    kept = "".join(
        char if char.isalnum() or unicodedata.category(char).startswith("M") else " "
        for char in text
    )
    return " ".join(kept.split())


def _parse_comp(row: dict[str, str]) -> Comp:
    for field in _REQUIRED:
        if not row[field]:
            raise ValueError(f"{field} is required")

    price = row["price_inr"]
    if not re.fullmatch(r"\+?\d+", price) or int(price) <= 0:
        raise ValueError("price_inr must be a positive integer")
    try:
        size = Decimal(row["size_cm"])
    except InvalidOperation:
        raise ValueError("size_cm must be a positive number") from None
    if not size.is_finite() or size <= 0:
        raise ValueError("size_cm must be a positive number")

    for field in ("source_url", "archived_url"):
        if not _http_url(row[field]):
            raise ValueError(f"{field} must be an HTTP(S) URL")
    for field in ("observed_at", "verified_at"):
        try:
            # fromisoformat accepts any separator between the date and time.
            date.fromisoformat(re.split(r"[Tt ]", row[field], maxsplit=1)[0])
            datetime.fromisoformat(row[field])
        except ValueError:
            raise ValueError(f"{field} must be an ISO date or timestamp") from None

    return Comp(**(row | {"size_cm": size, "price_inr": int(price)}))


def load_comps(path: str | Path) -> LoadResult:
    """Read comparable rows and report refusals with their starting line numbers."""
    comps = []
    refused = []
    seen = {}  # source_url -> row number of the accepted row
    with Path(path).open(encoding="utf-8-sig", newline="") as file:
        reader = csv.reader(file, strict=True)
        try:
            header = next(reader, [])
        except csv.Error:
            return LoadResult((), (RefusedRow(1, "malformed CSV header"),))
        if sorted(header) != sorted(_COLUMNS):
            return LoadResult((), (RefusedRow(1, "expected the comparables CSV columns"),))

        while True:
            row_number = reader.line_num + 1
            try:
                values = next(reader)
            except StopIteration:
                break
            except csv.Error:
                refused.append(RefusedRow(row_number, "malformed CSV row"))
                continue
            if not values:
                continue
            if len(values) != len(header):
                refused.append(RefusedRow(row_number, "wrong number of columns"))
                continue
            try:
                comp = _parse_comp(dict(zip(header, (value.strip() for value in values))))
            except ValueError as error:
                refused.append(RefusedRow(row_number, str(error)))
                continue
            if comp.source_url in seen:
                refused.append(RefusedRow(
                    row_number, f"source_url repeats row {seen[comp.source_url]}"))
                continue
            seen[comp.source_url] = row_number
            comps.append(comp)
    return LoadResult(tuple(comps), tuple(refused))


def cost_floor(
    material_cost_inr: float, hours: float, labour_rate_inr: float, overhead_inr: float
) -> int:
    material, duration, rate, overhead = (
        Fraction(str(value)) for value in (material_cost_inr, hours, labour_rate_inr, overhead_inr)
    )
    if min(material, duration, rate, overhead) < 0:
        raise ValueError("cost floor inputs must be non-negative")
    return ceil(material + duration * rate + overhead)


def _observed_time(comp: Comp) -> timedelta:
    observed = datetime.fromisoformat(comp.observed_at)
    return observed.replace(tzinfo=None) - datetime.min - (observed.utcoffset() or timedelta())


def _quartile(prices: list[int], quarter: int) -> int:
    index, remainder = divmod((len(prices) - 1) * quarter, 4)
    return round(Fraction(prices[index] * (4 - remainder) + prices[index + 1] * remainder, 4))


def quote(
    comps: Iterable[Comp], craft: str, material: str, size_cm: float,
    floor_inr: int, min_margin: float = 0.15,
) -> Quote:
    craft, material = _match_form(craft), _match_form(material)
    target_size = Fraction(str(size_cm))
    tolerance = target_size / 5
    matches = []
    for comp in comps:
        if _match_form(comp.craft) == craft and _match_form(comp.material) == material:
            distance = abs(Fraction(comp.size_cm) - target_size)
            if distance <= tolerance:
                matches.append((distance, comp))

    matches.sort(key=lambda match: (match[0], -_observed_time(match[1])))
    citations = tuple(
        CompCitation(comp.price_inr, comp.source_url, comp.observed_at, comp.archived_url)
        for _, comp in matches[:3]
    )
    matched = len(matches)
    if matched < 8:
        return Quote(floor_inr, floor_inr, floor_inr, None, "low", matched, citations)

    prices = sorted(comp.price_inr for _, comp in matches)
    low, high = _quartile(prices, 1), _quartile(prices, 3)
    midpoint = round(Fraction(low + high, 2))
    with_margin = ceil(floor_inr * (1 + Fraction(str(min_margin))))
    return Quote(floor_inr, low, high, max(midpoint, with_margin), "ok", matched, citations, high < floor_inr)
