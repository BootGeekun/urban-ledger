#!/usr/bin/env python3
"""Publish the 2023 IPSS regional population projections from retained workbooks."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from publish_housing_rent import REL_NS as REL, XLSX_NS as XLSX, cell_value, read_xml
from publish_retail_rent import json_bytes


DATASET = "population-projections"
DATA = Path(__file__).resolve().parents[1] / "data"
RELEASE_YEAR = 2023
PUBLISHED_ON = "2023-12-22"
SCHEMA_VERSION = 1
RAW = DATA / "raw" / DATASET / str(RELEASE_YEAR)
PUBLISHED = DATA / "published" / DATASET
SOURCE_ROOT = "https://www.ipss.go.jp/pp-shicyoson/j/shicyoson23/"
SOURCES = {"national": "suikei_kekka.xlsx", "hamamatsu": "sankou1.xlsx"}
TERMS = "https://www.ipss.go.jp/site-ad/link/anlink.html"
LICENSE = "https://www.digital.go.jp/resources/open_data/public_data_license_v1.0"
CREDIT = "「日本の地域別将来推計人口（令和５年推計）」（国立社会保障・人口問題研究所）を街模様が加工して作成"
PREFECTURES = {f"{number:02d}" for number in range(1, 48)}
MAX_SOURCE_BYTES = 10 * 1024 * 1024
MAX_XLSX_BYTES = 40 * 1024 * 1024
MAX_SHARD_BYTES = 512 * 1024
DIGEST = re.compile(r"[0-9a-f]{64}")
YEARS = tuple(range(2020, 2051, 5))
YEAR_LABELS = tuple(f"{year}年" for year in YEARS)
AGE_LABELS = tuple(f"{age}～{age + 4}歳" for age in range(0, 95, 5)) + ("95歳～",)
AGE_BANDS = tuple(f"{age}-{age + 4}" for age in range(0, 95, 5)) + ("95+",)
AGE_GROUPS = {"0-14": slice(0, 3), "15-64": slice(3, 13), "65+": slice(13, None),
              "65-74": slice(13, 15), "75+": slice(15, None), "20-29": slice(4, 6)}
CODE = re.compile(r"(?:0[1-9]|[1-3][0-9]|4[0-7])[0-9]{3}")
NATIONAL_KINDS = {"a": "prefecture", 0: "designated_city_ward", 1: "designated_city",
                  2: "city", 3: "town_or_village", 9: "combined_area"}
NATIONAL_COUNTS = {"prefecture": 47, "designated_city_ward": 175, "special_ward": 23,
                   "designated_city": 20, "city": 769, "town_or_village": 916,
                   "combined_area": 1}
HAMADORI = {"07204": "いわき市", "07209": "相馬市", "07212": "南相馬市",
            "07541": "広野町", "07542": "楢葉町", "07543": "富岡町", "07544": "川内村",
            "07545": "大熊町", "07546": "双葉町", "07547": "浪江町", "07548": "葛尾村",
            "07561": "新地町", "07564": "飯舘村"}
HAMAMATSU = {"22138": "浜松市中央区", "22139": "浜松市浜名区", "22140": "浜松市天竜区"}
OLD_HAMAMATSU = {f"2213{i}" for i in range(1, 8)}
CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]*)")
NATIONAL_COLUMNS = tuple("ABCDEFGHIJKLMNOPQRSTUVWXYZ") + ("BV", "BW", "BX", "BY", "BZ")


def check_workbook(book):
    members = book.infolist()
    if len({member.filename for member in members}) != len(members) or sum(
            member.file_size for member in members) > MAX_XLSX_BYTES:
        raise ValueError("Unexpected IPSS workbook archive layout or size")


def workbook_tables(book):
    sheets = read_xml(book, "xl/workbook.xml").findall(f".//{XLSX}sheet")
    relations = read_xml(book, "xl/_rels/workbook.xml.rels")
    worksheet_type = REL[1:-1] + "/worksheet"
    targets = {node.get("Id"): node.get("Target") for node in relations
               if node.get("Type") == worksheet_type}
    tables = {}
    for sheet in sheets:
        name = sheet.attrib["name"]
        target = targets[sheet.attrib[f"{REL}id"]]
        if name in tables or not re.fullmatch(r"worksheets/sheet[1-9][0-9]*\.xml", target):
            raise ValueError(f"Unexpected worksheet: {name!r}, {target!r}")
        tables[name] = "xl/" + target
    return tables


def shared_strings(book):
    root = read_xml(book, "xl/sharedStrings.xml")
    # Ignore phonetic guide text (rPh), which Excel displays separately.
    return [
        "".join(node.text or "" for node in item.findall(f"{XLSX}t")
                + item.findall(f"{XLSX}r/{XLSX}t"))
        for item in root
    ]


def sheet_rows(book, member, strings, columns, last_row=None):
    with book.open(member) as stream:
        sheet = None
        previous = 0
        for event, element in ET.iterparse(stream, events=("start", "end")):
            if event == "start" and element.tag == f"{XLSX}sheetData":
                sheet = element
            if event != "end" or element.tag != f"{XLSX}row":
                continue
            row = int(element.attrib["r"])
            if sheet is None or row <= previous:
                raise ValueError(f"Unexpected row order: {member}:{row}")
            if last_row is not None and row > last_row:
                return
            previous = row
            cells = {}
            for cell in element.iterfind(f"{XLSX}c"):
                ref = CELL.fullmatch(cell.attrib["r"])
                if ref is None or int(ref[2]) != row:
                    raise ValueError(f"Unexpected cell reference: {member}:{cell.attrib['r']}")
                column = ref[1]
                if column in columns:
                    if column in cells:
                        raise ValueError(f"Duplicate XLSX cell: {member}:{column}{row}")
                    cells[column] = cell_value(cell, strings)
            yield row, tuple(cells.get(column) for column in columns)
            sheet.remove(element)


def area_code(raw):
    code = f"{raw:05d}" if type(raw) is int else raw
    if not isinstance(code, str) or not CODE.fullmatch(code):
        raise ValueError(f"Invalid area code: {raw!r}")
    return code


def population(year, total, ages, context, subtotals):
    if type(total) is not int or total <= 0 or len(ages) != len(AGE_BANDS):
        raise ValueError(f"Invalid total or age columns: {context}")
    if any(type(n) is not int or n < 0 for n in ages) or sum(ages) != total:
        raise ValueError(f"Age counts do not match total: {context}")
    counts = {name: sum(ages[span]) for name, span in AGE_GROUPS.items()}
    if tuple(counts[name] for name in AGE_GROUPS if name != "20-29") != subtotals:
        raise ValueError(f"Age counts do not match source subtotals: {context}")
    return {
        "year": year,
        "kind": "census_base" if year == 2020 else "projection",
        "population": total,
        "age5": list(ages),
        "ageGroups": counts,
    }


def read_national(path):
    areas = {}
    headers = {}
    with ZipFile(path) as book:
        check_workbook(book)
        tables = workbook_tables(book)
        if set(tables) != {"Sheet1"}:
            raise ValueError("Expected the IPSS national worksheet Sheet1")
        for number, row in sheet_rows(book, tables["Sheet1"], shared_strings(book), NATIONAL_COLUMNS):
            if number <= 5:
                headers[number] = row
                continue
            raw_code, raw_kind, prefecture, name, year_label, total, *values = row
            code = area_code(raw_code)
            kind = NATIONAL_KINDS[raw_kind]
            if not isinstance(prefecture, str) or not prefecture or (code.endswith("000") != (kind == "prefecture")):
                raise ValueError(f"Invalid geography: national row {number}")
            if kind == "prefecture":
                if name is not None:
                    raise ValueError(f"Unexpected prefecture contents: {code}")
                name = prefecture
            if not isinstance(name, str) or not name:
                raise ValueError(f"Missing area name: {code}")
            if kind == "designated_city_ward" and "13101" <= code <= "13123":
                kind = "special_ward"
            if year_label not in YEAR_LABELS:
                raise ValueError(f"Unexpected year at national row {number}: {year_label!r}")
            year = YEARS[YEAR_LABELS.index(year_label)]
            geography = "2023-12-01"
            source_area = {
                "areaCode": code, "areaName": name, "prefectureName": prefecture, "geographyType": kind,
                "geographyDate": geography, "source": "national",
                "retiredOn": "2024-01-01" if code in OLD_HAMAMATSU else None,
            }
            area = areas.setdefault(code, {**source_area, "series": {}})
            if any(area[key] != value for key, value in source_area.items()) or year in area["series"]:
                raise ValueError(f"Conflicting area metadata or duplicate year: {code}, {year}")
            area["series"][year] = population(year, total, values[:20], f"{code} {year}", tuple(values[20:]))

    kinds = Counter(area["geographyType"] for area in areas.values())
    if (headers[4][:6] != ("コード", "市などの別", "都道府県", "市区町村", "年", "総数")
            or headers[5][5:26] != ("計", *AGE_LABELS)
            or headers[4][26:29] != ("（再掲）\n0～14歳", "（再掲）\n15～64歳", "（再掲）65歳以上")
            or headers[5][29:31] != ("（再掲）65～74歳", "（再掲）75歳以上")):
        raise ValueError("Unexpected IPSS national table headers")
    if kinds != NATIONAL_COUNTS or any(set(area["series"]) != set(YEARS) for area in areas.values()):
        raise ValueError("Unexpected number of national areas or years")
    if set(areas) & (HAMADORI.keys() | HAMAMATSU.keys()) or not OLD_HAMAMATSU <= areas.keys():
        raise ValueError("Unexpected Hamadori/Hamamatsu national codes")
    if areas["07999"]["geographyType"] != "combined_area" or areas["07999"]["areaName"] != "浜通り地域":
        raise ValueError("Missing Hamadori combined area")
    for code, area in areas.items():
        prefecture = areas[code[:2] + "000"]
        if area["prefectureName"] != prefecture["areaName"]:
            raise ValueError(f"Area-to-prefecture mismatch: {code}")
    return areas


def compare_prefectures(areas):
    by_prefecture = defaultdict(list)
    for code, area in areas.items():
        if area["geographyType"] not in {"prefecture", "designated_city_ward"}:
            by_prefecture[code[:2] + "000"].append(area)
    for code, area in areas.items():
        if area["geographyType"] != "prefecture":
            continue
        for year, record in area["series"].items():
            ages = (child["series"][year]["age5"] for child in by_prefecture[code])
            if record["age5"] != [sum(counts) for counts in zip(*ages, strict=True)]:
                raise ValueError(f"Prefecture age totals do not match component areas: {code} {year}")


def read_hamamatsu(path):
    areas = {}
    with ZipFile(path) as book:
        check_workbook(book)
        tables = workbook_tables(book)
        if set(tables) != {f"{code}_{name}" for code, name in HAMAMATSU.items()}:
            raise ValueError("Unexpected Hamamatsu reference worksheets")
        strings = shared_strings(book)
        for code, name in HAMAMATSU.items():
            sheet = tables[f"{code}_{name}"]
            rows = dict(sheet_rows(book, sheet, strings, tuple("ABCDEFGH"), last_row=30))
            if (rows[2][:2] != (int(code), name)
                    or rows[4] != ("男女計", *YEAR_LABELS)
                    or tuple(rows[n][0] for n in range(5, 26)) != ("総数", *AGE_LABELS)
                    or tuple(rows[n][0].strip() for n in range(26, 31)) != (
                        "（再掲）0～14歳", "（再掲）15～64歳", "（再掲）65歳以上",
                        "（再掲）65～74歳", "（再掲）75歳以上")):
                raise ValueError(f"Unexpected Hamamatsu reference table headers for {code}")
            series = {}
            for col, year in enumerate(YEARS, 1):
                ages = tuple(rows[n][col] for n in range(6, 26))
                subtotals = tuple(rows[n][col] for n in range(26, 31))
                series[year] = population(year, rows[5][col], ages, f"{code} {year}", subtotals)
            areas[code] = {
                "areaCode": code, "areaName": name, "prefectureName": "静岡県",
                "geographyType": "designated_city_ward", "geographyDate": "2024-01-01",
                "source": "hamamatsu", "retiredOn": None, "series": series,
            }
    return areas


def compare_hamamatsu(city, wards):
    for year, row in city["series"].items():
        rows = [area["series"][year] for area in wards.values()]
        totals = [sum(ages) for ages in zip(*(ward["age5"] for ward in rows), strict=True)]
        if row["age5"] != totals:
            raise ValueError(f"Hamamatsu wards do not match city age totals for {year}")


def read_source_manifest(raw_dir):
    path = raw_dir / "manifest.json"
    if path.is_symlink() or raw_dir.is_symlink() or path.stat().st_size > 64 * 1024:
        raise ValueError(f"Unexpected IPSS source manifest: {path}")
    manifest = json.loads(path.read_bytes())
    if (manifest["dataset"], manifest["releaseYear"], manifest["publishedOn"],
        manifest["sourceUrl"], manifest["terms"], manifest["license"], manifest["credit"]) != (
            DATASET, RELEASE_YEAR, PUBLISHED_ON, SOURCE_ROOT + "t-page.asp", TERMS, LICENSE, CREDIT):
        raise ValueError("Unexpected IPSS source metadata")
    if set(manifest["sourceFiles"]) != SOURCES.keys():
        raise ValueError("Expected the nationwide workbook and the Hamamatsu reference workbook")
    return manifest


def checked_paths(raw_dir, manifest):
    paths = {}
    for key, filename in SOURCES.items():
        entry = manifest["sourceFiles"][key]
        if (entry["filename"] != filename or entry["url"] != SOURCE_ROOT + "3kekka/" + filename
                or type(entry["bytes"]) is not int or not 0 < entry["bytes"] <= MAX_SOURCE_BYTES
                or not DIGEST.fullmatch(entry["sha256"])
                or datetime.fromisoformat(entry["fetchedAt"]).utcoffset() is None):
            raise ValueError(f"Unexpected IPSS workbook metadata: {key}")
        path = raw_dir / filename
        if path.is_symlink() or path.stat().st_size != entry["bytes"]:
            raise ValueError(f"IPSS workbook size or path differs from the manifest: {path}")
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
                raise ValueError(f"IPSS workbook SHA-256 differs from the manifest: {path}")
        paths[key] = path
    return paths


def package_release(source, areas, hamadori):
    prefectures = {}
    payloads = {}
    by_prefecture = defaultdict(dict)
    for code, area in areas.items():
        by_prefecture[code[:2]][code] = area
    for prefix, members in by_prefecture.items():
        payload = json_bytes({
            "dataset": DATASET, "schemaVersion": SCHEMA_VERSION, "prefectureCode": prefix,
            "areas": members, "combinedAreas": {"fukushima_hamadori": hamadori} if prefix == "07" else {},
        })
        if len(payload) > MAX_SHARD_BYTES:
            raise ValueError(f"IPSS prefecture shard exceeds size limit: {prefix}")
        prefectures[prefix] = {
            "path": f"prefectures/{prefix}.json", "sha256": sha256(payload).hexdigest(),
            "areaCount": len(members),
        }
        payloads[prefix] = payload
    index = {
        **source, "schemaVersion": SCHEMA_VERSION, "years": list(YEARS), "baseYear": YEARS[0],
        "referenceMonthDay": "10-01", "unit": "人", "age5Bands": list(AGE_BANDS),
        "ageGroupBands": list(AGE_GROUPS), "areaCount": len(areas), "prefectures": prefectures,
        "missingAreas": dict.fromkeys(HAMADORI, "hamadori_combined_only"),
        "methods": {
            "population": "男女計。20代は20～24歳と25～29歳の合計。各年10月1日現在。",
            "years": "2020年は国勢調査を基にした実績。2025年から2050年までは5年ごとの2023年公表推計。",
            "geography": "全国表は2023年12月1日の行政区域。政令市計と区を合算しない。",
            "hamamatsu": "2024年1月1日再編後の3区は参考表。旧7区にはretiredOnを付記。",
            "hamadori": "浜通り13市町村は広域推計。原表の07999は県07ファイルのcombinedAreasに収録。",
        },
    }
    return {**index, "version": sha256(json_bytes(index)).hexdigest()}, payloads


def build_release(raw_dir):
    source = read_source_manifest(raw_dir)
    paths = checked_paths(raw_dir, source)
    national = read_national(paths["national"])
    supplemental = read_hamamatsu(paths["hamamatsu"])
    compare_prefectures(national)
    compare_hamamatsu(national["22130"], supplemental)
    hamadori = national.pop("07999")
    hamadori["sourceCode"] = hamadori.pop("areaCode")
    hamadori["memberMunicipalities"] = HAMADORI
    return package_release(source, {**national, **supplemental}, hamadori)


def read_published_manifest(output):
    path = output / "current.json"
    if path.is_symlink() or output.is_symlink() or path.stat().st_size > 64 * 1024:
        raise ValueError(f"Unexpected IPSS published manifest: {path}")
    raw = path.read_bytes()
    manifest = json.loads(raw)
    index = {key: value for key, value in manifest.items() if key != "version"}
    prefectures = manifest["prefectures"]
    if (raw != json_bytes(manifest) or manifest["dataset"] != DATASET or manifest["schemaVersion"] != SCHEMA_VERSION
            or manifest["releaseYear"] != RELEASE_YEAR or manifest["years"] != list(YEARS)
            or sha256(json_bytes(index)).hexdigest() != manifest["version"]
            or set(prefectures) != PREFECTURES):
        raise ValueError("Unexpected IPSS publication manifest")
    for prefix, entry in prefectures.items():
        if (entry["path"] != f"prefectures/{prefix}.json"
                or type(entry["areaCount"]) is not int or entry["areaCount"] <= 0
                or not DIGEST.fullmatch(entry["sha256"])):
            raise ValueError(f"Unexpected IPSS prefecture index entry: {prefix}")
    if sum(entry["areaCount"] for entry in prefectures.values()) != manifest["areaCount"]:
        raise ValueError("IPSS publication area count mismatch")
    return manifest


def read_prefecture(output, manifest, prefix):
    if prefix not in PREFECTURES:
        raise ValueError(f"Invalid IPSS prefecture code: {prefix!r}")
    entry = manifest["prefectures"][prefix]
    shard = f"prefectures/{prefix}.json"
    path = output / shard
    if (entry["path"] != shard or output.is_symlink() or path.parent.is_symlink() or path.is_symlink()
            or path.stat().st_size > MAX_SHARD_BYTES):
        raise ValueError(f"Unexpected IPSS prefecture shard: {path}")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != entry["sha256"]:
        raise ValueError(f"IPSS published shard SHA-256 mismatch: {path}")
    document = json.loads(raw)
    areas = document["areas"]
    if (document["dataset"] != DATASET or document["schemaVersion"] != SCHEMA_VERSION
            or document["prefectureCode"] != prefix or len(areas) != entry["areaCount"]
            or any(not CODE.fullmatch(code) or not code.startswith(prefix) or area["areaCode"] != code
                   for code, area in areas.items())
            or areas.keys() & (HAMADORI.keys() | {"07999"})
            or set(document["combinedAreas"]) != ({"fukushima_hamadori"} if prefix == "07" else set())):
        raise ValueError(f"IPSS published shard geography mismatch: {path}")
    return document


def read_area(output, manifest, code):
    """Look up an exact area code, returning None when IPSS has no individual series."""
    code = area_code(code)
    return read_prefecture(output, manifest, code[:2])["areas"].get(code)


def verify_published(output, raw_dir):
    source = read_source_manifest(raw_dir)
    checked_paths(raw_dir, source)
    manifest = read_published_manifest(output)
    if any(manifest[key] != value for key, value in source.items()):
        raise ValueError("IPSS published source metadata differs from the retained original")
    shards = output / "prefectures"
    if shards.is_symlink() or {path.name for path in shards.iterdir()} != {f"{prefix}.json" for prefix in PREFECTURES}:
        raise ValueError("IPSS published prefecture inventory differs from the manifest")
    for prefix in sorted(PREFECTURES):
        read_prefecture(output, manifest, prefix)
    return manifest


def verify_release(output, manifest, payloads):
    if read_published_manifest(output) != manifest:
        raise ValueError("IPSS published manifest differs from the generated release")
    shards = output / "prefectures"
    if shards.is_symlink() or {path.name for path in shards.iterdir()} != {f"{prefix}.json" for prefix in payloads}:
        raise ValueError("IPSS published prefecture inventory differs from the manifest")
    for prefix, expected in payloads.items():
        path = shards / f"{prefix}.json"
        if path.is_symlink() or path.stat().st_size != len(expected) or path.read_bytes() != expected:
            raise ValueError(f"IPSS published file differs from the generated release: {path}")


def write_release(output, manifest, payloads):
    shards = output / "prefectures"
    if output.is_symlink() or shards.is_symlink():
        raise ValueError(f"Unexpected symbolic link in IPSS publish destination: {output}")
    shards.mkdir(parents=True, exist_ok=True)
    if {path.name for path in shards.iterdir()} - {f"{prefix}.json" for prefix in payloads}:
        raise ValueError("Unexpected files in the IPSS publish destination")
    files = {shards / f"{prefix}.json": payload for prefix, payload in payloads.items()}
    files[output / "current.json"] = json_bytes(manifest)
    if any(path.is_symlink() or path.exists() and not path.is_file() for path in files):
        raise ValueError(f"Unexpected file in the IPSS publish destination: {output}")
    for path, data in files.items():
        if path.exists() and path.stat().st_size == len(data) and path.read_bytes() == data:
            continue
        staging = None
        try:
            with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                staging = Path(stream.name)
                stream.write(data)
            staging.chmod(0o644)
            staging.replace(path)
        finally:
            if staging is not None:
                staging.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=PUBLISHED)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify", action="store_true", help="Rebuild in memory and compare with published files")
    modes.add_argument("--verify-published", action="store_true", help="Check source and release hashes without parsing Excel")
    args = parser.parse_args()
    try:
        if args.verify_published:
            manifest = verify_published(args.output, args.raw_dir)
        else:
            manifest, payloads = build_release(args.raw_dir)
            if args.verify:
                verify_release(args.output, manifest, payloads)
            else:
                write_release(args.output, manifest, payloads)
    except (BadZipFile, ET.ParseError, KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f"IPSS publication failed: {error}\n")
    print(f"IPSS {manifest['releaseYear']}: {manifest['areaCount']} areas, version {manifest['version']}")


if __name__ == "__main__":
    main()
