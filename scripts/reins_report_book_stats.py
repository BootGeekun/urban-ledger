"""Annual East and Kinki market segmentation and rents, alongside their station tables."""
import re

from reins_report_annual import plain
from reins_report_books import worksheets, yearbook
from reins_report_pdf_year import DISTRIBUTION_FIELDS, METRICS, STAGES, breakdown
from reins_report_values import KINDS, PRICE_FIELDS, count, number, prices, require, series


DIMENSIONS = ("価格帯", "価格帯", "価格帯", "土地面積帯", "面積帯", "専有面積帯", "建物面積帯",
              "築年帯", "築年帯", "間取り", "間取り", "交通", "交通")
EAST = ("価格帯",) * 4 + DIMENSIONS[3:11] + ("距離圏", "距離圏", "交通", "交通")
EAST_KINDS = ("condo", "houseAll", "land100to200", "land", "houseAll", "land", "condo", "houseAll",
              "condo", "house", "condo", "houseAll", "condo", "houseAll", "condo", "houseAll")
KINKI_KINDS = ("condo", "house", "land", "house", "land", "condo", "house", "condo", "house",
               "condo", "house", "condo", "house")


def segmentation(rows, table, year, east):
    offset = table - (7 if east else 5)
    subject = (EAST if east else DIMENSIONS)[offset]
    kind = (EAST_KINDS if east else KINKI_KINDS)[offset]
    area = "首都圏" if east else "近畿圏"
    header = next(i for i, row in enumerate(rows[:10]) if "計" in map(plain, row))
    titles = ["".join(map(plain, r)) for r in rows[:header]]
    require(any(subject in t and f"表{table}" in t for t in titles), f"Table {table}: expected {subject}")
    heading = list(map(plain, rows[header]))
    cal = "calendar" if "暦年" in heading else "fiscal"
    require("暦年" in heading or "年度" in heading, f"Table {table}: missing year basis")
    end = heading.index("計")
    start = next(i for i in range(1, end) if heading[i] and heading[i] not in ("暦年", "年度"))
    labels = [v.replace(",", "").replace("〜", "~") for v in heading[start:end]]
    require(3 <= len(labels) == len(set(labels)) <= 14 and all(labels), f"Table {table}: missing bins")
    assets = [kind]
    if subject in ("価格帯", "土地面積帯", "建物面積帯") and kind in ("house", "houseAll"):
        assets = ["houseAll", "house", "newHouse"] if east else ["house", "newHouse"]
    order = [(k, stage) for stage in (STAGES if subject not in ("間取り", "距離圏", "交通") else ("contract",))
             for k in assets]
    result = []
    selected = []
    for i in range(header+1, len(rows)):
        row = rows[i]
        if any(re.match(r"表[0-9]", plain(x)) for x in row[:start]):
            break
        if not plain(row[start-1]).endswith("件数(件)"):
            continue
        stamp = None
        for j, line in enumerate(rows[i:i+3]):
            if j and plain(line[start-1]).endswith("件数(件)"):
                break
            stamp = next((plain(x) for x in line[:start-1]
                          if re.fullmatch(r"20[0-9]{2}(?:\.0|\((?:中古|新築|全体)\))?", plain(x))), None)
            if stamp:
                break
        if stamp and stamp.startswith(year):
            metrics = {}
            for line in rows[i+1:i+7]:
                label = plain(line[start-1])
                if not label or label.endswith("件数(件)"):
                    break
                if label in METRICS:
                    key = METRICS[label]
                    require(key not in metrics, f"Table {table}: repeated indicator")
                    metrics[key] = line[start:end+1]
            selected.append((stamp, row[start:end+1], metrics))
    require(len(selected) == len(order), f"Table {table}: expected {len(order)}, found {len(selected)}")
    for (stamp, raw, metrics), (asset, stage) in zip(selected, order, strict=True):
        if len(assets) > 1:
            expected = {"house": "中古", "newHouse": "新築", "houseAll": "全体"}[asset]
            require(expected in stamp, f"Table {table}: detached house category changed")
        result.extend(breakdown(table, area, asset, stage, raw, labels, cal, metrics, subject))
    return result


def rent_rows(rows, sheet, year):
    labels, area = [], None
    for i, row in enumerate(rows):
        if plain(row[2]) == "年度":
            labels = [(j, plain(rows[i-1][j])) for j in range(3, len(row)) if plain(row[j]) == "件数"]
            require(labels and all(label and plain(row[j+1]) == "賃料" and plain(row[j+2]) == "m2単価"
                                   for j, label in labels), f"{sheet}: missing rent headings")
            area = None
        if row[1] and labels:
            area = plain(row[1])
        if plain(row[2]) not in (year, year+".0"):
            continue
        require(area and labels, f"{sheet}: missing rental geography")
        for j, name in labels:
            if all(x in ("", None, "-") for x in row[j:j+4]):
                continue
            n = count(row[j])
            data = [number(x) for x in row[j+1:j+4]] if n > 1 else [None]*3
            yield [sheet, area, name, n, *data]


def workbook_stats(body, year, east):
    first, last = (7, 22) if east else (5, 17)
    tables, rents, sales, outside, turnover = {}, [], [], [], []
    for name, data in yearbook(body):
        if "取扱高" in name:
            for sheet, rows in worksheets(data):
                turnover.extend(turnover_rows(rows, year, east))
            continue
        if "賃貸" in name or "住宅以外" in name or name.startswith("表3首都圏以外"):
            for sheet, rows in worksheets(data):
                title = "".join(plain(v) for row in rows[:3] for v in row)
                if "賃貸" in title:
                    prefix = "III." if name.startswith("III.") else "II."
                    rents.extend(rent_rows(rows, prefix+sheet, year))
                elif "住宅以外" in title:
                    sales.extend(non_residential(rows, year))
                elif "首都圏以外住宅の成約状況" in title:
                    outside.extend(outside_sales(rows, year))
                else:
                    raise ValueError("Unknown annual supplement")
            continue
        match = re.match(r"(?:I\.)?表([0-9]+)", name)
        if not match or not first <= int(match[1]) <= last:
            continue
        for sheet, rows in worksheets(data):
            anchor = re.fullmatch(r"表([0-9]+)(?:-1(?:~[0-9]+)?)?", sheet)
            if anchor:
                table = int(anchor[1])
                require(first <= table <= last and table not in tables, "Repeated book table")
                tables[table] = segmentation(rows, table, year, east)
    require(len(tables) == last-first+1 and rents, "Missing annual statistics or rents")
    require((32 <= len(sales) <= 42) if east else len(sales) == 26, "Missing non-residential coverage")
    groups = [series("annualDistributions", DISTRIBUTION_FIELDS, [r for n in sorted(tables) for r in tables[n]]),
              series("annualRent", "table area type count rentManYen unitYenM2 areaM2", rents),
              series("annualTurnover", "calendar area kind valueOkuYen", turnover),
              series("nonResidentialSales", "area kind " + PRICE_FIELDS.removesuffix(" ageYears"), sales)]
    if east:
        require(85 <= len(outside) <= 96, "Incomplete coverage outside Tokyo region")
        groups.append(series("outsideCapital", "area kind " + PRICE_FIELDS, outside))
    return groups


def turnover_rows(rows, year, east):
    kinds = ("condo", "houseAll", "house", "newHouse", "land100to200", "land") if east else KINDS
    names = set()
    area, calendar = None, 0
    for row in rows:
        title = re.fullmatch(r"表[0-9]+-[0-9]+取扱高\[(.+)\]", plain(row[1]))
        if title:
            require((area is None or calendar == 2) and title[1] not in names, "Annual turnover regions")
            area, calendar = title[1], 0
            names.add(area)
        elif row[2] == int(year):
            require(area and calendar < 2, "Annual turnover year")
            for j, kind in enumerate(kinds):
                yield ["fiscal" if calendar == 0 else "calendar", area, kind, number(row[3+2*j])]
            calendar += 1
    require(len(names) == (9 if east else 13) and calendar == 2, "Annual turnover regions incomplete")


def non_residential(rows, year):
    columns, area = [], None
    for row in rows:
        if row[2] == "年度":
            columns = [(i, plain(row[i+1]) == "価格") for i in range(3, len(row)) if plain(row[i]) == "件数"]
            area = None
        if row[1] and columns:
            area = plain(row[1])
        if row[2] == int(year):
            require(area and columns, "Non-residential heading missing")
            for i, whole in columns:
                if all(x in ("", None, "-") for x in row[i:i+4]):
                    continue
                n, a, b, c = row[i:i+4]
                output = (prices(n, price=a, land=b, floor=c, suppress=True) if whole else
                          prices(n, price=b, unit=a, floor=c, suppress=True))
                yield [area, "whole" if whole else "part", *output[:-1]]


def outside_sales(rows, year):
    columns, area = None, None
    for i, row in enumerate(rows):
        if row[2] == "年度":
            columns = {plain(rows[i-1][j]): j for j in range(3, len(row)) if plain(row[j]) == "件数"}
            area = None
        if row[1] and columns:
            area = plain(row[1])
        if row[2] != int(year):
            continue
        require(area and columns, "Missing outside-capital heading")
        for label, j in columns.items():
            kind = {"マンション": "condo", "戸建住宅(全体)": "houseAll", "戸建住宅(中古)": "house",
                    "戸建住宅(新築)": "newHouse", "土地(100~200m2)": "land100to200",
                    "土地(全体)": "land"}[label]
            if all(x in ("", None, "-") for x in row[j:j+4]):
                continue
            n, a, b, c = row[j:j+4]
            if kind == "condo":
                values = prices(n, unit=a, price=b, floor=c, age=row[j+4], suppress=True)
            elif kind.startswith("land"):
                values = prices(n, unit=a, price=b, land=c, suppress=True)
            else:
                values = prices(n, price=a, land=b, floor=c, age=None if kind == "newHouse" else row[j+4], suppress=True)
            yield [area, kind, *values]
