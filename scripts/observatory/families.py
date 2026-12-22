"""Local publication units, never individual application odds."""

from collections import defaultdict
from datetime import date
import re

from .inputs import Workbook, columns, compact, csv_rows, japanese_date, number, require


def summary(area, period, age, observations):
    known = [(v, w) for v, w in observations if v is not None]
    joined = [(v, w) for v, w in known if w is not None]
    return {
        "key": str(age),
        "area": area,
        "period": period,
        "age": age,
        "listed": len(observations),
        "vacancyReported": len(known),
        "places": sum(v for v, _ in known) if known else None,
        "withVacancy": sum(v > 0 for v, _ in known) if known else None,
        "matched": len(joined),
        "fullWithQueue": sum(v == 0 and w > 0 for v, w in joined) if joined else None,
    }


def roster(label, headings, rows, title, dates):
    require(label[0].endswith(title), "Childcare table label changed")
    dates.add(japanese_date(label[0]))
    fields = columns(
        headings, ["標準地域コード", "施設番号", "施設・事業名", *(f"{i}歳児" for i in range(6)), "合計"]
    )
    table = {}
    for row in rows:
        area, fid, name, *values = [row[i] for i in fields]
        require(
            re.fullmatch(r"141(?:0[1-9]|1[0-8])", area)
            and re.fullmatch(r"[0-9]{13}", fid)
            and fid not in table
            and name.strip(),
            "Unidentified or repeated Yokohama facility",
        )
        *cells, total = [number(v, nullable=True) for v in values]
        require(total is None or sum(v for v in cells if v is not None) == total, "Age sums disagree")
        table[fid] = (area, name, cells)
    return table


def yokohama_rosters(read, index):

    dataset = read.ckan(index)
    require(dataset["name"] == "kodomo_nyusho-jokyo", "Unexpected Yokohama dataset")
    tables, dates = [], set()
    for title in ("入所児童数", "受入可能数", "入所待ち人数"):
        (url,) = [
            r["url"] for r in dataset["resources"] if title in r["name"] and r["url"].endswith(".csv")
        ]
        label, headings, *rows = csv_rows(read(url))
        table = roster(label, headings, rows, title, dates)
        tables.append(table)
    (period,) = dates
    enrolled, spaces, queues = tables
    require(
        len(enrolled) >= 800 and enrolled.keys() == spaces.keys() == queues.keys(),
        "Facility rosters differ",
    )
    groups = defaultdict(list)
    for fid, (area, name, vacancies) in spaces.items():
        require(
            queues[fid][:2] == enrolled[fid][:2] == (area, name), "Facility identity changed across files"
        )
        for code in (area, "14100"):
            for age, value in enumerate(vacancies):
                groups[code, age].append((value, queues[fid][2][age]))
    require(len(groups) == 19 * 6, "Expected all 18 wards")
    return period, spaces, queues, groups


def yokohama(read, index):
    period, _, _, groups = yokohama_rosters(read, index)
    return period, [summary(code, period, age, group) for (code, age), group in groups.items()]


def sakai(read, index):
    files = [
        (int(m[1]) + 2018, int(m[2]), url)
        for url, t in read.page(index).links
        if (m := re.search(r"/R(\d{1,2})(\d{2})nyusyo\.xlsx$", url, re.I)) and "認定こども園" in t
    ]
    require(files, "No complete Sakai monthly workbook")
    year, month, url = max(files)
    book = Workbook(read(url))
    data = book.rows("公表")
    description = compact(data[2][0])
    period = japanese_date(description)
    stamp = japanese_date(description.split("空き状況を記載")[1])
    require(
        period == date(year, month, 1).isoformat()
        and stamp < period
        and "新規利用可能予定数" in description,
        "Application month and observation date must be confirmed separately",
    )
    wards = {name: str(i + 27141) for i, name in enumerate("堺 中 東 西 南 北 美原".split())}
    groups, seen = defaultdict(list), set()
    area, indices = None, None
    for i, row in data.items():
        if row[0] == "所在区":
            require(row[1:4] == ["施設種別", "施設名", "所在地"], "Unexpected facility columns")
            indices = columns(data[i + 1], [f"{age}歳" for age in range(6)])
            area = None
        elif indices and len(row) >= 4 and row[2] and row[3]:
            if row[0]:
                area = wards[compact(row[0])]
            require(area and (area, row[2], row[3]) not in seen, "Ambiguous Sakai facility")
            seen.add((area, row[2], row[3]))
            for code in (area, "27140"):
                for age, col in enumerate(indices):
                    groups[code, age].append(
                        (number(row[col] if col < len(row) else "", nullable=True), None)
                    )
    require(len(groups) == 48 and len(seen) >= 175, "Incomplete Sakai facilities")
    return period, [
        dict(summary(code, period, age, group), observedOn=stamp) for (code, age), group in groups.items()
    ]


def fukuoka(read, index):
    meta = read.ckan(index)
    require(
        "日本人" in meta["title"] and meta["name"] == "401307_population_school",
        "Population definition changed",
    )
    releases = [
        (m[1], r["url"])
        for r in meta["resources"]
        if (m := re.search(r"401307_population_school_(\d{6})\.csv$", r["url"]))
    ]
    require(
        len({m for m, _ in releases}) == len(releases) and releases, "Ambiguous school district releases"
    )
    month, url = max(releases)
    header, *rows = csv_rows(read(url))
    groups = [f"{i}-{i+4}歳" for i in range(0, 85, 5)] + ["85歳以上"]
    keys = columns(
        header,
        [
            "全国地方公共団体コード",
            "地域コード",
            "調査年月日",
            "区名",
            "校区名",
            "総人口",
            "世帯数",
            *(f"{a}の{s}" for a in groups for s in ("男性", "女性")),
        ],
    )
    result, dates = [], set()
    for r in rows:
        city, code, period, ward, name, total, households, *values = [r[i] for i in keys]
        dates.add(date.fromisoformat(period).isoformat())
        ages = [number(v) for v in values]
        require(
            city == "401307" and code and ward and name and number(total) == sum(ages),
            "District count changed",
        )
        result.append(
            {
                "key": code,
                "area": "40130",
                "name": ward + "・" + name,
                "period": period,
                "total": number(total),
                "households": number(households),
                "under15": sum(ages[:6]),
                "over64": sum(ages[26:]),
            }
        )
    (period,) = dates
    require(period.replace("-", "")[:6] == month and len(result) > 110, "Incomplete district coverage")
    return period, result


def nagoya(read, index):
    meta = read.ckan(index)
    require(meta["name"] == "231002_1479010000_01", "Incorrect facility registry")
    (resource,) = [r for r in meta["resources"] if r["url"].endswith(".csv")]
    rows = csv_rows(read(resource["url"]))
    period = japanese_date(rows[0][0])
    require(
        period == japanese_date(resource["name"]) and "認可施設" in rows[0][0], "Unclear capacity date"
    )
    counts = defaultdict(list)
    active = False
    ward = keys = None
    for row in rows:
        title = compact(row[0])
        if title.startswith("(1)確認を受けた"):
            active = True
        elif title.startswith("(2)確認を辞退"):
            active = False
            break
        elif active and title.endswith("区の認可施設・事業所等一覧"):
            ward = title.split("の認可施設")[0]
            keys = None
        elif active and title == "認可施設・事業所等名称":
            keys = columns(row, ["利用定員", "施設の類型"])
        elif active and keys and title and title != "(分園)":
            capacity = row[keys[0]]
            if capacity or row[keys[1]]:
                counts[ward].append(number(capacity, nullable=True))
    require(
        not active and len(counts) == 16 and sum(map(len, counts.values())) > 600,
        "Unclear boundary with former facilities",
    )
    return period, [
        {
            "key": ward,
            "area": "23100",
            "period": period,
            "facilities": len(items),
            "capacity": sum(items) if None not in items else None,
        }
        for ward, items in counts.items()
    ]


def osaka_police(read, index):
    meta = read.ckan(index)
    require(meta["name"] == "270008_policeoffice_list", "Incorrect Osaka dataset")
    (r,) = meta["resources"]
    period = japanese_date(r["name"])
    header, *rows = csv_rows(read(r["url"]))
    label, address = columns(header, ["名称", "所在地"])
    result = []
    for row in rows:
        # A current directory needs no historical phone numbers.
        name, place = row[label].strip(), row[address].strip()
        require(name and place, "Incomplete police office")
        result.append(
            {"area": "27000", "period": period, "key": name + "・" + place, "name": name, "place": place}
        )
    require(len(result) > 500, "Incomplete Osaka police directory")
    return period, result


def archive_table(raw, day, label):
    book = Workbook(raw)
    target = date.fromisoformat(day)
    (sheet,) = [
        s
        for s in book.sheets
        if re.fullmatch(f"R{target.year-2018}\\.0?{target.month}(?:\\.1)?", compact(s))
    ]
    rows = book.rows(sheet)
    dates = set()
    data = roster(rows[1], rows[2], [r for i, r in rows.items() if i > 2], label, dates)
    require(dates == {day}, "Wrong comparison month")
    return data


def yokohama_matched(read, index):
    from .catalog import FEEDS

    when, spaces, queues, _ = yokohama_rosters(read, FEEDS["yokohama-childcare"].index)
    latest = date.fromisoformat(when)
    fiscal = latest.year - (latest.month < 4)
    page = read.page(index)
    series = {when: (spaces, queues)}
    for row, links in zip(page.rows, page.row_links, strict=True):
        m = re.fullmatch(r"令和(\d+)年度", compact(row[0]))
        if not m:
            continue
        lag = fiscal - (2018 + int(m[1]))
        if lag not in (1, 2):
            continue
        previous = latest.replace(year=latest.year - lag).isoformat()
        require(previous not in series, "Duplicate previous survey year")
        tables = []
        for title in ("受入可能数", "入所待ち人数"):
            (url,) = [u for u, t in links if t.startswith(title) and u.endswith(".xlsx")]
            tables.append(archive_table(read(url), previous, title))
        require(
            tables[0].keys() == tables[1].keys(),
            "Coverage differs in the archived vacancy and waitlist tables",
        )
        series[previous] = tuple(tables)
    require(len(series) == 3, "Check same-month archive coverage")
    # Join using facility IDs within the same ward, not facility names (renames occur).
    common = set.intersection(*(set(left) for left, right in series.values()))
    require(len(common) >= 800, "Insufficient continuous facilities")
    result = []
    for age in range(6):
        groups = defaultdict(list)
        for fid in common:
            code = spaces[fid][0]
            counts = []
            for when_i, (vacancies, waiting) in sorted(series.items()):
                require(waiting[fid][:2] == vacancies[fid][:2], "Uncertain record identity")
                if vacancies[fid][0] != code:
                    break
                v, w = vacancies[fid][2][age], waiting[fid][2][age]
                if v is None or w is None:
                    break
                counts.append(int(v == 0 and w > 0))
            if len(counts) == len(series):
                for scope in (code, "14100"):
                    groups[scope].append(counts)
        for code, values in groups.items():
            result.append(
                {
                    "area": code,
                    "period": when,
                    "key": str(age),
                    "age": age,
                    "matched": len(values),
                    "periods": sorted(series),
                    "fullWithQueue": [sum(items) for items in zip(*values, strict=True)],
                }
            )
    require(len(result) == 6 * 19, "Confirm coverage of common facilities in all wards")
    return when, result
