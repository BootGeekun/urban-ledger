"""Approved indexes only. Releases with different definitions need a separate reader."""

from collections import defaultdict
from io import BytesIO
from datetime import date
import re

from .inputs import Workbook, compact, number, digest, require
from .national import CODES, PREFS

ESTAT_FILE = re.compile(
    r"https://www\.e-stat\.go\.jp/stat-search/file-download\?statInfId=\d{12}&fileKind=0"
)
RENT_AGE = [
    "00_総数",
    "01_25歳未満",
    "02_25~34歳",
    "03_35~44歳",
    "04_45~54歳",
    "05_55~64歳",
    "06_65歳以上",
]


def table(articles, prefix):
    (target,) = [(links, name) for links, name in articles if name.startswith(prefix)]
    links, name = target
    (url,) = [u for u in links if ESTAT_FILE.fullmatch(u)]
    release = re.search(r"調査年月(20\d\d)年(?:\d+月)?公開\(更新\)日(\d{4}-\d\d-\d\d)", name)
    require(release, "Missing e-Stat release date")
    return release[1], date.fromisoformat(release[2]).isoformat(), url


FLOW_MEASURES = ("他市区町村からの転入者数", "他市区町村への転出者数", "転入超過数")


def workbook_listing(code, inputs):
    """Bind the full files checked against earlier adoptions, excluding volatile index pages."""
    if code == "migration-age-balance":
        books = [r for r in inputs if ESTAT_FILE.fullmatch(r["url"])]
        require(len(books) == len(FLOW_MEASURES), "Incomplete annual migration workbooks")
    elif code == "projected-age-structure":
        books = [r for r in inputs if r["url"].endswith(".xlsx")]
        require(
            sorted(r["url"].rsplit("/", 1)[-1] for r in books) == ["sankou1.xlsx", "suikei_kekka.xlsx"],
            "Incomplete population projection workbooks",
        )
    else:
        return None
    require(len({r["url"] for r in books}) == len(books), "Duplicate original workbook")
    return digest(sorted((r["url"], r["bytes"], r["sha256"]) for r in books))


def gross_migration(data, year, part, signed):
    """Use gross annual tables directly, never reconstruct protected cells in the OD reference."""
    from publish_migration_by_age import observation

    measure = FLOW_MEASURES[part - 1]
    rows = Workbook(data, large_table=True).stream(f"b0110{part}")
    dimensions = [
        "表章項目",
        "国籍コード",
        "国籍",
        "時間軸（年次）コード",
        "時間軸（年次）",
        "全国・都道府県・市区町村コード",
        "全国・都道府県・市区町村",
    ]
    headings = [
        "総数",
        *[f"{n}歳～{n+4}歳" for n in range(0, 90, 5)],
        "90歳以上",
        "0歳～14歳",
        "15歳～64歳",
        "65歳以上",
    ]
    expected = [
        ["統計名：", "住民基本台帳人口移動報告 年報"],
        ["表番号：", f"11-{part}"],
        ["表題：", f"年齢（５歳階級）、男女別{measure}－全国、都道府県、市区町村"],
        [""] * 7 + ["総数"] * 23,
        [""] * 7 + headings,
        dimensions + ["人"] * 23,
    ]
    for number_, columns_ in enumerate(expected, 1):
        ix, row = next(rows)
        require(
            ix == number_ and row[: len(columns_)] == columns_,
            "Check migration yearbook columns, ages and units",
        )
    found = {}
    for _, row in rows:
        require(len(row) >= 30, "Incomplete migration row")
        if row[1] == "61000":
            require(
                row[2] == "日本人移動者" and set(found) == set(signed), "Incomplete migration coverage"
            )
            return found
        require(
            row[:5] == [measure, "60000", "移動者", year + "000000", year + "年"],
            "Unexpected domestic migration scope",
        )
        area, name = row[5:7]
        require(
            area in signed and area not in found and name == signed[area]["areaName"],
            "Geography differs across annual tables",
        )
        values = [number(v) for v in row[7:30]]
        record = observation(int(year), area, name, values)
        require(record["unallocatedNet"] >= 0, "Age groups exceed total movements")
        found[area] = values[:20]
    raise ValueError("Missing end of the all-nationalities table")


def net_migration(read, index):
    from publish_migration_by_age import modern_rows, collect_year

    year, list_url = max(
        (label[:4], url)
        for url, label in read.page(index).links
        if re.fullmatch(r"20\d\d年", label)
        and "tclass1=000001148746" in url
        and "year=" + label[:4] + "0" in url
    )
    articles = read.page(list_url).articles
    selected = [
        table(
            articles,
            f"表番号11-{part}年齢(5歳階級)、男女別{measure}-全国、都道府県、市区町村(移動者、日本人移動者、外国人移動者)",
        )
        for part, measure in enumerate(FLOW_MEASURES, 1)
    ]
    require(all(y == year for y, _, _ in selected), "Different annual migration vintages")
    data = read(selected[2][2])
    Workbook(data)
    current = collect_year(
        int(year), modern_rows(BytesIO(data), {"worksheet": "b01103", "year": int(year)})
    )
    arrivals, departures = [
        gross_migration(read(url), year, i, current) for i, (_, _, url) in enumerate(selected[:2], 1)
    ]
    result = []
    for code, row in current.items():
        inbound, outbound = arrivals[code], departures[code]
        require(
            [a - b for a, b in zip(inbound, outbound, strict=True)]
            == [row["netMigration"], *row["byAge"]],
            "Published inflow, outflow and net do not agree",
        )
        result.append(
            {
                "area": code,
                "key": "domestic-net",
                "period": year,
                "name": row["areaName"],
                "updated": max(stamp for _, stamp, _ in selected),
                "inbound": inbound,
                "outbound": outbound,
                "net": row["netMigration"],
                "netFiveYearBands": row["byAge"],
                "unallocated": row["unallocatedNet"],
            }
        )
    return year, result


def housing(read, index):
    annual = read.page(index).articles
    year, _, stock = table(
        annual, "表番号37-3住宅の建て方(4区分)、構造(2区分)別賃貸用の空き家数-全国、都道府県、市区町村"
    )
    rent_year, _, rent = table(
        annual,
        "表番号48-2家計を主に支える者の年齢(6区分)別住宅の1か月当たり家賃(10区分)別借家に居住する主世帯数及び1か月当たり家賃-全国、都道府県、市区町村",
    )
    require(year == rent_year, "Housing stock and paid rents use different years")
    left = Workbook(read(stock)).rows("e037_3")
    right = Workbook(read(rent)).rows("e048_2")
    for t in (left, right):
        require(
            ("令和" + str(int(year) - 2018) + "年住宅・土地統計調査") in compact(t[1][0]),
            "Different housing survey year",
        )
    require(
        left[5][4] == "空き家数"
        and left[6][4] == "戸"
        and left[7][:4] == ["地域識別コード", "地域区分", "住宅の建て方", "建物の構造"]
        and "賃貸用の空き家数" in left[2][0],
        "Unexpected vacancy unit",
    )
    require(
        right[9][:3] == ["地域識別コード", "地域区分", "家計を主に支える者の年齢"]
        and right[7][15:17] == ["1_家賃０円を含む", "2_家賃０円を含まない"]
        and right[8][15:17] == ["円", "円"]
        and "住宅の1か月当たり家賃" in compact(right[2][0]),
        "Unexpected rent unit",
    )
    values = defaultdict(dict)
    for i, r in left.items():
        if i <= 7 or r[2] not in ("0_総数", "3_共同住宅") or r[3] != "0_総数":
            continue
        require(r[2] not in values[r[1]], "Repeated vacancy geography")
        values[r[1]][r[2]] = number(r[4], nullable=True)
    paid = defaultdict(dict)
    for i, r in right.items():
        if i <= 9:
            continue
        name = compact(r[2])
        require(
            name in RENT_AGE and name not in paid[r[1]], "Unrecognized or repeated household age group"
        )
        paid[r[1]][name] = number(r[16], nullable=True)
    require(
        len(paid) > 1200 and paid.keys() == values.keys(), "The two housing tables use different areas"
    )
    rows = []
    for region, ages in paid.items():
        code, name = region.split("_", 1)
        require(len(ages) == 7 and len(values[region]) == 2, "Missing rental observation")
        rows.append(
            {
                "key": "rental-stock",
                "area": code,
                "name": name,
                "period": year,
                "vacantForRent": values[region]["0_総数"],
                "vacantApartmentsForRent": values[region]["3_共同住宅"],
                "monthlyYenExcludingZero": [ages[k] for k in RENT_AGE],
            }
        )
    return year, rows


def planning(read, index):
    # The permission-restricted check needs no third-party code. Only the preparation job
    # imports the already pinned XLS parser and inspects the verified binary.
    from check_urban_redevelopment_sources import parse_edition, parse_index, XLS_SIGNATURE

    pages = parse_index(read(index))
    year = max(pages)
    page = pages[year]
    when = f"{year}-03-31"
    body = read(page)
    selected = parse_edition(body, page, when, district_plans=read.feed_code == "district-plan-inventory")
    url = selected["archiveSource"]
    data = read(url, 6 * 1024**2)
    require(data.startswith(XLS_SIGNATURE), "Missing an XLS survey workbook")
    read.listing = digest([when, selected, read.sources[url]])
    if read.planning or read.previous_listing == read.listing:
        return when, None
    import xlrd
    from publish_resident_registry import XLRD_VERSION, xls_rows
    from publish_urban_redevelopment import read_totals as projects
    from publish_urban_district_plans import read_totals as districts

    district = read.feed_code == "district-plan-inventory"
    title = "地区計画" if district else "市街地再開発事業"
    require(xlrd.__version__ == XLRD_VERSION, "Unexpected XLS reader")
    with xlrd.open_workbook(file_contents=data) as book:
        require(book.sheet_names() == [title], "Unexpected annual survey")
        sheet = book.sheet_by_name(title)
        require(
            sheet.ncols == (20 if district else 18) and 67 <= sheet.nrows <= 20000,
            "Annual dimensions changed",
        )
        entry = {
            "worksheet": title,
            "worksheet_max_row": sheet.nrows,
            "worksheet_max_column": sheet.ncols,
            "file": "source.xls",
        }
    records = xls_rows(data, entry)
    prefs = {p: CODES[p] for p in PREFS}

    def record(code, counts):
        return {
            "key": "districts" if district else "redevelopment",
            "area": code,
            "period": when,
            "cities": counts[0],
            "districts": counts[1],
            "corrected": selected["correctedOn"],
            "url": url,
        }

    if district:
        total, totals = districts(records, prefs, when)
        rows = [record(prefs[p], value) for p, (_, value) in totals.items()]
    else:
        total, totals, first = projects(records, prefs, when)
        require(len(records[first:]) == total[1], "The number of districts and details disagree")
        rows = [
            record(code, (r["cityCount"], r["districtCount"]))
            for code, r in totals.items()
            if r["sourceRow"] is not None
        ]
    return when, [record("00000", total), *rows]


def census_moves(read, index):
    # Excel is ~22 MB compressed and ~160 MB of cells. Recheck the e-Stat revision before
    # retrieving it. The Ministry's separately labelled imputed series is intentional.
    year, stamp, url = table(
        read.page(index).articles,
        "表番号1男女、年齢(5歳階級)、5年前の常住地・現住地別人口-全国、都道府県、市区町村",
    )
    through = year + "-10-01"
    read.listing = digest([url, year, stamp, "imputed-residence-v1"])
    if read.previous_listing == read.listing:
        return through, None
    book = Workbook(read(url, 32 * 1024**2), large_table=True)
    groups = defaultdict(dict)
    labels = {
        "R1_(再掲)5歳以上": "fivePlus",
        "R4_(再掲)65歳以上": "older",
        "02_5~9歳": "age5To9",
        "03_10~14歳": "age10To14",
        "05_20~24歳": "age20To24",
        "06_25~29歳": "age25To29",
        "07_30~34歳": "age30To34",
        "08_35~39歳": "age35To39",
    }
    required = {
        1: "【不詳補完値】令和" + str(int(year) - 2018) + "年国勢調査移動人口の男女・年齢等集計",
        2: "第1表男女、年齢(5歳階級)、5年前の常住地・現住地別人口-全国、都道府県、市区町村",
    }
    headers = set()
    for i, r in book.stream("wf01"):
        if i in required:
            require(compact(r[0]) == required[i], "Census revision, year or imputation changed")
            headers.add(i)
        if i == 7:
            require(
                compact(r[5]) == "0_常住者(現住地による人口)"
                and r[12:15] == ["00212_県内他市町村から", "00213_他県から", "0022_国外から"],
                "Census origin columns changed",
            )
            headers.add(i)
        if i == 9:
            require(r[5:15] == ["人"] * 10, "Census unit changed")
            headers.add(i)
        if i <= 10 or r[3] != "0_総数" or compact(r[4]) not in labels:
            continue
        require(headers == {1, 2, 7, 9}, "Missing census definitions")
        code, name = r[2].split("_", 1)
        key = labels[compact(r[4])]
        cohort = groups[code, name]
        require(key not in cohort, "Duplicate census origin band")
        cohort[key] = [number(r[j], nullable=True) for j in (5, 12, 13, 14)]
    require(len(groups) >= 1800, "Incomplete census residence coverage")
    result = []
    for (code, name), cohorts in groups.items():
        require(set(cohorts) == set(labels.values()), "Missing origin band")
        result.append(
            {
                "area": code,
                "name": name,
                "period": through,
                "key": "residence-five-years-prior",
                "updated": stamp,
                "byAge": cohorts,
            }
        )
    return through, result


def local_projections(read, index):
    from publish_population_projections import (
        read_national,
        read_hamamatsu,
        compare_prefectures,
        compare_hamamatsu,
        YEARS,
        OLD_HAMAMATSU,
    )

    (url,) = [
        u for u, t in read.page(index).links if "地域別将来推計人口" in compact(t) and "市区町村" in t
    ]
    page = read.page(url)

    def workbook(suffix):
        (source,) = {u for u, t in page.links if u.endswith("/" + suffix + ".xlsx") and "階級別" in t}
        data = read(source)
        Workbook(data)
        return BytesIO(data)

    national = read_national(workbook("suikei_kekka"))
    new_wards = read_hamamatsu(workbook("sankou1"))
    compare_prefectures(national)
    compare_hamamatsu(national["22130"], new_wards)
    rows = []
    for code, area in (national | new_wards).items():
        # Hamadori is a combined area. Neither split it nor assign it to a municipality.
        if code == "07999" or code in OLD_HAMAMATSU:
            continue
        for year in YEARS:
            record = area["series"][year]
            rows.append(
                {
                    "area": code,
                    "period": str(year),
                    "key": "age-structure",
                    "population": record["population"],
                    "under15": record["ageGroups"]["0-14"],
                    "over74": record["ageGroups"]["75+"],
                    "kind": record["kind"],
                }
            )
    return str(YEARS[-1]), rows
