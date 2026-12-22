"""Urban detail stays within the geographical and temporal units of the municipal series."""

from collections import defaultdict
from datetime import date, datetime
import re

from .catalog import MEGURO_DATA
from .families import summary
from .inputs import Workbook, columns, compact, csv_rows, japanese_date, number, require, text


def latest_nursery_csv(meta):
    resources = [
        (japanese_date(r["name"]), r["url"]) for r in meta["resources"] if r["url"].endswith(".csv")
    ]
    require(resources, "No dated nursery CSV")
    stamp = max(d for d, _ in resources)
    require(sum(d == stamp for d, _ in resources) == 1, "Conflicting releases for the same nursery date")
    return max(resources)


def meguro(read, index):
    meta = read.ckan(index)
    require(
        meta["name"] == "t131105d0000000147" and "空き状況" in meta["title"],
        "Expected Meguro availability",
    )
    # The metropolitan CKAN is a mirror, sometimes several editions behind the ward.
    # Resolve only the pre-approved publisher, not a URL supplied by a CKAN document.
    require(
        meta.get("url") == "https://data.bodik.jp/dataset/131105_available_child_care",
        "Meguro catalogue owner changed",
    )
    publisher = read.ckan(MEGURO_DATA)
    require(
        publisher["organization"]["title"] == "目黒区"
        and publisher["id"] == "4c8591a5-dff1-4e12-ad9a-420db9a960fe"
        and publisher["name"] == "131105_available_child_care"
        and publisher["title"] == meta["title"],
        "Different childcare dataset",
    )
    stamp, link = latest_nursery_csv(publisher)
    require(stamp >= latest_nursery_csv(meta)[0], "Direct publication appears older than the catalogue")
    header, *records = csv_rows(read(link))
    name, day, *fields = columns(
        header, ["保育施設名", "利用調整日", *(f"{age}歳児" for age in range(6))]
    )
    seen = set()
    for r in records:
        require(
            datetime.strptime(r[day], "%Y/%m/%d").date().isoformat() == stamp
            and r[name]
            and r[name] not in seen,
            "Multiple dates or duplicated childcare facility",
        )
        seen.add(r[name])
    require(len(seen) >= 60, "Unexpected nursery coverage")
    return stamp, [
        summary("13110", stamp, i, [(number(r[col], nullable=True), None) for r in records])
        for i, col in enumerate(fields)
    ]


def sapporo(read, index):
    meta = read.ckan(index)
    require(meta["name"] == "juuki_9" and "住民基本台帳" in meta["title"], "Unexpected population roster")
    period, url = max(
        (m[1], r["url"])
        for r in meta["resources"]
        if (m := re.search(r"jounen(20\d{4})\.csv$", r["url"]))
    )
    stamp = datetime.strptime(period, "%Y%m").date().isoformat()
    header, *rows = csv_rows(read(url))
    name, total, child, working, older = columns(
        header, ["地域", "人口", "年少人口", "生産年齢人口", "老年人口"]
    )
    wards = {
        k: str(1101 + i).zfill(5)
        for i, k in enumerate("中央区 北区 東区 白石区 豊平区 南区 西区 厚別区 手稲区 清田区".split())
    }
    wards["全市"] = "01100"
    areas, seen = [], set()
    for row in rows:
        label = compact(row[name])
        if label not in wards:
            continue
        require(label not in seen, "Duplicate ward")
        seen.add(label)
        n, c, w, a = [number(row[i]) for i in (total, child, working, older)]
        require(n == c + w + a, "Sapporo age totals disagree")
        areas.append(
            {
                "area": wards[label],
                "period": stamp,
                "key": "population",
                "total": n,
                "under15": c,
                "over64": a,
            }
        )
    require(seen == set(wards), "Expected all ten wards")
    check_total(areas, "01100", ["total", "under15", "over64"])
    return stamp, areas


def check_total(rows, city, names):
    (total,) = [r for r in rows if r["area"] == city]
    for key in names:
        require(
            total[key] == sum(r[key] for r in rows if r["area"] != city),
            "Official total and wards do not agree",
        )


def saitama(read, index):
    year, url = max(
        (int(m[1]) + 2018, url)
        for url, title in read.page(index).links
        if (m := re.fullmatch("さいたま市の人口・世帯\\(令和(\\d+)年\\)", compact(title)))
    )
    period, link = max(
        (date(year, int(m[1]), int(m[2])).isoformat(), u)
        for u, t in read.page(url).links
        if "町名別人口" in t and (m := re.search(r"choujin\d\d(\d\d)(\d\d)\.csv$", u))
    )
    header, *records = csv_rows(read(link))
    fields = columns(
        header,
        ["年月日", "区名コード", "住所丁目", "町別世帯数", "町別男性人口", "町別女性人口", "町別人口"],
    )
    results = []
    for row in records:
        day, area, town, houses, men, women, total = [row[i] for i in fields]
        require(
            datetime.strptime(day, "%Y/%m/%d").date().isoformat() == period
            and re.fullmatch(r"111(?:0[1-9]|10)", area)
            and number(men) + number(women) == number(total),
            "Saitama date, area or count mismatch",
        )
        results.append(
            {
                "key": town,
                "period": period,
                "area": area,
                "total": number(total),
                "households": number(houses),
            }
        )
    require(len(results) > 500 and len({r["area"] for r in results}) == 10, "Missing towns or wards")
    return period, results


def kobe(read, index):
    meta = read.ckan(index)
    require(meta["title"] == "年齢別の市外転入数", "Expected Kobe arrivals only")
    year, link = max(
        (m[1], r["url"])
        for r in meta["resources"]
        if (m := re.search(r"/(20\d\d)-eurf350001\.csv$", r["url"]))
    )
    header, *records = csv_rows(read(link))
    fields = columns(header, ["対象年月", "区名", "行政区名", "性別", "年齢", "値"])
    named = {
        "全市": "28100",
        "東灘区": "28101",
        "灘区": "28102",
        "兵庫区": "28105",
        "長田区": "28106",
        "須磨区": "28107",
        "垂水区": "28108",
        "北区": "28109",
        "中央区": "28110",
        "西区": "28111",
    }
    grouped = defaultdict(dict)
    for row in records:
        month, ward, branch, sex, age, count = [compact(row[i]) for i in fields]
        if sex != "合計":
            continue
        require(ward in named and month[:4] == year, "Kobe ward or year definition changed")
        if branch != ("合計" if ward in ("全市", "北区", "須磨区", "西区") else "本区"):
            continue
        cohort = grouped[month, named[ward]]
        age = 100 if age == "100~" else number(age)
        require(age not in cohort, "Duplicate age within an aggregate")
        cohort[age] = number(count)
    values = defaultdict(list)
    for (month, area), cohort in grouped.items():
        period = datetime.strptime(month, "%Y%m").date().isoformat()[:7]
        require(set(cohort) == set(range(101)), "Incomplete age range")
        values[period].append(
            {
                "area": area,
                "period": period,
                "key": "arrivals",
                "arrivals": sum(cohort.values()),
                "under15": sum(cohort[i] for i in range(15)),
                "age20To39": sum(cohort[i] for i in range(20, 40)),
                "over64": sum(cohort[i] for i in range(65, 101)),
            }
        )
    for rows in values.values():
        require(len(rows) == 10, "Missing Kobe ward")
        check_total(rows, "28100", ["arrivals", "under15", "age20To39", "over64"])
    return max(values), [row for items in values.values() for row in items]


def kyoto(read, index):
    stamp, detail = max(
        (date(int(m[1]), int(m[2]), 1).isoformat()[:7], u)
        for u, t in read.page(index).links
        if (
            m := re.search(
                r"月別転入元転出先別移動者数令和\d+\((20\d\d)\)年(\d+)月外国人含む", compact(t)
            )
        )
    )
    (url,) = re.findall(r'name="upload_url"[^>]*?value="([^"]+)"', text(read(detail)))
    workbook = Workbook(read(url))
    codes = {
        "全市計": "26100",
        "北区": "26101",
        "上京区": "26102",
        "左京区": "26103",
        "中京区": "26104",
        "東山区": "26105",
        "下京区": "26106",
        "南区": "26107",
        "右京区": "26108",
        "伏見区": "26109",
        "山科区": "26110",
        "西京区": "26111",
    }
    results = []
    for name, area in codes.items():
        rows = workbook.rows(name)
        m = re.search(r"\((20\d\d)\)年(\d+)月中", compact(rows[1][0]))
        require(
            m and f"{m[1]}-{int(m[2]):02d}" == stamp and "外国人を含む" in compact("".join(rows[2])),
            "Kyoto survey scope or month changed",
        )
        (col,) = columns(rows[4], ["合計"])
        require(rows[5][col : col + 3] == ["転入元", "転出先", "社会増減"], "Kyoto columns changed")

        def pair(label):
            (row,) = [r for r in rows.values() if compact(r[0]) == label]
            a, b = map(number, row[col : col + 2])
            require(a - b == int(row[col + 2]), "Kyoto flow does not reconcile")
            return a, b

        domestic = pair("市外計")
        within_pref = pair("京都府内計")
        other_pref = pair("他府県計")
        require(
            domestic == tuple(a + b for a, b in zip(within_pref, other_pref, strict=True)),
            "Kyoto domestic and overseas coverage changed",
        )
        abroad = pair("国外")
        results.append(
            {
                "area": area,
                "period": stamp,
                "key": "moves",
                "fromOtherMunicipalities": domestic[0],
                "toOtherMunicipalities": domestic[1],
                "fromAbroad": abroad[0],
                "toAbroad": abroad[1],
            }
        )
    check_total(
        results, "26100", ["fromOtherMunicipalities", "toOtherMunicipalities", "fromAbroad", "toAbroad"]
    )
    return stamp, results


def kawasaki(read, index):
    stamp, detail = max(
        (japanese_date(t), u)
        for u, t in read.page(index).links
        if re.search(r"日現在の川崎市の世帯数・人口", compact(t))
    )
    (url,) = [
        u
        for u, t in read.page(detail).links
        if "川崎市の世帯数・人口" in compact(t) and u.endswith(".xlsx")
    ]
    book = Workbook(read(url))
    table = book.rows("推計人口裏")
    m = re.search(r"令和(\d+)年(\d+)月中", compact(table[3][1]))
    require(
        m
        and int(m[1]) + 2018 == int(stamp[:4]) - (stamp[5:7] == "01")
        and int(m[2]) == (int(stamp[5:7]) - 1 or 12),
        "Month of demographic flows changed",
    )
    when = date(int(m[1]) + 2018, int(m[2]), 1).isoformat()[:7]
    cols = columns(table[4], ["全市", "川崎区", "幸区", "中原区", "高津区", "宮前区", "多摩区", "麻生区"])
    keys = ["出生", "死亡", "自然増△減", "社会増△減", "人口増△減"]
    rows = {compact(r[1]): r for r in table.values() if len(r) > 1 and compact(r[1]) in keys}
    result = []
    for i, col in enumerate(cols):
        born, died, natural, social, change = [int(rows[k][col]) for k in keys]
        require(
            born >= 0 and died >= 0 and born - died == natural and natural + social == change,
            "Kawasaki changes disagree",
        )
        result.append(
            {
                "area": str(14130 + i),
                "period": when,
                "key": "demography",
                "births": born,
                "deaths": died,
                "natural": natural,
                "social": social,
                "net": change,
            }
        )
    check_total(result, "14130", ["births", "deaths", "natural", "social", "net"])
    return when, result


def osaka_wards():
    names = "都島区 福島区 此花区 西区 港区 大正区 天王寺区 浪速区 西淀川区 東淀川区 東成区 生野区 旭区 城東区 阿倍野区 住吉区 東住吉区 西成区 淀川区 鶴見区 住之江区 平野区 北区 中央区".split()
    codes = dict(
        zip(
            names,
            [
                str(27100 + i)
                for i in (
                    2,
                    3,
                    4,
                    6,
                    7,
                    8,
                    9,
                    11,
                    13,
                    14,
                    15,
                    16,
                    17,
                    18,
                    19,
                    20,
                    21,
                    22,
                    23,
                    24,
                    25,
                    26,
                    27,
                    28,
                )
            ],
            strict=True,
        )
    )
    return codes


OSAKA_WARDS = osaka_wards()


def osaka_directory(read, index):
    # The city index is a complete source for the reporting month and the 24 links.
    # It contains no vacancy counts. A file that cannot be read is never an observation of zero.
    from .inputs import Page

    body = read(index)
    m = re.search(r"令和(\d+)年(\d+)月現在\(令和(\d+)年(\d+)月利用\)", compact(text(body)))
    require(m, "Check the childcare reference and application months")
    stamp = date(2018 + int(m[1]), int(m[2]), 1)
    target = date(2018 + int(m[3]), int(m[4]), 1)
    require(
        (target.year - stamp.year) * 12 + target.month - stamp.month == 1, "Unexpected application window"
    )
    codes = OSAKA_WARDS
    results = []
    for url, title in Page(body, index).links:
        match = re.fullmatch(r"\d\d(.+区)", compact(title))
        if match:
            require(
                re.fullmatch(r"https://www\.city\.osaka\.lg\.jp/[a-z]+/page/\d+\.html", url),
                "Unknown Osaka ward guide",
            )
            results.append(
                {
                    "key": "directory",
                    "area": codes[match[1]],
                    "period": target.isoformat()[:7],
                    "referenceMonth": stamp.isoformat()[:7],
                    "name": match[1],
                    "url": url,
                }
            )
    require(
        len(results) == 24 and len({r["url"] for r in results}) == 24, "Incomplete list of ward bulletins"
    )
    return target.isoformat()[:7], results
