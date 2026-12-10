"""Read the 2013 housing stock estimates from official national and prefectural XLS files."""

from hashlib import sha256
import json
import re
from unicodedata import normalize

from extract_housing_rent_2013 import XLRD_INSTALL, XLRD_VERSION

ESTAT = "https://www.e-stat.go.jp"
SURVEY_2013 = "https://www.stat.go.jp/data/jyutaku/2013/"
ESTIMATION_2013 = f"{SURVEY_2013}pdf/sui_01.pdf"
NATIONAL_ARCHIVE_ID = "000028248852"

NATIONAL_HEADERS = {"J8": "住宅総数", "J9": "総数", "K9": "居住世帯ありOccupied",
                    "K10": "総数", "N9": "居住世帯なし", "N10": "総数", "P10": "空き家",
                    "P11": "総数", "T11": "賃貸用の住宅"}
LOCAL_HEADERS = {"J8": "住宅総数", "J9": "総数", "K9": "居住世帯ありOccupied",
                 "K10": "総数", "O9": "居住世帯なしUnoccupied", "N10": "総数",
                 "P10": "空き家Vacant", "P11": "総数", "R11": "賃貸用の住宅"}


def clean(text):
    return "".join(normalize("NFKC", text).split())


def checked_archive(raw, entry):
    area = entry["areaCode"]
    identifier = entry["statInfId"]
    expected_name = f"table-1-{area}-{identifier}.xls"
    if not re.fullmatch(r"[0-9]{12}", identifier) or entry.get("archive") != expected_name:
        raise ValueError(f"{area}: invalid 2013 housing stock filename or table ID")
    path = raw / expected_name
    size = path.stat().st_size
    if not 0 < size <= 128 * 1024 or size != entry["archiveBytes"]:
        raise ValueError(f"{path.name}: unexpected archive size")
    if sha256(path.read_bytes()).hexdigest() != entry["archiveSha256"]:
        raise ValueError(f"{path.name}: SHA-256 differs from the retained XLS")
    return path


def archive_source(entry):
    national = entry["areaCode"] == "00000"
    identifier = entry["statInfId"]
    return {
        "tableNumber": "1", "viewTableNumber": "1-1" if national else "2-1",
        "source": f"{ESTAT}/stat-search/files?stat_infid={identifier}",
        "archiveSource": f"{ESTAT}/stat-search/file-download?statInfId={identifier}&fileKind=0",
        "archiveBytes": entry["archiveBytes"], "archiveSha256": entry["archiveSha256"],
        "statInfId": identifier, "worksheet": "A001" if national else "A002",
    }


def read_value(cell, xlrd):
    if cell.ctype == xlrd.XL_CELL_NUMBER and 0 <= cell.value <= 2**53 - 1 and int(cell.value) == cell.value:
        return int(cell.value)
    if cell.ctype in (xlrd.XL_CELL_BLANK, xlrd.XL_CELL_EMPTY):
        return None
    if cell.ctype == xlrd.XL_CELL_TEXT and cell.value == "-":
        return cell.value
    raise ValueError(f"Unexpected 2013 housing stock estimate {cell.value!r}")


def read_table(path, entry, fields, project_counts, xlrd):
    national = entry["areaCode"] == "00000"
    headers = NATIONAL_HEADERS if national else LOCAL_HEADERS
    title_column = 16 if national else 13
    measure_columns = "JKNPT" if national else "JKNPR"
    source = archive_source(entry)
    with xlrd.open_workbook(path, on_demand=True) as workbook:
        if workbook.sheet_names() != [source["worksheet"]]:
            raise ValueError(f"{path.name}: unexpected 2013 housing stock worksheet")
        sheet = workbook.sheet_by_index(0)
        title = clean(sheet.cell_value(3, title_column) + sheet.cell_value(3, title_column + 1))
        prefix = "第1表居住世帯の有無(9区分)別住宅数" if national else "第1表居住世帯の有無(8区分)別住宅数"
        suffix = "―全国,市部,人口集中地区,都道府県" if national else "―市区町村"
        if (not title.startswith(prefix) or not title.endswith(suffix)
                or any(clean(sheet.cell_value(int(cell[1:]) - 1, ord(cell[0]) - 65)) != expected
                       for cell, expected in headers.items())):
            raise ValueError(f"{path.name}: unexpected 2013 Table 1 heading or count columns")

        result = {}
        designated_city = None
        for line in range(18 if national else 16, sheet.nrows):
            raw_code = sheet.cell_value(line, 1)
            code = re.fullmatch(r"([0-9]{5})([0-9]{2})", str(raw_code).strip())
            if not code:
                raise ValueError(f"{path.name}:{line + 1}: invalid 2013 source area identifier")
            area, kind = code.groups()
            if national and kind in {"01", "02"} and area in {"00001", "00000"}:
                continue  # 市部 and DID aggregates are not administrative areas.
            if (area in result or sheet.cell_value(line, 5) != 1
                    or str(sheet.cell_value(line, 0)).strip() != ("001" if national else "002")
                    or (not national and area[:2] != entry["areaCode"][:2])):
                raise ValueError(f"{path.name}:{line + 1}: invalid or duplicate area {area}")
            name = re.sub(r"^[0-9]+", "", clean(sheet.cell_value(line, 7)))
            if not name:
                raise ValueError(f"{path.name}:{line + 1}: missing area name")
            if national:
                expected = "00" if area == "00000" else "20"
                if kind != expected or area[2:] != "000" or not 0 <= int(area[:2]) <= 47:
                    raise ValueError(f"{path.name}:{line + 1}: invalid national or prefectural area")
                geography = "national" if area == "00000" else "prefecture"
            elif kind == "36":
                geography = "special_ward_area" if area == "13100" else "designated_city"
                designated_city = name
            elif kind == "56" and designated_city:
                geography = "special_ward" if designated_city == "特別区部" else "designated_city_ward"
                if geography == "designated_city_ward":
                    name = f"{designated_city}　{name}"
            elif kind in {"46", "66"}:
                geography = "municipality"
                designated_city = None
            else:
                raise ValueError(f"{path.name}:{line + 1}: invalid 2013 administrative classification {kind}")

            values = [read_value(sheet.cell(line, ord(column) - 65), xlrd) for column in measure_columns]
            result[area] = {
                "year": 2013, "areaName": name, "geographyType": geography, **project_counts(values),
                "verification": {
                    **source, "sourceCells": {field: f"{column}{line + 1}"
                                              for field, column in zip(fields, measure_columns, strict=True)},
                },
            }
        return result


def read_2013(raw, fields, project_counts):
    import xlrd

    if xlrd.__version__ != XLRD_VERSION:
        raise ValueError(f"Expected xlrd {XLRD_VERSION}; install it with {XLRD_INSTALL}")
    manifest = json.loads((raw / "manifest.json").read_bytes())
    archives = manifest["archives"]
    if (manifest["year"] != 2013 or manifest["referenceDate"] != "2013-10-01"
            or manifest["referenceTime"] != "00:00"
            or [entry["areaCode"] for entry in archives] != [f"{code:02}000" for code in range(48)]
            or len({entry["statInfId"] for entry in archives}) != 48
            or archives[0]["statInfId"] != NATIONAL_ARCHIVE_ID):
        raise ValueError("Expected the 2013 national and 47 prefectural housing stock workbooks")
    areas = {}
    for entry in archives:
        path = checked_archive(raw, entry)
        try:
            rows = read_table(path, entry, fields, project_counts, xlrd)
        except (xlrd.biffh.XLRDError, IndexError) as error:
            raise ValueError(f"{path.name}: invalid 2013 XLS: {error}") from error
        if areas.keys() & rows.keys():
            raise ValueError(f"{path.name}: 2013 housing stock areas overlap another workbook")
        areas.update(rows)
    if len(areas) != 1340 or not {f"{code:02}000" for code in range(48)} <= areas.keys() or "13100" not in areas:
        raise ValueError("Expected 1,340 areas in the 2013 housing stock editions")
    return areas, archive_source(archives[0])
