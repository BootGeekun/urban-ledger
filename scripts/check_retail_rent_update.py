"""Check e-Stat's official retail rent revision without downloading price data."""

import argparse
import json
from pathlib import Path

from fetch_retail_rent import ROOT, read_current, read_metadata, revision_changed
from source_update_errors import TRANSPORT_ERRORS, fail, source_transport, validate_source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=ROOT, help="Location of the retained archive")
    args = parser.parse_args()
    try:
        previous = read_current(args.raw_dir)
        with source_transport(), validate_source():
            metadata = read_metadata()
            changed = revision_changed(previous, metadata)
    except (OSError, KeyError, TypeError, ValueError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)
    fields = {key: metadata[key] for key in ("revision", "latest_month", "published_at")}
    if "updated_at" in metadata:
        fields["updated_at"] = metadata["updated_at"]
    print(json.dumps({"changed": changed, **fields}))


if __name__ == "__main__":
    main()
