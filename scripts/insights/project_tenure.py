"""Compare the share of private renter households within a single Census geography."""

from collections import defaultdict
import re

from publish_census_rental_tenure import DATASET, EDITION, ESTAT, ROW_FIELDS, TABLE, TOWN_CODE
from verify_census_consistency import verify_tenure_area

from .inputs import CODE


def _source(manifest, area, code):
    if not isinstance(manifest, dict):
        raise ValueError("Invalid Census Table 7-1 manifest")
    year = manifest.get("year")
    if (type(manifest.get("schemaVersion")) is not int or manifest["schemaVersion"] != 1
            or type(year) is not int or not 1000 <= year <= 9999
            or manifest.get("asOf") != f"{year}-10-01"
            or (manifest.get("tableNumber"), manifest.get("edition")) != (TABLE, EDITION)
            or manifest.get("rowFields") not in (ROW_FIELDS, list(ROW_FIELDS))):
        raise ValueError("Unexpected Census Table 7-1 edition or row layout")
    archives = manifest.get("archives")
    archive = archives.get(code[:2]) if isinstance(archives, dict) else None
    table_id = archive.get("statisticalTableId") if isinstance(archive, dict) else None
    if (not isinstance(table_id, str) or not re.fullmatch(r"[0-9]{12}", table_id)
            or area.get("areaCode") != code or area.get("statisticalTableId") != table_id
            or archive.get("source") != f"{ESTAT}files?stat_infid={table_id}"):
        raise ValueError("Census area and prefectural source disagree")
    return year, archive["source"]


def _rows(area):
    rows = area.get("rows")
    if not isinstance(rows, list):
        raise ValueError("Census area must contain Table 7-1 rows")
    by_code = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != len(ROW_FIELDS):
            raise ValueError("Invalid Census Table 7-1 row layout")
        code, level, town, aza, _, _, flag, target, includes = row
        if (type(level) is not int or level not in (1, 2, 3, 4)
                or not all(isinstance(value, str) for value in (code, town, aza, flag, target, includes))
                or code in by_code):
            raise ValueError("Invalid or duplicate Census Table 7-1 row")
        if level == 1:
            valid_code = (code, town, aza) == ("-", "-", "-")
        else:
            width = 6 if level == 4 else 4
            valid_code = re.fullmatch(rf"[0-9]{{{width}}}", code)
        if (not valid_code or (target and not re.fullmatch(TOWN_CODE, target))
                or (includes and not re.fullmatch(rf"{TOWN_CODE}(?:;{TOWN_CODE})*", includes))):
            raise ValueError("Invalid Census geography or confidentiality codes")
        by_code[code] = row
    if any(row[1] == 4 and by_code.get(code[:4], (None, None))[1] != 3 for code, row in by_code.items()):
        raise ValueError("Census subdivision has no source town subtotal")
    verify_tenure_area(area)
    return by_code


def _counts(row, affected_parents):
    if row is None:
        return None
    code, _, _, _, housed, renters, flag, _, _ = row
    if (flag or code in affected_parents or type(housed) is not int
            or type(renters) is not int or housed == 0):
        return None
    return housed, renters


def renter_comparisons(ledger, code, towns) -> list[dict]:
    """Compare two to four exact place names from one municipality or ward's Table 7-1."""
    if not isinstance(code, str) or not CODE.fullmatch(code):
        raise ValueError("A municipality or ward code is required")
    if (not isinstance(towns, list) or not 2 <= len(towns) <= 4
            or any(not isinstance(town, str) or not town or town != town.strip() or town == "-" for town in towns)
            or len(set(towns)) != len(towns)):
        raise ValueError("Provide two to four different Census place names")
    area = ledger.area(DATASET, code)
    if area is None:
        return []
    if not isinstance(area, dict) or not isinstance(area.get("areaName"), str) or not area["areaName"].strip():
        raise ValueError("Invalid Census area name")
    manifest = ledger.manifest(DATASET)
    year, source = _source(manifest, area, code)
    rows = _rows(area)

    # A cross-town transfer can alter the original subtotal even without a flag on that row.
    affected_parents = {
        merged_code[:4]
        for row in rows.values() if row[7] and row[0][:4] != row[7][:4]
        for merged_code in (row[0], row[7]) if rows[merged_code][1] == 4
    }
    by_name = defaultdict(list)
    for row in rows.values():
        _, level, town, aza, *_ = row
        if level == 4 and aza not in ("", "-"):
            by_name[("" if town == "-" else town) + aza].append(row)
        elif level in (2, 3) and town not in ("", "-"):
            by_name[town].append(row)
    selected = [by_name[town][0] if len(by_name[town]) == 1 else None for town in towns]
    selected_codes = {row[0] for row in selected if row is not None}
    if any(len(town_code) == 6 and town_code[:4] in selected_codes for town_code in selected_codes):
        raise ValueError("Use disjoint Census places without a town and its subdivision")

    groups = [(town, _counts(row, affected_parents)) for town, row in zip(towns, selected)]
    if sum(counts is not None for _, counts in groups) < 2:
        return []
    area_name = area["areaName"]
    total = _counts(rows.get("-"), affected_parents)
    if total is not None:
        groups.append((f"{area_name}全体", total))

    series, details, small = [], [], []
    for label, counts in groups:
        if counts is None:
            series.append({"label": label, "values": [None]})
            continue
        housed, renters = counts
        share = round(100 * renters / housed, 1)
        series.append({"label": label, "values": [share]})
        details.append(f"{label}{share:.1f}%（{renters:,}／{housed:,}世帯）")
        if housed < 100:
            small.append(label)
    caution = "国勢調査時点の居住世帯の構成。現在の募集戸数、家賃、空室や今後の需要を測る指標とは異なる。"
    if small:
        names = "、".join(small)
        caution += f"{names}は分母が100世帯未満で、1世帯の差が1ポイントを超える。"
    if any(counts is None for _, counts in groups):
        caution += "地名を一意に照合できない地域や、秘匿・合算・分母などで算出できない地域は空欄。"

    return [{
        "id": "town_renters", "title": f"{area_name}の町丁・字別の民営借家世帯の割合",
        "dataset": DATASET, "unit": "%", "periodKind": "year", "periods": [str(year)], "series": series,
        "summary": f"{year}年10月1日時点の民営借家世帯の割合は、{'、'.join(details)}。",
        "method": (
            f"国勢調査第{TABLE}表（{EDITION}）。{area_name}内の町丁・字ごとに、民営の借家に住む世帯数を"
            "住宅に住む一般世帯数で割り、小数第1位まで表示。市区全体は同表の総数を使用。"
        ),
        "caution": caution, "sources": [source],
        "credit": f"総務省統計局『国勢調査 小地域集計（{EDITION}）第{TABLE}表』（e-Stat）をもとに街模様が加工。",
    }]
