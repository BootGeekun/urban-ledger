#!/usr/bin/env python3
"""Publish signed domestic net migration by age from retained e-Stat annual reports."""

import argparse
from collections import defaultdict
from hashlib import file_digest
import json
from pathlib import Path
import re
from string import ascii_uppercase
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from publish_housing_rent import REL_NS, SHEET_PATH, XLSX_NS, cell_value, read_xml
from publish_land_prices import package_release
from publish_retail_rent import write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
DATASET = "migration-by-age"
SURVEY = "住民基本台帳人口移動報告"
TERMS = "https://www.e-stat.go.jp/terms-of-use"
ESTAT = "https://www.e-stat.go.jp/stat-search/"
SOURCES = {
    2018: ("000031790268", "000031790269", "000031790270"),
    2019: ("000031905559", "000031905560", "000031905561"),
    2020: ("000032047247",), 2021: ("000032163880",), 2022: ("000040008306",),
    2023: ("000040139326",), 2024: ("000040271508",), 2025: ("000040428750",),
}
AGES = [f"{age}〜{age + 4}歳" for age in range(0, 90, 5)] + ["90歳以上"]
PREFECTURES = {f"{i:02}000" for i in range(1, 48)}
# In this series the wards follow their designated city (or Tokyo special wards total).
WARD_TOTALS = (
    "01100 04100 11100 12100 13100 14100 14130 14150 15100 22100 22130 "
    "23100 26100 27100 27140 28100 33100 34100 40100 40130 43100"
).split()
PUBLIC_DATES = dict(zip(SOURCES, (
    "2019-01-31", "2020-01-31", "2021-01-29", "2022-01-28",
    "2023-01-30", "2024-01-30", "2025-04-24", "2026-04-23",
), strict=True))


def archive(raw_dir, entry, year, part, table_id):
    legacy = year < 2020
    table = "16-3" if legacy else "11-3"
    name = f"{year}-table-{table}" + (f"-part{part}.xls" if legacy else ".xlsx")
    expected = {
        "year": year, "archive": name, "tableNumber": table, "statisticalTableId": table_id,
        "publicUpdateDate": PUBLIC_DATES[year],
        "source": f"{ESTAT}files?stat_infid={table_id}",
        "archiveSource": f"{ESTAT}file-download?statInfId={table_id}&fileKind=0",
        "worksheet": "移動者 総数" + "abc"[part - 1] if legacy else "b01103",
    }
    if legacy:
        expected["part"] = part
    if any(entry.get(key) != val for key, val in expected.items()):
        raise ValueError(f"{year}: unexpected source for net migration table {table_id}")
    path = raw_dir / name
    if not 0 < path.stat().st_size == entry["archiveBytes"] <= 8 * 1024 * 1024:
        raise ValueError(f"{name}: unexpected archive size")
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != entry["archiveSha256"]:
            raise ValueError(f"{name}: archive SHA-256 mismatch")
    return path


def legacy_rows(path, entry):
    import xlrd

    year = entry["year"]
    labels = [" 総 数 1)", "0～4歳", *[f"{a}～{a + 4}" for a in range(5, 90, 5)], "90歳以上"]
    with xlrd.open_workbook(path, on_demand=True) as book:
        sheet = book.sheet_by_name(entry["worksheet"])
        if (sheet.cell_value(3, 16) != "第16－３表  年齢（５歳階級），男女別転入超過数"
                or not sheet.cell_value(5, 17).strip().endswith(f": {year}")
                or sheet.cell_value(7, 7) != "移動者（外国人含む）" or sheet.cell_value(8, 7) != "総数"
                or sheet.row_values(11, 8, 28) != labels):
            raise ValueError(f"{path}: unexpected legacy table headings")
        prefixes = (range(13), range(13, 30), range(30, 48))[entry["part"] - 1]
        for number in range(14, sheet.nrows):
            row = sheet.row_values(number, 0, 28)
            if not row[0] and not row[1] and (not any(row) or row[7].strip() in (
                    "1) 総数には年齢不詳を含む。", "*) 「第16表の注」を参照")):
                continue
            code = row[1].strip()
            if (row[0] != "01603" or row[2].strip() != "0101" or row[3] != "01"
                    or not re.fullmatch("[0-9]{5}", code) or int(code[:2]) not in prefixes):
                raise ValueError(f"{path}: unexpected legacy geography at row {number + 1}")
            # Printed names contain spaces, municipal numbers, transliterations and a footnote mark.
            name = re.sub(r"^[0-9*]+|[A-Za-z.*-]+$", "", "".join(row[7].split()))
            cells = sheet.row_slice(number, 8, 28)
            if any(cell.ctype != xlrd.XL_CELL_NUMBER or not cell.value.is_integer() for cell in cells):
                raise ValueError(f"{path}: missing or invalid signed count for {code}")
            yield code, name, [int(cell.value) for cell in cells]


def signed_cell(cell, strings):
    text = cell.findtext(f"{XLSX_NS}v", "")
    if (cell.get("t", "n") == "n" and re.fullmatch(r"-[1-9][0-9]*", text)
            and cell.find(f"{XLSX_NS}f") is None):
        return int(text)
    return cell_value(cell, strings)


def modern_rows(path, entry):
    year = entry["year"]
    headings = ["総数", *[f"{a}歳～{a + 4}歳" for a in range(0, 90, 5)], "90歳以上", "0歳～14歳", "15歳～64歳", "65歳以上"]
    dimensions = ["表章項目", "国籍コード", "国籍", "時間軸（年次）コード", "時間軸（年次）", "全国・都道府県・市区町村コード", "全国・都道府県・市区町村"]
    with ZipFile(path) as book:
        sheets = read_xml(book, "xl/workbook.xml").findall(f".//{XLSX_NS}sheet")
        if len(sheets) != 1 or sheets[0].get("name") != entry["worksheet"]:
            raise ValueError(f"{path}: unexpected worksheet")
        links = read_xml(book, "xl/_rels/workbook.xml.rels")
        targets = [link.get("Target") for link in links if link.get("Id") == sheets[0].get(f"{REL_NS}id")]
        if targets != ["worksheets/sheet1.xml"] or book.getinfo(SHEET_PATH).file_size > 24 * 1024 * 1024:
            raise ValueError(f"{path}: unexpected worksheet target or size")
        # Skip phonetic annotations (rPh) attached to Japanese place names and headers.
        strings = ["".join(t.text or "" for t in (
            *s.findall(f"{XLSX_NS}t"), *s.findall(f"{XLSX_NS}r/{XLSX_NS}t"),
        )) for s in read_xml(book, "xl/sharedStrings.xml")]
        columns = (*ascii_uppercase, "AA", "AB", "AC", "AD")
        with book.open(SHEET_PATH) as stream:
            headers = {}
            number = 0
            for _, node in ElementTree.iterparse(stream):
                if node.tag != f"{XLSX_NS}row":
                    continue
                number += 1
                if node.get("r") != str(number):
                    raise ValueError(f"{path}: non-sequential rows")
                cells = {c.get("r"): c for c in node.findall(f"{XLSX_NS}c")}
                row = [signed_cell(cells[f"{k}{number}"], strings) if f"{k}{number}" in cells else None for k in columns]
                node.clear()
                if number <= 6:
                    headers[number] = row
                    if number == 6 and (headers[1][1] != f"{SURVEY} 年報" or headers[2][1] != "11-3"
                            or headers[3][1].replace("，", "、") != "年齢（５歳階級）、男女別転入超過数－全国、都道府県、市区町村"
                            or headers[4][7:] != ["総数"] * 23 or headers[5][7:] != headings
                            or headers[6] != dimensions + ["人"] * 23):
                        raise ValueError(f"{path}: unexpected net migration headings")
                    continue
                if row[1] == 61000:  # Japanese-only and foreign-only blocks follow the all-nationalities block.
                    return
                if (row[:3] != ["転入超過数", 60000, "移動者"] or str(row[3]) != f"{year}000000"
                        or row[4] != f"{year}年"):
                    raise ValueError(f"{path}: unexpected measure, nationality or year at row {number}")
                yield row[5], row[6], row[7:]
    raise ValueError(f"{path}: incomplete net migration table")


def observation(year, code, name, counts):
    if not isinstance(code, str) or not re.fullmatch("[0-9]{5}", code) or not isinstance(name, str) or not name.strip():
        raise ValueError(f"{year}: invalid net migration area {code!r}")
    if len(counts) != (20 if year < 2020 else 23) or any(type(n) is not int for n in counts):
        raise ValueError(f"{year}/{code}: expected signed integer counts for all ages")
    ages = counts[1:20]
    broad = [sum(ages[:3]), sum(ages[3:13]), sum(ages[13:])]
    if year >= 2020 and counts[20:] != broad:
        raise ValueError(f"{year}/{code}: broad age groups differ from five-year age bands")
    return {
        "year": year, "areaName": name, "netMigration": counts[0], "byAge": ages,
        "age0To14": broad[0], "age15To64": broad[1], "age65Plus": broad[2],
        "unallocatedNet": counts[0] - sum(ages),
    }


def verify_sums(year, rows):
    def values(code):
        return [rows[code]["netMigration"], *rows[code]["byAge"]]

    def reconcile(parent, children):
        totals = [sum(parts) for parts in zip(*(values(code) for code in children), strict=True)]
        if totals != values(parent):
            raise ValueError(f"{year}/{parent}: signed totals do not reconcile with subdivisions")

    if not {"00000", *PREFECTURES, *WARD_TOTALS}.issubset(rows) or any(values("00000")):
        raise ValueError(f"{year}: missing geography or nonzero national domestic balance")
    municipalities, wards = defaultdict(list), defaultdict(list)
    for code, row in sorted(rows.items()):
        if code in PREFECTURES or code == "00000":
            continue
        if row["areaName"].endswith("区"):
            parent = max((city for city in WARD_TOTALS if city[:3] == code[:3] and city < code), default=None)
            if parent is None:
                raise ValueError(f"{year}: unexpected ward {code}")
            wards[parent].append(code)
        else:
            municipalities[code[:2] + "000"].append(code)
    if set(municipalities) != PREFECTURES or set(wards) != set(WARD_TOTALS):
        raise ValueError(f"{year}: incomplete subdivision coverage")
    for parent, children in {**municipalities, **wards}.items():
        reconcile(parent, children)
    reconcile("00000", PREFECTURES)


def collect_year(year, records):
    seen, rows = set(), {}
    for code, name, counts in records:
        row = observation(year, code, name, counts)
        if code in seen:
            raise ValueError(f"{year}: repeated area {code}")
        seen.add(code)
        # These overlapping subtotals were dropped from the 2025 source.
        if name not in ("市部", "郡部") and not name.endswith(("支庁", "振興局", "郡")):
            rows[code] = row
    if len(rows) != (1965 if year < 2024 else 1961) or len(seen) - len(rows) != (421 if year < 2025 else 0):
        raise ValueError(f"{year}: unexpected net migration coverage")
    verify_sums(year, rows)
    return rows


def build_release(raw_dir):
    manifest = json.loads((raw_dir / "manifest.json").read_bytes())
    sources = manifest["sources"]
    if (manifest.get("survey") != SURVEY or manifest.get("terms") != TERMS
            or len(sources) != sum(map(len, SOURCES.values()))):
        raise ValueError("Unexpected net migration manifest")
    annual, verification = defaultdict(list), []
    expected_codes = None
    for year, ids in SOURCES.items():
        entries = [s for s in sources if s["year"] == year]
        paths = [archive(raw_dir, entry, year, i, sid)
                 for i, (entry, sid) in enumerate(zip(entries, ids, strict=True), 1)]
        reader = legacy_rows if year < 2020 else modern_rows
        rows = collect_year(year, (record for path, entry in zip(paths, entries, strict=True)
                                   for record in reader(path, entry)))
        if expected_codes is None:
            expected_codes = set(rows)
        if year == 2024:  # Hamamatsu replaced seven wards with three.
            expected_codes.difference_update(str(code) for code in range(22131, 22138))
            expected_codes.update(("22138", "22139", "22140"))
        if rows.keys() != expected_codes:
            raise ValueError(f"{year}: unexpected change to the published geography codes")
        for code, row in rows.items():
            annual[code].append(row)
        meta = entries[0] if len(entries) == 1 else {
            "year": year, "tableNumber": "16-3", "source": entries[0]["source"],
            "parts": [{**entry, "firstPrefix": low, "lastPrefix": high}
                      for entry, (low, high) in zip(entries, (("00", "12"), ("13", "29"), ("30", "47")), strict=True)],
        }
        verification.append({
            **meta, "areaCount": len(rows), "nonzeroResidualCount": sum(bool(row["unallocatedNet"]) for row in rows.values()),
            "totalColumn": "I" if year < 2020 else "H", "ageColumns": "J:AB" if year < 2020 else "I:AA",
            "broadAgeColumns": None if year < 2020 else "AB:AD",
        })
    return package_release({
        "dataset": DATASET, "years": list(SOURCES), "ageBands": AGES, "unit": "人", "terms": TERMS,
        "credit": "出典：総務省統計局「住民基本台帳人口移動報告」（e-Stat）。街模様が国内の転入超過数を抽出・加工。",
        "yearlyVerification": verification,
        "methods": {
            "source": "2018・2019年は地域コードの先頭2桁を parts の firstPrefix〜lastPrefix と照合し、該当する分冊の source を参照する。年の source は第1分冊。",
            "netMigration": "各暦年の国内の転入者数から転出者数を引いた値。男女計、外国人を含む。負の値は転出超過。国外との移動は含まない。",
            "byAge": "5歳階級と90歳以上。3区分は5歳階級から合計し、2020年以降は原表の再掲と照合。20代は20〜24歳と25〜29歳の和。",
            "unallocatedNet": "年齢不詳を含む総数から19階級の合計を引いた差。正負のある純移動の差で、特定の年齢層に配分しない。",
            "geography": "各年の地域名とコードを使用。都道府県、政令市、東京都特別区部とその下位の地域は重複する。市部・郡部、郡、支庁、振興局等の補助集計は原本で保持。",
            "series": "月次の住基ネット情報に基づく人口移動報告。転出は転入者の従前住所から数える。住民基本台帳の人口動態とは別の統計。",
        },
    }, annual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=DATA / "raw" / DATASET)
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    args = parser.parse_args()
    try:
        write_flat(args.output, *build_release(args.raw_dir))
    except (BadZipFile, ElementTree.ParseError, KeyError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
