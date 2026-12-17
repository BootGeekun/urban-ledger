"""Private renter households from the census municipality and ward totals."""

from datetime import date
import re

from publish_census_rental_tenure import AS_OF, DATASET, EDITION, ESTAT, ROW_FIELDS, TABLE

from .model import Analysis


def _totals(rows):
    if not isinstance(rows, list):
        return None
    totals = [row for row in rows if isinstance(row, list) and len(row) > 1 and row[1] == 1]
    if len(totals) != 1 or len(totals[0]) != len(ROW_FIELDS):
        return None
    town_code, level, town, aza, households, renters, confidentiality, merged_into, includes = totals[0]
    if ((town_code, town, aza) != ("-", "-", "-") or type(level) is not int
            or (confidentiality, merged_into, includes) != ("", "", "")
            or type(households) is not int or type(renters) is not int
            or households <= 0 or not 0 <= renters <= households):
        return None
    return households, renters


def populate(a: Analysis):
    manifest = a.ledger.manifest(DATASET)
    as_of = manifest.get("asOf")
    if ((manifest.get("schemaVersion"), manifest.get("year"), as_of,
         manifest.get("tableNumber"), manifest.get("edition")) != (1, 2025, AS_OF, TABLE, EDITION)
            or tuple(manifest.get("rowFields", ())) != ROW_FIELDS):
        raise ValueError("Unexpected Census Table 7-1 edition or row layout")
    census_date = date.fromisoformat(as_of)
    date_label = f"{census_date.year}年{census_date.month}月{census_date.day}日"

    area = a.ledger.area(DATASET, a.code)
    if area is None:
        a.limit(f"国勢調査第{TABLE}表には、{a.name}全体の民営の借家世帯の集計が掲載されていません。")
        return
    archive = manifest["archives"].get(a.code[:2], {})
    table_id = archive.get("statisticalTableId", "")
    source = archive.get("source")
    if (area.get("areaCode") != a.code or area.get("areaName") != a.name
            or archive.get("prefectureName") != a.city.get("prefectureName")
            or area.get("statisticalTableId") != table_id
            or not isinstance(table_id, str) or not re.fullmatch(r"[0-9]{12}", table_id)
            or source != f"{ESTAT}files?stat_infid={table_id}"):
        a.limit(f"国勢調査第{TABLE}表の民営の借家世帯は、{a.name}の集計範囲と出典の対応を確認できません。")
        return
    counts = _totals(area.get("rows"))
    if counts is None:
        a.limit(f"国勢調査第{TABLE}表の民営の借家世帯は、{a.name}全体の割合を算出できる公表値がそろいません。")
        return
    households, renters = counts
    percent = renters / households * 100
    a.add("renter_share", DATASET, as_of,
          f"{date_label}時点の{a.name}では、住宅に住む一般世帯{households:,}世帯のうち、"
          f"民営の借家に住む世帯は{renters:,}世帯（{percent:.1f}%）です。国勢調査の不詳補完値です。",
          {"households": households, "privateRenters": renters, "percent": percent}, "世帯・％",
          sources=[source])
