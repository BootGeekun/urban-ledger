"""Release only the derived, attributed indicators of the LIFULL market report."""

import argparse
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re

from lifull_workbook import AREAS, MAX_WORKBOOK_BYTES, SEGMENTS, months
from publish_retail_rent import json_bytes


ROOT = Path(__file__).resolve().parents[1]
DATASET = "lifull-condo-response"
RAW = Path("data/raw", DATASET)
PUBLISHED = Path("data/published", DATASET)
NEWS = "https://lifull.com/news/?c=n-research"
ARTICLE = re.compile(r"https://lifull\.com/news/[1-9][0-9]{2,8}/")
# The publisher links this stable alias in the monthly announcement. A new alias needs review.
ALIAS = "https://inquiry.homes.co.jp/l/229832/2024-08-09/54zfcr/229832/1723179806h7sKaSZS/marketreport_monthly.xlsx"
STORAGE = re.compile(r"https://storage\.pardot\.com/229832/[a-zA-Z0-9]{8,60}/marketreport_monthly\.xlsx")
DIGEST = re.compile("[0-9a-f]{64}")
ETAG = re.compile('"[0-9A-Za-z._-]{1,128}"')
CREDIT = "株式会社LIFULL「LIFULL HOME'Sマーケットレポート」中古マンションの月別平均を街模様が加工"
EDITING = ("反響は問い合わせがあった物件。価格差率は反響平均÷掲載平均−1を百分率に換算。"
           "各価格の変化率は直近3か月の月別平均の単純平均を、その前3か月と比較。"
           "面積・築年数の差は最終月の反響平均から掲載平均を引いた値。")
EDITION_KEYS = {"through", "sourceUrl", "announcedOn", "sourceSha256", "workbookBytes",
                "storageUrl", "etag", "observationSha256"}


def digest(value):
    return sha256(json_bytes(value)).hexdigest()


def today_jst():
    return datetime.now(timezone(timedelta(hours=9))).date()


def check_dates(through, announced_on):
    announced = date.fromisoformat(announced_on)
    month = date.fromisoformat(through + "-01")
    if (announced.isoformat() != announced_on or month.isoformat()[:7] != through
            or announced > today_jst()
            or not 1 <= (announced.year - month.year) * 12 + announced.month - month.month <= 2):
        raise ValueError("Unexpected LIFULL announcement date")


def _edition(entry):
    if (not isinstance(entry, dict) or entry.keys() != EDITION_KEYS
            or any(not isinstance(entry[k], str) for k in EDITION_KEYS - {"workbookBytes", "etag"})
            or not ARTICLE.fullmatch(entry["sourceUrl"]) or not STORAGE.fullmatch(entry["storageUrl"])
            or entry["etag"] is not None and (not isinstance(entry["etag"], str) or not ETAG.fullmatch(entry["etag"]))
            or not DIGEST.fullmatch(entry["sourceSha256"]) or not DIGEST.fullmatch(entry["observationSha256"])
            or type(entry["workbookBytes"]) is not int or not 0 < entry["workbookBytes"] <= MAX_WORKBOOK_BYTES):
        raise ValueError("Invalid LIFULL edition or origin")
    check_dates(entry["through"], entry["announcedOn"])


def validate(manifest):
    if (not isinstance(manifest, dict)
            or manifest.keys() != {"schema", "dataset", "workbookUrl", "withdrawn", "editions"}
            or manifest["schema"] != "1" or manifest["dataset"] != DATASET or manifest["workbookUrl"] != ALIAS
            or type(manifest["withdrawn"]) is not bool or not isinstance(manifest["editions"], list)
            or not manifest["editions"]):
        raise ValueError("Invalid LIFULL ledger")
    seen = set()
    latest = None
    for entry in manifest["editions"]:
        _edition(entry)
        if (entry["sourceSha256"] in seen or (latest and (entry["through"] < latest["through"]
                or entry["announcedOn"] < latest["announcedOn"]))):
            raise ValueError("Duplicate or regressing LIFULL edition")
        seen.add(entry["sourceSha256"])
        latest = entry
    return latest


def observation_path(entry):
    return RAW / "observations" / (entry["observationSha256"] + ".json")


def _number(value, minimum=-100, maximum=10000):
    if value is not None and (type(value) not in (int, float) or not isfinite(value)
                              or not minimum < value < maximum or round(value, 2) != value):
        raise ValueError("Invalid derived LIFULL indicator")


def checked_observation(observation, edition):
    six = months(edition["through"])
    if (not isinstance(observation, dict) or observation.keys() != {"sourceSha256", "through", "areas", "monthSha256"}
            or observation["sourceSha256"] != edition["sourceSha256"] or observation["through"] != edition["through"]
            or not isinstance(observation["monthSha256"], dict) or sorted(observation["monthSha256"]) != six
            or any(not isinstance(d, str) or not DIGEST.fullmatch(d) for d in observation["monthSha256"].values())
            or not isinstance(observation["areas"], dict)
            or observation["areas"].keys() != AREAS.keys() or digest(observation) != edition["observationSha256"]):
        raise ValueError("LIFULL observation does not match the edition")
    for area in observation["areas"].values():
        if not isinstance(area, dict) or area.keys() != SEGMENTS.keys():
            raise ValueError("LIFULL segments changed")
        for segment in area.values():
            if (not isinstance(segment, dict)
                    or segment.keys() != {"rows", "listingChangePct", "responseChangePct", "sizeGapM2", "ageGapYears"}
                    or not isinstance(segment["rows"], list) or len(segment["rows"]) != 6):
                raise ValueError("Invalid six-month LIFULL indicators")
            for row, month in zip(segment["rows"], six, strict=True):
                if not isinstance(row, dict) or row.keys() != {"month", "gapPct"} or row["month"] != month:
                    raise ValueError("Unexpected LIFULL monthly fields")
                _number(row["gapPct"])
            _number(segment["listingChangePct"])
            _number(segment["responseChangePct"])
            _number(segment["sizeGapM2"], -1000, 1000)
            _number(segment["ageGapYears"], -200, 200)
            if (any(row["gapPct"] is None for row in segment["rows"])
                    != (segment["listingChangePct"] is None or segment["responseChangePct"] is None)):
                raise ValueError("Missing LIFULL values must not become zero or a partial-period change")
    return observation


def release(manifest, observation):
    edition = validate(manifest)
    checked_observation(observation, edition)
    common = {"dataset": DATASET, "schema": "1", "sourceSha256": edition["sourceSha256"],
              "sourceUrl": edition["sourceUrl"], "credit": CREDIT, "editing": EDITING,
              "from": months(edition["through"])[0], "through": edition["through"]}
    outputs, areas = {}, {}
    if not manifest["withdrawn"]:
        for code, name in AREAS.items():
            path = f"areas/{code}.json"
            body = json_bytes({**common, "code": code, "name": name, "segments": observation["areas"][code]})
            outputs[path] = body
            areas[code] = {"name": name, "path": path, "sha256": sha256(body).hexdigest(),
                           "from": common["from"], "through": common["through"]}
    index = {**common, "areas": areas, "withdrawn": manifest["withdrawn"], "frequency": "month"}
    outputs["current.json"] = json_bytes({**index, "version": digest(index)})
    return outputs


def read_json(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError("Missing or non-regular LIFULL ledger file")
    body = path.read_bytes()
    decoded = json.loads(body)
    if json_bytes(decoded) != body:
        raise ValueError("Non-canonical or duplicate fields in the LIFULL ledger")
    return decoded


def rebuild(repo):
    manifest = read_json(repo / RAW / "manifest.json")
    validate(manifest)
    expected = {RAW / "manifest.json"}
    for entry in manifest["editions"]:
        path = observation_path(entry)
        expected.add(path)
        observation = checked_observation(read_json(repo / path), entry)
    files = [f for f in (repo / RAW).rglob("*") if not f.is_dir() or f.is_symlink()]
    if any(f.is_symlink() for f in files) or {f.relative_to(repo) for f in files} != expected:
        raise ValueError("Untracked LIFULL payloads or missing observations")
    return release(manifest, observation)


def write(destination, files):
    for name, body in files.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("Use an empty output directory for the LIFULL indicators")
    write(args.output, rebuild(ROOT))


if __name__ == "__main__":
    main()
