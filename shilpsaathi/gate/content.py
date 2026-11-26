"""What the artisan approves, and how it is hashed."""

import hashlib
import json
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class ListingContent:
    """Every field shown on the public page. A new field is covered by the hash automatically."""

    maker_name: str
    title: str
    story: str
    price_low_inr: int
    price_high_inr: int

    def __post_init__(self):
        for name in ("maker_name", "title", "story"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty text")
        low, high = self.price_low_inr, self.price_high_inr
        if not (type(low) is int and type(high) is int and 0 <= low <= high):
            raise ValueError("prices must be whole rupees with 0 <= low <= high")

    def canonical(self) -> str:
        """One fixed JSON form, so that equal content always has an equal hash."""
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @classmethod
    def from_canonical(cls, text: str) -> "ListingContent":
        return cls(**json.loads(text))


def content_hash(canonical: str) -> str:
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
