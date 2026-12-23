"""Recheck the MLIT catalogue before storing a new national land ZIP."""

from datetime import date
import re
from urllib.request import HTTPRedirectHandler, Request, build_opener

import check_land_prices_update as ksj
from land_archive import CC, LEGACY
from land_sources import check
from source_update_errors import (
    TRANSPORT_ERRORS, declared_length, source_transport, validate_source, verify_received_size,
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_catalog(url):
    limit = 8 * 1024 * 1024
    request = Request(url, headers={"Cache-Control": "no-cache", "Accept-Encoding": "identity"})
    with build_opener(NoRedirect()).open(request, timeout=45) as response:
        check(response.status == 200 and response.geturl() == url
              and response.headers.get_content_type() == "text/html"
              and response.headers.get("Content-Encoding", "identity") == "identity", "unexpected MLIT catalogue")
        length = declared_length(response.headers, limit)
        body = response.read(limit + 1)
        verify_received_size(len(body), length, limit)
        return ksj.OfficialPage(body.decode(response.headers.get_content_charset("utf-8")))


def check_terms(item, latest_year, *, fetch=read_catalog):
    """Check a validated land_sources.entry against the latest series-wide catalogue."""
    series = item["series"]
    as_of = date.fromisoformat(item["date"])
    year = as_of.year
    check(series in ("L01", "L02") and type(latest_year) is int and 2000 <= year <= latest_year < 2100,
          "invalid land catalogue year or series")
    key = f"{series}-{year % 100:02d}"
    name = f"{key}_GML.zip"
    official = f"{ksj.BASE}ksj/gml/data/{series}/{key}/{name}"
    check(item["official"] == official and as_of == date(year, 1 if series == "L01" else 7, 1),
          "unexpected national land ZIP")
    catalog = f"{ksj.BASE}ksj/gml/datalist/KsjTmplt-{series}-{latest_year}.html"
    with validate_source(*TRANSPORT_ERRORS, LookupError, AttributeError), source_transport():
        page = fetch(catalog)
        # The same terms cell covers both periods. A CC prefix alone could hide
        # a new restriction, including a restriction on earlier editions.
        cutoff = 2019 if series == "L01" else 2018
        expected = f"{cutoff}年（平成{cutoff - 1988}年）以降：オープンデータ（CC_BY_4.0） 上記以外：商用可"
        agreements, files = [], []
        for cells, links in zip(page.rows, page.row_links, strict=True):
            urls = [ksj.official_url(link, catalog) for link in links]
            if cells and "使用許諾条件" in cells[0]:
                agreements.append((cells, urls))
            national = len(cells) > 2 and cells[0] == "全国" and cells[2].startswith(f"{year}年")
            if national or name in cells or official in urls:
                files.append((cells, urls))
        check(agreements == [(["このデータの使用許諾条件", expected],
                              [ksj.BASE + "ksj/other/agreement_01.html"])],
              f"{series} {year}: review the MLIT redistribution terms")
        check(len(files) == 1, f"{name}: missing or ambiguous national listing")
        row, urls = files[0]
        check(len(row) >= 5 and row[0] == "全国" and row[4] == name and urls == [official]
              and re.fullmatch(rf"{year}年(?:（(?:平成|令和)(?:元|[0-9]+)年）)?", row[2])
              and all(cell in ("", "file_download star") for cell in row[5:]),
              f"{name}: inconsistent national listing")
    return catalog, CC if year >= cutoff else LEGACY
