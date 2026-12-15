"""Operational activity counts. These include non-residential property and rentals."""
import re

import chubu_reins
from kinki_reins import compact
from reins_report_values import count, number, require, series, text


TYPES = ("土地", "戸建", "マンション", "住宅以外建物全部", "住宅以外建物一部")
CONTRACTS = ("専属", "専任", "一般", "媒介", "売主", "代理", "媒介以外", "総", "総")
EAST_PAGES = (("東日本",), ("首都圏",), ("東京", "埼玉"), ("千葉", "神奈川"))
ACTIVITY_FIELDS = "scope area market agency type previousInventory registered closed removed inventory"


def numeric_rows(page, width):
    rows = []
    for line in page.splitlines():
        fields = text(line).split()
        if len(fields) > width and all(re.fullmatch(r"(?:[0-9][0-9,]*|-)", v) for v in fields[-width:]):
            rows.append(("".join(fields[:-width]), fields[-width:]))
    return rows


def activity_grid(page, scope, areas, period):
    header = compact(page[:400])
    require(all(area in header for area in areas) and "前月末在庫当月登録当月成約当月削除当月末在庫" in header
            and period[:4] in header and f"{int(period[-2:])}月" in header, f"{areas}: registration header changed")
    rows = numeric_rows(page, len(areas)*5)
    require(len(rows) == 55 and rows[-1][0].endswith("総合計"), f"{areas}: incomplete activity grid")
    for j, area in enumerate(areas):
        totals = []
        for i, agency in enumerate(CONTRACTS):
            market = "rent" if i == 8 else "sale"
            cells = []
            for k, name in enumerate((*TYPES, agency + "計")):
                label, raw = rows[6*i+k]
                require(label.endswith(name), f"{area}: expected {name}")
                cells.append([count(v) for v in raw[5*j:5*j+5]])
                yield [scope, area, market, agency, name if k < 5 else "全種別", *cells[-1]]
            require([sum(c) for c in zip(*cells[:-1], strict=True)] == cells[-1],
                    f"{area}: inconsistent type totals")
            totals.append(cells[-1])
        total = [count(v) for v in rows[-1][1][5*j:5*j+5]]
        require([a+b for a, b in zip(*totals[-2:], strict=True)] == total, "Sale/rent totals differ")


def usage(doc, report):
    pages = [p for p in report.split("\f") if p.strip()]
    if doc.ref == "E12":
        groups = [(scope, areas) for scope in ("会員", "圏域") for areas in EAST_PAGES]
        pages_of_stats = [("東日本", pages[0]), ("首都圏", pages[2])]
        first = 4
    elif doc.ref == "C04":
        groups = [("圏域", (name,)) for name in ("中部圏域全体", *(p for code, p in chubu_reins.PREFECTURES.values()))]
        pages_of_stats = [("中部圏", pages[0])]
        first = 1
    else:
        groups = [("会員", ("近畿圏域全体",))]
        pages_of_stats = [("近畿圏", pages[0])]
        first = 1
    require(len(pages) == first + len(groups), f"{doc.ref}: registration report page count")
    access = []
    for name, page in pages_of_stats:
        counts = re.findall(r"総アクセス件数 +([0-9,]+)", text(page))
        require(len(counts) == 1, f"{doc.ref}: missing member activity")
        access.append([name, count(counts[0])])
    stats = []
    for page, (scope, areas) in zip(pages[first:], groups, strict=True):
        stats.extend(activity_grid(page, scope, areas, doc.period))
    return [series("memberAccess", "area count", access), series("activity", ACTIVITY_FIELDS, stats)]


def west_usage(doc, report):
    page = report.split("\f")[0]
    expected = f"{doc.period[:4]}年{int(doc.period[-2:])}月"
    require("物件登録の状況" + expected in compact(page[:130]) and "当月末前月末" in compact(page[:400]),
            "West registrations: wrong edition")
    cells = numeric_rows(page, 6)
    require(len(cells) == 44, "West registration grid changed")
    rows = []
    start = 0
    for market in ("sale", "rent"):
        agency = ("専属専任媒介", "専任媒介", "一般媒介", "売主", "代理") if market == "sale" else (
            "専任媒介", "一般媒介", "貸主", "代理")
        for event in ("registered", "closed"):
            raw = []
            for label in (*agency, "計", *TYPES):
                name, fields = cells[start]
                start += 1
                require(name.endswith(label), f"West registrations: missing {label}")
                data = [count(x) for x in fields[:4]] + [number(x) for x in fields[4:]]
                raw.append(data)
                rows.append([market, event, label, *data])
            for group in (raw[:len(agency)], raw[-len(TYPES):]):
                for col, target in enumerate(raw[len(agency)]):
                    require(target is None or target == sum(r[col] for r in group), "West totals differ")
    fields = "market event category count previous fiscalYtd priorFiscalYtd inventory previousInventory"
    return [series("registration", fields, rows)]
