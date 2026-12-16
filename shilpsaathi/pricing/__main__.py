"""Validate a comparables CSV from the command line."""

import argparse

from shilpsaathi.pricing import load_comps


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path")
    args = parser.parse_args()
    try:
        result = load_comps(args.path)
    except (OSError, UnicodeError) as error:
        parser.exit(1, f"Could not read comparables CSV: {error}\n")
    print(f"{len(result.comps)} accepted, {len(result.refused)} refused")
    for comp in result.comps:
        print(f"accepted {comp.craft}, {comp.material}, {comp.size_cm} cm, INR {comp.price_inr}")
    for row in result.refused:
        print(f"refused row {row.row_number}: {row.reason}")
    return int(bool(result.refused))


if __name__ == "__main__":
    raise SystemExit(main())
