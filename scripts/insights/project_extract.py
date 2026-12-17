"""Prepare private XIT001 district extracts from five annual requests made on demand."""

import argparse
from datetime import datetime, timezone
import gzip
from hashlib import sha256
from http.client import HTTPException
from io import BytesIO
import json
from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from zlib import error as CompressionError

from check_urban_redevelopment_sources import NoRedirect
from fetch_appraisal_roads import api_key

from .project_sales import FIRST_END_YEAR, SOURCE, _validate_scope, _year, summarize_sales, validate_summaries
from .project_tables import JST, completed_xit001_quarters
from .projects import ROOT, instant, private_location, write_private


ENDPOINT = SOURCE + "ex-api/external/XIT001"
WIRE_LIMIT = 4 * 1024 * 1024
BODY_LIMIT = 8 * 1024 * 1024


def _body(response, url):
    if response.status != 200 or response.geturl() != url:
        raise ValueError("Unexpected XIT001 response scope")
    body = response.read(WIRE_LIMIT + 1)
    length = response.headers.get("Content-Length")
    if len(body) > WIRE_LIMIT or (length is not None and length != str(len(body))):
        raise ValueError("Invalid XIT001 wire size")
    encoding = response.headers.get("Content-Encoding", "identity").lower()
    if encoding == "gzip" or (encoding == "identity" and body.startswith(b"\x1f\x8b")):
        with gzip.GzipFile(fileobj=BytesIO(body)) as archive:
            body = archive.read(BODY_LIMIT + 1)
    elif encoding != "identity":
        raise ValueError("Unknown XIT001 content encoding")
    if not body or len(body) > BODY_LIMIT:
        raise ValueError("Invalid XIT001 body size")
    return body


def _fetch(opener, code, year, key):
    url = f"{ENDPOINT}?year={year}&city={code}&priceClassification=02"
    request = Request(url, headers={"Ocp-Apim-Subscription-Key": key,
                                    "Accept": "application/json", "Accept-Encoding": "gzip"})
    try:
        with opener.open(request, timeout=30) as response:
            body = _body(response, url)
        payload = json.loads(body.decode("utf-8-sig"))
        if not isinstance(payload, dict) or payload.get("status") != "OK" or not isinstance(payload.get("data"), list):
            raise ValueError("Invalid XIT001 envelope")
    except HTTPError as exc:
        exc.close()
        raise ValueError(f"XIT001 request for {year} failed with HTTP {exc.code}") from None
    except (OSError, HTTPException, ValueError, EOFError, CompressionError, RecursionError):
        raise ValueError(f"XIT001 response for {year} could not be retrieved or validated") from None
    return payload["data"], {"request": url, "hash": sha256(body).hexdigest(),
                             "at": datetime.now(timezone.utc).isoformat()}


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True) + "\n"


def _publish(output, code, by_district, receipts):
    with TemporaryDirectory(dir=output.parent, prefix=".xit001-") as work:
        stage = Path(work) / "extracts"
        stage.mkdir(mode=0o700)
        refs = []
        for index, (district, rows) in enumerate(by_district.items()):
            name = f"{code}-{index}.packet"
            path = stage / name
            write_private(path, _json({"series": rows, "receipts": receipts}))
            refs.append({"path": name, "sha256": sha256(path.read_bytes()).hexdigest(), "district": district})
        write_private(stage / "references.json", _json(refs))
        # Claim a new destination only once each packet and the references are ready.
        output.mkdir(mode=0o700)
        try:
            stage.replace(output)
        except OSError:
            output.rmdir()
            raise


def _run(code, districts, end_year, output):
    if not 1 <= len(districts) <= 4 or len(set(districts)) != len(districts):
        raise ValueError("Select one to four distinct district names")
    for district in districts:
        _validate_scope(code, district)
    end_year = _year(end_year)
    if not FIRST_END_YEAR <= end_year <= datetime.now(JST).year:
        raise ValueError(f"Use a calendar year from {FIRST_END_YEAR} through the current year in Japan")
    private_location(output, ROOT)
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError("Use a new private output directory with an existing parent")
    output = output.resolve()
    key = api_key(getenv("REINFOLIB_API_KEY", ""))
    opener = build_opener(ProxyHandler({}), NoRedirect())
    by_district = {district: [] for district in districts}
    receipts = []
    for year in range(end_year - 4, end_year + 1):
        if receipts:
            sleep(1)
        data, receipt = _fetch(opener, code, year, key)
        for district, rows in by_district.items():
            rows.append(summarize_sales(data, code, year, district))
        completed = completed_xit001_quarters(year, instant(receipt["at"]))
        periods = {f"{year}年第{quarter}四半期" for quarter in range(1, completed + 1)}
        if any(row["Period"] not in periods for row in data):
            raise ValueError(f"XIT001 response for {year} contains a quarter that has yet to end in Japan")
        receipts.append(receipt)
        del data
    for district, rows in by_district.items():
        validate_summaries(rows, code, district)
    _publish(output, code, by_district, receipts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code", required=True)
    parser.add_argument("--district", action="append", required=True)
    parser.add_argument("--end-year", required=True)
    parser.add_argument("--out", type=Path, required=True, help="New private directory and primary evidence root")
    args = parser.parse_args(argv)
    try:
        _run(args.code, args.district, args.end_year, args.out)
    except OSError:
        parser.error("Could not write the private XIT001 extract")
    except ValueError as error:
        parser.error(str(error))
    print(f"Prepared {len(args.district)} private XIT001 district packets with references.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
