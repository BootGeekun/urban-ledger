"""East Japan quarterly rental/age figures and annual topical indicators."""
from collections import Counter
import re

from kinki_reins import compact
from reins_report_values import PRICE_FIELDS, count, number, prices, require, series, text


REGIONS = ("東京都", "都区部", "多摩", "埼玉県", "千葉県", "神奈川県", "横浜・川崎", "神奈川他", "首都圏")


def quarter_in(doc, report):
    start, end = int(doc.period[-2:])-2, int(doc.period[-2:])
    return re.search(doc.period[:4] + rf"年0?{start}~0?{end}月", compact(report[:500]))


def rentals(doc, report):
    require("首都圏賃貸居住用物件の取引動向" in compact(report[:240]) and quarter_in(doc, report),
            "Wrong rental edition")
    rows = []
    for page, asset in zip([p for p in report.split("\f") if p.strip()], ("マンション", "アパート"), strict=True):
        require(asset in page and "賃料(万円)建物面積(m2)m2単価(円)" in compact(page), "Wrong rental columns")
        parent, seen = None, set()
        for line in page.splitlines():
            parts = text(line).split()
            if len(parts) >= 2 and parts[1] == "件数(件)":
                parent = parts[0]
            elif parent and len(parts) in (2, 5) and re.fullmatch("[0-9,]+", parts[1]):
                area = parts[0].rstrip("*")
                n = count(parts[1])
                require((parent, area) not in seen and (n <= 1 or len(parts) == 5), "Ambiguous rental row")
                seen.add((parent, area))
                rows.append([asset, "首都圏" if parent == "都県・地域名" else parent, area, n,
                             *([number(x) for x in parts[2:]] if n > 1 else [None]*3)])
        require(Counter(p for p, area in seen) == {"都県・地域名": 6, "東京23区": 23, "横浜市": 18, "川崎市": 7},
                "Rental district coverage changed")
    return [series("residentialRents", "asset group area count rentManYen floorM2 unitYenM2", rows)]


def age_sales(doc, report):
    require(quarter_in(doc, report) and "築年帯別成約状況" in compact(report[:300]), "Wrong age topic edition")
    rows = []
    for page, asset in zip([p for p in report.split("\f") if p.strip()], ("condo", "house"), strict=True):
        lines = [text(line) for line in page.splitlines() if line.strip()]
        require("~築5年~築10年~築15年~築20年~築25年~築30年築30年~合計" in compact(page), "Age ranges changed")
        starts = [i for i, line in enumerate(lines) if line.startswith("件数(件)")]
        for area, i in zip(REGIONS, starts, strict=True):
            block = lines[i:i+9]
            require(area in block, f"Age topic: missing {area}")
            columns = [line.split() for line in block if line != area and not line.startswith("前年同期比")]
            labels = ["件数(件)", "m2単価(万円)", "価格(万円)", "専有面積(m2)"] if asset == "condo" else [
                "件数(件)", "価格(万円)", "土地面積(m2)", "建物面積(m2)"]
            require([r[0] for r in columns] == labels and all(len(r) == 9 for r in columns),
                    "Age topic: unexpected columns")
            require(sum(count(x) for x in columns[0][1:8]) == count(columns[0][8]), "Age count mismatch")
            for j, band in enumerate(("~5", "~10", "~15", "~20", "~25", "~30", "30~", "全体"), 1):
                n, a, b, c = (r[j] for r in columns)
                data = (prices(n, unit=a, price=b, floor=c, suppress=True) if asset == "condo"
                        else prices(n, price=a, land=b, floor=c, suppress=True))
                rows.append([area, asset, band, *data[:-1]])
    return [series("quarterlyAgeSales", "area kind ageBand " + PRICE_FIELDS.removesuffix(" ageYears"), rows)]


def costs(doc, report):
    require("管理費・修繕積立金" in compact(report[:250]) and doc.period + "年度" in compact(report[:250]),
            "Wrong monthly management and reserve cost edition")
    rows, by_year, history = [], [], []
    for line in report.splitlines():
        clean = text(line)
        parts = clean.split()
        if re.fullmatch(r"\S+(?: [0-9,]+ [0-9]+){3}(?: [0-9.]+){3}", clean):
            label = parts[0]
            dimension = "age" if label.startswith("築") else "units" if "戸" in label else "area"
            data, key, dest = parts[1:], [dimension, label], rows
        elif re.fullmatch(r"20[0-9]{2}(?: [0-9,]+ -?[0-9.]+){6}", clean):
            history.append([parts[0], *(number(v) for v in parts[1::2])])
            continue
        elif re.fullmatch(r"(?:19|20)[0-9]{2} [0-9]+(?: [0-9,]+ [0-9]+){3}(?: [0-9.]+){3}", clean):
            data, key, dest = parts[2:], [parts[0], count(parts[1])], by_year
        else:
            continue
        nums = [number(v) for v in data]
        for i, j, k in ((0, 2, 4), (1, 3, 5), (6, 7, 8)):
            require(abs(nums[i]+nums[j]-nums[k]) <= (1 if i < 2 else 0.011), "Monthly costs differ")
        dest.append([*key, *nums])
    require(Counter(row[0] for row in rows) == {"area": 9, "age": 4, "units": 5} and len(by_year) >= 40,
            "Cost coverage changed")
    fields = "managementYen managementYenM2 reserveYen reserveYenM2 totalYen totalYenM2"
    ratios = " managementAnnualPct reserveAnnualPct totalAnnualPct"
    data = [series("monthlyCosts", "dimension band " + fields + ratios, rows),
            series("costsByConstructionYear", "year age " + fields + ratios, by_year)]
    if history:
        require(history[-1][0] == doc.period and len(history) >= 4, "Inconsistent cost history")
        data.append(series("costTrend", "fiscalYear " + fields, history))
    return data


def age_market(doc, report):
    title = compact(report[:270])
    require("築年数から見た" in title and doc.period+"年" in title, "Unexpected age year")
    rows = []
    bands = ["築0~5年", *(f"築{n-4}~{n}年" for n in range(10, 41, 5)), "築41年~"]
    for page in report.split("\f"):
        groups = []
        for line in page.splitlines():
            parts = text(line).split()
            if len(parts) == 4 and parts[0] in bands and re.fullmatch(r"[0-9,.]+", parts[1]):
                groups.append(parts)
        if not groups:
            continue
        titles = re.findall(r"(中古マンション|中古戸建住宅)(成約|新規登録)状況", compact(page))
        require(titles == [(a, s) for a in ("中古マンション", "中古戸建住宅") for s in ("成約", "新規登録")]
                and [g[0] for g in groups] == bands * 4,
                "Annual age categories changed")
        for i, (band, price, a, b) in enumerate(groups):
            kind = "condo" if i < 18 else "house"
            data = [number(price), number(b), None, number(a)] if kind == "condo" else [
                number(price), None, number(a), number(b)]
            rows.append([kind, "contract" if i % 18 < 9 else "new", band, *data])
    require(Counter(r[0] for r in rows) == {"condo": 18, "house": 18}, "Incomplete annual age data")
    return [series("annualAgePrices", "kind stage ageBand priceManYen unitManYenM2 landM2 floorM2", rows)]


def registration_days(doc, report):
    """REINS registration to contract. Not a listing's time on a portal."""
    fiscal = doc.slot == "E06-fy"
    suffix = "年度" if fiscal else "年"
    require(f"首都圏不動産流通市場の動向({doc.period}{suffix})" in compact(report[:220]),
            "Unexpected annual registration-period cover")
    parts = report.split("■登録から成約に至る日数")
    require(len(parts) == 2, "Registration-to-contract series missing or duplicated")
    lines = [text(line) for line in parts[1].splitlines() if line.strip()]
    require("".join(map(compact, lines[:3])) ==
            "中古マンション中古戸建住宅新築戸建住宅土地" + suffix + "(日)前年比(%)" * 4,
            "Day count headings changed")
    rows = []
    for line in lines[3:]:
        cells = line.split()
        if not re.fullmatch(r"20[0-9]{2}", cells[0]):
            break
        require(len(cells) == 9 and int(cells[0]) == int(doc.period)-10+len(rows)//4,
                "Non-consecutive registration-to-contract years")
        for j, kind in enumerate(("condo", "house", "newHouse", "land")):
            days = number(cells[1+2*j])
            require(days is not None and days > 0, "Invalid time from registration to contract")
            rows.append(["fiscal" if fiscal else "calendar", cells[0], "首都圏", kind, days])
    require(len(rows) == 44 and rows[-1][1] == doc.period, "Registration-to-contract coverage changed")
    return [series("registrationToContract", "calendar year area kind days", rows)]
