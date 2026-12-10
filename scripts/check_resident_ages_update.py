"""Find new or corrected resident age workbooks in one e-Stat listing."""

import argparse
import json

import check_resident_registry_update as registry
from source_update_errors import TRANSPORT_ERRORS, fail


DATASET = "resident-ages"
RAW = registry.DATA / "raw" / DATASET
TITLE = "【総計】市区町村別年齢階級別人口"
TABLE = "04"
LISTING_URL = registry.listing_url(TITLE)
OBSERVATION = registry.OBSERVATION


def parse_listing(html, *, today=None):
    return registry.parse_listing(html, title=TITLE, table=TABLE, today=today)


def from_listing():
    return registry.from_listing(title=TITLE, table=TABLE)


def compare(manifest, baseline, observed):
    return registry.compare(manifest, baseline, observed, dataset=DATASET, url=LISTING_URL)


def check(raw=RAW, *, observe=from_listing):
    manifest = json.loads((raw / "manifest.json").read_bytes())
    baseline = json.loads((raw / OBSERVATION).read_bytes())
    return compare(manifest, baseline, observe())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        print(json.dumps(check(), ensure_ascii=False, sort_keys=True))
    except (OSError, KeyError, TypeError, ValueError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
