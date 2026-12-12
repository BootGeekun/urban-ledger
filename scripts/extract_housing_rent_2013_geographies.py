"""Extract direct 2013 national and prefectural rents from tables 113 and 96."""

import re

from extract_housing_rent_2013 import (
    DOWNLOAD, PREFECTURES, TABLE_TITLE, check_legacy_band_headers, open_pinned_workbook, read_region, read_values,
)


AREA_CODES = ("00000", *(f"{prefecture}000" for prefecture in PREFECTURES))
ESTAT_FILES = "https://www.e-stat.go.jp/stat-search/files"
SURVEY_RESULTS = "https://www.stat.go.jp/data/jyutaku/2013/tyousake.html"


def read_geography_archive(archive_dir, entry, expected_name):
    area, stat_id = entry["areaCode"], entry["statInfId"]
    national = area == "00000"
    worksheet = "A203" if national else "B203"
    table, scope = ("113", "全国") if national else ("96", "都道府県，21大都市")
    filename = f"table-{table}-{area}-{stat_id}.xls"
    source = f"{ESTAT_FILES}?stat_infid={stat_id}"
    download = f"{DOWNLOAD}?statInfId={stat_id}&fileKind=0"
    if (not re.fullmatch(r"[0-9]{12}", stat_id) or entry["tableNumber"] != table
            or entry["archive"] != filename or entry["archiveSource"] != download or entry["source"] != source
            or entry["areaName"] != expected_name or entry["worksheet"] != worksheet):
        raise ValueError(f"{area}: unexpected 2013 geography archive metadata")
    path = archive_dir / filename
    workbook = open_pinned_workbook(path, entry)
    try:
        if workbook.sheet_names() != [worksheet]:
            raise ValueError(f"expected only worksheet {worksheet}")
        sheet = workbook.sheet_by_name(worksheet)
        offset = 0 if national else 1
        heading = 16 + offset
        table_title = TABLE_TITLE.rsplit("―", 1)[0] + "―" + scope
        expected_rows = sheet.nrows == 58 if national else sheet.nrows > heading and (sheet.nrows - heading) % 42 == 0
        if (sheet.ncols != 32 or not expected_rows
                or sheet.cell_value(2 + offset, 8).strip() != f"第{table}表"
                or sheet.cell_value(2 + offset, 9) != table_title
                or sheet.cell_value(6 + offset, 30) != "１か月当たり家賃(円)"
                or "".join(sheet.cell_value(8 + offset, 31).split()) != "家賃0円を含まない"):
            raise ValueError("unexpected worksheet layout, area coverage or rent definition")
        check_legacy_band_headers(sheet, offset - 1)

        expected_caption = expected_name if national else area[:2] + expected_name
        source_id = area + ("00" if national else "24")
        if ("".join(sheet.cell_value(heading, 7).split()) != expected_caption
                or sheet.cell_value(heading + 1, 1).strip() != source_id):
            raise ValueError("original aggregate code or geographic caption differs")
        observation = {
            "year": 2013, "areaName": expected_name, "areaTypeCode": "a", "sourceAreaIdentifier": source_id,
            **read_values(sheet, heading, source_id),
        }
        cities = [read_region(sheet, start, area[:2]) for start in range(heading + 42, sheet.nrows, 42)]
        return observation, cities
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from error
    finally:
        workbook.release_resources()


def extract_geographies(archive_dir, manifest, city_records, prefecture_names):
    entries = manifest["archives"]
    if (manifest["year"] != 2013 or manifest["surveyDate"] != "2013-10-01"
            or manifest["source"] != SURVEY_RESULTS or manifest["meanColumn"] != "AF"
            or tuple(sorted(entry["areaCode"] for entry in entries)) != AREA_CODES
            or len({entry["statInfId"] for entry in entries}) != len(AREA_CODES)):
        raise ValueError("expected exactly one 2013 aggregate workbook for the nation and each prefecture")
    records, regional_sources, comparison = {}, {}, {}
    for entry in entries:
        area = entry["areaCode"]
        name = "全国" if area == "00000" else prefecture_names[area[:2]]
        records[area], cities = read_geography_archive(archive_dir, entry, name)
        regional_sources[area] = {key: entry[key] for key in ("source", "tableNumber", "archiveSource")}
        for code, record in cities:
            if code in comparison or record["areaTypeCode"] != "1" or code not in city_records:
                raise ValueError(f"{area}: unexpected or duplicate major-city comparison row {code}")
            comparison[code] = record
    if comparison.keys() != {code for code, row in city_records.items() if row["areaTypeCode"] == "1"}:
        raise ValueError("Table 96 and Table 84 major-city coverage differs")
    # Tables 84 and 96 publish different rounded counts for the major cities.
    # Keep their table 84 counts and compare the geography and average only.
    differences = [code for code, record in comparison.items()
                   if any(value != city_records[code][key] for key, value in record.items() if key != "rentBandCounts")]
    if differences:
        raise ValueError(f"Table 96 and Table 84 major-city records differ: {', '.join(sorted(differences))}")
    return records, regional_sources, len(comparison)
