"""Nationwide projections, housing finance and origin–destination flows."""

from collections import defaultdict
import re
from time import sleep

from .inputs import Workbook, columns, compact, digest, number, require


PREFS = (
    "北海道 青森県 岩手県 宮城県 秋田県 山形県 福島県 茨城県 栃木県 群馬県 埼玉県 千葉県 東京都 神奈川県 "
    "新潟県 富山県 石川県 福井県 山梨県 長野県 岐阜県 静岡県 愛知県 三重県 滋賀県 京都府 大阪府 兵庫県 奈良県 "
    "和歌山県 鳥取県 島根県 岡山県 広島県 山口県 徳島県 香川県 愛媛県 高知県 福岡県 佐賀県 長崎県 熊本県 "
    "大分県 宮崎県 鹿児島県 沖縄県"
).split()
CODES = {p: f"{i:02d}000" for i, p in enumerate(["全国", *PREFS])}
# The designated cities also appear as sums of their wards. Tokyo's special wards have their own parent.
PARENTS = set(
    "01100 04100 11100 12100 13100 14100 14130 14150 15100 22100 22130 23100 26100 27100 "
    "27140 28100 33100 34100 40100 40130 43100".split()
)
AGE_BANDS = ("0-9", "10-19", "20-29", "30-39", "40-49", "50-59", "60+")


def flat35(read, index):
    year, landing = max(
        (m[1], url)
        for url, label in read.page(index).links
        if (m := re.fullmatch(r"(20\d\d)年度", compact(label))) and url.endswith(m[1] + ".html")
    )
    page = read.page(landing)
    titles = [compact(r[0]) for r in page.rows if len(r) == 2 and "Excel" in r[1]]
    urls = [link for link, t in page.links if link.endswith(".xlsx")]
    require(len(titles) == len(urls) and titles.count("中古マンション") == 1, "JHF product table changed")
    book = Workbook(read(urls[titles.index("中古マンション")]))
    rows = book.rows()
    require(
        compact(rows[2][1]) == "(中古マンション)"
        and "地域別都道府県別主要指標" in compact("".join(rows[1])),
        "Unexpected loan product",
    )
    fields = columns(
        rows[3], ["件数", "世帯の年収", "所要資金額", "1か月当たり予定返済額", "総返済負担率"]
    )
    require(
        [compact(rows[6][i]) for i in fields[1:]] == ["(万円)", "(万円)", "(千円)", "(%)"],
        "JHF unit changed",
    )
    result = []
    # 北海道 appears as both a region and a prefecture. Require the complete ordered block.
    (start,) = [
        i
        for i, r in rows.items()
        if len(r) > 1
        and compact(r[1]) == PREFS[0]
        and [compact(rows[j][1]) for j in range(i, i + 47) if j in rows and len(rows[j]) > 1] == PREFS
    ]
    (national,) = [r for r in rows.values() if len(r) > 1 and compact(r[1]) == "全国"]
    for row in [national, *(rows[i] for i in range(start, start + 47))]:
        name = compact(row[1])
        count = number(row[fields[0]], nullable=True)
        income, cost, payment, burden = [number(row[i], nullable=True, integer=False) for i in fields[1:]]
        require(burden is None or 0 <= burden <= 100, "Invalid repayment ratio")
        result.append(
            {
                "area": CODES[name],
                "key": "used-condo",
                "period": year,
                "cases": count,
                "incomeManYen": income,
                "costManYen": cost,
                "repaymentThousandYen": payment,
                "debtServicePct": burden,
            }
        )
    require(
        {r["area"] for r in result} == set(CODES.values()) and len(result) == 48, "JHF coverage changed"
    )
    (total,) = (r["cases"] for r in result if r["area"] == "00000")
    require(
        sum(r["cases"] or 0 for r in result if r["area"] != "00000") == total,
        "JHF prefecture counts disagree",
    )
    return year, result


def households(read, index):
    (index,) = [
        u
        for u, t in read.page(index).links
        if re.fullmatch(r"日本の世帯数将来推計\(都道府県\)", compact(t))
    ]
    (url,) = [
        u
        for u, t in read.page(index).links
        if "家族類型別世帯数" in compact(t) and u.endswith("/shosai.xlsx")
    ]
    book = Workbook(read(url))
    require(len(book.sheets) == 48, "Expected Japan and all 47 prefectures")
    results, calendars = [], set()
    for identifier, sheet in enumerate(book.sheets):
        area = f"{identifier:02d}000"
        require(
            sheet[:2] == area[:2] and sheet[2:] in list(CODES)[identifier], "Unexpected prefecture order"
        )
        table = book.rows(sheet)
        require(
            compact(table[3][1]) == "一般世帯数"
            and compact(table[4][2]) == "単独"
            and compact(table[4][6]) == "夫婦と子"
            and compact(table[4][7]) == "ひとり親と子",
            "Household definitions changed",
        )
        years = []
        for i, row in table.items():
            if len(row) < 2 or not re.fullmatch(r"20\d\d年", compact(row[1])):
                continue
            year = compact(row[1])[:4]
            years.append(year)
            all_types = table[i + 1]
            require(all_types[0] == "総数", "Missing all-household estimate")
            (older,) = [r for j, r in table.items() if i < j < i + 23 and compact(r[0]) == "65歳以上"]
            total, single, parents, lone = [number(all_types[col], integer=False) for col in (1, 2, 6, 7)]
            solo = number(older[2], integer=False)
            require(
                0 <= solo <= single <= total and single + parents + lone <= total + 1,
                "Inconsistent household counts",
            )
            results.append(
                {
                    "area": area,
                    "key": "households",
                    "period": year,
                    "households": round(total),
                    "single": round(single),
                    "single65Plus": round(solo),
                    "coupleWithChildren": round(parents),
                    "oneParentWithChildren": round(lone),
                }
            )
        require(
            len(years) >= 6 and all(int(b) - int(a) == 5 for a, b in zip(years, years[1:])),
            "Projection horizon changed",
        )
        calendars.add(tuple(years))
    (years,) = calendars
    return years[-1], results


def flow_listing(read, index):
    page = read.page(index)
    links = [u for u, t in page.links if compact(t) == "参考表(第1表、第2表)" and "lid=" in u]
    require(links, "Missing annual transfer listing")
    # The index carries the most recent reference tables. Validate the year in each sheet too.
    tables = read.page(links[0]).articles
    listing, years = {}, set()
    for urls, label in tables:
        m = re.search(
            r"^表番号1参考表\(年齢\(10歳階級\)、男女、移動前の住所地別転入者数-都道府県、市区町村\(移動者\)\((20\d\d)年\)\)(.+?)調査年月\1年公開\(更新\)日(\d{4}-\d\d-\d\d)",
            label,
        )
        if not m:
            continue
        year, pref, stamp = m.groups()
        (url,) = [
            u
            for u in urls
            if re.fullmatch(
                r"https://www\.e-stat\.go\.jp/stat-search/file-download\?statInfId=\d+&fileKind=4", u
            )
        ]
        require(pref in PREFS and pref not in listing, "Unclear coverage for migration table 1")
        listing[pref] = (url, stamp)
        years.add(year)
    (year,) = years
    require(len(listing) == 47, "Expected 47 migration tables")
    return year, listing


def destination(table, name, year):
    require(
        compact(table[8][7]) == "現住地=" + compact(name)
        and compact(table[7][7]) == "移動者"
        and "移動前の住所地別転入者数" in compact("".join(table[4]))
        and year + "年" in "".join(table[4]),
        "Unexpected origin/destination direction, year or nationality",
    )
    headers = [compact(x.split("\n")[0]) for x in table[11][8:17]]
    require(
        headers
        == ["コード", "総数", "0~9歳", "10~19歳", "20~29歳", "30~39歳", "40~49歳", "50~59歳", "60歳以上"],
        "Unexpected origin age groups",
    )
    require(compact(table[11][17]).startswith("不詳/その他"), "Unknown ages moved to another column")
    cells, seen = {}, set()
    area = name[:5]
    group = area.endswith("000") or area in PARENTS
    within = None
    for n, r in table.items():
        if n <= 11 or len(r) < 9 or not r[8]:
            continue
        code = r[8]
        require(
            re.fullmatch(r"\d{5}", code) and code not in seen and len(r) >= 18,
            "Unexpected origin identity",
        )
        seen.add(code)
        if group and code == area:
            within = tuple(number(v, nullable=True) for v in r[9:18])
        if code != "00000" and (code.endswith(("000", "999")) or code in PARENTS):
            continue
        cells[code] = tuple(number(v, nullable=True) for v in r[9:18])
        if None not in cells[code]:
            require(cells[code][0] == sum(cells[code][1:]), "Age counts disagree")
    total = cells.pop("00000")
    require(not group or within, "Missing intra-region migration row")

    def outside(i):
        if total[i] is None or (group and within[i] is None):
            return None
        value = total[i] - (within[i] if group else 0)
        require(value >= 0, "Intra-region migration exceeds total movers")
        return value

    groups = {}
    for i, band in enumerate(AGE_BANDS, 1):
        # Withheld cells and 'other municipalities' cannot be ranked or allocated.
        visible = sorted(
            (
                (value[i], code)
                for code, value in cells.items()
                if value[i] is not None and value[i] >= 10
            ),
            key=lambda pair: (-pair[0], pair[1]),
        )
        if total[i] is not None:
            require(sum(n for n, _ in visible) <= total[i], "Overlapping transfer origins")
        groups[band] = {
            "total": total[i],
            "outside": outside(i),
            "leading": [[code, n] for n, code in visible[:3]],
        }
    return {
        "key": "inbound",
        "area": name[:5],
        "name": name[5:],
        "period": year,
        "movers": total[0],
        "outside": outside(0),
        "unknownAge": total[-1],
        "byAge": groups,
    }


def migration(read, index):
    year, listing = flow_listing(read, index)
    stamp = digest(["domestic-flows-within-v2", listing])
    # Recheck dated file IDs, not all workbooks, on subsequent unchanged checks.
    read.listing = stamp
    if getattr(read, "previous_listing", None) == stamp:
        return year, None
    result = []
    for pref, (url, _) in listing.items():
        if getattr(read, "pace", False):
            sleep(1.5)
        book = Workbook(read(url))
        for name in book.sheets:
            require(
                name.startswith(CODES[pref][:2]) and re.match(r"\d{5}", name),
                "Wrong prefecture for transfer sheet",
            )
            result.append(destination(book.rows(name), name, year))
    require(
        len(result) >= 1800 and len({r["area"] for r in result}) == len(result), "Missing municipalities"
    )
    return year, result
