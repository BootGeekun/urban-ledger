"""Historical East REINS annual public PDFs, superseded by workbooks from FY2020."""
from collections import Counter
import re

from kinki_reins import compact
from regional_reins_pdf import pdf_text
from reins_report_annual import check_heading, geography, location_groups
from reins_report_values import ATTRIBUTES, LOCATION_FIELDS, count, location, require, series


def parts(line):
    # Retain horizontal whitespace. A one-sale cell in either of the two
    # detached-house columns can be the only value printed on a line.
    cells = list(re.finditer(r"\S+", line))
    i = len(cells)
    while i and re.fullmatch(r"[0-9,.]+|######", cells[i-1][0]):
        i -= 1
    if i == len(cells):
        return None
    labels = [m[0] for m in cells[:i]]
    values = [None if m[0] == "######" else m[0] for m in cells[i:]]
    return labels, values, cells[i].start()


def subrows(asset, values, start):
    if asset != "house":
        yield asset, values
        return
    require(start < 46 or start > 60, "Indeterminate detached-house column")
    if start < 46:
        size = 1 if values[0] == "1" else 6
        yield "house", values[:size]
        values = values[size:]
    if values:
        yield "newHouse", values


def historical_locations(report, year, table):
    station, kind = geography(True, table)
    check_heading(compact(report[:350]), year, table, station, kind)
    group, line_total, total = None, Counter(), {}
    result, held = [], []
    block = []
    for line in report.splitlines():
        split = parts(line)
        if split is None:
            # This row starts the printed Tokyo Toyoko-line block but has
            # no values. Preserve its line name without fabricating a sale.
            if station and line.split() == ["東横線", "渋谷"]:
                require(group is None, "Unexpected empty station")
                group = "東横線"
            continue
        labels, values, start = split
        assets = list(subrows(kind, values, start))
        if not labels or "合計" in labels[0]:
            subtotal = {key: count(data[0]) for key, data in assets}
            if station:
                require(group and block, "Empty line subtotal")
                (result if line_total == subtotal else held).extend(block)
                group, line_total, block = None, Counter(), []
            elif labels and labels[0] in ("首都圏合計", "総合計"):
                total = subtotal
            continue
        if station and len(labels) == 2:
            if group == "湘南新宿ライン" and labels[0] in ("宇都宮横須賀線", "高崎東海道線"):
                group += labels[0]
                for row in block:
                    row[1] = group
            else:
                require(group is None, f"{year}/{table}: previous line has no subtotal")
                group = labels[0]
        if not station and labels[0] in ("東京都", "埼玉県", "千葉県", "神奈川県"):
            group = labels[0]
        require(group, f"{year}/{table}: missing line or prefecture")
        for asset, data in assets:
            n = count(data[0])
            fields = data[1:-1]  # Exclude transaction volume.
            if n > 1 and asset in ("condo", "houseAll", "house") and len(fields) == 3:
                fields.append(None)
            (block if station else result).append(location(table, group, labels[-1], asset, n, fields))
            line_total[asset] += n
    require(len(result) >= (300 if station else 70) and
            (not line_total if station else line_total == total), f"{year}/{table}: unreconciled data")
    return result, held


def archive_series(bodies, year):
    found, held = {}, []
    for table in range(24, 34):
        found[table], pending = historical_locations(pdf_text(bodies[table]), year, table)
        held.extend(pending)
    result = location_groups(found, True)
    if held:
        result.append(series("unmatchedLineTotals", LOCATION_FIELDS, held,
                             hold="駅別件数の和が沿線計と一致しないため比較を保留"))
    return result
