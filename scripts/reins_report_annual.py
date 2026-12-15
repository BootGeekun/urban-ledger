"""Fiscal-year sales by municipality / line and station, with suppressed cells."""
from collections import Counter
import re

from kinki_reins import compact
from regional_reins_pdf import pdf_text
from reins_report_books import worksheets, yearbook
from reins_report_values import (ATTRIBUTES, KINDS, LOCATION_FIELDS, count, location,
                                 require, series, text)


EAST_KINDS = ("condo", "houseAll", "house", "land100to200", "land")
WEST_WARNING = "市区町村の合算と原表の圏域計が一致しないため比較を保留"


def plain(v):
    if v in (None, ""):
        return ""
    if v == 0:
        return "原表0（未特定）"
    return compact(str(v))


def geography(east, table):
    first = 24 if east else 19
    kinds = EAST_KINDS if east else KINDS
    return table >= first + len(kinds), kinds[(table - first) % len(kinds)]


def check_heading(title, year, table, station, kind):
    label = {"condo": "中古マンション", "houseAll": "戸建", "house": "戸建", "newHouse": "新築",
             "land100to200": "100~200", "land": "土地"}[kind]
    require(f"表{table}" in title and f"{year}年度" in title and label in title
            and ("駅別" if station else "町村別") in title and "成約" in title,
            f"Yearbook {year}/{table}: unexpected title")


def book_locations(rows, year, east, table):
    station, kind = geography(east, table)
    offset = 3 if station else 5 if east else 4
    title = "".join(plain(x) for row in rows[:6] for x in row)
    check_heading(title, year, table, station, kind)
    require(("線駅" in title.replace("線名", "線") if station else "所在地" in title) and "件数" in title and "価格" in title,
            f"Yearbook {year}/{table}: missing location headers")
    offsets = [(kind, offset)]
    if east and kind == "house":
        require("中古" in title and "新築" in title, "Missing separate house columns")
        offsets.append(("newHouse", offset + 6))
    result = []
    group = None
    totals = {}
    for row in rows:
        if not any(isinstance(row[i], (int, float)) for _, i in offsets):
            continue
        labels = [plain(x) for x in row[:offset]]
        if any("合計" in s or "全体" in s for s in labels):
            if labels[0] == "" and labels[1] in ("近畿圏全体", "首都圏合計", "総合計"):
                totals = {k: count(row[i]) for k, i in offsets}
            continue
        place = labels[-1]
        # A numeric zero denotes an unknown line on just this record.
        # A blank on the next record resumes the preceding named line.
        unknown = station and row[1] == 0
        if labels[1] and not unknown:
            group = labels[1]
        if not station and not place and totals:
            # A subtotal may be unlabelled. Only accept if the remaining
            # observations reconcile with the printed grand total below.
            continue
        if station and not place and group and not any(labels):
            for asset, i in offsets:
                require(sum(r[4] for r in result if r[1] == group and r[3] == asset) == count(row[i]),
                        f"Yearbook {year}/{table}: unnamed station or incorrect subtotal")
            continue
        require(group and place, f"Yearbook {year}/{table}: unnamed location")
        for asset, i in offsets:
            if row[i] in (None, "", "-"):
                continue
            raw = row[i+1:i+1+len(ATTRIBUTES[asset])]
            result.append(location(table, labels[1] if unknown else group, place, asset, row[i], raw))
    require(len(result) >= (300 if station else 70), f"Yearbook {year}/{table}: too few locations")
    if not station:
        for asset, total in totals.items():
            require(sum(r[4] for r in result if r[3] == asset) == total,
                    f"Yearbook {year}/{table}: municipality total differs")
    return result


def annual_locations(body, year, east):
    first, last = (24, 33) if east else (19, 26)
    found = {}
    for name, data in yearbook(body):
        match = re.match(r"(?:I\.)?表([0-9]+)", name)
        if not match or not first <= int(match[1]) <= last:
            continue
        for sheet, rows in worksheets(data):
            heading = re.fullmatch(r"表([0-9]+)", sheet)
            require(heading, f"Unexpected location worksheet for {year}")
            table = int(heading[1])
            require(first <= table <= last and table not in found, f"Unexpected table {table}")
            found[table] = book_locations(rows, year, east, table)
    require(found.keys() == set(range(first, last + 1)), f"{year}: missing annual locations")
    return location_groups(found, east)


def location_groups(found, east):
    groups = []
    for station, name in ((False, "municipalitySales"), (True, "stationSales")):
        rows = [r for table in sorted(found) if geography(east, table)[0] == station for r in found[table]]
        if east:
            groups.extend(checked_houses(name, rows, station))
        else:
            groups.append(series(name, LOCATION_FIELDS, rows))
    return groups


def checked_houses(name, rows, station):
    # The East book publishes the combined and separate house counts in
    # different tables. Never redistribute a discrepancy between stations.
    difference = Counter()
    for _, group, place, asset, n, *_ in rows:
        if asset in ("houseAll", "house", "newHouse"):
            difference[group, place] += n if asset == "houseAll" else -n
    ready, pending = [], []
    for row in rows:
        affected = row[3] in ("houseAll", "house", "newHouse") and difference[row[1], row[2]]
        (pending if affected else ready).append(row)
    require(station or not pending, "Municipality house counts differ between tables")
    result = [series(name, LOCATION_FIELDS, ready)]
    if pending:
        result.append(series("unmatchedHouseStations", LOCATION_FIELDS, pending,
                             hold="駅別の戸建全体と中古・新築の合計が一致しないため比較を保留"))
    return result


def pdf_municipalities(report, year, table, west):
    kind = KINDS[table - 19]
    check_heading(compact(report[:350]), year, table, False, kind)
    result, total, pref, city = [], None, None, None
    for line in report.splitlines():
        match = re.fullmatch(r"(.+?) ([0-9]+)(?: ([0-9. ]+))?", text(line).replace(",", ""))
        if not match or not re.search(r"[ぁ-鿿]", match[1]):
            continue
        label, n, fields = match.groups()
        if "全体" in label:
            total = count(n)
            continue
        if any(token in label for token in ("合計", "(", "*", "表", "単価")):
            continue
        parts = label.split()
        if parts[0].endswith("県"):
            pref, city = parts.pop(0), None
        if len(parts) >= 2 and parts[-2].endswith("市"):
            city = parts[-2]
        place = parts[-1]
        if place.endswith("区") and "市" not in place:
            require(city, f"{table}: unnamed city for ward")
            place = city + place
        require(pref, f"{table}: missing prefecture")
        data = (fields or "").split()
        result.append(location(table, pref, place, kind, n, data[:-1]))
    require(total and len(result) >= 80, f"{table}: missing municipality data")
    differs = sum(r[4] for r in result) != total
    require(west or not differs, f"{table}: inconsistent municipal total")
    return series(f"municipalitySales{table}", LOCATION_FIELDS, result, hold=WEST_WARNING if differs else "")
