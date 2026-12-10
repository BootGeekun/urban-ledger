#!/usr/bin/env python3
"""Publish housing stock and vacancy from the retained official survey tables."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from extract_housing_stock_2013 import ESTIMATION_2013, SURVEY_2013, read_2013
from publish_housing_rent import MARKERS, shared_strings, worksheet_rows
from publish_land_prices import package_release
from publish_retail_rent import write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
DATASET = "housing-stock"
SURVEY = "https://www.stat.go.jp/data/jyutaku/"
ESTAT = "https://www.e-stat.go.jp"
TERMS = f"{ESTAT}/terms-of-use"
FIELDS = ("totalDwellings", "occupiedDwellings", "unoccupiedDwellings", "vacantDwellings", "rentalVacantDwellings")
CATEGORIES = ("0_総数", "1_居住世帯あり", "2_居住世帯なし", "22_空き家")
PREFECTURES = {f"{code:02}000" for code in range(1, 48)}
SPECIAL_WARDS = {f"{code:05}" for code in range(13101, 13124)}
# Sampling exclusions from the Statistics Bureau's methods for each survey.
FUKUSHIMA_EXCLUSIONS = {
    2013: (("07542", "07543", "07545", "07546", "07547", "07548", "07564"),
           ("07211", "07212", "07308", "07541", "07544"), ESTIMATION_2013),
    2018: (("07545", "07546"), ("07212", "07543", "07547", "07548", "07564"),
           f"{SURVEY}2018/pdf/sui_00.pdf"),
    2023: ((), ("07212", "07543", "07545", "07546", "07547", "07548", "07564"),
           f"{SURVEY}2023/pdf/sui.pdf"),
}


def coverage_exclusions(year):
    whole, partial, source = FUKUSHIMA_EXCLUSIONS[year]
    return {
        "wholeAreaCodes": whole, "partialAreaCodes": partial,
        "affectedAreaCodes": sorted({"00000", "07000", *whole, *partial}), "source": source,
    }


@dataclass(frozen=True)
class Layout:
    stat_inf_id: str
    view_id: str
    first_data_row: int
    columns: tuple[str, ...]
    survey_title_cell: str
    table_title_cell: str
    survey_year: str
    geography_separators: str
    category_row: int
    measure_row: int
    dimension_row: int
    geography_heading: str
    rental_category: str
    area_count: int

    table_number = "001_2"  # The workbook sheet is e001_2, with an underscore.

    @property
    def headers(self):
        kind, area, *measures = self.columns
        heading = self.first_data_row - 1
        return {
            self.survey_title_cell: self.survey_year + "住宅・土地統計調査　住宅及び世帯に関する基本集計",
            self.table_title_cell: "第１－２表　居住世帯の有無(8区分)別住宅数及び住宅以外で人が居住する建物数－"
            + self.geography_separators.join(("全国", "都道府県", "市区町村")),
            f"{kind}{heading}": "地域識別コード",
            f"{area}{heading}": self.geography_heading,
            **{f"{column}{self.measure_row}": "住宅数" for column in measures},
            **{f"{column}{self.dimension_row}": "居住世帯の有無" for column in measures},
            **{f"{column}{self.category_row}": label
               for column, label in zip(measures, (*CATEGORIES, self.rental_category), strict=True)},
            **{f"{column}{self.category_row + 1}": "戸" for column in measures},
        }


LAYOUTS = {
    2018: Layout("000031865669", "0003355290", 12, ("E", "F", "G", "H", "K", "M", "O"), "D2", "D3",
                 "平成30年", "，", 9, 6, 7, "地域区分－全国・都道府県・市区町村", "222_賃貸用の住宅", 1310),
    2023: Layout("000040209842", "0004021421", 10, ("A", "B", "C", "D", "G", "I", "K"), "A1", "A2",
                 "令和５年", "、", 7, 5, 6, "地域区分", "222_賃貸用の空き家", 1283),
}


def verify_archive(raw, entry, layout):
    year = entry["year"]
    name = f"{year}-table-1-2.xlsx"
    source = {
        "archive": name, "statInfId": layout.stat_inf_id,
        "source": f"{ESTAT}/dbview?sid={layout.view_id}",
        "archiveSource": f"{ESTAT}/stat-search/file-download?statInfId={layout.stat_inf_id}&fileKind=0",
        "tableNumber": "1-2", "viewTableNumber": "1-2-1",
        "referenceDate": f"{year}-10-01", "referenceTime": "00:00",
        "surveyOutline": f"{SURVEY}{year}/tyougai.html",
        "methodSource": f"{SURVEY}{year}/pdf/riyou.pdf",
        "definitionSource": f"{SURVEY}{year}/pdf/yougo.pdf",
        "areaCount": layout.area_count,
    }
    if any(entry.get(key) != value for key, value in source.items()):
        raise ValueError(f"{year}: unexpected housing stock source or table metadata")
    path = raw / name
    if not path.is_file():
        raise ValueError(f"Missing {name}; restore the pinned workbook from {source['archiveSource']}")
    length = path.stat().st_size
    if not 0 < length <= 1024 * 1024 or length != entry["archiveBytes"]:
        raise ValueError(f"{name}: size differs from the archived workbook")
    if sha256(path.read_bytes()).hexdigest() != entry["archiveSha256"]:
        raise ValueError(f"{name}: SHA-256 differs from the archived workbook")
    return path


def geography(code, area_type):
    if not re.fullmatch(r"(?:00000|(?:0[1-9]|[1-3][0-9]|4[0-7])[0-9]{3})", code):
        return None
    if code == "00000":
        return "national" if area_type == "a" else None
    if code in PREFECTURES:
        return "prefecture" if area_type == "a" else None
    if code == "13100":
        return "special_ward_area" if area_type == "1" else None
    if code in SPECIAL_WARDS:
        return "special_ward" if area_type == "0" else None
    return {"0": "designated_city_ward", "1": "designated_city", "2": "municipality", "3": "municipality"}.get(area_type)


def project_counts(values):
    counts = {}
    markers = {}
    for field, value in zip(FIELDS, values, strict=True):
        if value is None or type(value) is int and 0 <= value <= 2**53 - 1:
            counts[field] = value
        elif value in MARKERS:
            counts[field] = None
            markers[field] = value
        else:
            raise ValueError(f"Unexpected housing stock count for {field}: {value!r}")
    if markers:
        counts["sourceMarkers"] = markers
    vacancy, rental = counts["vacantDwellings"], counts["rentalVacantDwellings"]
    if vacancy is not None and rental is not None and rental > vacancy:
        raise ValueError("Rental vacancy count exceeds the published vacancy total")
    return counts


def read_table(path, year, layout):
    headers = {}
    areas = {}
    with ZipFile(path) as workbook:
        strings = shared_strings(workbook, layout)
        for number, cells in worksheet_rows(workbook, strings, layout):
            if number < layout.first_data_row:
                headers.update({f"{column}{number}": value for column, value in cells.items()})
                continue
            area_type, area, *counts = (cells.get(column) for column in layout.columns)
            code, _, name = area.partition("_") if isinstance(area, str) else ("", "", "")
            kind = geography(code, str(area_type))
            if not kind or not name or code in areas:
                raise ValueError(f"{path.name}:{number}: invalid or duplicate housing stock region")
            areas[code] = {"year": year, "areaName": name, "geographyType": kind, **project_counts(counts)}
    if any(headers.get(cell) != value for cell, value in layout.headers.items()):
        raise ValueError(f"{path.name}: expected the Table 1-2 dwelling count headers")
    if len(areas) != layout.area_count or not {"00000", "13100", *PREFECTURES} <= areas.keys():
        raise ValueError(f"{path.name}: incomplete source geography coverage")
    return areas


def edition_counts(areas):
    stats = Counter()
    markers = Counter()
    for row in areas.values():
        for field in FIELDS:
            if row[field] is not None:
                stats["published"] += 1
                stats["zero"] += row[field] == 0
            elif marker := row.get("sourceMarkers", {}).get(field):
                markers[marker] += 1
            else:
                stats["blank"] += 1
    return {"publishedValueCount": stats["published"], "zeroValueCount": stats["zero"],
            "blankValueCount": stats["blank"], "markerCounts": dict(markers)}


def build_release(raw):
    source = json.loads((raw / "manifest.json").read_bytes())
    archives = source["archives"]
    if (source["dataset"] != DATASET or source["terms"] != TERMS
            or [entry["year"] for entry in archives] != list(LAYOUTS)):
        raise ValueError("Unexpected housing stock archive inventory")
    legacy, national_source = read_2013(raw / "2013", FIELDS, project_counts)
    annual = defaultdict(list, {code: [row] for code, row in legacy.items()})
    verification = [{
        **national_source, "year": 2013, "referenceDate": "2013-10-01", "referenceTime": "00:00",
        "surveyOutline": f"{SURVEY_2013}2.html", "methodSource": f"{SURVEY_2013}riyou.html",
        "definitionSource": f"{SURVEY_2013}pdf/giy14_1.pdf", "coverageSource": ESTIMATION_2013,
        "coverageNote": "福島県の楢葉町・富岡町・大熊町・双葉町・浪江町・葛尾村・飯舘村は全域、"
                        "田村市・南相馬市・川俣町・広野町・川内村は一部の避難地域等を抽出対象から除外しました。",
        "coverageExclusions": coverage_exclusions(2013),
        "areaCount": len(legacy), **edition_counts(legacy),
    }]
    for entry in archives:
        year = entry["year"]
        layout = LAYOUTS[year]
        path = verify_archive(raw, entry, layout)
        areas = read_table(path, year, layout)
        for code, row in areas.items():
            annual[code].append(row)
        verification.append({**entry, "coverageExclusions": coverage_exclusions(year), **edition_counts(areas)})
    return package_release({
        "dataset": DATASET, "years": [2013, *LAYOUTS], "unit": "戸", "source": SURVEY, "terms": TERMS,
        "credit": "総務省統計局「住宅・土地統計調査」確報集計第1表、住宅及び世帯に関する基本集計第1-2表（e-Stat）の原表をもとに街模様が加工",
        "markers": MARKERS,
        "methods": {
            "counts": "各調査年10月1日午前零時現在の住宅数の推計。原表から住宅の種類を限定せず、総住宅数、居住世帯あり、居住世帯なし、空き家、空き家のうち賃貸用の各戸数を掲載。",
            "vacancy": "居住世帯なしの住宅には、一時現在者のみの住宅、空き家、建築中の住宅が含まれる。空き家は原表の空き家全体。",
            "rentalVacancy": "空き家のうち新築・中古を問わず賃貸のために空き家になっている住宅。原表では2013年・2018年「賃貸用の住宅」、2023年「賃貸用の空き家」。",
            "precision": "標本誤差を含む推計値。2013年は全国・都道府県が100戸単位、市区町村が10戸単位。2018年・2023年は全国・都道府県・21大都市が100戸単位、その他の市区町村が10戸単位に四捨五入。総数に不詳を含む場合もあり、各項目を原表の掲載値で保持する。",
            "geography": "全国・都道府県と、市区・人口1万5千人以上の町村の原表掲載行を収録。調査年ごとに原表の地域コードと名称を保持し、区域の組み替えや未掲載地域・年の補完は行わない。同じ地域コードでも区域や調査範囲が年によって異なる場合がある。",
            "missing": "原表の数値0は集計した数値が表章単位に満たないことを示す。記号のセルは値nullに原表記号を併記し、空欄は値nullとする。地域の行なしと区別する。",
        },
        "yearlyVerification": verification,
    }, annual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=DATA / "raw" / DATASET)
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    args = parser.parse_args()
    try:
        manifest, payloads = build_release(args.raw)
        write_flat(args.output, manifest, payloads)
    except (OSError, ValueError, KeyError, TypeError, ParseError, BadZipFile) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(f"{len(payloads)} areas, {sum(year['areaCount'] for year in manifest['yearlyVerification'])} area-years (version {manifest['version']})")


if __name__ == "__main__":
    main()
