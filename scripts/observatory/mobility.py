"""Read only comparable road classes and injury-crash counts at administrative scale."""

from collections import Counter
from io import BytesIO, TextIOWrapper
import csv
import re

from .inputs import Workbook, compact, columns, csv_rows, digest, number, require
from .national import CODES, PARENTS

CITIES = dict(
    zip(
        (
            "札幌市 仙台市 さいたま市 千葉市 東京都特別区部 横浜市 川崎市 相模原市 新潟市 静岡市 浜松市 名古屋市 京都市 大阪市 堺市 神戸市 岡山市 広島市 北九州市 福岡市 熊本市"
        ).split(),
        sorted(PARENTS),
        strict=True,
    )
)
NPA = "https://www.npa.go.jp/publications/statistics/koutsuu/opendata/"
ROAD = "https://www.mlit.go.jp/road/census/"


def jurisdiction(name):
    if name == "合計":
        return "00000"
    if name == "東京都（特別区）":
        return "13100"
    return CODES.get(name.removesuffix("全域")) or CITIES.get(name)


def segment(rows, *, volume):
    headings = (
        [
            "交通量推定不能区間",
            "都道府県",
            "道路種別",
            "沿道状況",
            "２４時間平均交通量（台／日）／合計",
            "混雑度",
        ]
        if volume
        else [
            "都道府県",
            "道路種別",
            "朝夕旅行速度（混雑時旅行速度）（ｋｍ／ｈ）／合計",
            "昼間旅行速度（非混雑時旅行速度）（ｋｍ／ｈ）／合計",
        ]
    )
    positions = columns(rows[0], headings)
    selected = {}
    mode = name = kind = None
    for row in rows[1:]:
        require(len(row) == len(rows[0]), "Incomplete road summary")
        fields = [row[i] for i in positions]
        if volume:
            basis, scope, category, land, amount, ratio = fields
            mode = basis or mode
        else:
            scope, category, peak, day = fields
        name = scope or name
        kind = category or (None if scope else kind)
        if kind != "一般道路計" or (
            volume and (mode != "交通量推定不能区間を含まない" or land != "合計")
        ):
            continue
        area = jurisdiction(name)
        if not area:
            # The 2021 volume file truncates two exclusion-area names. Never
            # match partial labels to municipalities. Full coverage is checked below.
            require("（" in name and name.partition("（")[0] in CODES, "Road area label changed")
            continue
        require(area not in selected, "Duplicated traffic group")
        if volume:
            selected[area] = {
                "dailyAverageVehicles": number(amount),
                "congestion": number(ratio, integer=False, maximum=12),
            }
        else:
            selected[area] = {
                "peakKmh": number(peak, integer=False, maximum=150),
                "dayKmh": number(day, integer=False, maximum=150),
            }
    require(set(selected) == set(CODES.values()) | PARENTS, "Missing prefectural or city traffic records")
    return selected


def roads(read, index):
    choices = []
    for url, text in read.page(index).links:
        match = re.match(
            r"令和([0-9]+)年度全国道路・街路交通情勢調査一般交通量調査結果\(集計結果整理表", compact(text)
        )
        if match:
            require(url == ROAD + "r" + match[1] + "/index.html", "Unexpected road survey location")
            choices.append((str(2018 + int(match[1])), url))
    year, url = max(choices)
    page = read.page(url)
    paths = [url.removesuffix("index.html") + f"data/csv/syuukei0{i}.csv" for i in (4, 5)]
    require(
        all(sum(u == path for u, t in page.links) == 1 for path in paths), "Road survey files changed"
    )
    volumes, speed = [segment(csv_rows(read(u)), volume=(n == 0)) for n, u in enumerate(paths)]
    return year, [
        {"area": k, "period": year, "key": "ordinary-roads", **volumes[k], **speed[k]} for k in volumes
    ]


def codes(book):
    city = book.rows("市区町村")
    require(
        any("総務省所管の統計に用いる標準地域コード" in "".join(r) for r in city.values()),
        "Recheck municipality identifiers",
    )
    category = {
        r[1]: r[2] for r in book.rows("事故類型（本票）").values() if len(r) > 2 and r[1].isnumeric()
    }
    require(
        category == {"01": "人対車両", "21": "車両相互", "41": "車両単独", "61": "列車"},
        "New collision classification",
    )
    lookup = {name[:-1]: code[:2] for name, code in CODES.items() if name not in ("全国", "北海道")}
    result = {}
    for r in book.rows("都道府県").values():
        if len(r) < 3 or not r[1].isnumeric():
            continue
        require(r[1] not in result, "Duplicate police geography")
        result[r[1]] = "01" if re.fullmatch("北海道（.+方面）", r[2]) else lookup[r[2]]
    require(
        len(result) == 51 and set(result.values()) == {f"{x:02}" for x in range(1, 48)},
        "Unknown accident geography",
    )
    return result


def designated(area):
    if area[2] != "1":
        return None
    # Standard ward codes in the 100 series. Some prefectures have three designated cities.
    choices = [code for code in PARENTS if code[:3] == area[:3] and code < area]
    require(choices, "Unmatched municipal ward")
    return max(choices)


def summarise(body, year, lookup):
    # Do not keep dates, coordinates, police case numbers or individual information.
    text = TextIOWrapper(BytesIO(body), encoding="cp932", errors="strict", newline="")
    reader = csv.reader(text, strict=True)
    header = next(reader)
    indexes = columns(
        header,
        [
            "資料区分",
            "都道府県コード",
            "市区町村コード",
            "発生日時 年",
            "発生日時 月",
            "事故内容",
            "事故類型",
        ],
    )
    months = Counter()
    totals, pedestrians, earlier = Counter(), Counter(), Counter()
    for line in reader:
        require(len(line) == len(header), "Incomplete crash record")
        kind, police, town, yr, month, damage, category = (line[i] for i in indexes)
        require(
            kind == "1"
            and re.fullmatch("[0-9]{4}", yr)
            and 1900 <= int(yr) <= int(year)
            and re.fullmatch("[0-9]{3}", town)
            and damage in ("1", "2")
            and category in ("01", "21", "41", "61"),
            "Unrecognized report scope",
        )
        area = lookup[police] + town
        require(area not in PARENTS and town != "000", "A total was mixed into local accident records")
        targets = [area, area[:2] + "000", "00000"]
        if city := designated(area):
            targets.append(city)
        if yr == year:
            months[int(month)] += 1
        else:
            earlier.update(targets)
        totals.update(targets)
        if category == "01":
            pedestrians.update(targets)
    require(
        set(months) == set(range(1, 13))
        and min(months.values()) > 10000
        and earlier["00000"] < totals["00000"] * 0.15,
        "Incomplete accident year",
    )
    return [
        dict(
            area=k,
            period=year,
            key="injury-crashes",
            injuryCrashes=n,
            priorOccurrence=earlier[k],
            pedestrianVehicle=pedestrians[k],
        )
        for k, n in totals.items()
    ]


def collisions(read, index):
    issued = []
    for u, t in read.page(index).links:
        m = re.fullmatch(re.escape(NPA) + r"(20[0-9]{2})/opendata_\1.html", u)
        if m and m[1] in compact(t):
            issued.append((m[1], u))
    year, url = max(issued)
    page = read.page(url)
    book = NPA + year + "/codebook_" + year + ".xlsx"
    incidents = NPA + year + "/honhyo_" + year + ".csv"
    require(
        sum(u == book for u, _ in page.links) == 1
        and sum(u == incidents and "本票" in t and "01-12" in compact(t) for u, t in page.links) == 1,
        "Check the annual NPA file",
    )
    # NPA describes these annual releases as frozen. The first sight of a
    # new year, listing or dictionary obtains the bulk file. Old values stay versioned.
    dictionary = read(book)
    mapping = codes(Workbook(dictionary))
    read.listing = digest(
        ["traffic-v1", year, incidents, read.sources[book]["sha256"], read.sources[url]["sha256"]]
    )
    if read.previous_listing == read.listing:
        return year, None
    return year, summarise(read(incidents, 86 * 1024**2), year, mapping)
