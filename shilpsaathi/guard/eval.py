"""Evaluate the guard on the synthetic planted errors and clean controls."""

import json
from pathlib import Path

from shilpsaathi.gate.content import ListingContent
from shilpsaathi.guard import Evidence, check_listing

_DATASET = Path(__file__).resolve().parents[2] / "eval" / "planted_errors.json"


def _blocked(case: dict) -> bool:
    content = ListingContent.from_canonical(json.dumps(case["listing"], ensure_ascii=False))
    evidence = Evidence(case["transcript"], tuple(case.get("confirmed_attributes", ())))
    return not check_listing(content, evidence).passed


def evaluate() -> tuple[int, int, int, int]:
    """Return counts for caught errors, all errors, blocked controls and all controls."""
    data = json.loads(_DATASET.read_text(encoding="utf-8"))
    planted, controls = data["planted"], data["controls"]
    return sum(map(_blocked, planted)), len(planted), sum(map(_blocked, controls)), len(controls)


def main() -> None:
    caught, planted, blocked, controls = evaluate()
    print(f"Catch rate: {caught}/{planted} ({caught / planted:.0%})")
    print(f"False-positive rate: {blocked}/{controls} ({blocked / controls:.0%})")


if __name__ == "__main__":
    main()
