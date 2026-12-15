"""Archive e-Stat's nationwide monthly retail price table for private rent."""

import argparse
import base64
from datetime import datetime, timedelta, timezone
import fcntl
import gzip
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from extract_retail_rent import PRICE, iso_month, read_table
from source_update_errors import (
    RetrySource, TRANSPORT_ERRORS, fail, is_transient, retry_after, source_transport, validate_source,
)


ROOT = Path(__file__).resolve().parents[1] / "data/raw/rent/retail-prices"
STAT_DATA_ID = "0003421913"
ITEM_CODE = "3001"
DB_ITEM_CODE = "03001"
BASE_URL = "https://www.e-stat.go.jp/dbview"
SOURCE_URL = f"{BASE_URL}?sid={STAT_DATA_ID}"
MODEL_URL = f"{BASE_URL}/api_get_model?sid={STAT_DATA_ID}"
TABLE_URL = f"{BASE_URL}/api_get_result?sid={STAT_DATA_ID}"
MINIMUM_FIRST_MONTH = "2000-01"
SAKAI_CODE = "27140"
RETRY_DELAYS = (1, 3)
JST = timezone(timedelta(hours=9))


def get_response(url, fields=None):
    request = Request(
        url,
        data=None if fields is None else urlencode(fields).encode("ascii"),
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept-Encoding": "gzip",
            "Referer": SOURCE_URL,
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    for delay in (*RETRY_DELAYS, None):
        try:
            with urlopen(request, timeout=60) as response:
                body = response.read()
                if response.headers.get("Content-Encoding") != "gzip":
                    return body
                try:
                    return gzip.decompress(body)
                except EOFError as error:
                    raise RetrySource("Incomplete compressed e-Stat response") from error
        except TRANSPORT_ERRORS as error:
            if delay is None or not is_transient(error) or retry_after(error):
                raise
            sleep(delay)


class MetadataParser(HTMLParser):
    """Read the viewer metadata and selectable axes without requesting price data."""

    def __init__(self):
        super().__init__()
        self.cells = []
        self.cell = None
        self.dates = {}
        self.axes = {str(number): [] for number in (1, 2, 4)}
        self.totals = {}

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.cells = []
        elif tag in ("th", "td"):
            self.cell = []
        elif tag == "option":
            attrs = dict(attrs)
            matter = attrs.get("data-matter_id")
            if matter in self.axes and "data-total" in attrs:
                if matter in self.totals:
                    raise ValueError(f"Duplicate e-Stat axis total: {matter}")
                self.totals[matter] = attrs["data-total"]
            elif matter in self.axes:
                self.axes[matter].append(attrs.get("data-code", ""))

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("th", "td") and self.cell is not None:
            self.cells.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and len(self.cells) >= 2:
            name, value = self.cells[:2]
            if name in ("公開年月日時分", "更新年月日時分"):
                if name in self.dates:
                    raise ValueError(f"Duplicate e-Stat date field: {name}")
                self.dates[name] = value


def month_range(codes):
    months = sorted(iso_month(code) for code in codes)
    if not months:
        raise ValueError("e-Stat monthly axis is empty")
    year, month = map(int, months[0].split("-"))
    for actual in months:
        if actual != f"{year:04d}-{month:02d}":
            raise ValueError(f"e-Stat monthly axis is missing or duplicates month {year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return months


def parse_metadata(body):
    page = body.decode("utf-8")
    identities = re.findall(r"\bvar\s+statDispId\s*=\s*['\"](\d+)['\"]", page)
    if identities != [STAT_DATA_ID]:
        raise ValueError("Unexpected e-Stat metadata table identity")
    parser = MetadataParser()
    parser.feed(page)
    parser.close()
    if parser.totals != {matter: str(len(options)) for matter, options in parser.axes.items()}:
        raise ValueError("e-Stat metadata differs from its stated axis totals; human review required")
    areas = parser.axes["1"]
    months = month_range(parser.axes["2"])
    if (DB_ITEM_CODE not in parser.axes["4"] or SAKAI_CODE not in areas
            or len(areas) != len(set(areas)) or not all(re.fullmatch(r"\d{5}", code) for code in areas)):
        raise ValueError("Unexpected e-Stat item or area metadata")
    if months[0] > MINIMUM_FIRST_MONTH:
        raise ValueError("e-Stat metadata is missing historical months; human review required")
    if "公開年月日時分" not in parser.dates:
        raise ValueError("Missing official e-Stat publication date")
    dates = {
        key: datetime.strptime(parser.dates[label], "%Y-%m-%d %H:%M").replace(tzinfo=JST)
        for key, label in (("published_at", "公開年月日時分"), ("updated_at", "更新年月日時分"))
        if label in parser.dates
    }
    latest_date = max(dates.values())
    if latest_date > datetime.now(JST):
        raise ValueError("e-Stat reports a future release timestamp; human review required")
    return {
        "url": SOURCE_URL,
        "revision": f"{months[-1]}-{latest_date:%Y%m%dT%H%M%S}JST",
        "first_month": months[0],
        "latest_month": months[-1],
        "month_count": len(months),
        "area_codes": sorted(areas),
        **{key: date.isoformat(timespec="seconds") for key, date in dates.items()},
    }


def read_metadata():
    with source_transport(), validate_source(gzip.BadGzipFile):
        return parse_metadata(get_response(SOURCE_URL))


def revision_changed(previous, metadata):
    (source,) = previous["sources"]
    if (metadata["latest_month"] < source["last_month"]
            or metadata["first_month"] > source["first_month"]
            or len(metadata["area_codes"]) < source["area_count"]):
        raise ValueError("e-Stat metadata lost retained month or area coverage; human review required")
    baseline = previous.get("source_metadata")
    if baseline is None:
        return True
    if not set(baseline["area_codes"]).issubset(metadata["area_codes"]):
        raise ValueError("e-Stat metadata lost retained area codes; human review required")
    if max(metadata.get("updated_at", ""), metadata["published_at"]) < max(
        baseline.get("updated_at", ""), baseline["published_at"],
    ):
        raise ValueError("e-Stat metadata predates the retained official revision; human review required")
    if metadata != baseline and metadata["revision"] == baseline["revision"]:
        raise ValueError("e-Stat metadata changed under the same revision identifier; human review required")
    return metadata != baseline


def dimension(model, number, *, position=None, code=None):
    source = model["matters"][f"matter{number}"]
    fields = {name: source[name] for name in ("matterId", "tableName", "dispTableName")}
    fields["positionNum"] = source["positionNum"] if position is None else position
    fields["listData"] = [
        {
            "name": entry["name"],
            "code": entry["code"],
            "unit": entry["unitName"],
            "explanation": entry["explanation"],
        }
        for entry in source["listData"].values()
        if code is None or entry["code"] == code
    ]
    if not fields["listData"]:
        raise ValueError(f"Missing dimension or requested code in e-Stat model: {number}, {code}")
    fields["allSelected"] = int(len(fields["listData"]) == len(source["listData"]))
    return fields


def display_selection(entries):
    # The public DB view sends layout selections as gzipped, base64-encoded JSON.
    body = json.dumps(entries, ensure_ascii=False).encode("utf-8")
    return base64.b64encode(gzip.compress(body, mtime=0)).decode("ascii")


def build_table_request(model):
    measure = dimension(model, 18, position=1, code="10")
    item = dimension(model, 4, position=2, code=DB_ITEM_CODE)
    price = dimension(model, 3, code="0020")
    areas = dimension(model, 1)
    months = dimension(model, 2)
    tops = display_selection([measure, item])
    return {
        "tops": tops,
        "apiTops": tops,
        "cols": display_selection([price, areas]),
        "rows": display_selection([months]),
        "inputNumberOfRows": len(months["listData"]),
        "inputNumberOfCols": len(areas["listData"]),
        "movementId": 0,
        "annotationFlg": 1,
        "rowNoDataDispFlg": 1,
        "colNoDataDispFlg": 1,
        "commaType": 0,
        "replaceSpChars": 0,
        "rightMoveFlg": 0,
        "underMoveFlg": 0,
        "leftMoveFlg": 0,
        "upMoveFlg": 0,
        "graphType": model["graphType"],
        "graphTitle": model["graphTitle"],
        "graphBasis": model["graphBasis"],
        "graphAxis": model["graphAxis"],
        "graphSort": model["graphSort"],
        "mode": "table",
        "layoutName": "",
    }


def coverage(model, table):
    area_codes = {entry["code"] for entry in dimension(model, 1)["listData"]}
    months = month_range(entry["code"] for entry in dimension(model, 2)["listData"])
    if months[0] > MINIMUM_FIRST_MONTH or sorted(table.rows) != months:
        raise ValueError("e-Stat table does not cover the complete monthly model")
    if table.areas.keys() != area_codes or SAKAI_CODE not in area_codes:
        raise ValueError("e-Stat table does not cover the complete area model")
    return {
        "first_month": months[0],
        "last_month": months[-1],
        "month_count": len(months),
        "area_count": len(area_codes),
        "cell_count": len(months) * len(area_codes),
    }


def describe_input(body, endpoint, kind):
    digest = sha256(body).hexdigest()
    return {
        "path": f"objects/{digest}.{kind}.json",
        "sha256": digest,
        "bytes": len(body),
        "url": SOURCE_URL,
        "download_url": endpoint,
        "method": "POST",
        "stat_data_id": STAT_DATA_ID,
    }


def read_input(raw_dir, spec):
    body = (raw_dir / spec["path"]).read_bytes()
    if sha256(body).hexdigest() != spec["sha256"] or len(body) != spec["bytes"]:
        raise ValueError(f"Checksum or size mismatch: {spec['path']}")
    return body


def encode_manifest(manifest):
    return (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def save_bytes(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temp_path = Path(temporary.name)
        try:
            temporary.write(body)
            temporary.flush()
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)


def save_object(raw_dir, spec, body):
    path = raw_dir / spec["path"]
    if path.exists():
        read_input(raw_dir, spec)
    else:
        save_bytes(path, body)


def read_current(raw_dir):
    current_path = raw_dir / "current.json"
    body = current_path.read_bytes()
    manifest = json.loads(body)
    manifest_id = manifest["snapshot_id"]
    content = {key: value for key, value in manifest.items() if key != "snapshot_id"}
    if manifest_id != sha256(encode_manifest(content)).hexdigest():
        raise ValueError("Current e-Stat archive manifest has an invalid snapshot ID")
    if (raw_dir / "snapshots" / f"{manifest_id}.json").read_bytes() != body:
        raise ValueError("Current e-Stat archive manifest differs from its immutable snapshot")
    return manifest


def verify_cached(raw_dir, manifest):
    model = json.loads(read_input(raw_dir, manifest["model"]))
    (source,) = manifest["sources"]
    table = read_table(json.loads(read_input(raw_dir, source)), STAT_DATA_ID)
    if any(source[key] != value for key, value in coverage(model, table).items()):
        raise ValueError("Archived e-Stat coverage differs from its manifest")
    if "source_metadata" in manifest:
        verify_metadata_coverage(manifest["source_metadata"], source, table)


def verify_metadata_coverage(metadata, source, table):
    if (metadata["first_month"] != source["first_month"]
            or metadata["latest_month"] != source["last_month"]
            or metadata["month_count"] != source["month_count"]
            or metadata["area_codes"] != sorted(table.areas)):
        raise ValueError("e-Stat metadata and rent table disagree on coverage; human review required")


def verify_retained_history(previous, current):
    if not previous.rows.keys() <= current.rows.keys() or not previous.areas.keys() <= current.areas.keys():
        raise ValueError("e-Stat removed retained months or area codes; human review required")
    current_columns = {code: column for column, code in enumerate(current.areas)}
    for month, previous_cells in previous.rows.items():
        current_cells = current.rows[month]
        for code, value in zip(previous.areas, previous_cells, strict=True):
            if PRICE.fullmatch(value) and not PRICE.fullmatch(current_cells[current_columns[code]]):
                raise ValueError(f"e-Stat removed a published rent value for {month} / {code}; human review required")


def update(raw_dir, previous, expected_revision=None):
    metadata = read_metadata()
    if expected_revision is not None and metadata["revision"] != expected_revision:
        raise RetrySource("e-Stat revision changed since the update check; retry from the check step")
    with source_transport(), validate_source(gzip.BadGzipFile):
        if previous:
            revision_changed(previous, metadata)
        model_body = get_response(MODEL_URL, {})
        model = json.loads(model_body)
        source_body = get_response(TABLE_URL, build_table_request(model))
        if metadata != read_metadata():
            raise RetrySource("e-Stat metadata changed while downloading the rent table; retry from the check step")
        table = read_table(json.loads(source_body), STAT_DATA_ID)
        area_time = coverage(model, table)
        model_input = describe_input(model_body, MODEL_URL, "model")
        source = {
            **describe_input(source_body, TABLE_URL, "table"),
            "item_code": ITEM_CODE,
            "db_item_code": DB_ITEM_CODE,
            **area_time,
        }
        verify_metadata_coverage(metadata, source, table)

        if previous:
            (previous_source,) = previous["sources"]
            previous_body = read_input(raw_dir, previous_source)
            previous_table = read_table(json.loads(previous_body), STAT_DATA_ID)
            verify_retained_history(previous_table, table)
            for month in table.rows.keys() - previous_table.rows.keys():
                if not any(PRICE.fullmatch(value) for value in table.rows[month]):
                    raise ValueError(f"e-Stat added a month without published rent values: {month}; human review required")

    if (previous and model_input == previous["model"] and source == previous_source
            and metadata == previous.get("source_metadata")):
        read_input(raw_dir, model_input)
        return previous, "unchanged"

    save_object(raw_dir, model_input, model_body)
    save_object(raw_dir, source, source_body)
    manifest = {
        "schema_version": 1,
        "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "previous_snapshot_id": previous["snapshot_id"] if previous else None,
        "publisher": "総務省統計局",
        "survey": "小売物価統計調査（動向編）",
        "table": "主要品目の都市別小売価格－都道府県庁所在市及び人口15万以上の市(2000年1月～)",
        "source_url": SOURCE_URL,
        "stat_data_id": STAT_DATA_ID,
        "item_code": ITEM_CODE,
        "item_name": "民営家賃",
        "source_metadata": metadata,
        "model": model_input,
        "sources": [source],
    }
    manifest_id = sha256(encode_manifest(manifest)).hexdigest()
    manifest["snapshot_id"] = manifest_id
    manifest_body = encode_manifest(manifest)
    save_bytes(raw_dir / "snapshots" / f"{manifest_id}.json", manifest_body)
    save_bytes(raw_dir / "current.json", manifest_body)
    return manifest, "archived"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Verify the retained archive without network access")
    parser.add_argument("--raw-dir", type=Path, default=ROOT, help="Location of the raw archive")
    parser.add_argument("--expected-revision", help="Only ingest this official e-Stat revision")
    args = parser.parse_args()
    try:
        if args.offline:
            manifest = read_current(args.raw_dir)
            verify_cached(args.raw_dir, manifest)
            status = "verified"
        else:
            args.raw_dir.mkdir(parents=True, exist_ok=True)
            directory = os.open(args.raw_dir, os.O_RDONLY)
            try:
                fcntl.flock(directory, fcntl.LOCK_EX)
                previous = read_current(args.raw_dir) if (args.raw_dir / "current.json").exists() else None
                manifest, status = update(args.raw_dir, previous, args.expected_revision)
            finally:
                os.close(directory)
    except (OSError, KeyError, TypeError, ValueError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)

    (source,) = manifest["sources"]
    print(
        f"{status}: {source['first_month']} through {source['last_month']}, "
        f"{source['area_count']} areas ({manifest['snapshot_id']})"
    )


if __name__ == "__main__":
    main()
