"""Chubu and Western Japan statistical yearbooks. The two calendars stay separate."""
from collections import defaultdict
import re

from kinki_reins import compact
from regional_reins_pdf import pdf_text
from reins_report_annual import pdf_municipalities
from reins_report_books import yearbook
from reins_report_values import (ATTRIBUTES, KINDS, PRICE_FIELDS, count, number,
                                 prices, require, series, text)


STAGES = ("contract", "new", "inventory")
CALENDARS = ("fiscal", "calendar")
LAYOUTS = ("ワンルーム", "1DK・LDK", "2DK・LDK", "3DK・LDK", "4DK・LDK", "5DK・LDK以上")
AGE = ("~築5年", "築6~10年", "築11~15年", "築16~20年", "築21~25年", "築26~30年", "築31~35年", "築36年~")
ACCESS = ("徒歩5分以内", "6~10分以内", "11~20分以内", "21分以上", "バス便")
SUBJECTS = {5: "価格帯", 6: "価格帯", 7: "価格帯", 8: "土地面積帯", 9: "面積帯", 10: "専有面積帯",
            11: "建物面積帯", 12: "築年帯", 13: "築年帯", 14: "間取り", 15: "間取り",
            16: "交通条件", 17: "交通条件"}
DISTRIBUTION_FIELDS = ("table calendar area kind stage dimension category count total sharePct "
                       "priceManYen unitManYenM2 landM2 floorM2 ageYears")
METRICS = {"価格(万円)": "price", "m2単価(万円)": "unit", "m2単価(万円/m2)": "unit",
           "面積(m2)": "land", "土地面積(m2)": "land", "専有面積(m2)": "floor",
           "建物面積(m2)": "floor", "築年(年)": "age"}


def regional_blocks(report, table, west):
    header = rf"表{table}-[0-9]+[^\n]*?\[([^\]]+)\]"
    blocks = re.split(header, report)
    groups = defaultdict(list)
    for name, block in zip(blocks[1::2], blocks[2::2], strict=True):
        groups[compact(name)].append(block)
    require(len(groups) == (23 if west else 9) and ("西日本" if west else "中部圏") in groups,
            f"Table {table}: region coverage changed")
    return [(name, "\n".join(parts)) for name, parts in groups.items()]


def basic_metrics(report, year, table, west):
    turnover = table == 18
    require(("取扱高" if turnover else "基本指標") in report[:180], "Unexpected annual release")
    rows = []
    for area, body in regional_blocks(report, table, west):
        current = re.findall(rf"(?m)(?:^|[ \t]){year}[ \t]+([0-9][0-9., \t-]+)$", body)
        require(len(current) == (2 if turnover else 6), f"Table {table}: dates for {area}")
        for i, line in enumerate(current):
            parts = line.split()
            if turnover:
                require(len(parts) == 8, "Turnover table changed")
                rows.extend([CALENDARS[i], area, kind, number(parts[j*2])] for j, kind in enumerate(KINDS))
            else:
                kind = KINDS[table-1]
                require(len(parts) == (9 if table <= 2 else 8), "Yearbook metric columns changed")
                values = dict(zip(ATTRIBUTES[kind], parts[2::2], strict=True))
                data = prices(parts[0], **values, suppress=True)
                rows.append([CALENDARS[i % 2], area, kind, STAGES[i//2], *data])
    if turnover:
        return series("annualTurnover", "calendar area kind valueOkuYen", rows)
    return series(f"annualMetrics{table}", "calendar area kind stage " + PRICE_FIELDS, rows)


def categories(table, west=True):
    if table < 8:
        return tuple("~"+str(n)+"万円" for n in (500, 1000, 1500, 2000, 2500, 3000, 4000)) + ("4001万円~",)
    if table < 12:
        nums = {10: (20, 40, 50, 60, 70, 80, 100, 120), 11: (40, 60, 80, 100, 120, 140)}.get(
            table, (100, 125, 150, 175, 200, 225, 250, 300, 400))
        if not west and table in (8, 9):
            nums = (60, 80, 100, 120, 140, 160, 180, 200) if table == 8 else (
                80, 100, 120, 140, 160, 180, 200, 300, 500)
        return tuple(f"~{v}m2" for v in nums) + (f"{nums[-1]+1}m2~",)
    if table in (12, 13):
        return AGE
    if table in (14, 15):
        return LAYOUTS[table-14:]
    return ACCESS


def split_kinds(table):
    if table in (6, 8, 11):
        return ("house", "newHouse")
    if table in (7, 9):
        return ("land",)
    if table in (13, 15, 17):
        return ("house",)
    return ("condo",)


def breakdown(table, area, asset, stage, values, labels, calendar, metrics, dimension=None):
    dimension = dimension or SUBJECTS[table]
    excluded = {"面積帯": "land", "土地面積帯": "land", "専有面積帯": "floor",
                "建物面積帯": "floor", "価格帯": "price", "築年帯": "age"}.get(dimension, "age")
    expected = set(ATTRIBUTES[asset]) - {excluded}
    require(metrics.keys() == expected and all(len(v) == len(values) for v in metrics.values()),
            f"Table {table}: {asset} {dimension} indicators changed")
    data = [count(v) for v in values]
    total = data.pop()
    require(len(data) == len(labels) and sum(data) == total, f"Table {table}: band total mismatch in {area}")
    for i, (band, n) in enumerate(zip(labels, data, strict=True)):
        summary = prices(n, suppress=True, **{name: v[i] for name, v in metrics.items()})
        yield [table, calendar, area, asset, stage, dimension, band, n, total,
               number(100*n/total) if total else None, *summary[1:]]


def distributions(report, year, table, west):
    area = "西日本" if west else "中部圏"
    body = re.split(r"表[0-9]+[-ー]2\b", report, maxsplit=1)[0]
    header = compact(body[:600]).replace(",", "")
    labels = categories(table, west)
    require(header.startswith((f"表{table}-", f"表{table}ー", f"表{table}中")) and SUBJECTS[table] in header and area in header, f"Table {table}: unexpected subject")
    for label in labels:
        marker = label.replace("万円", "").removesuffix("~").removesuffix("以上")
        require(marker in header, f"Table {table}: unexpected bands, missing {marker}")
    calendar = "calendar" if table in (12, 13) else "fiscal"
    require(("暦年" if calendar == "calendar" else "年度") in header, f"Table {table}: year basis")
    # A year is printed in the middle of its group of related lines. Pair
    # each count with the year within that group, never that of a neighbour.
    groups = re.split(r"(?:成約)?件数\(件\)", body)[1:]
    selected = [part.strip().splitlines() for part in groups
                if re.search(rf"(?m)^[^0-9\n]*{year}(?:\s|$)", part)]
    order = [(kind, stage) for stage in (STAGES if table <= 13 else STAGES[:1]) for kind in split_kinds(table)]
    require(len(selected) == len(order), f"Table {table}: {len(selected)} missing or additional distributions")
    rows = []
    for (kind, stage), lines in zip(order, selected, strict=True):
        metrics = {}
        for line in lines[1:9]:
            if "表" in line:
                break
            for label, name in METRICS.items():
                if label in line.split():
                    require(name not in metrics, f"Table {table}: repeated indicator")
                    metrics[name] = line.split(label, 1)[1].split()
                    break
        rows.extend(breakdown(table, area, kind, stage, lines[0].split(), labels, calendar, metrics))
    return series(f"annualDistribution{table}", DISTRIBUTION_FIELDS, rows)


def non_residential(report, year, west):
    require("表1売買・住宅以外の建物全部・一部の成約状況" in compact(report[:180]), "Non-residential title")
    rows, seen = [], set()
    area = None
    for line in report.splitlines():
        parts = text(line).split()
        if len(parts) > 1 and parts[1] == str(int(year)-1):
            area = parts[0]
        if parts[:1] != [year]:
            continue
        require(area and area not in seen and len(parts) in (6, 9), "Invalid non-residential annual table")
        seen.add(area)
        n, a, b, c, sub, *part = parts[1:]
        first = prices(n, price=a, land=b, floor=c, suppress=True)
        require(len(part) == 3 or count(sub) == 0, "Missing non-residential values")
        second = prices(sub, **dict(zip(("unit", "price", "floor"), part)), suppress=True)
        rows.extend([[area, "whole", *first[:-1]], [area, "part", *second[:-1]]])
    require(len(seen) == (23 if west else 9), "Non-residential areas changed")
    return series("nonResidentialSales", "area kind " + PRICE_FIELDS.removesuffix(" ageYears"), rows)


def annual_table(report, year, table, west):
    report = report.replace("〜", "~")
    if table <= 4 or table == 18:
        return basic_metrics(report, year, table, west)
    if table < 18:
        return distributions(report, year, table, west)
    if table <= 22:
        return pdf_municipalities(report, year, table, west)
    return non_residential(report, year, west)


def chubu_yearbook(body, year):
    groups = {}
    for name, data in yearbook(body):
        match = re.fullmatch(r"(I|II)\.表([0-9]+).*\.pdf", name)
        require(match, "Chubu yearbook filenames changed")
        table = 23 if match[1] == "II" and match[2] == "1" else int(match[2])
        require(1 <= table <= 23 and table not in groups, "Repeated Chubu annual table")
        groups[table] = annual_table(pdf_text(data), year, table, False)
    require(len(groups) == 23, "Incomplete Chubu annual data")
    return [groups[n] for n in sorted(groups)]
