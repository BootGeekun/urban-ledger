"""The public sample is a schema fixture. It is never an observation of present-day addresses."""

from datetime import date
from gzip import GzipFile
from io import BytesIO
import re

from .inputs import Page, compact, csv_rows, digest, require

NEW = (
    "pref_code lg_code machiaza_id machiaza_type_code pref pref_kana pref_roma county county_kana "
    "county_roma city city_kana city_roma ward ward_kana ward_roma kyoto_st kyoto_st_kana kyoto_st_roma "
    "oaza_cho oaza_cho_kana oaza_cho_roma chome chome_kana chome_number chome_roma koaza koaza_kana "
    "koaza_roma oaza_cho_dist koaza_dist rsdt_addr_code rsdt_addr_type_code oaza_cho_aka_flg "
    "koaza_aka_flg status_flg kiban_flg efct_date ablt_date oaza_cho_gj koaza_gj kyoto_st_gj rep_lon rep_lat"
).split()


def inspect_csv(body):
    require(
        len(body) <= 12 * 1024**2 and not body.startswith(b"\xef\xbb\xbf"),
        "Unexpected address CSV format",
    )
    body.decode("utf-8", errors="strict")
    header, *rows = csv_rows(body)
    require(len(header) == len(NEW) and set(header) == set(NEW), "Revalidate the address format")
    indices = [header.index(h) for h in NEW]
    identities = set()
    for values in rows:
        require(len(values) == len(header), "Truncated address sample")
        values = [values[i] for i in indices]
        pref, city, town = values[:3]
        require(
            re.fullmatch(r"[0-9]{2}", pref)
            and re.fullmatch(r"[0-9]{6}", city)
            and city[:2] == pref
            and re.fullmatch("[0-9]{7}", town),
            "Unexpected or shortened area identifier",
        )
        start = date.fromisoformat(values[37])
        require(
            not values[38] or date.fromisoformat(values[38]) >= start, "Address ends before it exists"
        )
        key = (city, town, values[37])
        require(key not in identities, "Repeated address edition")
        identities.add(key)
        lon, lat = values[-2:]
        require(
            (not lon and not lat)
            or (lon and lat and 120 <= float(lon) <= 155 and 20 <= float(lat) <= 46),
            "Unexpected or incomplete address coordinates",
        )
    return len(identities)


def inspect_release(body, format_name, *, published, today, calendar):
    """For a future approved municipal download. A 200 response cannot override the end of updates."""
    start = date.fromisoformat(calendar["freezeStart"])
    end = date.fromisoformat(calendar["freezeEnd"])
    switch = date.fromisoformat(calendar["transition"])
    require(start <= switch <= end, "Address format change plan must be reviewed")
    if today >= switch and format_name == "mt_town":
        return "legacy-frozen"
    if start <= today <= end:
        return "scheduled-pause"
    require(
        published <= today and format_name == "mt_machiaza" and published >= switch,
        "Missing verified post-transition publication date",
    )
    require(len(body) <= 4 * 1024**2 and body.startswith(b"\x1f\x8b"), "Expecting a new municipal gzip")
    with GzipFile(fileobj=BytesIO(body)) as f:
        inspect_csv(f.read(12 * 1024**2 + 1))
    return "checked-format"


def review_fields(rows):
    """The notice groups some adjacent columns, but must still cover the full format."""
    seen = set()
    for row in rows:
        if len(row) < 5 or not row[0][:1].isnumeric():
            continue
        span = re.fullmatch(r"([0-9]+)(?:(から|、)([0-9]+))?", compact(row[0]))
        require(span, "Unexpected address column range")
        first, how, last = span.groups()
        start, end = int(first), int(last or first)
        require(
            1 <= start <= end <= len(NEW) and (how != "、" or end == start + 1),
            "Invalid address field numbers",
        )
        declared = compact(row[1])
        expected = NEW[start - 1 : end]
        labels = "、".join(expected)
        valid = declared == labels or (how == "から" and declared == expected[0] + "から" + expected[-1])
        positions = set(range(start, end + 1))
        require(valid and seen.isdisjoint(positions), "New or repeated address fields require review")
        seen.update(positions)
    require(len(seen) == len(NEW), "Missing address field declarations")


def transition(read, index):
    body = read(index)
    p = Page(body, index)
    text = compact(body.decode("utf-8"))

    def date_in(pattern):
        m = re.search(pattern.replace("DATE", r"(20\d\d)年(\d+)月(\d+)日"), text)
        require(m, "Confirm the Digital Agency's transition calendar")
        return date(*map(int, m.groups())).isoformat()

    published = date_in("公開日:DATE")
    switch = date_in("システム移行日:DATE")
    start = date_in(r"DATEから20\d\d年\d+月\d+日まで")
    end = date_in(r"20\d\d年\d+月\d+日からDATEまで")
    require(
        start <= switch <= end and "現行フォーマットの町字データは更新しません" in text,
        "Old address archive updates or transition notices changed",
    )
    (detail,) = [u for u, t in p.links if u == index + "/summary"]
    (sample,) = [u for u, t in p.links if u.endswith(".csv") and "サンプル" in t]
    rows = read.page(detail).rows
    require(
        ["圧縮形式", "zip", "gzip"] in rows and any("mt_machiaza/city/" in r[-1] for r in rows),
        "Town compression or storage path changed",
    )
    review_fields(rows)
    count = inspect_csv(read(sample))
    return published, [
        {
            "area": "00000",
            "key": "address-transition",
            "period": published,
            "freezeStart": start,
            "transition": switch,
            "freezeEnd": end,
            "formatDigest": digest(NEW),
            "sampleRows": count,
        }
    ]
