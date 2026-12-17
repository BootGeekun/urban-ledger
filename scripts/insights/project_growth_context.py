"""Regional population projections and economic census for selected project reports."""

from datetime import date

from .housing import _round_percentage
from .project_context import ECONOMIC, PROJECTIONS, compact, municipality_kind, statistical_names
from .project_tables import (PROJECTION_LABELS, PROJECTION_PUBLISHED, PROJECTION_TABLE, PROJECTION_YEARS,
                             comparison_table)


HAMAMATSU_WARDS = {"22138", "22139", "22140"}
ECONOMIC_MEASURES = (
    ("establishments", "9-1A", "事業所数", "事業所"),
    ("employees", "9-1B", "従業者数", "人"),
)


def population_projection(ledger, code, area, today):
    if today < PROJECTION_PUBLISHED:
        return None
    manifest = ledger.manifest(PROJECTIONS)
    if (manifest["schemaVersion"] != 1 or manifest["releaseYear"] != 2023 or manifest["baseYear"] != 2020
            or manifest["unit"] != "人" or tuple(manifest["years"]) != PROJECTION_YEARS
            or date.fromisoformat(manifest["publishedOn"]) != PROJECTION_PUBLISHED):
        raise ValueError("Unsupported IPSS projection edition")
    row = ledger.area(PROJECTIONS, code)
    name, kind = area["areaName"], area["geographyType"]
    if kind == "municipality":
        kind = "city" if name.endswith("市") else "town_or_village"
    hamamatsu = code in HAMAMATSU_WARDS
    source = "hamamatsu" if hamamatsu else "national"
    if (row is None or row["retiredOn"] is not None or row["areaCode"] != code or row["source"] != source
            or compact(row["areaName"]) not in statistical_names(area) or row["geographyType"] != kind
            or row["prefectureName"] != area["prefectureName"]
            or row["geographyDate"] != ("2024-01-01" if hamamatsu else "2023-12-01")):
        return None
    cells = row["series"]
    if cells.keys() != set(map(str, PROJECTION_YEARS)):
        raise ValueError(f"Incomplete population projection years: {code}")
    totals, twenties = [], []
    for year in PROJECTION_YEARS:
        cell = cells[str(year)]
        if cell["year"] != year or cell["kind"] != ("census_base" if year == 2020 else "projection"):
            raise ValueError(f"Population projection census baseline and estimate disagree: {code}/{year}")
        totals.append(cell["population"])
        twenties.append(cell["ageGroups"]["20-29"])
    if any(type(x) is not int or type(y) is not int or not 0 <= y <= x for x, y in zip(totals, twenties, strict=True)):
        raise ValueError(f"Invalid population projection counts: {code}")
    base_only = [None] * (len(PROJECTION_YEARS) - 1)
    values = [[totals[0], *base_only], [twenties[0], *base_only], [None, *totals[1:]], [None, *twenties[1:]]]
    local = ("2020年の値は、2024年の浜松市の3区の範囲に合わせた参考表の国勢調査人口です。" if hamamatsu
             else f"推計の{municipality_kind(area)}は2023年12月1日時点の区域です。")
    return comparison_table(
        PROJECTION_TABLE, PROJECTIONS, f"{name}の将来推計人口（総人口と20代）", "人", "year", PROJECTION_YEARS,
        zip(PROJECTION_LABELS, values, strict=True),
        f"2020年国勢調査では総人口{totals[0]:,}人、20代{twenties[0]:,}人でした。"
        f"2050年の推計は総人口{totals[-1]:,}人、20代{twenties[-1]:,}人です。",
        "2020年10月1日の国勢調査を基準とする令和5年推計を使用。"
        "各推計年は10月1日時点で、20代は20〜24歳と25〜29歳の合計です。" + local,
        "2025〜2050年の全ての値は2023年12月公表の推計です。"
        f"{municipality_kind(area)}全体が対象で、個別事業による将来の人口や需給の変化は分かりません。",
        [manifest["sourceUrl"], manifest["sourceFiles"][source]["url"]],
    )


def _count(value, markers):
    if type(value) is int and value >= 0:
        return value
    if value is None or (isinstance(value, str) and value in markers):
        return None
    raise ValueError("Invalid economic census count or suppression marker")


def economic_context(ledger, code, area, today, industries):
    manifest = ledger.manifest(ECONOMIC)
    survey = date.fromisoformat(manifest["referenceDate"])
    published = date.fromisoformat(manifest["published"])
    if manifest["schemaVersion"] != 1 or published < survey:
        raise ValueError("Unexpected economic census edition")
    if today < published:
        return []
    row = ledger.area(ECONOMIC, code)
    name = area["areaName"]
    kind = {"special_ward": "0", "designated_city_ward": "0", "designated_city": "1",
            "municipality": "2" if name.endswith("市") else "3"}[area["geographyType"]]
    if row is None or compact(row["areaName"]) not in statistical_names(area) or row["areaTypeCode"] != kind:
        return []

    tables = []
    sources = {source["tableNumber"]: source["source"] for source in manifest["sources"]}
    for field, table_number, title, unit in ECONOMIC_MEASURES:
        total = _count(row[field], manifest["markers"])
        if total is None:
            continue
        denom = "全産業（事業内容等不詳を除く）" if field == "establishments" else "全産業（男女計）"
        series = [(denom, [total])]
        summaries = [f"全産業の{title}は{total:,}{unit}です。"]
        for sector in industries:
            label = manifest["industries"][sector]
            count = _count(row["industries"][sector][field], manifest["markers"])
            series.append((label, [count]))
            if count is None:
                continue
            if count > total:
                raise ValueError(f"Economic census industry exceeds its denominator: {code}/{sector}/{field}")
            share = f"（全産業の{_round_percentage(count, total):.1f}%）" if total else ""
            summaries.append(f"{label}は{count:,}{unit}{share}でした。")
        method = f"経済センサス‐活動調査（{survey.year}年{survey.month}月{survey.day}日）第{table_number}表。"
        method += f"構成比の分母は同じ表の{denom}の{title}です。原表の記号や空欄は欠測として表示します。"
        tables.append(comparison_table(
            f"economic_{field}", ECONOMIC, f"{name}の{title}（経済センサス）", unit, "date", [survey],
            series, "".join(summaries), method,
            f"事業所の所在地に基づく{municipality_kind(area)}全体の集計です。現在の事業所数や住民の就業構成、計画地周辺の商圏は分かりません。",
            [sources[table_number]],
        ))
    return tables
