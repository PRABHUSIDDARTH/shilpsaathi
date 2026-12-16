"""What the artisan approves, and how it is hashed."""

import hashlib
import json
import re
from dataclasses import asdict, dataclass

ARTISAN_STATED = "ARTISAN_STATED"
IMAGE_OBSERVED = "IMAGE_OBSERVED"
PRICE_CONFIDENCE = ("demo", "low", "ok")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _require_text(item, *names: str) -> None:
    for name in names:
        value = getattr(item, name)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be non-empty text")


@dataclass(frozen=True)
class Claim:
    """One statement on the page and what it rests on. The guard judges the evidence."""

    text: str
    source: str
    evidence: str

    def __post_init__(self):
        _require_text(self, "text")
        if self.source not in (ARTISAN_STATED, IMAGE_OBSERVED):
            raise ValueError("source must be ARTISAN_STATED or IMAGE_OBSERVED")
        if not isinstance(self.evidence, str):
            raise ValueError("evidence must be text")


@dataclass(frozen=True)
class CompCitation:
    """A comparable price and where it was seen."""

    price_inr: int
    source_url: str
    observed_at: str
    archived_url: str

    def __post_init__(self):
        if not (type(self.price_inr) is int and self.price_inr > 0):
            raise ValueError("price_inr must be a positive whole number of rupees")
        _require_text(self, "source_url", "observed_at", "archived_url")


@dataclass(frozen=True)
class ListingContent:
    """Every field shown on the public page. A new field is covered by the hash automatically."""

    maker_name: str
    title: str
    story: str
    price_low_inr: int
    price_high_inr: int
    claims: tuple[Claim, ...] = ()
    comps: tuple[CompCitation, ...] = ()
    photos: tuple[str, ...] = ()  # sha256 of stored media
    price_confidence: str = "demo"

    def __post_init__(self):
        _require_text(self, "maker_name", "title", "story")
        low, high = self.price_low_inr, self.price_high_inr
        if not (type(low) is int and type(high) is int and 0 <= low <= high):
            raise ValueError("prices must be whole rupees with 0 <= low <= high")
        for name, kind in (("claims", Claim), ("comps", CompCitation), ("photos", str)):
            items = getattr(self, name)
            if type(items) is not tuple or not all(isinstance(i, kind) for i in items):
                raise ValueError(f"{name} must be a tuple of {kind.__name__}")
        if not all(_SHA256.fullmatch(photo) for photo in self.photos):
            raise ValueError("photos must be sha256 hex digests")
        if self.price_confidence not in PRICE_CONFIDENCE:
            raise ValueError("price_confidence must be demo, low or ok")

    def canonical(self) -> str:
        """One fixed JSON form, so that equal content always has an equal hash."""
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @classmethod
    def from_canonical(cls, text: str) -> "ListingContent":
        """Load a stored snapshot. Older ones lack the later fields, which keep their defaults."""
        data = json.loads(text)
        data["claims"] = tuple(Claim(**c) for c in data.get("claims", ()))
        data["comps"] = tuple(CompCitation(**c) for c in data.get("comps", ()))
        data["photos"] = tuple(data.get("photos", ()))
        return cls(**data)


def content_hash(canonical: str) -> str:
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
