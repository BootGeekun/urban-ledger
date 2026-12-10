#!/usr/bin/env python3
"""Publish the retained, corrected MLIT municipal redevelopment table."""

import argparse
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata

from publish_land_prices import package_area_release
from publish_resident_registry import read_pinned_source, summarize, xls_rows
from publish_retail_rent import verify_flat, write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
DATASET = "urban-redevelopment"
AS_OF = "2025-03-31"
PREVIOUS_AS_OF = "2024-03-31"
RAW = DATA / "raw" / DATASET / AS_OF
REGISTRY = DATA / "raw" / "resident-registry"
PUBLISHED = DATA / "published" / DATASET
NATIONAL = "00000"
MLIT = "https://www.mlit.go.jp/toshi/tosiko/"
TERMS = "https://www.mlit.go.jp/link.html"
LICENSE = "https://www.digital.go.jp/resources/open_data/public_data_license_v1.0"
REGISTRY_EDITION = {
    "2024-01-01": (
        "f76c54a5f59f1e78a53910a649d96fa24001bfd2efc5d91ecef66b4849bb246b",
        "https://www.e-stat.go.jp/stat-search/files?page=1&layout=datalist&cycle=7&year=20240"
        "&toukei=00200241&tstat=000001039591&tclass1=000001039601&tclass2val=0&stat_infid=000040306672",
    ),
    "2025-01-01": (
        "5e6c474d2b0c89e6006b8ccca844b7422c3d867e2444e3f5ef14627b2bc06f8a",
        "https://www.e-stat.go.jp/stat-search/files?page=1&layout=datalist&cycle=7&year=20250"
        "&toukei=00200241&tstat=000001039591&tclass1=000001039601&tclass2val=0&stat_infid=000040306653",
    ),
}
AREA_TYPES = {"municipality", "designated_city", "special_ward"}
ALIASES = {
    ("北海道", "音更町"): ("河東郡音更町", "01631"),
    ("北海道", "芽室町"): ("河西郡芽室町", "01637"),
    ("宮城県", "大河原町"): ("柴田郡大河原町", "04321"),
    ("奈良県", "田原本町"): ("磯城郡田原本町", "29363"),
    ("奈良県", "王寺町"): ("北葛城郡王寺町", "29425"),
    ("沖縄県", "嘉手納町"): ("中頭郡嘉手納町", "47325"),
}
JOINT_PREFECTURE = "東京都"
JOINT_CITY = "江東区・江戸川区"
JOINT_NAME = "亀戸・大島・小松川地区"
JOINT_CODES = {"江東区": "13108", "江戸川区": "13123"}
COLUMNS = {
    "sourcePrefecture": (0, "都道府県"),
    "sourceCity": (2, "都市名"),
    "type": (4, "区分"),
    "name": (5, "名称"),
    "initialDecision": (14, "当初決定\n年月日"),
    "lastChange": (15, "最終変更\n年月日"),
    "completionOrPlanned": (16, "完了（予定）\n年月日"),
    "remarks": (17, "摘要"),
}
DIFFERENCE_FIELDS = ("lastChange", "completionOrPlanned", "remarks")
ERAS = {
    "S": (1925, date(1926, 12, 25), date(1989, 1, 7)),
    "H": (1988, date(1989, 1, 8), date(2019, 4, 30)),
    "R": (2018, date(2019, 5, 1), date.max),
}


def read_edition(raw_dir, as_of=AS_OF):
    entry = json.loads((raw_dir / "manifest.json").read_bytes())
    corrected_on = date.fromisoformat(entry["correctedOn"])
    if (entry["dataset"] != DATASET or entry["schemaVersion"] != 1 or entry["asOf"] != as_of
            or entry["correctedOn"] != corrected_on.isoformat() or corrected_on < date.fromisoformat(entry["asOf"])
            or not re.fullmatch(re.escape(MLIT) + r"toshi_tosiko_tk_[0-9]+\.html", entry["source"])
            or not re.fullmatch(re.escape(MLIT) + r"content/[0-9]+\.xls", entry["archiveSource"])
            or entry["terms"] != TERMS or entry["license"] != LICENSE
            or entry["file"] != f"districts-corrected-{corrected_on}.xls"
            or entry["worksheet"] != "市街地再開発事業"
            or type(entry["worksheet_max_row"]) is not int or entry["worksheet_max_row"] <= 19
            or entry["worksheet_max_column"] != 18
            or type(entry["archiveBytes"]) is not int or entry["archiveBytes"] <= 0
            or not re.fullmatch(r"[0-9a-f]{64}", entry["archiveSha256"])):
        raise ValueError("Unexpected corrected MLIT edition metadata")
    source = raw_dir / entry["file"]
    if source.stat().st_size != entry["archiveBytes"]:
        raise ValueError("The corrected MLIT workbook size differs from the manifest")
    data = source.read_bytes()
    if len(data) != entry["archiveBytes"] or sha256(data).hexdigest() != entry["archiveSha256"]:
        raise ValueError("The corrected MLIT workbook SHA-256 differs from the manifest")
    return entry, xls_rows(data, entry)


def key_text(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def geography_key(prefecture, city):
    return key_text(prefecture), key_text(city)


def read_geography(registry_dir, as_of):
    year = date.fromisoformat(as_of).year
    reference_date = f"{year}-01-01"
    digest, catalogue = REGISTRY_EDITION[reference_date]
    entry, workbook = read_pinned_source(registry_dir, year, digest)
    records = summarize(workbook, entry, year)
    prefectures = {row["areaName"]: code for code, row in records.items() if row["geographyType"] == "prefecture"}
    names = defaultdict(list)
    for code, row in records.items():
        if row["geographyType"] in AREA_TYPES:
            names[geography_key(row["prefectureName"], row["areaName"])].append(code)
    for (prefecture, abbreviated), (full_name, expected_code) in ALIASES.items():
        alias = geography_key(prefecture, abbreviated)
        match = names[geography_key(prefecture, full_name)]
        if names[alias] or match != [expected_code]:
            raise ValueError(f"Unexpected municipality alias {prefecture} {abbreviated}")
        names[alias] = match
    if any(names[geography_key(JOINT_PREFECTURE, name)] != [code] for name, code in JOINT_CODES.items()):
        raise ValueError("The jointly listed Tokyo wards differ from the pinned geography")
    return records, prefectures, names, {
        "dataset": "resident-registry", "asOf": reference_date, "source": catalogue, "archiveSha256": digest,
    }


def counts_at(row, label):
    cities, districts = row[3], row[6]
    if type(cities) is not int or type(districts) is not int or not 0 <= cities <= districts or bool(cities) != bool(districts):
        raise ValueError(f"Invalid city or district subtotal for {label}")
    return cities, districts


def read_totals(rows, prefectures, as_of):
    reference = date.fromisoformat(as_of)
    date_label = f"{reference.year - 2018}.{reference.month}.{reference.day}現在"
    if (rows[0][0] != "§９　市街地開発事業" or rows[1][0] != "（４）市街地再開発事業"
            or (rows[2][0], rows[2][3], rows[2][17]) != ("　①市街地再開発事業", "都 市 別 内 訳 表", date_label)
            or any(rows[3][column] != heading for column, heading in COLUMNS.values())
            or (rows[3][3], rows[3][6]) != ("都市数", "地区数")
            or rows[5][0] != "全国計"):
        raise ValueError("Unexpected titles, columns or reference date in the corrected MLIT workbook")
    national = counts_at(rows[5], "全国計")
    totals = {code: {"name": name, "cityCount": 0, "districtCount": 0, "sourceRow": None}
              for name, code in prefectures.items()}
    seen = set()
    for number, row in enumerate(rows[18:], start=19):
        if all(cell in (None, "") for cell in row):
            break
        name = row[0]
        if name not in prefectures or name in seen or row[1] != "計" or row[2] or row[5]:
            raise ValueError(f"Unexpected or repeated prefecture subtotal {name!r}")
        cities, districts = counts_at(row, name)
        seen.add(name)
        totals[prefectures[name]].update({"cityCount": cities, "districtCount": districts, "sourceRow": number})
    else:
        raise ValueError("Missing blank row between prefecture subtotals and district details")
    if (sum(value["cityCount"] for value in totals.values()),
            sum(value["districtCount"] for value in totals.values())) != national:
        raise ValueError("Prefecture subtotals differ from the official national totals")
    return national, totals, number


def source_notes(districts, prefecture_counts, joint_count):
    wording = "名称・区分・年月日・摘要は原表の文字列です。"
    if any(row["sourceCity"] == "名取市" and row["name"] == row["type"] == "0" for row in districts):
        wording += "名取市の名称・区分「0」も原表どおりで、全国計の1地区に含まれます。"
    notes = ["「完了（予定）年月日」欄には、原表の完了と予定の記載が混在します。", wording]
    cities = "都市数は都道府県内で異なる原表の都市名の数です。"
    if joint_count:
        notes.append("江東区・江戸川区の共同掲載1地区は両区の地域ファイルに収録し、全国では1地区として数えます。")
        cities += "共同表記の「江東区・江戸川区」は1都市として数えます。"
    notes.append(cities)
    unlisted = [row["name"] for _, row in sorted(prefecture_counts.items()) if row["sourceRow"] is None]
    total = f"全国計と、原表に県計がある{len(prefecture_counts) - len(unlisted)}都道府県の都市数・地区数を明細から検算しています。"
    if unlisted:
        separator = "と" if len(unlisted) == 2 else "、"
        total += separator.join(unlisted) + "は県計も明細もなく、掲載行数に基づく0です。"
    notes.extend([total, "政令指定都市は原表の都市全体です。行政区別の位置は原表にありません。"])
    return notes


def assemble_edition(entry, rows, registry_dir):
    records, prefectures, names, geography_reference = read_geography(registry_dir, entry["asOf"])
    national, prefecture_counts, details_start = read_totals(rows, prefectures, entry["asOf"])
    all_districts = []
    area_districts = defaultdict(list)
    district_counts = Counter()
    city_counts = Counter()
    seen_districts = set()
    seen_cities = set()
    joint_count = 0
    for number, cells in enumerate(rows[details_start:], start=details_start + 1):
        values = {field: cells[column] if cells[column] is not None else "" for field, (column, _) in COLUMNS.items()}
        if not all(isinstance(value, str) for value in values.values()) or cells[6] != 1:
            raise ValueError(f"Missing or invalid district fields in row {number}")
        prefecture, city, name = (values[key] for key in ("sourcePrefecture", "sourceCity", "name"))
        if prefecture not in prefectures or not city.strip() or not name.strip() or not values["type"].strip():
            raise ValueError(f"Missing district locality or identification in row {number}")
        code = prefectures[prefecture]
        key = geography_key(prefecture, city)
        # Reject duplicated detail cells, excluding the first-row city subtotal marker.
        # Distinct original rows with the same name are retained and cannot be compared.
        district_key = (*cells[:3], *cells[4:])
        if district_key in seen_districts:
            raise ValueError(f"Duplicate source district in row {number}")
        seen_districts.add(district_key)
        first_city_row = key not in seen_cities
        if cells[3] != (1 if first_city_row else None):
            raise ValueError(f"Unexpected source city count in row {number}")
        seen_cities.add(key)
        district_counts[code] += 1
        city_counts[code] += first_city_row
        if (prefecture, city, name) == (JOINT_PREFECTURE, JOINT_CITY, JOINT_NAME):
            area_codes = sorted(JOINT_CODES.values())
            joint_count += 1
        else:
            area_codes = names[key]
            if len(area_codes) != 1 or area_codes[0][:2] != code[:2]:
                raise ValueError(f"Unmatched or ambiguous municipality {prefecture} {city!r} in row {number}")
        district = {"sourceRow": number, **values, "areaCodes": area_codes}
        all_districts.append(district)
        for area_code in area_codes:
            area_districts[area_code].append(district)

    if (len(seen_cities), len(all_districts)) != national:
        raise ValueError("District detail rows disagree with the official national totals")
    for code, expected in prefecture_counts.items():
        if (district_counts[code], city_counts[code]) != (expected["districtCount"], expected["cityCount"]):
            raise ValueError(f"{expected['name']}: detail rows disagree with the official subtotal")

    areas = {code: {"areaCode": code, "areaName": records[code]["areaName"], "rows": districts}
             for code, districts in sorted(area_districts.items())}
    areas[NATIONAL] = {"areaCode": NATIONAL, "areaName": "全国", "rows": all_districts}
    index = {
        **{key: entry[key] for key in ("dataset", "schemaVersion", "asOf", "correctedOn", "source", "archiveSource",
                                      "archiveSha256", "archiveBytes", "worksheet", "terms", "license", "credit")},
        "counts": {
            "districtCount": len(all_districts), "sourceCityCount": len(seen_cities),
            "publishedAreaCount": len(area_districts), "jointDistrictCount": joint_count,
        },
        "prefectureCounts": prefecture_counts,
        "geographyReference": geography_reference,
        "sourceHeadings": [rows[0][0], rows[1][0], rows[2][0], rows[2][3], rows[2][17]],
        "sourceColumns": {field: heading for field, (_, heading) in COLUMNS.items()},
        "sourceNotes": source_notes(all_districts, prefecture_counts, joint_count),
    }
    return index, areas


def has_decision_date(value, as_of):
    matched = re.fullmatch(r"([SHR])([1-9][0-9]?)\.([0-9]{1,2})\.([0-9]{1,2})", value)
    if not matched:
        return False
    era, year, month, day = matched.groups()
    offset, starts, ends = ERAS[era]
    try:
        decision = date(offset + int(year), int(month), int(day))
    except ValueError:
        return False
    return starts <= decision <= min(ends, as_of)


def attach_previous_differences(previous, current, previous_as_of):
    groups = []
    for rows in (previous, current):
        buckets = defaultdict(list)
        for row in rows:
            key = tuple(key_text(row[field]) for field in ("sourcePrefecture", "sourceCity", "name"))
            buckets[key].append(row)
        groups.append(buckets)
    earlier_groups, later_groups = groups
    eligible = changed = 0
    areas_changed = set()
    for key, later in later_groups.items():
        earlier = earlier_groups.get(key, [])
        if len(earlier) != 1 or len(later) != 1 or key[2] in {"", "0", "-", "—", "未定", "不明"}:
            continue
        old, new = earlier[0], later[0]
        # Only exact source identity and geography qualify. The normalized key also checks
        # for competing spellings in the same edition, which prevent pairing.
        if (any(old[field] != new[field] for field in
                ("sourcePrefecture", "sourceCity", "name", "areaCodes", "type", "initialDecision"))
                or old["type"] not in {"第1種", "第2種"} or not has_decision_date(old["initialDecision"], previous_as_of)):
            continue
        eligible += 1
        changes = {field: old[field] for field in DIFFERENCE_FIELDS if old[field] != new[field]}
        if changes:
            new["previous"] = {"sourceRow": old["sourceRow"], "fields": changes}
            changed += 1
            areas_changed.update(new["areaCodes"])
    return {
        "eligibleDistrictCount": eligible,
        "changedDistrictCount": changed,
        "changedAreaCount": len(areas_changed),
        "method": "両版で都道府県・都市名・名称の原文、地域コードの範囲、種別と明確な当初決定日が一致し、各版で候補が1地区の行を比較。旧欄は記載が異なる場合に収録。片年だけの掲載や対応不明の行は比較しません。",
    }


def build_release(raw_dir, registry_dir=REGISTRY):
    entry, rows = read_edition(raw_dir)
    index, areas = assemble_edition(entry, rows, registry_dir)
    if "previousAsOf" in entry:
        if entry["previousAsOf"] != PREVIOUS_AS_OF:
            raise ValueError("Unexpected previous MLIT reference date")
        previous_entry, previous_rows = read_edition(raw_dir.parent / PREVIOUS_AS_OF, PREVIOUS_AS_OF)
        _, previous_areas = assemble_edition(previous_entry, previous_rows, registry_dir)
        index["previousEdition"] = {field: previous_entry[field] for field in
                                    ("asOf", "correctedOn", "source", "archiveSource", "archiveSha256",
                                     "archiveBytes", "worksheet")}
        index["comparison"] = attach_previous_differences(
            previous_areas[NATIONAL]["rows"], areas[NATIONAL]["rows"], date.fromisoformat(PREVIOUS_AS_OF))
    return package_area_release(index, areas)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    parser.add_argument("--output", type=Path, default=PUBLISHED)
    parser.add_argument("--verify", action="store_true", help="Verify the retained publication without overwriting it")
    args = parser.parse_args()
    try:
        index, payloads = build_release(args.raw, args.registry)
        (verify_flat if args.verify else write_flat)(args.output, index, payloads)
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(f"{index['asOf']}: {index['counts']['districtCount']} districts in {len(payloads)} shards (version {index['version']})")


if __name__ == "__main__":
    main()
