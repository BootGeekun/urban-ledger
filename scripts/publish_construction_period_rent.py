#!/usr/bin/env python3
"""Publish private rents per tatami by construction period from pinned e-Stat workbooks."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from extract_construction_period_rent_2013 import PERIODS_2013, read_2013
from publish_housing_rent import MARKERS, shared_strings, worksheet_rows
from publish_land_prices import package_area_release
from publish_retail_rent import write_flat

DATASET = "construction-period-rent"
DATA = Path(__file__).resolve().parents[1] / "data"
RAW = DATA / "raw/rent/construction-period"
TERMS = "https://www.e-stat.go.jp/terms-of-use"
SOURCE = "https://www.stat.go.jp/data/jyutaku/"
SOURCE_BASE = "https://www.e-stat.go.jp/stat-search"
CITIES = set("01100 04100 11100 12100 13100 14100 14130 14150 15100 22100 22130 23100 26100 27100 27140 "
             "28100 33100 34100 40100 40130 43100".split())
PREFECTURES = {f"{prefecture:02d}000" for prefecture in range(1, 48)}
AREAS = {"00000", *PREFECTURES, *CITIES}
OVERALL = "00"
PERIODS_COMMON = ("1950年以前", "1951～1970年", "1971～1980年", "1981～1990年")
PERIODS_2001_TO_2015 = ("2001～2005年", "2006～2010年", "2011～2015年")
PERIODS_BY_YEAR = {
    2018: (*PERIODS_COMMON, "1991～1995年", "1996～2000年", *PERIODS_2001_TO_2015, "2016～2018年9月"),
    2023: (*PERIODS_COMMON, "1991～2000年", *PERIODS_2001_TO_2015, "2016～2020年", "2021～2023年9月"),
}
PERIOD_CODES = ("01", "02", "04", "05", "06", "07", "08", "09", "10", "11")


@dataclass(frozen=True)
class Layout:
    table_number: str  # Worksheet name suffix, using the workbook's underscore.
    stat_id: str
    survey_id: str
    definition_id: str
    first_data_row: int
    survey_title_cell: str
    table_title_cell: str
    survey_title: str
    columns: tuple[str, str, str, str, str, str]
    headers: dict[str, str]


LAYOUTS = {
    2018: Layout("108_2", "000031865869", "000001127155", "000031824089", 12, "D2", "D3",
                 "平成30年住宅・土地統計調査", ("E", "F", "H", "M", "N", "O"), {
                     "M6": "１畳当たり家賃", "M7": "住宅の種類", "M9": "13_民営借家", "M10": "円",
                     "N9": "131_民営借家（木造）", "O9": "132_民営借家（非木造）",
                     "E11": "地域識別コード", "F11": "地域区分－全国・都道府県", "H11": "住宅の建築の時期",
                 }),
    2023: Layout("107_2", "000040210035", "000001207800", "000040178341", 10, "A1", "A2",
                 "令和５年住宅・土地統計調査", ("A", "B", "C", "H", "I", "J"), {
                     "H5": "１畳当たり家賃", "H6": "住宅の種類", "H7": "13_民営借家", "H8": "円",
                     "I7": "131_民営借家（木造）", "J7": "132_民営借家（非木造）",
                     "A9": "地域識別コード", "B9": "地域区分", "C9": "住宅の建築の時期",
                 }),
}


def verify_source(raw, entry, layout):
    year = entry["year"]
    table = layout.table_number.replace("_", "-")
    filename = f"{year}-table-{table}-rent-per-tatami.xlsx"
    source = urlsplit(entry["source"])
    query = parse_qs(source.query)
    if (entry["tableNumber"] != table or entry["statInfId"] != layout.stat_id
            or entry["surveyDate"] != f"{year}-10-01" or entry["archive"] != filename
            or not entry["source"].startswith(f"{SOURCE_BASE}/files?") or source.fragment
            or query.get("stat_infid") != [layout.stat_id] or query.get("tstat") != [layout.survey_id]
            or query.get("toukei") != ["00200522"]
            or entry["archiveSource"] != f"{SOURCE_BASE}/file-download?statInfId={layout.stat_id}&fileKind=0"
            or entry["definitionSource"] != f"{SOURCE_BASE}/file-download?statInfId={layout.definition_id}&fileKind=2"):
        raise ValueError(f"{year}: unexpected e-Stat table or source references")
    path = raw / filename
    length = path.stat().st_size
    if not 0 < length <= 1024 * 1024 or length != entry["archiveBytes"]:
        raise ValueError(f"{filename}: workbook size differs from the archived original")
    if sha256(path.read_bytes()).hexdigest() != entry["archiveSha256"]:
        raise ValueError(f"{filename}: SHA-256 differs from the archived original")
    return path


def observation(value, source_cell):
    result = {"sourceCell": source_cell, "yenPerMonthPerTatami": None}
    if type(value) is int and 0 <= value <= 2**53 - 1:
        result["yenPerMonthPerTatami"] = value
    elif value in MARKERS:
        result["sourceSymbol"] = value
    elif value is not None:
        raise ValueError(f"{source_cell}: unexpected rent value {value!r}")
    return result


def read_edition(path, entry, layout, labels):
    year = entry["year"]
    class_col, area_col, period_col, value_col, wooden_col, non_wooden_col = layout.columns
    areas = {}
    header = {}
    structures = defaultdict(dict)
    with ZipFile(path) as workbook:
        strings = shared_strings(workbook, layout)
        for row, cells in worksheet_rows(workbook, strings, layout):
            if row < layout.first_data_row:
                header.update({f"{col}{row}": value for col, value in cells.items()})
                continue
            code, name = cells[area_col].split("_", 1)
            period, label = cells[period_col].split("_", 1)
            if code not in AREAS or not name or labels.get(period) != label:
                raise ValueError(f"{path.name}:{row}: unexpected area or construction period")
            expected_class = "1" if code in CITIES else "a"
            if str(cells[class_col]) != expected_class:
                raise ValueError(f"{path.name}:{row}: unexpected geography class for {code}")
            geography = ("national" if code == "00000" else "prefecture" if code in PREFECTURES
                         else "special_ward_area" if code == "13100" else "major_city")
            record = areas.setdefault(code, {"year": year, "areaName": name, "geographyType": geography, "periods": {}})
            if record["areaName"] != name or period in record["periods"]:
                raise ValueError(f"{path.name}:{row}: conflicting area name or repeated construction period")
            record["periods"][period] = observation(cells.get(value_col), f"{value_col}{row}")
            structures[code][period] = {
                kind: observation(cells.get(column), f"{column}{row}")
                for kind, column in (("wooden", wooden_col), ("nonWooden", non_wooden_col))
            }

    title = header.get(layout.table_title_cell)
    if (header.get(layout.survey_title_cell) != f"{layout.survey_title}　住宅及び世帯に関する基本集計"
            or title != entry["tableTitle"] or "共益費" in title or "管理費" in title
            or any(header.get(cell) != value for cell, value in layout.headers.items())):
        raise ValueError(f"{path.name}: expected the private rent column for the survey and table without fees")
    if areas.keys() != AREAS or any(set(record["periods"]) != labels.keys() for record in areas.values()):
        raise ValueError(f"{path.name}: expected 69 areas with all 10 source periods and overall")
    for record in areas.values():
        values = record["periods"]
        record["overall"] = values[OVERALL]
        record["periods"] = [{"periodCode": code, **values[code]} for code in PERIOD_CODES]
    return areas, {
        code: {
            **{key: record[key] for key in ("year", "areaName", "geographyType")},
            "overall": structures[code][OVERALL],
            "periods": [{"periodCode": period, **structures[code][period]} for period in PERIOD_CODES],
        }
        for code, record in areas.items()
    }


def structure_verification():
    periods = {
        2013: [{"periodCode": f"{i:02d}", "label": label, "sourceLabel": source_label}
               for i, (label, source_label) in enumerate(PERIODS_2013, start=1)],
        **{year: [{"periodCode": code, "label": label} for code, label in zip(PERIOD_CODES, labels, strict=True)]
           for year, labels in PERIODS_BY_YEAR.items()},
    }
    occurrences = Counter(period["label"] for year in periods.values() for period in year)
    for year in periods.values():
        for period in year:
            if occurrences[period["label"]] > 1:
                period["comparisonKey"] = period["label"]
    return [{"year": year, "surveyDate": f"{year}-10-01", "periods": labels} for year, labels in periods.items()]


def build_release(raw):
    source = json.loads((raw / "manifest.json").read_bytes())
    archives = source["archives"]
    if (source["dataset"] != DATASET or source["publisher"] != "総務省統計局" or source["terms"] != TERMS
            or source["includesCommonAndManagementFees"] is not False
            or [entry["year"] for entry in archives] != list(LAYOUTS)):
        raise ValueError("Expected the 2018 and 2023 private-rent editions without common or management fees")

    annual = defaultdict(list)
    structural = defaultdict(list)
    verification = []
    comparable = set.intersection(*(set(labels) for labels in PERIODS_BY_YEAR.values()))
    for entry in archives:
        year = entry["year"]
        layout = LAYOUTS[year]
        path = verify_source(raw, entry, layout)
        labels = dict(zip(PERIOD_CODES, PERIODS_BY_YEAR[year], strict=True))
        editions, structures = read_edition(path, entry, layout, {OVERALL: "総数", **labels})
        for code, edition in editions.items():
            annual[code].append(edition)
            structural[code].append(structures[code])
        periods = [{
            "periodCode": code, "label": label,
            **({"comparisonKey": label} if label in comparable else {}),
        } for code, label in labels.items()]
        verification.append({
            key: entry[key] for key in (
                "year", "surveyDate", "tableNumber", "tableTitle", "source", "archiveSource", "archiveSha256",
                "archiveBytes", "definitionSource", "publishedOn", "statInfId",
            )
        } | {"periods": periods, "sheet": f"e{layout.table_number}"})

    legacy = read_2013(raw / "2013", annual, observation)
    return package_area_release({
        "dataset": DATASET, "years": list(LAYOUTS), "unit": "円/月・居住室1畳",
        "source": SOURCE, "terms": TERMS, "markers": MARKERS,
        "credit": "総務省統計局「住宅・土地統計調査」（e-Stat）の公表表をもとに街模様が加工",
        "methods": {
            "measure": "専用住宅の民営借家に住む主世帯について、最近支払った1か月分の家賃の居住室1畳当たり公表平均。共益費・管理費を含まない。",
            "unit": "畳のない居住室は3.3㎡を2畳と換算。居間や寝室などの居住室の広さを用いる。玄関、浴室、廊下などは含まない。",
            "coverage": "各年の全国・47都道府県・21大都市。東京の特別区部は23区全体。大都市の各行政区の値は掲載なし。",
            "periods": "建築の時期は原表の区分。1950年以前は始期を定めない。2018年と2023年で同じ範囲の区分に同一の比較キーを付けた。総数には建築時期不詳も含まれ、不詳の値は単独で掲載されていない。",
            "interpretation": "調査年ごとの標本平均であり、募集家賃や同じ住宅の追跡結果ではない。この表には区分別の標本数や標準誤差は掲載されていない。家賃0円の集計上の扱いは確認できていない。",
            "missing": "正確な0の数値と原表の記号・空欄を区別する。記号・空欄の家賃はnull。有効な標本数が少ないかどうかはこの表の値から判定しない。",
        },
        "yearlyVerification": verification,
        "structureVerification": structure_verification(),
        "structureMethods": {
            "coverage": "木造と非木造は2013年、2018年、2023年。2013年の全構造の民営借家は掲載なし。",
            "construction": "2013年の木造は防火木造を含む。各年の比較には同じ構造と建築時期を用いる。",
            "source": "2013年の全国は第101表の入居時期総数、都道府県と21大都市は第85表。共益費・管理費を含まない欄（その2）。",
        },
    }, {code: {"areaCode": code, "annual": rows, "structureAnnual": [legacy[code], *structural[code]]}
        for code, rows in annual.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    args = parser.parse_args()
    try:
        manifest, payloads = build_release(args.raw)
        write_flat(args.output, manifest, payloads)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, BadZipFile, ParseError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    structure_years = [edition["year"] for edition in manifest["structureVerification"]]
    print(f"All structures {manifest['years']}; by structure {structure_years}: {len(payloads)} areas"
          f" (version {manifest['version']})")


if __name__ == "__main__":
    main()
