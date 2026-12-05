"""Validate the release schemas, input/GT indexes and image files offline."""

import argparse
import json
from pathlib import Path

from jsonschema.exceptions import SchemaError, ValidationError

from benchmark_index_validation import validate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=Path(__file__).resolve().parent / "data", type=Path)
    parser.add_argument(
        "--indexes-only", action="store_true", help="Verify indexes without opening image files."
    )
    args = parser.parse_args()
    try:
        report = validate(args.data_dir, indexes_only=args.indexes_only)
    except (ValueError, OSError, KeyError, ValidationError, SchemaError) as exc:
        parser.exit(1, f"Validation failed: {getattr(exc, 'message', str(exc))}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
