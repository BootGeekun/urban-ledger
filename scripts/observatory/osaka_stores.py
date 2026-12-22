"""Aggregate Osaka City store notices. No personal names, addresses or workbook bytes are published."""

from collections import Counter
from datetime import date, timedelta
from calendar import monthrange
import re
from urllib.parse import urljoin

from osaka_city_retail import Listing
from .cities import OSAKA_WARDS
from .inputs import columns, compact, digest, japanese_date, local_base, require, text

BASE = "https://www.city.osaka.lg.jp/keizaisenryaku/"
AREAS = {**OSAKA_WARDS, "大阪市": "27100"}
ACTIONS = {"新5-1": "new", "廃止": "retired"}
OTHER = {"変6-1", "変6-2", "附5-1", "承11-3", "通8-7", "変8-7"}


def sheet_url(body, index, label, slug):
    base = local_base(body, index, BASE)
    listing = Listing()
    listing.attachment_label = label + "(XLS形式"
    listing.feed(text(body))
    listing.close()
    require(
        listing.titles == ["大規模小売店舗立地法(大店立地法)"]
        and len(listing.links) == 1
        and listing.licensed_links == listing.links,
        "Review the Osaka store attachment or CC BY terms",
    )
    url = urljoin(base, listing.links[0])
    date_link = re.fullmatch(
        re.escape(BASE + "cmsfiles/contents/0000373/373985/" + slug) + r"(20[0-9]{6})[.]xls", url
    )
    require(date_link, "Unexpected XLS link")
    return date.fromisoformat(date_link[1]), url


def windows(cutoff):
    require(
        cutoff.month in (3, 6, 9, 12) and cutoff.day == monthrange(cutoff.year, cutoff.month)[1],
        "Expected an end-of-quarter update",
    )
    return [
        (
            cutoff.replace(year=cutoff.year - n - 1) + timedelta(days=1),
            cutoff.replace(year=cutoff.year - n),
        )
        for n in range(3)
    ]


def rows(body, cutoff, inventory):
    import xlrd
    from publish_resident_registry import XLRD_VERSION

    require(xlrd.__version__ == XLRD_VERSION, "Check pinned XLS reader")
    with xlrd.open_workbook(file_contents=body) as book:
        title = r"大店立地法市内店舗一覧" if inventory else r"大規模小売店舗立地法届出一覧"
        (sheet,) = book.sheets()
        m = re.fullmatch(title + r"\((R\d+\.\d+\.\d+)現在\)", compact(sheet.name))
        require(
            m
            and japanese_date(m[1]) == cutoff.isoformat()
            and 250 <= sheet.nrows <= 30000
            and sheet.ncols <= 150,
            "Check city workbook dimensions or reference dates",
        )
        idx, action, district, when = columns(
            sheet.row_values(0), ["整理番号", "届出区分", "区名", "届出日"]
        )
        seen = set()
        for row in range(1, sheet.nrows):
            ward = compact(sheet.cell_value(row, district)) + "区"
            law = compact(sheet.cell_value(row, action))
            code = compact(sheet.cell_value(row, idx))
            require(
                ward in OSAKA_WARDS and code and law in ACTIONS.keys() | OTHER,
                "Check store category or ward",
            )
            value = sheet.cell(row, when)
            if value.ctype == xlrd.XL_CELL_DATE:
                stamp = xlrd.xldate_as_datetime(value.value, book.datemode).date()
            else:
                require(re.fullmatch(r"R\d+\.\d+\.\d+", compact(value.value)), "Expected a filing date")
                stamp = date.fromisoformat(japanese_date(value.value))
            require(date(2000, 6, 1) <= stamp <= cutoff, "Filing date outside the series")
            if not inventory and law in ACTIONS:
                require((code, law) not in seen, "Duplicate establishment or cessation filing")
                seen.add((code, law))
            yield ward, law, stamp


def collect(read, index):
    body = read(index)
    cutoff, main = sheet_url(body, index, "届出一覧", "to")
    ref, stores = sheet_url(body, index, "市内店舗一覧", "si")
    periods = windows(cutoff)
    require(cutoff == ref, "Wait until both city sheets refer to the same day")
    notices = read(main, 6 * 1024**2)
    stock = read(stores, 4 * 1024**2)
    read.listing = digest([read.sources[main], read.sources[stores]])
    if read.planning or read.previous_listing == read.listing:
        return cutoff.isoformat(), None
    items = Counter()
    for ward, _, _ in rows(stock, cutoff, True):
        for area in [ward, "大阪市"]:
            items[area, "stock"] += 1
    floor = cutoff
    for ward, law, stamp in rows(notices, cutoff, False):
        floor = min(floor, stamp)
        if law not in ACTIONS:
            continue
        for lo, hi in periods:
            if lo <= stamp <= hi:
                for area in [ward, "大阪市"]:
                    items[area, hi, ACTIONS[law]] += 1
    require(floor <= periods[-1][0], "Archive no longer spans the comparisons")
    return cutoff.isoformat(), [
        dict(
            area=code,
            key="annual",
            period=cutoff.isoformat(),
            name=name,
            inventory=items[name, "stock"],
            years=[
                [lo.isoformat(), hi.isoformat(), items[name, hi, "new"], items[name, hi, "retired"]]
                for lo, hi in periods
            ],
        )
        for name, code in AREAS.items()
    ]


def check_store_row(row):
    require(
        row["area"] == AREAS[row["name"]]
        and row["key"] == "annual"
        and type(row["inventory"]) is int
        and row["inventory"] > 0,
        "Unexpected store table",
    )
    for (lo, hi), (start, end, a, b) in zip(
        windows(date.fromisoformat(row["period"])), row["years"], strict=True
    ):
        require(
            (lo.isoformat(), hi.isoformat()) == (start, end)
            and all(type(x) is int and 0 <= x < 10000 for x in (a, b)),
            "Unaligned store notices",
        )


def check_city(records):
    require(
        len(records) == 25
        and {r["area"] for r in records} == set(AREAS.values())
        and len({r["period"] for r in records}) == 1,
        "Incomplete Osaka ward list",
    )
    (city,) = [r for r in records if r["area"] == "27100"]
    wards = [r for r in records if r["area"] != "27100"]
    require(city["inventory"] == sum(r["inventory"] for r in wards), "Ward inventory mismatch")
    for i in range(3):
        for j in (2, 3):
            require(city["years"][i][j] == sum(r["years"][i][j] for r in wards), "Ward count mismatch")
