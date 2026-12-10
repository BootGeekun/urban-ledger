"""Read the structural categories in the 2013 housing survey's retained XLS originals."""

from hashlib import sha256
import json
import re
from unicodedata import normalize

from extract_housing_rent_2013 import XLRD_VERSION, XLRD_INSTALL
from publish_housing_rent import MARKERS

ESTAT = "https://www.e-stat.go.jp/stat-search"
DEFINITION = "https://www.stat.go.jp/data/jyutaku/2013/pdf/giy14_2.pdf"
CD_RENT = {"(CD-29)", "(CD-29A)"}
PERIODS_2013 = (
    ("1950年以前", "昭和25年以前"),
    ("1951～1960年", "昭和26年～35年"),
    ("1961～1970年", "昭和36年～45年"),
    ("1971～1980年", "昭和46年～55年"),
    ("1981～1990年", "昭和56年～平成２年"),
    ("1991～1995年", "平成３年～７年"),
    ("1996～2000年", "平成８年～12年"),
    ("2001～2005年", "平成13年～17年"),
    ("2006～2010年", "平成18年～22年"),
    ("2011～2013年9月", "平成23年～25年９月"),
)


def compact(text):
    return "".join(normalize("NFKC", text).split())


def archive_path(raw, entry, table):
    code, identifier = entry["areaCode"], entry["statInfId"]
    filename = f"table-{table}-{code}-{identifier}.xls"
    if (not re.fullmatch(r"[0-9]{12}", identifier) or entry["tableNumber"] != table
            or filename != entry["archive"]):
        raise ValueError(f"{code}: unexpected 2013 source identity")
    path = raw / filename
    if not 0 < path.stat().st_size <= 128 * 1024 or path.stat().st_size != entry["archiveBytes"]:
        raise ValueError(f"{filename}: unexpected 2013 source size")
    if sha256(path.read_bytes()).hexdigest() != entry["archiveSha256"]:
        raise ValueError(f"{filename}: 2013 source SHA-256 differs")
    return path


def read_value(sheet, row, col, xlrd):
    cell = sheet.cell(row, col)
    if cell.ctype == xlrd.XL_CELL_NUMBER and 0 <= cell.value <= 2**53 - 1 and int(cell.value) == cell.value:
        return int(cell.value)
    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return None
    if cell.ctype == xlrd.XL_CELL_TEXT and cell.value in MARKERS:
        return cell.value
    raise ValueError(f"{sheet.name}:{row + 1}: invalid 2013 rent value {cell.value!r}")


def read_legacy_archive(path, entry, areas, observation, xlrd):
    national = entry["areaCode"] == "00000"
    sheet_name = "A180" if national else "A181"
    table = entry["tableNumber"]
    with xlrd.open_workbook(path, on_demand=True) as workbook:
        if workbook.sheet_names() != [sheet_name]:
            raise ValueError(f"{path.name}: unexpected 2013 sheet")
        sheet = workbook.sheet_by_index(0)
        title = "".join(sheet.cell_value(row, 8) for row in range(2, 5))
        if (compact(sheet.cell_value(2, 7)) != f"第{table}表"
                or "専用住宅の所有の関係(5区分)" not in compact(title)
                or "建築の時期(10区分)" not in compact(title)
                or "1畳当たり家賃・間代" not in compact(title).replace("･", "・")
                or "共益費" in title or "管理費" in title
                or compact(sheet.cell_value(10, 10)).split("Principal")[0] != "借家に居住する主世帯"
                or not compact(sheet.cell_value(11, 11)).startswith("専用住宅")
                or [compact(sheet.cell_value(12, col)) for col in (14, 15)] != [
                    "民営借家(木造)", "民営借家(非木造)",
                ]):
            raise ValueError(f"{path.name}: unexpected 2013 rent table layout")
        expected_areas = {code for code in areas if code[:2] == entry["areaCode"][:2]}
        found = {}
        for start, marker in enumerate(sheet.col_values(8)):
            if marker not in CD_RENT:
                continue
            code = sheet.cell_value(start + 1, 1).strip()[:5]
            if (code not in expected_areas or code in found or start + 11 >= sheet.nrows
                    or compact(sheet.cell_value(start, 7)) != "(その2.1畳当たり家賃・間代(円))"
                    or (national and start != 102)):
                raise ValueError(f"{path.name}:{start + 1}: unexpected rent block or area")
            name = re.sub(r"^[0-9]+", "", compact(sheet.cell_value(25 if national else start - 13, 7)))
            current = areas[code][0]
            if name != current["areaName"]:
                raise ValueError(f"{path.name}: unexpected name in area {code}: {name!r}")
            values = []
            for index, source_label in enumerate(("総数", *(label for _, label in PERIODS_2013))):
                row = start + 1 + index
                area_code = sheet.cell_value(row, 1).strip()
                label = compact(sheet.cell_value(row, 7)).removesuffix("に建築")
                if (label != compact(source_label) or not re.fullmatch(rf"{code}[0-9]{{2}}", area_code)
                        or sheet.cell_value(row, 0).strip() != ("180" if national else "181")
                        or sheet.cell_value(row, 5) != (76 if national else 12) + index):
                    raise ValueError(f"{path.name}:{row + 1}: unexpected 2013 rent measure or period")
                values.append({
                    kind: observation(read_value(sheet, row, column, xlrd), f"{letter}{row + 1}")
                    for kind, letter, column in (("wooden", "O", 14), ("nonWooden", "P", 15))
                })
            identifier = entry["statInfId"]
            found[code] = {
                "year": 2013, "areaName": name, "geographyType": current["geographyType"], "overall": values[0],
                "periods": [{"periodCode": f"{i:02d}", **value} for i, value in enumerate(values[1:], start=1)],
                "verification": {
                    **{key: entry[key] for key in ("tableNumber", "statInfId", "archiveSha256", "archiveBytes")},
                    "source": f"{ESTAT}/files?stat_infid={identifier}",
                    "archiveSource": f"{ESTAT}/file-download?statInfId={identifier}&fileKind=0",
                    "definitionSource": DEFINITION,
                    "sheet": sheet_name,
                },
            }
        if set(found) != expected_areas:
            raise ValueError(f"{path.name}: missing or extra 2013 region")
        return found


def read_2013(raw, areas, observation):
    import xlrd

    if xlrd.__version__ != XLRD_VERSION:
        raise ValueError(f"Expected xlrd {XLRD_VERSION}; install it with {XLRD_INSTALL}")
    manifest = json.loads((raw / "manifest.json").read_bytes())
    archives = manifest["archives"]
    if (manifest["year"] != 2013 or manifest["surveyDate"] != "2013-10-01"
            or [entry["areaCode"] for entry in archives] != [f"{n:02d}000" for n in range(48)]
            or len({entry["statInfId"] for entry in archives}) != 48):
        raise ValueError("Expected one national and 47 prefectural 2013 rent originals")
    result = {}
    for entry in archives:
        table = "101" if entry["areaCode"] == "00000" else "85"
        path = archive_path(raw, entry, table)
        try:
            edition = read_legacy_archive(path, entry, areas, observation, xlrd)
        except (xlrd.biffh.XLRDError, IndexError) as error:
            raise ValueError(f"{path.name}: invalid 2013 XLS: {error}") from error
        result.update(edition)
    return result
