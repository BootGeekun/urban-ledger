#!/usr/bin/env python3
"""Archive only factual XCT001 fields, grouped by report year and prefecture."""

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import sleep
from urllib.request import HTTPRedirectHandler, Request, build_opener

from publish_appraisal_roads import RAW, SOURCE, USES, Record, read_extract, reference_points
from publish_retail_rent import json_bytes


MAX_RESPONSE_BYTES = 64_000_000
INTERVAL_SECONDS = 4
JST = timezone(timedelta(hours=9))
API = SOURCE + "ex-api/external/XCT001"
CITY = "標準地番号 市区町村コード "
LOCATION = "標準地 所在地 "
ROAD = "標準地 接面道路の状況 前面道路 "


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("XCT001 moved; verify the API endpoint before sending a key")


def extract(row, year, prefecture, use):
    if (row["価格時点"] != str(year) or row[CITY + "県コード"].zfill(2) != prefecture
            or row["標準地番号 用途区分"] != USES[use]):
        raise ValueError(f"{year}/{prefecture}/{use}: report does not match the requested edition")
    record = Record(
        prefecture + row[CITY + "市区町村コード"].zfill(3), use,
        row["標準地番号 連番"].zfill(3), row["標準地番号 地域名"],
        row[LOCATION + "所在地番"], row[LOCATION + "仮換地番号"], row["標準地 地積 地積"],
        row[ROAD + "方位"], row[ROAD + "道路種別"], row[ROAD + "道路幅員"],
        row["標準地 法令上の規制等 用途地域"], row["路線価 年"],
        row["路線価 相続税路線価"], row["路線価 倍率"], row["路線価 倍率種別"],
    )
    record.validate(prefecture, year)
    return record


def read_response(stream):
    with gzip.GzipFile(fileobj=stream) as compressed:
        data = compressed.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise ValueError("XCT001 decompressed response too large")
    return data


def download(cache_file, year, prefecture, division, key):
    if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise ValueError("A valid REINFOLIB_API_KEY is required for retrieval")
    # Keep the retrieval log private. Neither response bodies, headers nor exception text belong in it.
    entry = {"startedAt": datetime.now(JST).isoformat(timespec="seconds"),
             "year": year, "area": prefecture, "division": division}
    with (cache_file.parent / "XCT001-requests.jsonl").open("a", encoding="utf-8") as log:
        try:
            save_response(cache_file, year, prefecture, division, key)
        except Exception as exc:
            entry.update(status=getattr(exc, "code", None), error=type(exc).__name__)
            raise
        else:
            entry["status"] = 200
        finally:
            log.write(json.dumps(entry) + "\n")


def save_response(cache_file, year, prefecture, division, key):
    url = f"{API}?year={year}&area={prefecture}&division={division}"
    request = Request(url, headers={
        "Accept": "application/json", "Accept-Encoding": "gzip",
        "Ocp-Apim-Subscription-Key": key,
    })
    with build_opener(NoRedirect()).open(request, timeout=75) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError("Unexpected response to XCT001")
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = read_response(response)
        else:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES or json.loads(raw).get("status") != "OK":
            raise ValueError("Unexpected XCT001 response body")
    with NamedTemporaryFile(dir=cache_file.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(gzip.compress(raw, mtime=0))
            stream.close()
            tmp.replace(cache_file)
        finally:
            tmp.unlink(missing_ok=True)


def retain_prefecture(year, pref, expected, cache, retrieve, output):
    requests = {}
    records = []
    for use in sorted({key[1] for key in expected}):
        division = use[1:]
        file = cache / f"{pref}-{year}-{division}.json.gz"
        if not file.exists() and retrieve:
            download(file, year, pref, division, os.environ.get("REINFOLIB_API_KEY", "").strip())
            # The source requests spaced calls. Do not retry bursts or issue requests in parallel.
            sleep(INTERVAL_SECONDS)
        with file.open("rb") as stream:
            raw = read_response(stream)
        parsed = json.loads(raw)
        if parsed["status"] != "OK" or not isinstance(parsed["data"], list):
            raise ValueError(f"{file}: invalid XCT001 status or reports")
        batch = [extract(row, year, pref, use) for row in parsed["data"]]
        requests[division] = {
            "reportCount": len(batch), "responseBytes": len(raw),
            "cachedOn": datetime.fromtimestamp(file.stat().st_mtime, JST).date().isoformat(),
            "responseSha256": sha256(raw).hexdigest(),
        }
        records.extend(batch)
    if Counter(r.point for r in records) != Counter({key: 2 for key in expected}):
        raise ValueError(f"{year}/{pref}: unexpected sites or report counts")
    data = gzip.compress(json_bytes(sorted(records)), mtime=0)
    dest = output / (pref + ".json.gz")
    dest.write_bytes(data)
    entry = {"file": dest.name, "bytes": len(data), "sha256": sha256(data).hexdigest(), "requests": requests}
    read_extract(dest, entry, pref, year, expected)
    return entry


def collect(year, cache, retrieve, output):
    if output.exists():
        raise ValueError(f"Refusing to replace {output}. Use a new output path to compare revisions.")
    reference = reference_points(year)
    if retrieve:
        cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        directory = Path(temp) / "snapshot"
        directory.mkdir()
        entries = {pref: retain_prefecture(year, pref, sites, cache, retrieve, directory)
                   for pref, sites in sorted(reference.items())}
        index = {"api": "XCT001", "reportYear": year, "fields": Record._fields,
                 "prefectures": entries}
        (directory / "manifest.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        directory.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, required=True, help="Appraisal report year, not the tax year")
    parser.add_argument("--cache", type=Path, required=True, help="Private directory outside this repository")
    parser.add_argument("--download", action="store_true", help="Fetch missing responses from MLIT")
    parser.add_argument("--output", type=Path, help="New directory for the validated edition")
    args = parser.parse_args()
    if args.cache.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("Use a private response cache outside this repository")
    destination = args.output or RAW / str(args.year)
    collect(args.year, args.cache, args.download, destination)
    print(f"Archived {args.year} extracts in {destination}")


if __name__ == "__main__":
    main()
