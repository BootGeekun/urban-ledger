"""Rebuild attributed market indicators from normalized numbers, never the original reports."""

import argparse
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re

import chubu_reins
import collect_kinki_stations as stations
import kinki_reins
from kinki_station_prices import parse_archive
from publish_retail_rent import json_bytes
from regional_reins_pdf import EAST, WEST_INDEX, east_url, parse_east, parse_west, west_url
from reins_listing import MONTH
from source_update_errors import RetrySource

ROOT = Path(__file__).resolve().parents[1]
KINKI, ANNUAL, CHUBU, WEST, EAST_ID = (
    "reins-kinki", "reins-kinki-stations", "reins-chubu", "reins-west", "reins-east")
ORIGINS = {
    KINKI: (kinki_reins.CREDIT, kinki_reins.ARCHIVE),
    ANNUAL: (stations.CREDIT, stations.INDEX_URL),
    CHUBU: (chubu_reins.PUBLISHER + "「中部圏市場動向」成約・在庫価格推移", "https://www.chubu-reins.or.jp/report"),
    WEST: ("公益社団法人西日本不動産流通機構「県別等レポート」", WEST_INDEX),
    EAST_ID: ("公益財団法人東日本不動産流通機構「月例速報マーケットウオッチ」首都圏版・全国版"
              "（全国版は東日本・中部圏・近畿圏・西日本の4機構）", EAST + "/"),
}
COLUMNS = ["areaCode", "areaName", "station", "propertyType", "stage", "period",
           "count", "priceManYen", "unitManYenM2", "ageYears", "areaM2"]
HASH = re.compile(r"[0-9a-f]{64}")
AREA = re.compile(r"[a-z0-9][a-z0-9-]{0,49}")
YEAR = re.compile(r"20[0-9]{2}")
ETAG = re.compile(r'"[a-zA-Z0-9_.:-]{1,120}"')


def digest(content):
    return sha256(content).hexdigest()


def metadata(source):
    credit, url = ORIGINS[source]
    return {"schema": 1, "dataset": source, "credit": credit, "sourceUrl": url,
            "editing": ("公表された月次値の直近3か月単純平均を街模様で算出。欠測がある指標は非表示。"
                        if source == EAST_ID else "公表値をもとに街模様が集計・加工。"),
            "frequency": "fiscalYear" if source == ANNUAL else "month"}


def valid_document(source, doc, url):
    if source == KINKI:
        return kinki_reins.valid_url(doc, url)
    if source == ANNUAL:
        return YEAR.fullmatch(doc) and stations.valid_zip_url(int(doc), url)
    if source == CHUBU:
        return {**chubu_reins.documents(), **chubu_reins.history_documents()}.get(doc) == url
    if source == WEST:
        return west_url(doc, url)
    return source == EAST_ID and east_url(doc) == url


def manifest(source, entries):
    return {**metadata(source), "columns": COLUMNS, "reports": entries}


def validate_entry(source, item):
    if not isinstance(item, dict) or set(item) != {"id", "url", "through", "sha256", "tableSha256", "etag"}:
        raise ValueError("Invalid regional report metadata")
    doc, period = item["id"], item["through"]
    if (not all(isinstance(v, str) for v in item.values()) or not valid_document(source, doc, item["url"])
            or not (YEAR if source == ANNUAL else MONTH).fullmatch(period)
            or any(not HASH.fullmatch(item[k]) for k in ("sha256", "tableSha256"))
            or (item["etag"] and not ETAG.fullmatch(item["etag"]))
            or (source == KINKI and period != kinki_reins.shift(doc, -1))
            or (source in (WEST, ANNUAL) and doc != period)
            or (source == EAST_ID and doc.split(":")[1] != period)):
        raise ValueError("Unexpected regional REINS report")


def retained(repo, source):
    state = json.loads((repo / "data/raw" / source / "manifest.json").read_bytes())
    entries = state["reports"]
    if (not isinstance(entries, list) or not entries or state != manifest(source, entries)
            or len({entry["sha256"] for entry in entries}) != len(entries)):
        raise ValueError("Invalid regional REINS history")
    for item in entries:
        validate_entry(source, item)
    return entries


def rounded(value):
    if value is None:
        return None
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def normalize_row(row):
    if "fiscalYear" in row:
        name = {"阪和線": "JR阪和線", "0": "路線未特定（原表0）"}.get(row["line"], row["line"])
        code = "line-" + digest(name.encode())[:16]
        period = str(row["fiscalYear"])
    else:
        name, code, period = row["areaName"], row["areaCode"], row["month"]
    return [code, name, row.get("station", ""), row["propertyType"], row.get("stage", "contract"),
            period, row["count"], *(rounded(row.get(field)) if row["count"] else None for field in COLUMNS[7:])]


def validate_row(source, row):
    code, label, station, kind, stage, period, count, price, unit, age, area = row
    annual = source == ANNUAL
    if (not AREA.fullmatch(code) or not 1 <= len(label) <= 100 or len(station) > 80
            or bool(station) != annual or (annual and code != "line-" + digest(label.encode())[:16])
            or any(ord(c) < 32 or c in "<>" for c in label + station)
            or not (YEAR if annual else MONTH).fullmatch(period)
            or kind not in ("land", "condo", "house") or stage not in ("contract", "new", "inventory")
            or (source in (ANNUAL, WEST) and stage != "contract")
            or (source == CHUBU and stage == "new") or (kind == "house" and source not in (WEST, EAST_ID))
            or (source != EAST_ID and type(count) is not int)
            or any(type(v) not in (int, float) or not isfinite(v) or v < 0 or v > 10**8
                   for v in [count] + [n for n in (price, unit, age, area) if n is not None])
            or ((not count or (annual and count == 1)) and any(n is not None for n in row[7:]))
            or (kind == "house" and unit is not None) or (kind == "land" and age is not None)):
        raise ValueError("Invalid regional REINS indicator")


def table_bytes(source, doc, rows):
    return json_bytes({**metadata(source), "report": doc, "columns": COLUMNS, "rows": rows})


def station_rows(parsed):
    # Some loops have multiple records with exactly the same labels. Do not join
    # them across years or combine them with a suppressed value.
    def identity(row):
        return row["line"], row["station"], row["propertyType"], row["fiscalYear"]
    counts = Counter(map(identity, parsed))
    seen = Counter()
    for row in parsed:
        key = identity(row)
        if counts[key] > 1:
            seen[key] += 1
            suffix = f"（{row['fiscalYear']}年度・原表{seen[key]}/{counts[key]}）"
            row = {**row, "station": row["station"] + suffix}
        yield row


def extract(source, doc, url, body, etag=""):
    if not valid_document(source, doc, url):
        raise ValueError("Invalid regional report URL")
    if source == ANNUAL:
        parsed = station_rows(parse_archive(body, int(doc)))
    else:
        parsed = {KINKI: kinki_reins.parse, CHUBU: chubu_reins.parse, WEST: parse_west,
                  EAST_ID: parse_east}[source](doc, body)
    rows = sorted(normalize_row(row) for row in parsed)
    if not rows:
        raise ValueError("Empty regional REINS source")
    table = table_bytes(source, doc, rows)
    entry = {"id": doc, "url": url, "sha256": digest(body), "tableSha256": digest(table),
             "through": max(row[5] for row in rows), "etag": etag if ETAG.fullmatch(etag) else ""}
    validate_entry(source, entry)
    return entry, table


def archive_path(item):
    return Path("tables", item["sha256"] + ".json")


def indicators(source, entries, table_for):
    # Same-month corrections supersede the older edition, including suppressed values.
    # Chubu's rolling editions take priority over its three-year back issues.
    combined, labels = {}, {}
    rolling = chubu_reins.documents() if source == CHUBU else {}
    latest = {item["id"]: item for item in entries}
    if rolling and (rolling.keys() - latest.keys() or len({latest[k]["through"] for k in rolling}) != 1):
        raise RetrySource("Not all 15 Chubu tables have advanced to the same month")
    if source == EAST_ID:
        for key in latest:
            if companion_report(key) not in latest:
                raise RetrySource("Both East REINS series are required")
    order = sorted(enumerate(entries), key=lambda pair: (
        pair[1]["id"] in rolling, pair[1]["through"], pair[0]))
    for _, item in order:
        validate_entry(source, item)
        raw = table_for(item)
        if digest(raw) != item["tableSha256"]:
            raise ValueError("Regional REINS extraction checksum mismatch")
        rows = json.loads(raw)["rows"]
        if (not rows or table_bytes(source, item["id"], rows) != raw or
                max(row[5] for row in rows) != item["through"]):
            raise ValueError("Regional report period or attribution mismatch")
        seen = set()
        for row in rows:
            validate_row(source, row)
            code, name, station, kind, stage, period, *values = row
            identity = (code, station, kind, stage, period)
            if identity in seen or labels.setdefault(code, name) != name:
                raise ValueError("Duplicate row or conflicting regional label")
            seen.add(identity)
            if latest[item["id"]] == item or source == CHUBU:
                combined[identity] = values
    periods = defaultdict(list)
    for code, station, kind, stage, period in sorted(combined):
        periods[code, station, kind, stage].append(period)
    if source == ANNUAL:
        years = sorted(int(year) for year in latest)
        if years != list(range(stations.FIRST_YEAR, years[-1] + 1)):
            raise ValueError("Missing station report year")
    else:
        through = max(item["through"] for item in entries)
        for dates in periods.values():
            if dates[-1] != through or any(kinki_reins.shift(a, 1) != b for a, b in zip(dates, dates[1:])):
                raise ValueError("Missing regional market month")
    return labels, combined


def companion_report(key):
    kind, month = key.split(":")
    return ("MW:" if kind == "ZMW" else "ZMW:") + month


def public_files(source, entries, table_for):
    labels, combined = indicators(source, entries, table_for)
    groups = defaultdict(list)
    station_names = defaultdict(set)
    for (code, station, kind, stage, period), values in sorted(combined.items()):
        if station:
            station_names[code].add(station)
        groups[code].append([station, kind, stage, period, *values])
    headers = {**metadata(source), "columns": COLUMNS[2:]}
    areas, result = {}, {}
    for code, name in sorted(labels.items()):
        rows = groups[code]
        if not rows:
            raise ValueError("A regional market disappeared")
        path = f"areas/{code}.json"
        dates = [row[3] for row in rows]
        start, through = min(dates), max(dates)
        descriptor = {"name": name, "from": start, "through": through}
        if source == ANNUAL:
            descriptor["stations"] = sorted(station_names[code])
        content = json_bytes({**headers, **descriptor, "code": code, "rows": rows})
        result[Path(path)] = content
        areas[code] = {**descriptor, "path": path, "sha256": digest(content)}
    index = {**headers, "areas": areas, "from": min(a["from"] for a in areas.values()),
             "through": max(a["through"] for a in areas.values())}
    result[Path("current.json")] = json_bytes({**index, "version": digest(json_bytes(index))})
    return result


def release_files(repo, source, entries, additions):
    root = Path("data/raw", source)
    tables = {root / archive_path(item): data for item, data in additions}
    def read_table(item):
        path = root / archive_path(item)
        return tables[path] if path in tables else (repo / path).read_bytes()
    updated = entries + [item for item, _ in additions]
    if len({item["sha256"] for item in updated}) != len(updated):
        raise ValueError("Previously seen regional report returned")
    release = public_files(source, updated, read_table)
    return {**tables, root / "manifest.json": json_bytes(manifest(source, updated)),
            **{Path("data/published", source, name): data for name, data in release.items()}}


def write_files(stage, files):
    for path, data in files.items():
        target = stage / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return list(files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=ORIGINS, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source = args.source
    entries = retained(ROOT, source)
    base = ROOT / "data/raw" / source
    if {p.relative_to(base) for p in (base / "tables").iterdir()} != {archive_path(item) for item in entries}:
        raise ValueError("Unexpected or missing regional REINS archive")
    write_files(args.output, public_files(source, entries, lambda item: (base / archive_path(item)).read_bytes()))


if __name__ == "__main__":
    main()
