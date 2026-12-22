"""Observe late corrections to adopted tables separately from the next survey's publication."""

from datetime import date
from io import BytesIO
import re
from time import sleep
from zipfile import ZipFile
from urllib.parse import urlencode

from .inputs import require

ESTAT = "https://www.e-stat.go.jp/stat-search/"
CENSUS = "census-archive-watch"
HOUSING = "housing-archive-watch"
BUSINESS = "business-archive-watch"
TENURE = "census-rental-tenure"
# Keep table IDs in reviewed code. Inputs may not choose a method, new URL or file kind.
HOUSING_TABLES = {
    "000040210078": ("housing-rent", "2023", "130"),
    "000040209842": ("housing-stock", "2023", "1-2"),
    "000040210035": ("construction-period-rent", "2023", "107-2"),
}
BOOKS = {
    CENSUS: {
        "000040506423": ("census-boundary-totals", "2025"),
        "000032214141": ("census-daytime", "2020"),
    },
    HOUSING: {key: (dataset, year) for key, (dataset, year, _) in HOUSING_TABLES.items()},
    BUSINESS: {
        "000040067800": ("economic-census", "2021"),
        "000040067884": ("economic-census", "2021"),
        "000040067885": ("economic-census", "2021"),
    },
}
TENURE_LIST = (
    ESTAT
    + "files?"
    + urlencode(
        {
            "toukei": "00200521",
            "tstat": "000001230925",
            "tclass1": "000001230928",
            "tclass2": "000001244578",
            "tclass3": "000001250617",
            "page": 1,
            "layout": "dataset",
            "metadata": 1,
            "data": 0,
            "query": '"住宅の所有の関係別一般世帯数－町丁・字等"',
        }
    )
)


def workbook_url(identifier):
    return ESTAT + "file-download?statInfId=" + identifier + "&fileKind=0"


def dataset_page(code):
    return ESTAT + "files?stat_infid=" + next(iter(BOOKS[code]))


def origins(code):
    return (
        dataset_page(code),
        *(workbook_url(k) for k in BOOKS[code]),
        *((TENURE_LIST,) if code == CENSUS else ()),
    )


def collect(read, index):
    from .national import PREFS

    code = read.feed_code
    require(index == dataset_page(code), "Unexpected adopted table list")
    rows = []
    for key, (dataset, year) in BOOKS[code].items():
        if read.pace and rows:
            sleep(1)
        url = workbook_url(key)
        data = read(url, 32 * 1024**2)
        # This is an identity check. A replacement is not interpreted as revised statistics.
        require(data.startswith(b"PK\x03\x04"), "Expected an XLSX response")
        with ZipFile(BytesIO(data)) as book:
            names = book.namelist()
            require(
                {"[Content_Types].xml", "xl/workbook.xml"} <= set(names)
                and any(x.startswith("xl/worksheets/sheet") and x.endswith(".xml") for x in names)
                and len(set(names)) == len(names)
                and len(names) <= 4000,
                "Malformed statistical workbook",
            )
        rows.append(dict(key=key, dataset=dataset, area="00000", period=year, **read.sources[url]))
    if code == CENSUS:
        from collect_census_rental_tenure import LISTING_URL, parse_catalog
        from release_calendar import JST
        from datetime import datetime

        require(TENURE_LIST == LISTING_URL, "Review the adopted tenure series")
        if read.pace:
            sleep(1)
        # 47 metadata comparisons in one request. A listing change needs review before fetching CSVs.
        listing = parse_catalog(
            read(TENURE_LIST).decode("utf-8-sig"),
            {f"{i:02}": p for i, p in enumerate(PREFS, 1)},
            datetime.now(JST).date(),
        )
        for r in listing:
            rows.append(
                dict(
                    key=TENURE,
                    area=r["prefecture_code"] + "000",
                    period="2025",
                    table=r["statistical_table_id"],
                    file=r["catalog_file_id"],
                    edition=r["catalog_release_count"],
                    released=r["catalog_release_or_updated_date"],
                )
            )
    return max(r["period"] for r in rows), rows


def validate_row(code, row):
    if row["key"] == TENURE:
        require(
            code == CENSUS
            and set(row) == {"area", "key", "period", "table", "file", "edition", "released"}
            and row["period"] == "2025"
            and all(re.fullmatch(r"[0-9]{12}", row[k]) for k in ("table", "file"))
            and type(row["edition"]) is int
            and row["edition"] > 0
            and date.fromisoformat(row["released"]) >= date(2026, 12, 1),
            "Unexpected census catalogue stamp",
        )
        return
    require(
        set(row) == {"area", "key", "period", "dataset", "url", "bytes", "sha256"}
        and row["area"] == "00000"
        and BOOKS[code].get(row["key"]) == (row["dataset"], row["period"])
        and row["url"] == workbook_url(row["key"])
        and type(row["bytes"]) is int
        and 0 < row["bytes"] <= 32 * 1024**2
        and re.fullmatch("[a-f0-9]{64}", row["sha256"]),
        "Unregistered statistical table",
    )


def coverage(code, rows):
    books = [r["key"] for r in rows if r["key"] != TENURE]
    require(sorted(books) == sorted(BOOKS[code]), "Incomplete adopted file set")
    if code == CENSUS:
        entries = [r for r in rows if r["key"] == TENURE]
        require(
            sorted(r["area"] for r in entries) == [f"{i:02}000" for i in range(1, 48)]
            and all(len({r[k] for r in entries}) == 47 for k in ("table", "file")),
            "Census listing must cover all prefectures once",
        )


def validate_evidence(code, rows, inputs):
    expected = {
        r["url"]: {k: r[k] for k in ("url", "bytes", "sha256")} for r in rows if r["key"] != TENURE
    }
    actual = {r["url"]: r for r in inputs}
    if code == CENSUS:
        require(actual.pop(TENURE_LIST, None), "Missing tenure catalogue")
    require(expected == actual, "Adopted workbook digest does not match retained evidence")
